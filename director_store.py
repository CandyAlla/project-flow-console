"""Durable per-version dispatch choices, leases and task bindings for the manager."""

from __future__ import annotations

from contextlib import closing, contextmanager
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any
import uuid

from task_manager import Manager, ManagerError, _now, _project, _text, enabled as manager_enabled


UNASSIGNED = "__unassigned__"
LEASE_SECONDS = 120
STATUSES = {"queued", "preparing", "running", "review", "repair", "waiting", "blocked", "completed", "archived_unverified"}
OWNER_SEPARATOR = re.compile(r"[,，、;；/|\r\n]")
INACTIVE_PROGRESS = {"completed", "cancelled", "deferred", "merged", "merged_inactive"}
_observed_managed_tasks = set()


def active_versions(root: Path, project: str | None = None) -> list[tuple[str, str]]:
    """Scheduler probe. Leave disabled and pre-director installations untouched."""
    database = Path(root).resolve() / "manager.sqlite3"
    if not manager_enabled(root) or not database.is_file():
        return []
    if project is not None:
        _project(project)
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='director_settings'").fetchone():
            return []
        if project is None:
            return db.execute("SELECT project_id,version FROM director_settings WHERE enabled=1 ORDER BY project_id,version").fetchall()
        return db.execute("SELECT project_id,version FROM director_settings WHERE enabled=1 AND project_id=? ORDER BY version", (project,)).fetchall()


def bound_predecessors(root, project, task_id, version=""):
    """Read existing overlap receipts without creating or upgrading a manager database."""
    database = Path(root).resolve() / "manager.sqlite3"
    if not task_id or not manager_enabled(root) or not database.is_file():
        return []
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            bound = db.execute("""SELECT r.id, json_extract(r.data, '$.version') AS version
                FROM bindings b JOIN requirements r ON r.id=b.requirement_id AND r.project_id=b.project_id
                WHERE b.project_id=? AND b.task_id=?""", (project, task_id)).fetchone()
            if not bound or not bound["version"] or version and version != bound["version"]:
                return []
            settings = DirectorStore._settings(db, project, bound["version"])
            if not settings["enabled"]:
                return []
            active = {row["bound_task"]: row for row in DirectorStore._rows(db, project, bound["version"])
                      if row["started"] and row["bound_task"] == row["reserved_task"] and row["manual"] != 0}
            if task_id not in active:
                return []
            dependencies = json.loads(active[task_id]["prerequisites"] or "[]")
            return [(row["taskId"], row["commitId"]) for row in dependencies
                    if isinstance(row, dict) and row.get("taskId") in active and row["taskId"] != task_id
                    and active[row["taskId"]]["status"] in {"waiting", "running", "completed"}
                    and isinstance(row.get("commitId"), str)]
    except (sqlite3.DatabaseError, TypeError, KeyError, ValueError):
        # A missing or expired receipt can never explain an unexpected commit.
        return []


def published_task_decisions(root, project, task_id, *, known_managed=False):
    """Read applicable answers for a currently bound, selected task without initializing a manager."""
    database = Path(root).resolve() / "manager.sqlite3"
    binding = (database, project, task_id)
    if not task_id or not manager_enabled(root) or not database.is_file():
        _observed_managed_tasks.discard(binding)
        return None
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='director_decision_publications'").fetchone():
                _observed_managed_tasks.discard(binding)
                return None
            row = db.execute("""SELECT r.id, s.version, p.answers FROM bindings b
                JOIN requirements r ON r.id=b.requirement_id AND r.project_id=b.project_id
                JOIN director_settings s ON s.project_id=r.project_id AND s.version=json_extract(r.data, '$.version') AND s.enabled=1
                LEFT JOIN director_decision_publications p ON p.project_id=s.project_id AND p.version=s.version
                WHERE b.project_id=? AND b.task_id=?""", (project, task_id)).fetchone()
            if not row:
                _observed_managed_tasks.discard(binding)
                return None
            bound = DirectorStore._rows(db, project, row["version"], row["id"]).fetchone()
            settings = DirectorStore._settings(db, project, row["version"])
            if (not DirectorStore._item(bound, settings, time.time())["selected"]
                    or bound["started"] and bound["reserved_task"] != task_id):
                _observed_managed_tasks.discard(binding)
                return None
            _observed_managed_tasks.add(binding)
            return [answer for answer in json.loads(row["answers"] or "{}").values() if row["id"] in answer["requirementIds"]]
    except (sqlite3.DatabaseError, ValueError, TypeError, KeyError, AttributeError) as exc:
        if known_managed or binding in _observed_managed_tasks:
            raise ManagerError("暂时无法核对托管任务的最新业务决定，请稍后重试。", 409) from exc
        return None


def _version(value: str) -> str:
    value = _text(value, "版本", 500)
    if not value:
        raise ManagerError("请选择版本。")
    return value


def _owner_matches(owner: str, cell: str) -> bool:
    if not owner:
        return False
    name = owner.casefold()
    return any(part.strip().removeprefix("@").strip().casefold() == name for part in OWNER_SEPARATOR.split(cell))


class DirectorStore:
    def __init__(self, root: Path | str):
        self.manager = Manager(root)
        with self.manager._connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS director_settings (
                    project_id TEXT NOT NULL, version TEXT NOT NULL, enabled INTEGER NOT NULL,
                    auto_enroll INTEGER NOT NULL, owner TEXT NOT NULL,
                    PRIMARY KEY(project_id,version)
                );
                CREATE TABLE IF NOT EXISTS director_entries (
                    requirement_id TEXT NOT NULL REFERENCES requirements(id), version TEXT NOT NULL,
                    manual INTEGER, status TEXT NOT NULL DEFAULT 'queued', reason TEXT NOT NULL DEFAULT '',
                    reserved_task TEXT NOT NULL DEFAULT '', started INTEGER NOT NULL DEFAULT 0,
                    lease TEXT NOT NULL DEFAULT '', lease_until REAL NOT NULL DEFAULT 0,
                    claim_binding TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL,
                    analysis_run_id TEXT NOT NULL DEFAULT '', prerequisites TEXT,
                    PRIMARY KEY(requirement_id,version)
                );
                CREATE TABLE IF NOT EXISTS director_resolutions (
                    project_id TEXT NOT NULL, version TEXT NOT NULL, scope TEXT NOT NULL,
                    choice TEXT NOT NULL, order_ids TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(project_id,version,scope)
                );
                CREATE TABLE IF NOT EXISTS director_resolution_sources (
                    project_id TEXT NOT NULL, version TEXT NOT NULL, scope TEXT NOT NULL,
                    run_id TEXT NOT NULL, findings TEXT NOT NULL,
                    PRIMARY KEY(project_id,version,scope),
                    FOREIGN KEY(project_id,version,scope) REFERENCES director_resolutions(project_id,version,scope)
                );
                CREATE TABLE IF NOT EXISTS director_decision_publications (
                    project_id TEXT NOT NULL, version TEXT NOT NULL, run_id TEXT NOT NULL,
                    revision TEXT NOT NULL, answers TEXT NOT NULL,
                    PRIMARY KEY(project_id,version)
                );
            """)
            columns = {"analysis_run_id": "TEXT NOT NULL DEFAULT ''", "prerequisites": "TEXT", "commit_releases": "TEXT",
                       "wait_for_id": "TEXT NOT NULL DEFAULT ''", "wait_since": "TEXT NOT NULL DEFAULT ''"}
            def existing_columns():
                return {row["name"] for row in db.execute("PRAGMA table_info(director_entries)")}
            if columns.keys() - existing_columns():
                db.execute("BEGIN IMMEDIATE")
                for column in columns.keys() - existing_columns():
                    db.execute(f"ALTER TABLE director_entries ADD COLUMN {column} {columns[column]}")
                db.commit()

    @contextmanager
    def _transaction(self, *, write: bool):
        with self.manager._connection() as db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()

    @staticmethod
    def _settings(db, project, version):
        row = db.execute("SELECT * FROM director_settings WHERE project_id=? AND version=?", (project, version)).fetchone()
        return {"projectId": project, "version": version, "enabled": bool(row and row["enabled"]),
                "autoEnroll": bool(row and row["auto_enroll"]), "owner": row["owner"] if row else ""}

    @staticmethod
    def _rows(db, project, version, requirement_id=None, *, waits=False):
        # Keep an accepted choice scoped to its original version after a source moves a need.
        sql = """
            SELECT r.id,r.source_state,json_extract(r.data,'$.owner') AS owner,p.status AS progress,
                   b.task_id AS bound_task,q.manual,q.status,q.reason,q.started,q.reserved_task,
                   q.lease,q.lease_until,q.claim_binding,q.updated_at,q.analysis_run_id,q.prerequisites,q.commit_releases
            """ + (",q.wait_for_id,q.wait_since" if waits else "") + """
            FROM requirements r
            LEFT JOIN bindings b ON b.requirement_id=r.id
            LEFT JOIN requirement_progress p ON p.requirement_id=r.id
            LEFT JOIN director_entries q ON q.requirement_id=r.id AND q.version=?
            WHERE r.project_id=? AND COALESCE(NULLIF(json_extract(r.data,'$.version'),''),?)=?
        """
        args = [version, project, UNASSIGNED, version]
        if requirement_id is not None:
            sql += " AND r.id=?"
            args.append(requirement_id)
        return db.execute(sql + " ORDER BY r.rowid", args)

    @staticmethod
    def _item(row, settings, now):
        auto = (settings["autoEnroll"] and row["source_state"] == "current"
                and row["progress"] not in INACTIVE_PROGRESS
                and _owner_matches(settings["owner"], row["owner"] or ""))
        leased = bool(row["lease"] and row["lease_until"] > now)
        manual = row["manual"]
        selected = bool(manual) if manual is not None else bool(auto or leased or row["started"])
        status = row["status"] or "queued"
        reason = row["reason"] or ""
        if selected and row["started"] and row["bound_task"] != row["reserved_task"]:
            status, reason = "blocked", "关联的执行任务已更换或解除，请核对原任务后恢复关联。"
        elif selected and row["source_state"] != "current" and not row["started"]:
            status, reason = "blocked", "需求来源已变化，等待核对后再派发。"
        return {
            "requirementId": row["id"], "selected": selected,
            "origin": "manual" if manual is not None else ("auto" if selected else ""),
            "status": status if selected else "", "reason": reason if selected else "",
            "analysisRunId": (row["analysis_run_id"] or "") if selected and status == "waiting" else "",
            "taskId": row["bound_task"] or "", "started": bool(row["started"]),
            "canDeselect": bool(selected and not row["started"] and not leased),
            "updatedAt": row["updated_at"] or "",
        }

    def state(self, project: str, version: str, *, include_prerequisites=False) -> dict[str, Any]:
        project, version = _project(project), _version(version)
        with self._transaction(write=False) as db:
            settings = self._settings(db, project, version)
            now = time.time()
            items = []
            for row in self._rows(db, project, version, waits=True):
                item = self._item(row, settings, now)
                waiting = item["status"] == "waiting"
                item["waitForRequirementId"] = (row["wait_for_id"] or "") if waiting else ""
                item["waitSince"] = (row["wait_since"] or item["updatedAt"]) if waiting else ""
                if include_prerequisites:
                    item["prerequisites"] = json.loads(row["prerequisites"]) if row["prerequisites"] else None
                    if row["commit_releases"]:
                        item["commitReleases"] = json.loads(row["commit_releases"])
                items.append(item)
            return {**settings, "items": items}

    def configure(self, project: str, version: str, *, enabled=None, auto_enroll=None, owner=None) -> dict:
        project, version = _project(project), _version(version)
        if version == UNASSIGNED:
            raise ManagerError("请先为需求指定版本，再设置托管。")
        if any(flag is not None and type(flag) is not bool for flag in (enabled, auto_enroll)):
            raise ManagerError("托管和自动加入必须使用布尔值。")
        with self._transaction(write=True) as db:
            known = db.execute("SELECT 1 FROM version_prefs WHERE project_id=? AND version=?", (project, version)).fetchone()
            if not known and not self._rows(db, project, version).fetchone():
                raise ManagerError("该项目中不存在这个版本。", 404)
            settings = self._settings(db, project, version)
            enabled = settings["enabled"] if enabled is None else enabled
            auto_enroll = settings["autoEnroll"] if auto_enroll is None else auto_enroll
            owner = settings["owner"] if owner is None else _text(owner, "负责人", 500).removeprefix("@").strip()
            if OWNER_SEPARATOR.search(owner) or auto_enroll and not owner:
                raise ManagerError("自动入队需要一位负责人的完整姓名。")
            db.execute("""INSERT INTO director_settings VALUES(?,?,?,?,?) ON CONFLICT(project_id,version) DO UPDATE SET
                enabled=excluded.enabled, auto_enroll=excluded.auto_enroll, owner=excluded.owner""",
                       (project, version, int(enabled), int(auto_enroll), owner))
        return self.state(project, version)

    def select(self, project: str, version: str, requirement_id: str, selected: bool) -> dict:
        return self.update_queue(project, version, [{"requirementId": requirement_id, "selected": selected}])

    def update_queue(self, project: str, version: str, changes: list[dict]) -> dict:
        """Apply the edited choices together, leaving other selections and active claims intact."""
        project, version = _project(project), _version(version)
        if version == UNASSIGNED:
            raise ManagerError("请在已指定的版本中勾选需求。")
        if not isinstance(changes, list):
            raise ManagerError("队列选择必须是列表。")
        if not changes:
            return self.state(project, version)
        choices = {}
        for change in changes:
            if not isinstance(change, dict) or type(change.get("selected")) is not bool:
                raise ManagerError("队列选择必须使用布尔值。")
            requirement_id = _text(change.get("requirementId"), "需求标识", 500)
            if not requirement_id or requirement_id in choices:
                raise ManagerError("队列中的需求标识必须非空且唯一。")
            choices[requirement_id] = change["selected"]
        with self._transaction(write=True) as db:
            settings = self._settings(db, project, version)
            now = time.time()
            for requirement_id, selected in choices.items():
                row = self._rows(db, project, version, requirement_id).fetchone()
                if not row:
                    raise ManagerError("该项目和版本中不存在这条需求。", 404)
                item = self._item(row, settings, now)
                if not selected and item["selected"] and not item["canDeselect"]:
                    raise ManagerError("总监已经接手该需求，请在执行任务中查看进度。", 409)
                if row["manual"] == int(selected):
                    continue
                db.execute("""INSERT INTO director_entries(requirement_id,version,manual,updated_at) VALUES(?,?,?,?)
                    ON CONFLICT(requirement_id,version) DO UPDATE SET manual=excluded.manual,
                    status=CASE WHEN excluded.manual=0 THEN 'queued' ELSE status END,
                    reason=CASE WHEN excluded.manual=0 THEN '' ELSE reason END,
                    wait_for_id=CASE WHEN excluded.manual=0 THEN '' ELSE wait_for_id END,
                    wait_since=CASE WHEN excluded.manual=0 THEN '' ELSE wait_since END,
                    analysis_run_id=CASE WHEN excluded.manual=0 THEN '' ELSE analysis_run_id END,
                    lease=CASE WHEN excluded.manual=0 THEN '' ELSE lease END, updated_at=excluded.updated_at""",
                           (requirement_id, version, int(selected), _now()))
        return self.state(project, version)

    def enabled_versions(self, project=None):
        return active_versions(self.manager.root, project)

    def release_dependency(self, project, version, dependent_id, prerequisite_id, task_id, commit_id):
        """Authorize one selected requirement to consume a particular predecessor delivery."""
        project, version = _project(project), _version(version)
        if (not dependent_id or not prerequisite_id or dependent_id == prerequisite_id
                or not isinstance(commit_id, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", commit_id)):
            raise ManagerError("请选择不同的前后序需求，并指定完整的实现提交编号。")
        with self.manager._write(project) as db:
            settings = self._settings(db, project, version)
            before = self._rows(db, project, version, prerequisite_id).fetchone()
            after = self._rows(db, project, version, dependent_id).fetchone()
            if (not before or not task_id or not before["started"]
                    or before["bound_task"] != task_id or before["reserved_task"] != task_id):
                raise ManagerError("前置需求与指定执行任务的关联已变化。", 409)
            if not after or not self._item(after, settings, time.time())["selected"] or after["source_state"] != "current":
                raise ManagerError("后续需求须在当前版本的托管队列中。", 409)
            releases = json.loads(after["commit_releases"] or "{}")
            old = releases.get(prerequisite_id, {})
            if old.get("taskId") == task_id and old.get("commitId") == commit_id:
                return
            if after["started"]:
                raise ManagerError("后续需求已经派发，请核对其已保存的前置成果。", 409)
            now = _now()
            releases[prerequisite_id] = {"taskId": task_id, "commitId": commit_id, "approvedAt": now}
            db.execute("""INSERT INTO director_entries(requirement_id,version,commit_releases,updated_at) VALUES(?,?,?,?)
                ON CONFLICT(requirement_id,version) DO UPDATE SET commit_releases=excluded.commit_releases,
                updated_at=excluded.updated_at""", (dependent_id, version, json.dumps(releases), now))

    def resolutions(self, project: str, version: str) -> dict[str, dict[str, Any]]:
        """Saved conflict choices, keyed by the conflict's sorted requirement-ID scope."""
        project, version = _project(project), _version(version)
        with self._transaction(write=False) as db:
            rows = db.execute("SELECT r.*,s.run_id,s.findings FROM director_resolutions r "
                              "LEFT JOIN director_resolution_sources s USING(project_id,version,scope) "
                              "WHERE r.project_id=? AND r.version=?",
                              (project, version)).fetchall()
        return {row["scope"]: {"requirementIds": row["scope"].split("|"), "choice": row["choice"],
                               "orderIds": [i for i in row["order_ids"].split(",") if i],
                               "runId": row["run_id"] or "", "findings": json.loads(row["findings"] or "[]"),
                               "note": row["note"], "updatedAt": row["updated_at"]} for row in rows}

    def publication(self, project: str, version: str) -> dict:
        with self._transaction(write=False) as db:
            row = db.execute("SELECT run_id,revision,answers FROM director_decision_publications "
                             "WHERE project_id=? AND version=?", (_project(project), _version(version))).fetchone()
        if not row:
            return {"runId": "", "revision": "", "answers": {}}
        return {"runId": row["run_id"], "revision": row["revision"], "answers": json.loads(row["answers"])}

    def publish_decisions(self, project, version, run_id, answers, *, expected_revision, catalog_revision):
        project, version = _project(project), _version(version)
        if not isinstance(expected_revision, str):
            raise ManagerError("缺少已同步答案的修订号，请刷新后重试。")
        revision = uuid.uuid4().hex
        # Use the same catalog revision checked for report freshness. A publish
        # also invalidates any dispatch claim still using the previous answers.
        with self.manager._write(project, catalog_revision) as db:
            row = db.execute("SELECT revision FROM director_decision_publications WHERE project_id=? AND version=?",
                             (project, version)).fetchone()
            if expected_revision != (row["revision"] if row else ""):
                raise ManagerError("该版本的答案已在其他页面更新，请刷新核对后再同步。", 409)
            db.execute("""INSERT INTO director_decision_publications(project_id,version,run_id,revision,answers)
                VALUES(?,?,?,?,?) ON CONFLICT(project_id,version) DO UPDATE SET run_id=excluded.run_id,
                revision=excluded.revision, answers=excluded.answers""",
                       (project, version, run_id, revision, json.dumps(answers, ensure_ascii=False)))
        return {"runId": run_id, "revision": revision, "answers": answers}

    def resolve(self, project: str, version: str, requirement_ids, choice: str,
                order_ids=None, note: str = "", *, run_id="", findings=None, catalog_revision=None) -> dict:
        """Record how the user wants a confirmed rule conflict handled; the scheduler reads it."""
        project, version = _project(project), _version(version)
        if (not isinstance(requirement_ids, list) or len(requirement_ids) < 2
                or any(not isinstance(i, str) or not i or "|" in i or "," in i for i in requirement_ids)
                or len(set(requirement_ids)) != len(requirement_ids)):
            raise ManagerError("请选择冲突涉及的至少两条需求。")
        if choice not in {"serial", "parallel", "hold"}:
            raise ManagerError("排期选择必须是按顺序做、可以并行或继续暂停。")
        order_ids = list(order_ids or [])
        if choice == "serial" and sorted(order_ids) != sorted(requirement_ids):
            raise ManagerError("按顺序做时，需要给出涉及需求的完整先后顺序。")
        if choice != "serial":
            order_ids = []
        note = _text(note, "备注", 2000)
        scope = "|".join(sorted(requirement_ids))
        # Invalidate a claim prepared with a previous hold/order at its next
        # authorization check, exactly as for a changed requirement or binding.
        with self.manager._write(project, catalog_revision) as db:
            known = {row["id"] for row in self._rows(db, project, version)}
            if not set(requirement_ids) <= known:
                raise ManagerError("冲突涉及的需求不属于该项目和版本。", 404)
            db.execute("""INSERT INTO director_resolutions VALUES(?,?,?,?,?,?,?) ON CONFLICT(project_id,version,scope)
                DO UPDATE SET choice=excluded.choice, order_ids=excluded.order_ids, note=excluded.note,
                updated_at=excluded.updated_at""",
                       (project, version, scope, choice, ",".join(order_ids), note, _now()))
            if run_id:
                db.execute("""INSERT INTO director_resolution_sources VALUES(?,?,?,?,?)
                    ON CONFLICT(project_id,version,scope) DO UPDATE SET run_id=excluded.run_id,
                    findings=excluded.findings""", (project, version, scope, run_id, json.dumps(findings, ensure_ascii=False)))
            else:
                db.execute("DELETE FROM director_resolution_sources WHERE project_id=? AND version=? AND scope=?",
                           (project, version, scope))
        return self.resolutions(project, version)

    def still_authorized(self, project, version, requirement_id, token, *, expected_revision=None):
        """Recheck after potentially slow preparation, immediately before a workflow action."""
        if not token or not manager_enabled(self.manager.root):
            return False
        with self._transaction(write=False) as db:
            if expected_revision is not None and self.manager._revision(db, project) != expected_revision:
                return False
            row = self._rows(db, project, version, requirement_id).fetchone()
            settings = self._settings(db, project, version)
            if (not settings["enabled"] or not row or row["lease"] != token or row["lease_until"] <= time.time()
                    or (row["bound_task"] or "") != row["claim_binding"]
                    or (row["started"] and row["bound_task"] != row["reserved_task"])
                    or (not row["started"] and row["source_state"] != "current")):
                return False
            # A live lease makes work visible but cannot authorize a new dispatch
            # when its automatic ownership rule has ceased to match.
            if row["started"] or row["manual"] is not None:
                return bool(row["started"] or row["manual"])
            return (settings["autoEnroll"] and row["progress"] not in INACTIVE_PROGRESS
                    and _owner_matches(settings["owner"], row["owner"] or ""))

    @contextmanager
    def keep_claim(self, project, version, requirement_id, token):
        """Keep the current token alive during checkout. Process exit still releases it by expiry."""
        stop = threading.Event()

        def renew():
            while not stop.wait(LEASE_SECONDS / 3):
                try:
                    with self._transaction(write=True) as db:
                        now = time.time()
                        changed = db.execute("""UPDATE director_entries SET lease_until=? WHERE
                            requirement_id=? AND version=? AND lease=? AND lease_until>?
                            AND EXISTS (SELECT 1 FROM requirements WHERE id=? AND project_id=?)""",
                            (now + LEASE_SECONDS, requirement_id, version, token, now, requirement_id, project))
                        if not changed.rowcount:
                            return
                except ManagerError:
                    # A busy database may recover before expiry; stale tokens cannot revive.
                    continue

        worker = threading.Thread(target=renew, name="director-lease", daemon=True)
        worker.start()
        try:
            yield
        finally:
            stop.set()
            worker.join()

    def claim(self, project: str, version: str, requirement_id: str, *, revisit_completed: bool = False,
              expected_revision: int | None = None) -> dict | None:
        project, version = _project(project), _version(version)
        with self._transaction(write=True) as db:
            if expected_revision is not None and self.manager._revision(db, project) != expected_revision:
                return None
            settings = self._settings(db, project, version)
            row = self._rows(db, project, version, requirement_id).fetchone()
            now = time.time()
            if (not settings["enabled"] or not row or not self._item(row, settings, now)["selected"]
                    or row["status"] == "completed" and not (revisit_completed and row["started"] and row["bound_task"])
                    or (row["lease"] and row["lease_until"] > now)
                    or (row["started"] and row["bound_task"] != row["reserved_task"])
                    or (not row["started"] and row["source_state"] != "current")):
                return None
            task_id = row["bound_task"] or row["reserved_task"] or str(uuid.uuid4())
            token = str(uuid.uuid4())
            db.execute("""INSERT INTO director_entries(requirement_id,version,reserved_task,lease,lease_until,claim_binding,updated_at)
                VALUES(?,?,?,?,?,?,?) ON CONFLICT(requirement_id,version) DO UPDATE SET reserved_task=excluded.reserved_task,
                lease=excluded.lease,lease_until=excluded.lease_until,claim_binding=excluded.claim_binding""",
                       (requirement_id, version, task_id, token, now + LEASE_SECONDS, row["bound_task"] or "", _now()))
            return {"token": token, "taskId": task_id, "bound": bool(row["bound_task"]), "started": bool(row["started"])}

    def finish(self, project: str, version: str, requirement_id: str, token: str,
               status: str, reason: str = "", task_id: str = "", *, analysis_run_id: str = "", prerequisites=None,
               wait_for_id: str = "") -> bool:
        project, version = _project(project), _version(version)
        if status not in STATUSES or not token:
            raise ManagerError("总监执行状态或认领凭据无效。")
        reason = _text(reason, "调度说明", 8000)
        with self._transaction(write=True) as db:
            row = db.execute("""SELECT q.*,b.task_id AS bound_task FROM director_entries q
                JOIN requirements r ON r.id=q.requirement_id LEFT JOIN bindings b ON b.requirement_id=r.id
                WHERE r.project_id=? AND q.version=? AND q.requirement_id=? AND q.lease=?""",
                             (project, version, requirement_id, token)).fetchone()
            if not row:
                return False
            if task_id and task_id != row["reserved_task"]:
                raise ManagerError("派发任务与已认领任务不一致。", 409)
            if task_id and not row["bound_task"] and not row["claim_binding"]:
                # Serialize with manual Manager.bind. A concurrent rebind/unbind wins.
                conflict = db.execute("SELECT 1 FROM bindings WHERE project_id=? AND task_id=?", (project, task_id)).fetchone()
                if not conflict:
                    db.execute("INSERT INTO bindings VALUES(?,?,?)", (requirement_id, project, task_id))
                    db.execute("""INSERT INTO revisions VALUES(?,1) ON CONFLICT(project_id) DO UPDATE SET value=value+1""", (project,))
            started = bool(task_id or row["started"])
            if status != "waiting" or wait_for_id == requirement_id or analysis_run_id:
                wait_for_id = ""
            changed = (status, reason, started, analysis_run_id, wait_for_id) != (
                row["status"], row["reason"], bool(row["started"]), row["analysis_run_id"], row["wait_for_id"])
            updated = _now() if changed or status in {"completed", "archived_unverified"} else row["updated_at"]
            # Upstream status changes can change the sentence without ending the wait.
            wait_since = ""
            if status == "waiting":
                continuing = (row["status"] == "waiting" and row["analysis_run_id"] == analysis_run_id
                              and (wait_for_id and wait_for_id == row["wait_for_id"]
                                   or not row["wait_for_id"] and row["reason"] == reason))
                wait_since = (row["wait_since"] or row["updated_at"]) if continuing else updated
            db.execute("""UPDATE director_entries SET status=?,reason=?,started=?,lease='',lease_until=0,updated_at=?,analysis_run_id=?,
                wait_for_id=?,wait_since=?,prerequisites=COALESCE(prerequisites,?)
                WHERE requirement_id=? AND version=?""", (status, reason, int(started), updated, analysis_run_id,
                wait_for_id, wait_since, json.dumps(prerequisites) if task_id and prerequisites is not None else None, requirement_id, version))
            return True
