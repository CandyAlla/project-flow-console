"""Keep compact intervals from the local macOS power log across rotation."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time

import knowledge_usage


_EMPTY = {"coverage": [], "sleep": []}
_CACHE = {}
_LOCK = threading.Lock()
_DATE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} [+-]\d{4})\s")


def _interval(start, end):
    return {"startedAt": start.isoformat(), "endedAt": end.isoformat()}


def _merge(rows):
    return [_interval(start, end) for start, end in knowledge_usage._intervals(rows)]


def _snapshot(log, until):
    """Only mark a truncated or unmatched sleep/wake span covered when it is paired."""
    sleep = []
    coverage = []
    pending = None
    begin = None
    for line in log.splitlines():
        if begin is None:
            first = _DATE.match(line)
            if first is None:
                continue
            begin = datetime.strptime(first[1], "%Y-%m-%d %H:%M:%S %z")
        event = knowledge_usage._POWER_EVENT.match(line)
        if not event:
            continue
        at = datetime.strptime(event[1], "%Y-%m-%d %H:%M:%S %z")
        if at > until:
            break
        if event[2] == "Sleep":
            if pending is None and begin < at:
                coverage.append(_interval(begin, at))
            # Two sleep entries without a wake leave the intervening span unknown.
            pending = at
        else:
            if pending is not None and at > pending:
                span = _interval(pending, at)
                sleep.append(span)
                coverage.append(span)
            # A wake without a start (e.g. a rotated log beginning asleep)
            # cannot establish whether the preceding interval was awake.
            begin, pending = at, None
    if pending is None and begin and begin < until:
        coverage.append(_interval(begin, until))
    return {"coverage": _merge(coverage), "sleep": _merge(sleep)}


def _load(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return {key: _merge([row for row in value[key] if isinstance(row, dict)]) for key in _EMPTY}
    except (OSError, ValueError, KeyError, TypeError):
        return _EMPTY


def _store(path, history):
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".power-history-", delete=False) as handle:
            name = handle.name
            json.dump(history, handle, separators=(",", ":"))
        os.replace(name, path)
    finally:
        if name and os.path.exists(name):
            os.unlink(name)


def history(runtime_root, *, until=None, refresh=False):
    """Serve cached observations; probe at most once a minute on newer handoffs."""
    if runtime_root is None:
        return _EMPTY
    path = Path(runtime_root) / "handoff-power-history.json"
    with _LOCK:
        cached = _CACHE.get(path)
        previous = cached[1] if cached else _load(path)
        if cached and time.monotonic() - cached[0] < 60:
            return previous
        last = previous["coverage"][-1] if previous["coverage"] else None
        if not refresh and last and until and until <= knowledge_usage._parse_time(last["endedAt"]):
            _CACHE[path] = (cached[0] if cached else float("-inf"), previous)
            return previous
        _CACHE[path] = (time.monotonic(), previous)
        if sys.platform != "darwin":
            return previous
        at = datetime.now(timezone.utc)
        try:
            raw = subprocess.run(["/usr/bin/pmset", "-g", "log"], capture_output=True, text=True,
                                 errors="replace", timeout=8, check=True)
            newer = _snapshot(raw.stdout, at)
            if not newer["coverage"]:
                return previous
            merged = {key: _merge(previous[key] + newer[key]) for key in _EMPTY}
            _CACHE[path] = (time.monotonic(), merged)
            _store(path, merged)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass  # Preserve earlier observations even if collection or persistence fails.
        return _CACHE[path][1]
