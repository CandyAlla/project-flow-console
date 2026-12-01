"""Run and measure one isolated Plan CLI invocation."""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
from queue import Empty, Full, Queue
import re
import selectors
import signal
import stat
import subprocess
import tempfile
import threading
import time


_TOOLS = {"command_execution", "file_change", "mcp_tool_call", "collab_tool_call", "web_search"}
_ITEMS = _TOOLS | {"agent_message", "reasoning", "todo_list"}
_EVENTS = {"thread.started", "turn.started", "turn.completed", "turn.failed", "error",
           "item.started", "item.updated", "item.completed"}
_TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens",
                 "reasoning_output_tokens", "total_tokens")
_LINE_LIMIT = 4_000_000


@dataclass(frozen=True)
class TrialConfig:
    idle_timeout: float = 120
    hard_timeout: float = 600
    closeout_timeout: float = 45
    poll_interval: float = 0.1
    kill_grace: float = 5
    event_tail: int = 160

    def __post_init__(self):
        for value in (self.idle_timeout, self.hard_timeout, self.closeout_timeout,
                      self.poll_interval, self.kill_grace):
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError("Trial timeouts and intervals must be positive and finite.")
        if self.hard_timeout < self.idle_timeout or type(self.event_tail) is not int or not 1 <= self.event_tail <= 200:
            raise ValueError("Trial requires hard_timeout >= idle_timeout and an event tail of 1–200.")


@dataclass
class TrialResult:
    status: str = "running"
    timeout_reason: str | None = None
    timeout_phase: str | None = None
    elapsed_ms: int = 0
    exit_code: int | None = None
    error: str = ""
    turn_completed: bool = False
    result_file_nonempty: bool = False
    usage: dict = field(default_factory=dict)
    milestones: dict = field(default_factory=dict)
    events: list = field(default_factory=list)
    event_count: int = 0
    progress_count: int = 0
    last_progress_ms: int | None = None
    output_sizes: list = field(default_factory=list)
    output_checkpoints: list = field(default_factory=list)
    stderr_summary: dict = field(default_factory=dict)
    phases: list = field(default_factory=list)
    last_agent_message: str = field(default="", repr=False)
    _started: float = field(default_factory=time.monotonic, repr=False)

    def _elapsed(self, at=None):
        return round(((time.monotonic() if at is None else at) - self._started) * 1000)

    @contextmanager
    def phase(self, name):
        """Measure local parsing or rendering in the caller after CLI closeout."""
        phase = {"name": name, "elapsedMs": self._elapsed(), "status": "running"}
        self.phases.append(phase)
        self.milestones.setdefault(name + "_started", {"elapsedMs": phase["elapsedMs"]})
        try:
            yield
        except BaseException:
            phase["status"] = "failed"
            raise
        else:
            phase["status"] = "completed"
        finally:
            ended = self._elapsed()
            phase["durationMs"] = ended - phase["elapsedMs"]
            self.milestones[name + "_finished"] = {"elapsedMs": ended}

    def to_dict(self):
        """Project an explicit trace schema, excluding all agent content."""
        return {
            "version": 1, "status": self.status, "timeoutReason": self.timeout_reason,
            "timeoutPhase": self.timeout_phase, "elapsedMs": self.elapsed_ms,
            "exitCode": self.exit_code, "error": self.error, "turnCompleted": self.turn_completed,
            "agentMessage": bool(self.last_agent_message), "resultFileNonempty": self.result_file_nonempty,
            "usage": self.usage, "milestones": self.milestones, "events": self.events,
            "eventCount": self.event_count, "outputSizes": self.output_sizes,
            "progressCount": self.progress_count, "lastProgressMs": self.last_progress_ms,
            "outputCheckpoints": self.output_checkpoints,
            "stderrSummary": self.stderr_summary, "phases": self.phases,
        }


def _diagnostic(raw):
    """Record classifications only. CLI stderr may contain credentials or request data."""
    for category, pattern in (
        ("mcp_startup", rb"mcp.{0,120}(?:startup|failed|timeout|error)|(?:failed|error).{0,120}mcp"),
        ("authentication", rb"\b(?:401|403|unauthorized|authentication|credential)\b"),
        ("service", rb"\b(?:429|502|503|504|disconnected|reconnect(?:ing)?)\b"),
        ("config", rb"\b(?:config(?:uration)?|deprecated)\b"),
        ("timeout", rb"\b(?:timeout|timed out)\b"),
    ):
        if re.search(pattern, raw, re.I):
            return category
    return "other"


def _file_state(path):
    try:
        info = path.lstat()
        if stat.S_ISREG(info.st_mode):
            return info.st_size, info.st_mtime_ns, info.st_ino
    except OSError:
        pass
    return None


def _signal_group(process, sig):
    try:
        os.killpg(process.pid, sig)  # start_new_session makes pid the private group ID.
    except ProcessLookupError:
        pass


def _reap(process, grace):
    _signal_group(process, signal.SIGTERM)
    try:
        process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        _signal_group(process, signal.SIGKILL)
        process.wait(timeout=grace)
    else:
        # The leader can exit before a descendant holding its pipes.
        _signal_group(process, signal.SIGKILL)


def _tool_succeeded(item, item_type):
    if item_type == "command_execution":
        return type(item.get("exit_code")) is int and item["exit_code"] == 0
    if item.get("error") or item.get("status") in ("failed", "error", "cancelled", "canceled"):
        return False
    return item.get("status") in (None, "completed", "succeeded", "success", "ok")


def _read_lines(stream, buffer):
    """Yield bounded binary lines from each ready pipe, including a last partial line."""
    data = os.read(stream.fileno(), 65536)
    if not data:
        lines = [buffer[0]] if buffer[0] is not None and buffer[0] else []
        return lines, True
    lines = data.split(b"\n")
    first = buffer[0] + lines[0] if buffer[0] is not None else None
    if len(lines) == 1:
        buffer[0] = first if first is not None and len(first) <= _LINE_LIMIT else None
        return [], False
    buffer[0] = lines[-1]
    return [line for line in [first, *lines[1:-1]] if line is not None and len(line) <= _LINE_LIMIT], False


def run_trial(command, cwd, *, config=None, env=None, output_paths=(), evidence_path=None, report_is_valid=None):
    """Observe a trusted argv in a temporary checkout. Return bounded diagnostic data."""
    config = config or TrialConfig()
    cwd = Path(cwd).resolve(strict=True)
    paths = [cwd / Path(path) for path in output_paths]
    if isinstance(command, (str, bytes)) or not command:
        raise ValueError("Trial command must be an argument sequence.")
    initial_files = [_file_state(path) for path in paths]
    files = list(initial_files)
    events = deque(maxlen=config.event_tail)
    outputs = deque(maxlen=config.event_tail)
    completed_items = set()
    running_items = set()
    result = TrialResult()
    last_progress = result._started
    completed_at = None
    exited_at = None
    turn_failed = False
    snapshot_key = None
    pending_reports = Queue(maxsize=1)
    valid_report_times = Queue(maxsize=1)
    validation_done = threading.Event()

    def validate_reports():
        while not validation_done.is_set():
            entry = pending_reports.get()
            if entry is None:
                break
            content, received_at = entry
            if report_is_valid(content):
                try:
                    valid_report_times.put_nowait(received_at)
                except Full:
                    pass
                break

    if report_is_valid is not None:
        threading.Thread(target=validate_reports, name="plan-report-check", daemon=True).start()

    def snapshot(*, force=False):
        nonlocal snapshot_key
        key = len(result.milestones), result.progress_count, tuple(files)
        if not force and (evidence_path is None or key == snapshot_key):
            return
        result.events = list(events)
        result.output_checkpoints = list(outputs)
        result.output_sizes = [state[0] if state else None for state in files]
        result.result_file_nonempty = any(current and current[0] and current != baseline
                                          for current, baseline in zip(files, initial_files))
        result.elapsed_ms = result._elapsed()
        if evidence_path is None:
            return
        destination = Path(evidence_path)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                             delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(result.to_dict(), stream, ensure_ascii=False)
            temporary.replace(destination)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        snapshot_key = key

    def mark(name, at, *, latest=False):
        if latest or name not in result.milestones:
            result.milestones[name] = {"elapsedMs": result._elapsed(at)}

    def observe_report(content, now):
        if report_is_valid is not None and "valid_report_received" not in result.milestones:
            try:
                pending_reports.put_nowait((content, now))
            except Full:
                pass

    def observe_validated_report():
        try:
            at = valid_report_times.get_nowait()
        except Empty:
            return
        mark("valid_report_received", at)
        if at > last_progress:
            advance(at)

    def advance(now):
        nonlocal last_progress
        last_progress = now
        result.progress_count += 1
        result.last_progress_ms = result._elapsed(now)

    def observe(raw, now):
        nonlocal completed_at, turn_failed
        try:
            event = json.loads(raw)
        except (ValueError, RecursionError):
            return
        if not isinstance(event, dict):
            return
        kind = event.get("type")
        kind = kind if isinstance(kind, str) and kind in _EVENTS else "other"
        item = event.get("item")
        item = item if isinstance(item, dict) else {}
        item_type = item.get("type")
        item_type = item_type if isinstance(item_type, str) and item_type in _ITEMS else "other"
        row = {"elapsedMs": result._elapsed(now), "type": kind}
        mark("first_event", now)
        if kind.startswith("item."):
            row["itemType"] = item_type
        if item_type in _TOOLS and kind in {"item.started", "item.completed"}:
            # Codex's IDs correlate starts with completions without exposing
            # command contents in the trace. Ignore repeated completions.
            identity = item.get("id")
            identity = (item_type, identity if isinstance(identity, str) and 0 < len(identity) <= 128 else "")
            if kind == "item.started":
                mark("first_tool_started", now)
                if identity not in completed_items and len(running_items) < 10000:
                    running_items.add(identity)
            else:
                running_items.discard(identity)
                mark("first_tool_completed", now)
                row["success"] = _tool_succeeded(item, item_type)
                if row["success"] and identity not in completed_items and len(completed_items) < 10000:
                    completed_items.add(identity)
                    mark("first_successful_tool_completed", now)
                    mark("last_tool_completed", now, latest=True)
                    if item_type == "command_execution":
                        mark("first_successful_command_completed", now)
                    advance(now)
        if kind == "item.completed" and item_type == "agent_message":
            message = item.get("text")
            if isinstance(message, str) and message.strip():
                result.last_agent_message = message
                mark("first_agent_message", now)
                observe_report(message, now)
        if kind == "turn.completed" and completed_at is None:
            completed_at = now
            advance(now)
            result.turn_completed = True
            mark("turn_completed", now)
            usage = event.get("usage")
            if isinstance(usage, dict):
                result.usage = {key: usage[key] for key in _TOKEN_FIELDS
                                if type(usage.get(key)) is int and 0 <= usage[key] <= 2**53}
        if kind == "turn.failed":
            turn_failed = True
            mark("turn_failed", now)
        if kind in {"turn.failed", "error"}:
            row["category"] = _diagnostic(raw)
        result.event_count += 1
        events.append(row)

    def observe_outputs(now):
        for index, path in enumerate(paths):
            current = _file_state(path)
            if current == files[index]:
                continue
            files[index] = current
            size = current[0] if current else None
            outputs.append({"outputIndex": index, "elapsedMs": result._elapsed(now), "size": size})
            if size and current != initial_files[index]:
                mark("output_file_nonempty", now)
                if (report_is_valid is not None and "valid_report_received" not in result.milestones
                        and size <= _LINE_LIMIT):
                    try:
                        with path.open("rb") as stream:
                            content = stream.read(_LINE_LIMIT + 1)
                        if len(content) <= _LINE_LIMIT:
                            observe_report(content.decode("utf-8"), now)
                    except (OSError, UnicodeError):
                        pass

    try:
        process = subprocess.Popen(list(command), cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    except OSError as exc:
        validation_done.set()
        try:
            pending_reports.put_nowait(None)
        except Full:
            pass
        result.status = "spawn_failed"
        result.error = type(exc).__name__
        snapshot(force=True)
        return result

    mark("process_spawned", time.monotonic())
    finished = False
    try:
        snapshot()
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ, ("stdout", [b""]))
            selector.register(process.stderr, selectors.EVENT_READ, ("stderr", [b""]))
            while True:
                closeout_start = completed_at if completed_at is not None else exited_at
                deadline = min(result._started + config.hard_timeout,
                               last_progress + config.idle_timeout if closeout_start is None
                               else closeout_start + config.closeout_timeout)
                wait = max(0.0, min(config.poll_interval, deadline - time.monotonic()))
                for key, _ in selector.select(wait):
                    channel, buffer = key.data
                    lines, eof = _read_lines(key.fileobj, buffer)
                    now = time.monotonic()
                    for line in lines:
                        if channel == "stdout":
                            observe(line, now)
                        elif line.strip():
                            category = _diagnostic(line)
                            result.stderr_summary[category] = result.stderr_summary.get(category, 0) + 1
                    if eof:
                        selector.unregister(key.fileobj)
                        mark(channel + "_eof", now)

                now = time.monotonic()
                observe_outputs(now)
                observe_validated_report()
                if process.poll() is not None and exited_at is None:
                    exited_at = now
                    mark("process_exit", now)
                if exited_at is not None and not selector.get_map():
                    finished = True
                    break
                snapshot()

                closeout_start = completed_at if completed_at is not None else exited_at
                if now - result._started >= config.hard_timeout:
                    result.timeout_reason = "hard"
                elif closeout_start is not None and now - closeout_start >= config.closeout_timeout:
                    result.timeout_reason = "closeout"
                elif closeout_start is None and now - last_progress >= config.idle_timeout:
                    result.timeout_reason = "idle"
                if result.timeout_reason:
                    result.timeout_phase = ("cli_closeout" if closeout_start is not None else
                                            "awaiting_turn_completed" if result.last_agent_message else
                                            "tool_in_progress" if running_items else "model_or_transport")
                    mark("timeout", now)
                    break
    except BaseException:
        result.status = "interrupted"
        raise
    finally:
        validation_done.set()
        try:
            pending_reports.put_nowait(None)
        except Full:
            pass
        try:
            if not finished:
                _reap(process, config.kill_grace)
            result.exit_code = process.poll()
            if result.exit_code is not None:
                mark("process_exit", time.monotonic())
        finally:
            process.stdout.close()
            process.stderr.close()
            if result.status == "interrupted":
                snapshot(force=True)

    now = time.monotonic()
    observe_outputs(now)
    if result.timeout_reason:
        result.status = "timed_out"
    elif turn_failed or result.exit_code != 0 or not result.turn_completed:
        result.status = "failed"
        result.error = ("turn_failed" if turn_failed else
                        "cli_exit_nonzero" if result.exit_code else "missing_turn_completed")
    else:
        result.status = "completed"
    snapshot(force=True)
    return result
