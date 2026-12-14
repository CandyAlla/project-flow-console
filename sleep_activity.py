"""Read-only task activity for macOS idle-sleep protection.

Waiting for a user, evidence or a retry is deliberately activity here.  The
probe never resumes jobs or changes workflow/acceptance state.
"""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time
from typing import Any

import director_store
import task_manager
import task_queue


# Finished reports (including partial/error) are history. Actual blocked
# version work remains covered by selected entries in the enabled director.
ANALYSIS_WAITING = {"queued", "reading", "analyzing", "waiting_materials"}


def task_requires_awake(task: dict[str, Any], state: str | None = None) -> bool:
    """Include established unfinished tasks, but exclude an empty intake draft."""
    bucket = task_queue.queue_state(task, state)
    if bucket in {"archived", "done"}:
        return False
    if bucket in task_queue.ACTIVE_STATES:
        return True
    if state == "error" or task_queue.has_execution_blockers(task):
        return True
    if any(isinstance(task.get(section), dict)
           and task[section].get("status") in task_queue.ERROR_STATUSES
           for section in ("sourceRead", "discussion", "plan", "worktree")):
        return True
    return bool(task.get("stage") not in {None, "", "input"}
                and bucket in {"attention", "pendingTesting"})


def director_requires_awake(root: Path, project_id: str | None = None) -> bool:
    """Inspect selected work in enabled versions without constructing a store."""
    database = Path(root).resolve() / "manager.sqlite3"
    if not database.is_file():
        return False
    settings_path = database.parent / "settings.json"
    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    if not isinstance(settings, dict):
        raise ValueError("Task manager settings are not an object")
    if settings.get("enabled") is not True:
        return False
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='director_settings'").fetchone():
            return False
        sql = "SELECT project_id,version FROM director_settings WHERE enabled=1"
        args = ()
        if project_id is not None:
            sql += " AND project_id=?"
            args = (project_id,)
        for row in db.execute(sql, args).fetchall():
            project, version = row["project_id"], row["version"]
            settings = director_store.DirectorStore._settings(db, project, version)
            for entry in director_store.DirectorStore._rows(db, project, version):
                item = director_store.DirectorStore._item(entry, settings, time.time())
                if item["selected"] and item["status"] not in {"completed", "archived_unverified"}:
                    return True
    return False


class RuntimeActivity:
    """Cache small projections by file identity; refresh atomic replacements."""

    def __init__(self, runtime_base: Path, project_id: str | None = None):
        self.runtime_base = Path(runtime_base).resolve()
        self.project_id = task_manager._project(project_id) if project_id is not None else None
        self._cache: dict[Path, tuple[tuple[int, int, int], Any]] = {}

    def _read(self, path: Path, *, analysis: bool = False) -> Any:
        stat = path.stat()
        signature = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        cached = self._cache.get(path)
        if cached is not None and cached[0] == signature:
            return cached[1]
        if analysis:
            # Reuse the writer's progress-header contract; live reports can be
            # large and change on every streamed model update.
            from task_manager_analysis import _read_progress
            value = _read_progress(path, *signature)
        else:
            with path.open(encoding="utf-8") as handle:
                value = json.load(handle)
        if not isinstance(value, dict):
            raise ValueError(f"Activity record is not an object: {path}")
        if analysis:
            projection = {key: value.get(key) for key in ("projectId", "version", "status", "createdAt")}
            projection["mtimeNs"] = stat.st_mtime_ns
        else:
            projection = task_requires_awake(value)
        self._cache[path] = (signature, projection)
        return projection

    def required(self) -> bool:
        project = self.project_id or "*"
        seen: set[Path] = set()
        required = False
        errors: list[Exception] = []
        for path in self.runtime_base.glob(f"{project}/tasks/*/task.json"):
            seen.add(path)
            try:
                required = bool(self._read(path)) or required
            except FileNotFoundError:
                # Deletion between glob and open is an ordinary task removal.
                continue
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                errors.append(exc)
        root = task_manager.manager_root(self.runtime_base)
        latest: dict[tuple[str, str], dict[str, Any]] = {}
        for path in (root / "analysis").glob("*.json"):
            seen.add(path)
            try:
                run = self._read(path, analysis=True)
            except FileNotFoundError:
                continue
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                errors.append(exc)
                continue
            if self.project_id is not None and run["projectId"] != self.project_id:
                continue
            key = (str(run["projectId"] or ""), str(run["version"] or ""))
            order = (str(run["createdAt"] or ""), run["mtimeNs"])
            previous = latest.get(key)
            if previous is None or order > (str(previous["createdAt"] or ""), previous["mtimeNs"]):
                latest[key] = run
        self._cache = {path: value for path, value in self._cache.items() if path in seen}
        if required or any(run["status"] in ANALYSIS_WAITING for run in latest.values()):
            return True
        try:
            if director_requires_awake(root, self.project_id):
                return True
        except (OSError, ValueError, sqlite3.Error) as exc:
            errors.append(exc)
        if errors:
            # A corrupt unrelated record must never mask a known active job.
            # With no positive evidence, retain the guard's last observation.
            raise errors[0]
        return False
