"""Compare frozen evidence only. This module has no controller or dispatch API."""
from __future__ import annotations

import collections
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import time


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(value):
    return sha(encode(value).encode())


def private_dir(path):
    path.mkdir(mode=0o700, exist_ok=True)
    if path.is_symlink() or not path.is_dir() or path.stat().st_mode & 0o077:
        raise ValueError("unsafe diagnostic directory")
    return path


def _private_file(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_mode & 0o077:
        os.close(fd)
        raise ValueError("unsafe diagnostic file")
    return fd


@contextlib.contextmanager
def slot(directory):
    """Share the four read slots across workers without using production job locks."""
    start = time.monotonic_ns()
    while True:
        for i in range(4):
            fd = _private_file(directory / ("reader-%d.lock" % i))
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                yield i, (time.monotonic_ns() - start) / 1e6
                return
            finally:
                os.close(fd)
        if time.monotonic_ns() - start > 30_000_000_000:
            raise TimeoutError("shadow read slots busy")
        time.sleep(.01)


class Journal:
    """Append-only facts and versioned diagnostic results. No dispatch outbox."""
    def __init__(self, directory, *, readonly=False, existing=False):
        self.path = directory / "evidence.sqlite3"
        if readonly or existing:
            if self.path.is_symlink() or not self.path.is_file():
                raise ValueError("missing diagnostic log")
            access = "ro" if readonly else "rw"
            self.db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=" + access, uri=True, timeout=.25)
            if existing and not readonly:
                self.db.execute("PRAGMA synchronous=FULL")
            return
        os.close(_private_file(self.path))
        self.db = sqlite3.connect(str(self.path), timeout=.25)
        try:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, run TEXT NOT NULL, key TEXT NOT NULL,
                    body TEXT NOT NULL, hash TEXT NOT NULL, UNIQUE(run,key,hash));
                CREATE INDEX IF NOT EXISTS by_run ON events(run,seq);
                CREATE TABLE IF NOT EXISTS results (
                    run TEXT NOT NULL, through INTEGER NOT NULL, root TEXT NOT NULL,
                    report TEXT NOT NULL, checksum TEXT NOT NULL, PRIMARY KEY(run,through));
                CREATE TABLE IF NOT EXISTS ready_times (
                    run TEXT NOT NULL, through INTEGER NOT NULL, stamp TEXT NOT NULL,
                    checksum TEXT NOT NULL, PRIMARY KEY(run,through));
            """)
        except Exception:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def append(self, run, events):
        # Duplicate delivery of a stable source ID is a no-op. Both versions
        # of a conflicting fact remain available for diagnosis.
        before = self.db.total_changes
        with self.db:
            for event in events:
                key = encode([event["phase"], event.get("item", "")])
                body = encode(event)
                self.db.execute("INSERT OR IGNORE INTO events(run,key,body,hash) VALUES(?,?,?,?)",
                                (run, key, body, digest([run, key, body])))
        return self.db.total_changes - before

    def freeze(self, run):
        rows = self.db.execute("SELECT seq,key,body,hash FROM events WHERE run=? ORDER BY seq", (run,)).fetchall()
        if not rows:
            raise ValueError("missing run")
        if any(digest([run, key, body]) != h for _, key, body, h in rows):
            raise ValueError("journal digest mismatch")
        return rows[-1][0], digest([(seq, h) for seq, _, _, h in rows]), tuple(row[2] for row in rows)

    def save(self, run, snapshot, result, *, clock=None):
        through, root, _ = snapshot
        started = time.monotonic_ns()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.freeze(run)[:2] != (through, root):
                return False
            body = encode(result)
            checksum = digest([run, through, root, body])
            inserted = self.db.execute("INSERT OR IGNORE INTO results VALUES(?,?,?,?,?)",
                                       (run, through, root, body, checksum)).rowcount
        # The immutable result itself is the recoverable, local-only notice.
        # Stamp *after* its commit. A crash here leaves a readable notice with
        # unknown timing. A retry cannot fabricate or reset the original time.
        notice = result.get("notice")
        if inserted and notice:
            committed = time.monotonic_ns()
            same_clock = clock and notice["clock"] == clock
            stamp = encode({"readyUnixMs": time.time_ns() // 1000000,
                            "commitMs": round((committed - started)/1e6, 3),
                            "decisionToReadyMs": round((committed - notice["clockNs"])/1e6, 3)
                            if same_clock and committed >= notice["clockNs"] else None})
            with self.db:
                self.db.execute("INSERT INTO ready_times VALUES(?,?,?,?)",
                                (run, through, stamp, digest([checksum, stamp])))
        return True

    def runs(self):
        return [r for r, in self.db.execute("SELECT DISTINCT run FROM events ORDER BY run")]

    def latest(self, run):
        through, root, _ = self.freeze(run)
        row = self.db.execute("SELECT through,root,report,checksum FROM results WHERE run=? ORDER BY through DESC LIMIT 1",
                              (run,)).fetchone()
        if row is None or row[0] < through:
            return None
        if row[0] != through or row[1] != root or row[3] != digest([run, through, root, row[2]]):
            raise ValueError("journal changed after verification")
        result = json.loads(row[2])
        if result.get("notice"):
            stamp = self.db.execute("SELECT stamp,checksum FROM ready_times WHERE run=? AND through=?",
                                    (run, through)).fetchone()
            if stamp:
                if stamp[1] != digest([row[3], stamp[0]]):
                    raise ValueError("notice timestamp changed")
                result["ready"] = json.loads(stamp[0])
        return result


def receipt_info(path):
    """Capture a bounded, redacted view. Never follow a receipt symlink or execute its contents."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size > 32 * 1024 * 1024:
            raise ValueError("invalid receipt")
        raw = source.read(before.st_size + 1)
        current = os.stat(path, follow_symlinks=False)
        if (not os.path.samestat(before, current) or before.st_mtime_ns != current.st_mtime_ns
                or before.st_size != len(raw) or current.st_size != len(raw)):
            raise ValueError("receipt changed")
    result = {"sha256": sha(raw), "size": len(raw)}
    if not raw:
        return result
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError):
        return result
    if not isinstance(data, dict) or not data:
        return result
    verdict = data.get("verdict") or data.get("outcome")
    if not verdict and type(data.get("can_continue")) is bool:
        verdict = "can_continue" if data["can_continue"] else "hold"
    if verdict and verdict not in ("pass", "needs_fix", "blocked", "partial", "ready_for_verification",
                                    "hold", "can_continue", "completed", "failed", "needs_attention"):
        return result
    result.update(reported=verdict or "record", payload=digest(data), findings=[], resolutions=[])
    for field, name in (("findings", "findings"), ("finding_resolutions", "resolutions")):
        if field in data and not isinstance(data[field], list):
            result.pop("reported", None)
            return result
        result[name] = [digest(v) for v in data.get(field, [])]
    result["manual_missing"] = verdict == "ready_for_verification" and not data.get("manual_cases")
    result["external_review"] = bool(data.get("external_chain_review"))
    return result


def edge_key(event):
    return event.get("item", ""), event["phase"]


def edge_digest(edges):
    return digest(sorted(edges, key=edge_key))


def verify(frozen):
    """Reconstruct facts from immutable bytes, independently of the old result.

    A comparison is only about retained evidence. There is deliberately no
    transition from a matching observation to approval, retry or notification.
    """
    facts, issues, gaps = {}, set(), set()
    cancelled = rejected = failed = False
    for raw in frozen:
        event = json.loads(raw)
        key = edge_key(event)
        if event.get("phase") in ("finish", "terminal", "turn"):
            cancelled |= event.get("status") in ("cancelled", "canceled", "interrupted")
            failed |= event.get("status") == "failed"
        if event.get("phase") == "disposition":
            rejected |= event.get("decision") == "rejected"
        if key in facts and encode(event) != encode(facts[key]):
            issues.add("conflicting_event")
        facts.setdefault(key, event)
    def single(phase):
        return facts.get(("", phase), {})

    meta, end, output = single("begin"), single("finish"), single("output")
    reference = end.get("reference", {})
    historical = meta.get("mode") == "history"
    receipt = output.get("receipt", {})
    if not meta or not end:
        gaps.add("unfinished")
    if not all(meta.get(k) for k in ("task", "project", "run", "transport", "stage", "job")):
        gaps.add("incomplete_identity")
    if not meta.get("source_total"):
        gaps.add("source_total_unknown")
    scope = digest(meta)
    if end and end.get("scope") != scope:
        issues.add("scope_mismatch")
    if not historical:
        gaps.add("release_not_evaluated")
    issues.update(reference.get("issues", []))
    terminal = end.get("status")
    items = collections.defaultdict(dict)
    edges = []
    writes = collections.defaultdict(set)
    identity = single("identity")
    for e in facts.values():
        phase = e["phase"]
        if phase != "begin" and e.get("scope", scope) != scope:
            issues.add("scope_mismatch")
        if e.get("run") and e["run"] != meta.get("run"):
            issues.add("foreign_run")
        if any(e.get(key) and identity.get(key) and e[key] != identity[key] for key in ("thread", "turn")):
            issues.add("foreign_turn")
        if phase in ("write_start", "write_end"):
            writes[e["item"]].add(phase)
            if phase == "write_end" and not e.get("fingerprint"):
                gaps.add("write_fingerprint_unknown")
        if e.get("gap"):
            gaps.add(e["gap"])
        if e.get("issue"):
            issues.add(e["issue"])
        if phase in ("start", "end"):
            edges.append(e)
            items[e["item"]][phase] = e
    if any(len(pair) != 2 for pair in writes.values()):
        issues.add("missing_write_edge")
    if failed and terminal == "completed":
        issues.add("failed_turn")
    counts = collections.Counter()
    observed = {}
    for item, pair in items.items():
        # Do not infer source order from arrival order or from tied timestamps.
        start, stop = pair.get("start"), pair.get("end")
        if not start or not stop:
            issues.add("missing_edge")
            continue
        counts["commands"] += 1
        if start.get("at", 0) > stop.get("at", 0):
            issues.add("reversed_clock")
        if start.get("command") != stop.get("command"):
            issues.add("command_changed")
        if not start.get("basis") or not stop.get("basis"):
            gaps.add("basis_unknown")
        elif start["basis"] != stop["basis"]:
            gaps.add("basis_changed")
        code = stop.get("exit")
        if type(code) is not int:
            gaps.add("unknown_exit")
            counts["unknown"] += 1
        if code != 0 or stop.get("status") == "failed":
            counts["failed"] += 1
        if not stop.get("output"):
            gaps.add("output_unknown")
        if not historical and stop.get("status") not in ("completed", "failed"):
            gaps.add("command_status_unknown")
        observed[item] = [stop.get(k) for k in ("command", "exit", "output")]
    for key in ("commands", "failed", "unknown"):
        if "expected_" + key in reference and reference["expected_" + key] != counts[key]:
            issues.add(key + "_count_mismatch")
    if reference.get("edge_digest") and edge_digest(edges) != reference["edge_digest"]:
        issues.add("edge_digest_mismatch")
    if "checkpoints" in reference and observed != reference["checkpoints"]:
        issues.add("checkpoint_mismatch")
    if not reference.get("checkpoint"):
        gaps.add("no_checkpoint")
    if historical:
        # Redacted historical edges are not native tool streams.
        gaps.add("historical_source_partial")
        if reference.get("checkpoint_digest") != single("checkpoint").get("digest"):
            issues.add("checkpoint_mismatch")
        if reference.get("adoptions") != single("adoptions").get("entries"):
            issues.add("adoption_mismatch")
    if not historical:
        if meta.get("transport") == "cli":
            code = output.get("exit_code")
            if type(code) is not int:
                gaps.add("process_exit_unknown")
            elif code != 0 and terminal == "completed":
                issues.add("process_failed")
        elif meta.get("transport") == "app-server":
            identity = single("identity")
            if not identity.get("thread") or not identity.get("turn"):
                gaps.add("unbound_turn")
            elif output and any(identity[k] != output.get(k) for k in ("thread", "turn")):
                issues.add("foreign_turn")
            if output.get("turn_status") != "completed" and terminal == "completed":
                issues.add("turn_not_completed")
        else:
            gaps.add("transport_unknown")
    expected = reference.get("receipt_sha256")
    if expected and expected != receipt.get("sha256"):
        issues.add("receipt_mismatch")
    for key in ("findings", "resolutions"):
        if key in reference and reference[key] != receipt.get(key, []):
            issues.add(key + "_mismatch")
    if terminal == "completed" and not receipt.get("reported"):
        issues.add("missing_or_invalid_receipt")
    if receipt.get("manual_missing"):
        gaps.add("manual_steps_missing")
    if receipt.get("external_review"):
        gaps.add("external_authorization_unverified")
    if not historical and terminal == "completed":
        model = single("validated").get("payload")
        if not model:
            gaps.add("no_independent_receipt_digest")
        elif model != receipt.get("payload"):
            gaps.add("normalized_report_differs")
    # Explicit refusal or cancellation supersedes any successful model output.
    if cancelled:
        observation = "interrupted" if terminal == "interrupted" else "cancelled"
    elif failed:
        observation = "failed"
    elif rejected:
        observation = "rejected"
    elif terminal == "completed":
        observation = receipt.get("reported", "unknown")
    else:
        observation = "unknown"
    if reference.get("decision") and reference["decision"] != observation:
        issues.add("decision_mismatch")
    if reference.get("status") and terminal != reference["status"]:
        issues.add("terminal_mismatch")
    notice = single("decision")
    if notice and (historical or not terminal or notice.get("terminal") != terminal
                   or not meta.get("job") or notice.get("job") != meta["job"]
                   or notice.get("run") != meta.get("run")
                   or notice.get("status") not in {"next_call", "completed", "cancelled", "failed", "superseded"}
                   or (notice.get("status") == "next_call") != bool(notice.get("next"))
                   or notice.get("next") == meta.get("run")
                   or not notice.get("clock") or type(notice.get("clockNs")) is not int):
        issues.add("decision_binding_mismatch")
    if issues or gaps or observation == "unknown":
        evidence = "conflict" if issues else "incomplete"
    else:
        evidence = "consistent"
    return {**({"notice": dict(notice, authority="none")} if notice and not issues else {}),
            "evidence": evidence, "issues": sorted(issues), "gaps": sorted(gaps), "observed": observation,
            "terminal": terminal, "reported": receipt.get("reported"), "receiptBytes": receipt.get("size", 0),
            "edges": len(edges), "commands": counts["commands"], "failed": counts["failed"],
            "unknownExit": counts["unknown"], "findings": len(receipt.get("findings", [])),
            "resolutions": len(receipt.get("resolutions", [])), "checkpoint": bool(reference.get("checkpoint")),
            "authority": "none"}
