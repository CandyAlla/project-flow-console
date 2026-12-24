"""Stage-three shadow consumer. Only writes private diagnostic files.

The controller never waits for, reads or applies a verdict from this module.
"""
from __future__ import annotations

import collections
from concurrent.futures import ThreadPoolExecutor
import contextlib
import contextvars
import functools
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
import uuid

from recheck_evidence import command_text
from shadow_verification import Journal, digest, private_dir, receipt_info, sha, slot, verify

LOG = logging.getLogger(__name__)
NAME = ".shadow-verification"
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="shadow-read")
_condition = threading.Condition()
_pending = collections.OrderedDict()
_running = set()
_losses = set()
_writer = contextvars.ContextVar("shadow_writer", default=None)
_clock = uuid.uuid4().hex


@contextlib.contextmanager
def recording():
    """Reuse one WAL connection per runner, never an uncommitted transaction."""
    session = {}
    token = _writer.set(session)
    try:
        yield
    finally:
        _writer.reset(token)
        if session:
            with contextlib.suppress(Exception):
                session["db"].close()


@contextlib.contextmanager
def _journal(directory):
    session = _writer.get()
    if session is None:
        with contextlib.closing(Journal(_root(directory))) as db:
            yield db
        return
    if not session:
        db = Journal(_root(directory))
        try:
            session.update(db=db, directory=directory, file=db.path.stat())
        except Exception:
            db.close()
            raise
    db = session["db"]
    if (session["directory"] != directory or db.path.is_symlink() or db.path.parent.is_symlink()
            or not os.path.samestat(session["file"], db.path.stat())):
        raise ValueError("stale diagnostic writer")
    yield db


def _label(value):
    return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,160}", value) else ""


def _guard(fn):
    @functools.wraps(fn)
    def protected(directory, run_id, *args, **kwargs):
        if os.environ.get("PROJECT_FLOW_SHADOW", "1") == "0":
            return
        try:
            directory = Path(directory)
            if not _label(run_id) or directory.is_symlink() or not directory.is_dir():
                return
            fn(directory, run_id, *args, **kwargs)
        except Exception as exc:
            # A lost diagnostic must not be confused with successful capture.
            with _condition:
                _losses.add((str(directory), str(run_id)))
            # A rejected/late event can arrive after finish. Persist a separate
            # warning even if the SQLite writer is unavailable.
            with contextlib.suppress(Exception):
                flag = _root(directory) / ("loss-" + digest(run_id))
                fd = os.open(flag, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                os.close(fd)
            LOG.warning("Shadow observation unavailable (%s, %s)", fn.__name__, type(exc).__name__)
    return protected


def _root(directory):
    return private_dir(directory / NAME)


def _slots(directory):
    # Project workers are sibling processes. Only the four diagnostic locks
    # are shared. There is never a claim on an execution slot.
    base = directory.parents[2] if directory.parent.name == "tasks" and len(directory.parents) > 2 else directory
    return private_dir(base / ".shadow-readers")


def _submit(directory, run):
    # Coalesce verification requests, never evidence. Rotate tasks after each
    # frozen prefix, so a hot producer cannot consume all four slots.
    with _condition:
        _pending.setdefault(directory, collections.OrderedDict()).setdefault(run, time.monotonic_ns())
        _pump()


def _pump():
    for directory in list(_pending):
        if len(_running) >= 4:
            break
        if directory in _running:
            continue
        group = _pending.pop(directory)
        run, queued = group.popitem(last=False)
        if group:
            _pending[directory] = group
        _running.add(directory)
        try:
            _pool.submit(_consume, directory, run, queued)
        except Exception:
            _running.remove(directory)
            raise


def _consume(directory, run, queued):
    try:
        where = directory / NAME
        if not where.is_dir() or where.is_symlink():
            return
        with slot(_slots(directory)) as (index, waited):
            start = time.monotonic_ns()
            cpu = time.thread_time_ns()
            with contextlib.closing(Journal(where, readonly=True)) as reader:
                frozen = reader.freeze(run)
            result = verify(frozen[2])
            result.update(reader=index, slotWaitMs=round(waited, 3), queueMs=round((start-queued)/1e6, 3),
                          verifyCpuMs=round((time.thread_time_ns()-cpu)/1e6, 3),
                          verifyMs=round((time.monotonic_ns()-start)/1e6, 3))
        # Task cleanup may have moved this directory after the read. Never
        # create a replacement database for a stale worker.
        with contextlib.closing(Journal(where, existing=True)) as writer:
            writer.save(run, frozen, result, clock=_clock)
    except Exception as exc:
        LOG.warning("Shadow verification pending (%s)", type(exc).__name__)
    finally:
        with _condition:
            _running.discard(directory)
            _pump()
            _condition.notify_all()


def drain(timeout=10):
    """Test/diagnostic helper only. Never called on a production runner path."""
    with _condition:
        return _condition.wait_for(lambda: not (_pending or _running), timeout)


def _record(directory, run, entry, *, check=False):
    with _journal(directory) as db:
        if not db.append(run, [entry]):
            return
        # Bound prefix reads on long runs. A terminal marker, or any event
        # arriving after it, always requests another complete comparison.
        if not check:
            check = db.db.execute("SELECT 1 FROM events WHERE run=? AND key=? LIMIT 1",
                                  (run, '["finish",""]')).fetchone() is not None
            if not check and entry["phase"] == "end":
                count = db.db.execute("SELECT count(*) FROM events WHERE run=?", (run,)).fetchone()[0]
                check = count < 6 or count % 64 in (0, 1)
    if check:
        _submit(directory, run)


def begin(directory, project, task_id, run_id, job_id, transport, stage):
    _begin(directory, run_id, project, task_id, job_id, transport, stage)


@_guard
def _begin(directory, run_id, project, task_id, job_id, transport, stage):
    with _journal(directory) as db:
        # Resume only pending observations, never a historical tool or a job.
        waiting = db.db.execute("""SELECT run FROM events GROUP BY run HAVING max(seq) >
            COALESCE((SELECT max(through) FROM results WHERE results.run=events.run),0)""").fetchall()
        db.append(run_id, [{"phase": "begin", "mode": "live", "project": _label(project),
                            "task": _label(task_id), "run": run_id, "job": _label(job_id),
                            "transport": _label(transport), "stage": _label(stage)}])
    for prior, in waiting:
        if prior != run_id:
            _submit(directory, prior)


def _id(value):
    return digest(value) if value else None


def _item_id(value):
    return sha(value.encode(errors="replace")) if isinstance(value, str) and value else None


@_guard
def identity(directory, run_id, thread_id, turn_id=None):
    _record(directory, run_id, {"phase": "identity", "thread": _id(thread_id), "turn": _id(turn_id)})


def _command(value):
    command = command_text(value)
    return sha(command.encode()) if command else None


@_guard
def event(directory, run_id, event, basis=None, snapshot=None):
    params = event.get("params") or {}
    kind = (event.get("method") or event.get("type") or "").replace("/", ".")
    item = event.get("item") or params.get("item") or {}
    if kind in ("turn.completed", "turn.failed"):
        turn = params.get("turn") or {}
        status = turn.get("status") or ("completed" if kind == "turn.completed" else "failed")
        _record(directory, run_id, {"phase": "turn", "status": _label(status),
                                    "turn": _id(turn.get("id")), "thread": _id(params.get("threadId"))})
        return
    if kind not in ("item.started", "item.completed") or not isinstance(item, dict):
        return
    command = item.get("type") in ("command_execution", "commandExecution")
    writes = item.get("type") in ("fileChange", "file_change")
    if not (command or writes):
        return
    key = _item_id(item.get("id"))
    start = kind == "item.started"
    entry = {"item": key or uuid.uuid4().hex, "phase": "start" if start else "end",
             "thread": _id(params.get("threadId")), "turn": _id(params.get("turnId"))}
    if not key:
        entry["gap"] = "source_id_unknown"
    if writes:
        entry.update(phase="write_start" if start else "write_end", fingerprint=_id(snapshot), ref=digest(item))
        if not start and not snapshot:
            entry["gap"] = "write_fingerprint_unknown"
    else:
        entry.update(command=_command(item.get("command")), basis=_id(basis))
        if not entry["command"]:
            entry["gap"] = "command_unknown"
        if not start:
            output = item.get("aggregated_output", item.get("aggregatedOutput"))
            code = item.get("exit_code", item.get("exitCode"))
            entry.update(exit=code if type(code) is int else None, status=_label(item.get("status")),
                         output=sha(output.encode()) if isinstance(output, str) else None)
    _record(directory, run_id, entry)


@_guard
def output(directory, run_id, output_path, *, exit_code=None, turn_status=None, thread_id=None, turn_id=None):
    path = Path(output_path)
    entry = {"phase": "output", "exit_code": exit_code if type(exit_code) is int else None,
             "turn_status": _label(turn_status), "thread": _id(thread_id), "turn": _id(turn_id)}
    try:
        if path.parent.resolve() != directory.resolve():
            raise ValueError("foreign output")
        entry["file"] = digest(path.name)
        entry["receipt"] = receipt_info(path)
    except (OSError, ValueError):
        entry["gap"] = "receipt_unavailable"
    _record(directory, run_id, entry)


@_guard
def validated(directory, run_id, payload):
    # Compare what the original runner actually returned with the on-disk
    # candidate. Parsing, repair and fallback stay entirely in the controller.
    _record(directory, run_id, {"phase": "validated", "payload": digest(payload)})


@_guard
def finish(directory, run_id, status, *, decision=None, checkpoint=None):
    with _journal(directory) as db:
        row = db.db.execute("SELECT body FROM events WHERE run=? AND key=? ORDER BY seq LIMIT 1",
                            (run_id, '["begin",""]')).fetchone()
    meta = json.loads(row[0]) if row else {}
    ref = {"checkpoint": bool(checkpoint), "issues": []}
    if decision:
        ref["decision"] = _label(decision)
    if checkpoint:
        rows = checkpoint.get("commands") or []
        if (checkpoint.get("runId") != run_id or checkpoint.get("status") != status
                or checkpoint.get("omittedCommands") or any(c.get("runId") != run_id for c in rows)):
            ref["issues"].append("incomplete_checkpoint")
        ref["expected_commands"] = len(rows)
        ref["checkpoints"] = {_item_id(c["eventId"]): [_command(c.get("command")), c.get("exitCode"),
                                                    c.get("outputDigest")] for c in rows}
    with _condition:
        key = (str(directory), str(run_id))
        if key in _losses:
            ref["issues"].append("capture_failed")
            _losses.discard(key)
    _record(directory, run_id, {"phase": "finish", "status": _label(status),
                               "scope": digest(meta), "reference": ref}, check=True)


@_guard
def decision(directory, run_id, saved):
    """Record only a confirmed controller boundary. No executable payload."""
    _record(directory, run_id, {"phase": "decision", "clock": _clock, **saved}, check=True)


@_guard
def disposition(directory, run_id, decision):
    where = directory / NAME
    if decision != "rejected" or where.is_symlink() or not (where / "evidence.sqlite3").is_file():
        return
    with contextlib.closing(Journal(where, readonly=True)) as db:
        if run_id not in db.runs():
            return
    _record(directory, run_id, {"phase": "disposition", "decision": "rejected"}, check=True)
