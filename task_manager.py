"""Opt-in personal requirement catalog, independent of workflow task storage.

Importing this module does no IO. Callers supply a complete reader result and
validate task ownership before binding; this module never reads or writes tasks,
profiles, credentials, or remote services.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from typing import Any, Iterator
from urllib.parse import urlsplit
import uuid


FIELDS = ("title", "version", "priority", "owner", "description", "prdUrl")
PROGRESS_STATUSES = frozenset({
    "not_started", "needs_confirmation", "in_progress", "partial", "implemented",
    "pending_merge", "merged", "merged_inactive", "partially_merged", "not_found",
    "verifying", "verification_failed", "completed",
    "blocked", "deferred", "cancelled", "needs_check",
})
PROJECT_ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_ROWS = 10_000


class ManagerError(ValueError):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def manager_root(runtime_base: Path | str) -> Path:
    return Path(runtime_base).expanduser().resolve(strict=False) / "_personal" / "task-manager"


def enabled(root: Path | str) -> bool:
    """Missing, malformed, or unreadable settings leave the feature disabled."""
    try:
        path = Path(root) / "settings.json"
        if path.stat().st_size > 64 * 1024:
            return False
        value = json.loads(path.read_text(encoding="utf-8"))
        return isinstance(value, dict) and value.get("enabled") is True
    except (OSError, UnicodeError, ValueError):
        return False


def project_versions(runtime_base: Path, project_id: str, *, include_catalog: bool = False) -> tuple[str, list[str]]:
    """Read the current version and, for the picker, the local catalog in the same snapshot."""
    root = manager_root(runtime_base)
    database = root / "manager.sqlite3"
    if not enabled(root) or not database.exists():
        return "", []
    project = _project(project_id)
    versions = []
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=2)) as connection:
            connection.execute("BEGIN")
            rows = connection.execute(
                "SELECT version FROM version_prefs WHERE project_id=? AND status='current' LIMIT 2",
                (project,),
            ).fetchall()
            if include_catalog:
                versions = [row[0] for row in connection.execute(
                    "SELECT version FROM version_prefs WHERE project_id=? "
                    "UNION SELECT json_extract(data, '$.version') FROM requirements WHERE project_id=?",
                    (project, project),
                ) if row[0]]
    except sqlite3.DatabaseError as exc:
        raise ManagerError("无法读取「我的版本任务」中的当前版本。") from exc
    if len(rows) > 1:
        raise ManagerError("请在「我的版本任务」中重新指定一个当前版本。")
    return (rows[0][0] if rows else ""), versions


def current_version(runtime_base: Path, project_id: str) -> str:
    current, _ = project_versions(runtime_base, project_id)
    return current


def bound_task_versions(runtime_base: Path, project_id: str) -> dict[str, str]:
    """Use each bound requirement's version, even when the selected version changes."""
    root = manager_root(runtime_base)
    database = root / "manager.sqlite3"
    if not enabled(root) or not database.is_file():
        return {}
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            rows = db.execute("""SELECT b.task_id, json_extract(r.data, '$.version') FROM bindings b
                JOIN requirements r ON r.id=b.requirement_id AND r.project_id=b.project_id
                WHERE b.project_id=?""", (_project(project_id),))
            return {task: version for task, version in rows if version}
    except sqlite3.DatabaseError as exc:
        raise ManagerError("无法读取任务绑定的版本。") from exc


def bound_requirement_version(runtime_base: Path, project_id: str, task_id: str) -> dict[str, str]:
    """Read exactly one active binding. A selected release or similar title is insufficient."""
    root = manager_root(runtime_base)
    database = root / "manager.sqlite3"
    if not task_id or not enabled(root) or not database.is_file():
        return {}
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            row = db.execute("""SELECT r.id, json_extract(r.data, '$.version') FROM bindings b
                JOIN requirements r ON r.id=b.requirement_id AND r.project_id=b.project_id
                WHERE b.project_id=? AND b.task_id=? AND r.detached=0 AND r.source_state='current'""",
                             (_project(project_id), task_id)).fetchone()
    except sqlite3.DatabaseError as exc:
        raise ManagerError("无法核对任务所属的需求版本。") from exc
    if not row or not isinstance(row[1], str) or not row[1].strip() or row[1] == "__unassigned__":
        return {}
    return {"requirementId": row[0], "version": row[1]}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _text(value: Any, label: str, limit: int = 4000) -> str:
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise ManagerError(f"{label} 必须是长度合适的文本。")
    if any(0xD800 <= ord(character) <= 0xDFFF for character in value):
        raise ManagerError(f"{label} 包含无效字符。")
    return value.strip()


def _project(value: Any) -> str:
    if not isinstance(value, str) or not PROJECT_ID.fullmatch(value):
        raise ManagerError("项目 ID 无效。")
    return value


def _fingerprint(data: dict[str, str]) -> str:
    return hashlib.sha256(_json({key: data.get(key, "") for key in FIELDS}).encode("utf-8")).hexdigest()


def _change_id(source_id: str, identity: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"devconductor:manager:{source_id}:{identity}"))


def _safe_url(candidate: str) -> str:
    candidate = candidate.strip().strip("<>")
    if any(ord(character) < 32 or character.isspace() for character in candidate):
        return ""
    try:
        parsed = urlsplit(candidate)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return ""
        if parsed.username is not None or parsed.password is not None or "\\" in candidate:
            return ""
        parsed.port
    except ValueError:
        return ""
    return candidate


def prd_link_metadata(value: Any) -> dict[str, str]:
    """Keep a PRD hyperlink's supplied label without inventing a document name.

    This pure helper also serves explicit local backfills. Names are display
    metadata; only the safe URL belongs to a requirement's content fingerprint.
    """
    raw = _text(value if value is not None else "", "PRD 链接", 8000)
    markdown = re.search(r"\[((?:\\.|[^\]\\\n])*)\]\(\s*(<?[^<>\s]+>?)\s*\)", raw)
    display_link = re.fullmatch(r"(.*?)\s+\((<?https?://[^\s<>]+>?)\)", raw, re.DOTALL)
    if markdown:
        label, candidate = markdown.groups()
        label = re.sub(r"\\([\\`*_{}\[\]()#+.!>\-])", r"\1", label)
    elif display_link:
        label, candidate = display_link.groups()
    else:
        label, candidate = "", raw
    url = _safe_url(candidate)
    label = label.strip() if url else ""
    if label and _safe_url(label):
        label = ""
    return {"prdUrl": url, "prdTitle": label}


def _safe_link(value: str) -> str:
    """Compatibility helper for callers that only need the hyperlink URL."""
    return prd_link_metadata(value)["prdUrl"]


def _read_time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ManagerError("读取结果的时间格式无效。") from exc
    if parsed.tzinfo is None:
        raise ManagerError("读取结果的时间缺少时区。")
    return parsed


def _source_identity(source: dict[str, Any]) -> str:
    kind = _text(source.get("kind", ""), "表格类型", 80)
    url = _text(source.get("url", ""), "来源链接", 8000)
    if not kind or not url:
        raise ManagerError("读取结果缺少来源类型或链接。")
    if source.get("baseToken") and source.get("tableId"):
        return _json([kind, source["baseToken"], source["tableId"], source.get("viewId", "")])
    return _json([kind, url])


def _prepare(
    read_result: Any, mapping: Any, options: Any
) -> tuple[dict[str, Any], dict[str, str], dict[str, str], list[dict[str, Any]]]:
    if not isinstance(read_result, dict) or read_result.get("complete") is not True:
        raise ManagerError("表格没有完整读取；保留原数据，请重试。")
    source = read_result.get("source")
    fields = read_result.get("fields")
    raw_rows = read_result.get("rows")
    if not isinstance(source, dict) or not isinstance(fields, list) or not isinstance(raw_rows, list):
        raise ManagerError("表格读取结果格式无效。")
    _source_identity(source)
    if len(raw_rows) > MAX_ROWS:
        raise ManagerError(f"个人管理页每个来源最多读取 {MAX_ROWS} 条记录。")
    known_fields: set[str] = set()
    for field in fields:
        if not isinstance(field, dict):
            raise ManagerError("表格字段定义无效。")
        key = _text(field.get("key", ""), "字段标识", 500)
        if not key or key in known_fields:
            raise ManagerError("表格字段标识为空或重复。")
        known_fields.add(key)
    if not isinstance(mapping, dict) or any(key not in FIELDS for key in mapping):
        raise ManagerError("字段映射无效。")
    normalized_mapping = {key: _text(mapping.get(key, ""), "映射字段", 500) for key in FIELDS}
    if not normalized_mapping["title"]:
        raise ManagerError("请选择需求名称对应的字段。")
    if any(value and value not in known_fields for value in normalized_mapping.values()):
        raise ManagerError("映射字段已不存在；保留原数据，请重新确认表头。")
    if not isinstance(options, dict) or any(key not in {"ownerFilter", "defaultVersion"} for key in options):
        raise ManagerError("来源筛选设置无效。")
    normalized_options = {
        "ownerFilter": _text(options.get("ownerFilter", ""), "负责人筛选", 500),
        "defaultVersion": _text(options.get("defaultVersion", ""), "默认版本", 500),
    }
    if normalized_options["ownerFilter"] and not normalized_mapping["owner"]:
        raise ManagerError("设置负责人筛选时，需要先选择负责人字段。")
    rows: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for row in raw_rows:
        if not isinstance(row, dict) or not isinstance(row.get("values"), dict):
            raise ManagerError("表格记录格式无效。")
        record_key = _text(row.get("key") or "", "记录标识", 1000)
        if record_key and record_key in seen_keys:
            raise ManagerError("读取结果含重复记录标识；保留原数据，请重试。")
        if record_key:
            seen_keys.add(record_key)
        data = {}
        for key, field_key in normalized_mapping.items():
            data[key] = _text(
                row["values"].get(field_key, "") if field_key else "",
                f"需求{key}", 120_000 if key == "description" else 8000,
            )
        if not data["title"]:
            continue
        if normalized_options["ownerFilter"].casefold() not in data["owner"].casefold():
            continue
        data["version"] = data["version"] or normalized_options["defaultVersion"]
        data.update(prd_link_metadata(data["prdUrl"]))
        data["sourceUrl"] = _text(row.get("url") or source["url"], "需求来源链接", 8000)
        rows.append({"key": record_key, "data": data, "fingerprint": _fingerprint(data)})
    metadata = {key: source.get(key, "") for key in ("kind", "url", "name", "baseToken", "tableId", "viewId")}
    for key, value in metadata.items():
        metadata[key] = _text(value, f"来源{key}", 8000)
    metadata["fields"] = [
        {"key": field["key"], "name": _text(field.get("name") or field["key"], "字段名", 1000)}
        for field in fields
    ]
    metadata["fetchedAt"] = _text(read_result.get("fetchedAt") or _now(), "读取时间", 100)
    _read_time(metadata["fetchedAt"])
    return metadata, normalized_mapping, normalized_options, rows


class Manager:
    """A small SQLite sidecar. Each write transaction is bounded local work."""

    def __init__(self, root: Path | str, *, read_only: bool = False) -> None:
        self.root = Path(root).expanduser().resolve(strict=False)
        if not enabled(self.root):
            raise ManagerError("个人版本管理器尚未启用。", 403)
        self.database = self.root / "manager.sqlite3"
        self.read_only = read_only
        if read_only:
            return
        self.root.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS revisions (
                    project_id TEXT PRIMARY KEY, value INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS sources (
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, identity TEXT NOT NULL,
                    metadata TEXT NOT NULL, mapping TEXT NOT NULL, options TEXT NOT NULL,
                    snapshot TEXT NOT NULL, refreshed_at TEXT NOT NULL,
                    UNIQUE(project_id, identity)
                );
                CREATE TABLE IF NOT EXISTS requirements (
                    id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id),
                    project_id TEXT NOT NULL, source_key TEXT NOT NULL DEFAULT '',
                    data TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    source_state TEXT NOT NULL DEFAULT 'current',
                    detached INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS requirement_record
                    ON requirements(source_id, source_key)
                    WHERE source_key != '' AND detached = 0;
                CREATE TABLE IF NOT EXISTS bindings (
                    requirement_id TEXT PRIMARY KEY REFERENCES requirements(id),
                    project_id TEXT NOT NULL, task_id TEXT NOT NULL,
                    UNIQUE(project_id, task_id)
                );
                CREATE TABLE IF NOT EXISTS requirement_progress (
                    requirement_id TEXT PRIMARY KEY REFERENCES requirements(id),
                    status TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
                    evidence TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS shared_deliveries (
                    revision INTEGER PRIMARY KEY,
                    requirement_id TEXT NOT NULL REFERENCES requirements(id),
                    project_id TEXT NOT NULL,
                    task_id TEXT NOT NULL, record TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS shared_delivery_latest
                    ON shared_deliveries(project_id,requirement_id,revision);
                CREATE TABLE IF NOT EXISTS changes (
                    id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id),
                    project_id TEXT NOT NULL, kind TEXT NOT NULL,
                    requirement_id TEXT NOT NULL DEFAULT '', incoming TEXT,
                    source_key TEXT NOT NULL DEFAULT '', candidates TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending', updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS version_prefs (
                    project_id TEXT NOT NULL, version TEXT NOT NULL, status TEXT NOT NULL,
                    PRIMARY KEY(project_id, version)
                );
            """)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = None
        try:
            target = self.database.as_uri() + "?mode=ro" if self.read_only else self.database
            connection = sqlite3.connect(target, timeout=2, isolation_level=None, uri=self.read_only)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            yield connection
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                raise ManagerError("管理数据正在更新，请刷新后重试。", 409) from exc
            raise ManagerError("无法读取个人管理数据；原任务数据不受影响。", 500) from exc
        except sqlite3.DatabaseError as exc:
            raise ManagerError("个人管理数据格式异常；请保留文件并检查。", 500) from exc
        finally:
            if connection is not None:
                connection.close()

    @contextmanager
    def _write(self, project_id: str, expected_revision: Any = None) -> Iterator[sqlite3.Connection]:
        _project(project_id)
        if expected_revision is not None and (
            not isinstance(expected_revision, int) or isinstance(expected_revision, bool) or expected_revision < 0
        ):
            raise ManagerError("修订号无效。")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                revision = self._revision(connection, project_id)
                if expected_revision is not None and expected_revision != revision:
                    raise ManagerError("管理数据已变化，请刷新页面后重试。", 409)
                yield connection
                connection.execute(
                    "INSERT INTO revisions(project_id,value) VALUES(?,?) "
                    "ON CONFLICT(project_id) DO UPDATE SET value=excluded.value",
                    (project_id, revision + 1),
                )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    @staticmethod
    def _revision(connection: sqlite3.Connection, project_id: str) -> int:
        row = connection.execute("SELECT value FROM revisions WHERE project_id=?", (project_id,)).fetchone()
        return int(row["value"]) if row else 0

    @staticmethod
    def _source(row: sqlite3.Row) -> dict[str, Any]:
        result = json.loads(row["metadata"])
        result.update({
            "id": row["id"], "projectId": row["project_id"],
            "mapping": json.loads(row["mapping"]), "options": json.loads(row["options"]),
            "refreshedAt": row["refreshed_at"],
        })
        return result

    def state(self, project_id: str) -> dict[str, Any]:
        _project(project_id)
        with self._connection() as connection:
            connection.execute("BEGIN")
            sources = [
                self._source(row) for row in connection.execute(
                    "SELECT * FROM sources WHERE project_id=? ORDER BY rowid", (project_id,)
                )
            ]
            requirements = []
            for row in connection.execute(
                "SELECT r.*,b.project_id AS bound_project,b.task_id,"
                "p.status AS progress_status,p.note AS progress_note,"
                "p.evidence AS progress_evidence,p.updated_at AS progress_updated_at "
                "FROM requirements r "
                "LEFT JOIN bindings b ON r.id=b.requirement_id "
                "LEFT JOIN requirement_progress p ON r.id=p.requirement_id "
                "WHERE r.project_id=? ORDER BY r.rowid", (project_id,),
            ):
                value = json.loads(row["data"])
                value.setdefault("prdTitle", "")
                value.update({
                    "id": row["id"], "sourceId": row["source_id"], "projectId": row["project_id"],
                    "sourceState": row["source_state"], "updatedAt": row["updated_at"],
                    "binding": {"projectId": row["bound_project"], "taskId": row["task_id"]}
                    if row["task_id"] else None,
                    "progress": {
                        "status": row["progress_status"], "note": row["progress_note"],
                        "evidence": row["progress_evidence"], "updatedAt": row["progress_updated_at"],
                    } if row["progress_status"] else None,
                })
                requirements.append(value)
            pending = []
            for row in connection.execute(
                "SELECT * FROM changes WHERE project_id=? AND status='pending' ORDER BY rowid", (project_id,)
            ):
                incoming = json.loads(row["incoming"]) if row["incoming"] else None
                if incoming is not None:
                    incoming.setdefault("prdTitle", "")
                pending.append({
                    "id": row["id"], "sourceId": row["source_id"], "projectId": row["project_id"],
                    "kind": row["kind"], "requirementId": row["requirement_id"],
                    "incoming": incoming,
                    "candidates": json.loads(row["candidates"]), "updatedAt": row["updated_at"],
                })
            prefs = {
                row["version"]: row["status"] for row in connection.execute(
                    "SELECT version,status FROM version_prefs WHERE project_id=?", (project_id,)
                )
            }
            if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='shared_deliveries'").fetchone():
                records = {row["requirement_id"]: {**json.loads(row["record"]), "revision": row["revision"]}
                           for row in connection.execute(
                    """SELECT requirement_id, record, revision FROM shared_deliveries WHERE revision IN
                       (SELECT max(revision) FROM shared_deliveries WHERE project_id=? GROUP BY requirement_id)""",
                    (project_id,))}
                for item in requirements:
                    if item["id"] in records:
                        item["sharedDelivery"] = records[item["id"]]
            return {
                "ok": True, "projectId": project_id, "revision": self._revision(connection, project_id),
                "sources": sources, "requirements": requirements,
                "pendingChanges": pending, "versionPrefs": prefs,
            }

    def get_source(self, source_id: str) -> dict[str, Any]:
        source_id = _text(source_id, "来源标识", 500)
        with self._connection() as connection:
            row = connection.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
            if row is None:
                raise ManagerError("来源不存在。", 404)
            return self._source(row)

    def connect_source(
        self, project_id: str, read_result: Any, mapping: Any, options: Any
    ) -> dict[str, Any]:
        _project(project_id)
        metadata, mapping, options, rows = _prepare(read_result, mapping, options)
        identity = _source_identity(metadata)
        with self._write(project_id) as connection:
            existing = connection.execute(
                "SELECT * FROM sources WHERE project_id=? AND identity=?", (project_id, identity)
            ).fetchone()
            if existing:
                if _read_time(metadata["fetchedAt"]) < _read_time(existing["refreshed_at"]):
                    raise ManagerError("该读取结果已过期，请重新刷新来源。", 409)
                source_id = existing["id"]
                connection.execute(
                    "UPDATE sources SET metadata=?,mapping=?,options=?,snapshot=?,refreshed_at=? WHERE id=?",
                    (_json(metadata), _json(mapping), _json(options), _json(rows), metadata["fetchedAt"], source_id),
                )
                self._reconcile(connection, source_id, project_id, rows)
            else:
                source_id = str(uuid.uuid4())
                connection.execute(
                    "INSERT INTO sources VALUES(?,?,?,?,?,?,?,?)",
                    (source_id, project_id, identity, _json(metadata), _json(mapping),
                     _json(options), _json(rows), metadata["fetchedAt"]),
                )
                for row in rows:
                    self._insert_requirement(connection, source_id, project_id, row)
        return self.state(project_id)

    def refresh_source(
        self, source_id: str, read_result: Any, *, apply_changes: bool = False
    ) -> dict[str, Any]:
        source = self.get_source(source_id)
        metadata, _, _, rows = _prepare(read_result, source["mapping"], source["options"])
        if _source_identity(metadata) != _source_identity(source):
            raise ManagerError("读取结果不属于该来源；原数据保持不变。")
        project_id = source["projectId"]
        with self._write(project_id) as connection:
            # A settings change while the caller was reading must not apply rows
            # interpreted with an obsolete mapping or filter.
            live = connection.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
            if live is None:
                raise ManagerError("来源不存在。", 404)
            if _read_time(metadata["fetchedAt"]) < _read_time(live["refreshed_at"]):
                raise ManagerError("较新的读取结果已经保存，请重新刷新。", 409)
            if json.loads(live["mapping"]) != source["mapping"] or json.loads(live["options"]) != source["options"]:
                raise ManagerError("来源设置已变化，请重新读取。", 409)
            if (read_result.get("versionSync") or {}).get("mode") == "newer_versions":
                # Different views have different source identities. Do not let
                # automatic expansion clone a record already owned by another
                # source; transferring its task/history needs an explicit merge.
                own_keys = {row[0] for row in connection.execute(
                    "SELECT source_key FROM requirements WHERE source_id=?", (source_id,),
                )}
                new_keys = {row["key"] for row in rows if row["key"]} - own_keys
                for other in connection.execute(
                    "SELECT r.source_key,s.metadata FROM requirements r "
                    "JOIN sources s ON r.source_id=s.id "
                    "WHERE r.project_id=? AND r.source_id<>?", (project_id, source_id),
                ):
                    other_source = json.loads(other["metadata"])
                    if (
                        other["source_key"] in new_keys and metadata.get("baseToken") and metadata.get("tableId")
                        and all(metadata.get(key) == other_source.get(key) for key in ("kind", "baseToken", "tableId"))
                    ):
                        raise ManagerError("同一张表存在重叠来源，新版本需求已由另一来源管理；请先整理来源范围。原数据和任务关联已保留。", 409)
            connection.execute(
                "UPDATE sources SET metadata=?,snapshot=?,refreshed_at=? WHERE id=?",
                (_json(metadata), _json(rows), metadata["fetchedAt"], source_id),
            )
            self._reconcile(connection, source_id, project_id, rows)
            if apply_changes:
                summary = self._apply_source_updates(connection, source_id)
                summary["versions"] = list(dict.fromkeys(
                    row["data"]["version"] for row in rows if row["data"]["version"]
                ))
        state = self.state(project_id)
        if apply_changes:
            state["updateSummary"] = summary
        return state

    def _apply_source_updates(self, connection: sqlite3.Connection, source_id: str) -> dict[str, Any]:
        """Apply only stable record identities; unresolved identity choices stay pending."""
        summary = {"added": 0, "updated": 0, "retained": 0, "pending": 0}
        pending = list(connection.execute(
            "SELECT * FROM changes WHERE source_id=? AND status='pending' ORDER BY rowid", (source_id,)
        ))
        for change in pending:
            if change["kind"] == "missing":
                action, count = "ignore", "retained"
            elif change["kind"] == "new" and change["source_key"]:
                action, count = "new", "added"
            elif change["kind"] == "changed" and change["source_key"]:
                exact = connection.execute(
                    "SELECT id FROM requirements WHERE id=? AND source_id=? AND source_key=? AND detached=0",
                    (change["requirement_id"], source_id, change["source_key"]),
                ).fetchone()
                if exact is None:
                    continue
                action, count = "update", "updated"
            else:
                continue
            self._resolve_change(connection, change, action)
            summary[count] += 1
        summary["pending"] = connection.execute(
            "SELECT COUNT(*) FROM changes WHERE source_id=? AND status='pending'", (source_id,)
        ).fetchone()[0]
        return summary

    @staticmethod
    def _insert_requirement(
        connection: sqlite3.Connection, source_id: str, project_id: str, row: dict[str, Any]
    ) -> str:
        requirement_id = str(uuid.uuid4())
        connection.execute(
            "INSERT INTO requirements(id,source_id,project_id,source_key,data,fingerprint,updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (requirement_id, source_id, project_id, row["key"],
             _json(row["data"]), row["fingerprint"], _now()),
        )
        return requirement_id

    @staticmethod
    def _reconcile(
        connection: sqlite3.Connection, source_id: str, project_id: str, rows: list[dict[str, Any]]
    ) -> None:
        old = list(connection.execute(
            "SELECT * FROM requirements WHERE source_id=? AND detached=0 ORDER BY rowid", (source_id,)
        ))
        by_id = {row["id"]: row for row in old}
        by_key = {row["source_key"]: row for row in old if row["source_key"]}
        by_fingerprint: dict[str, list[sqlite3.Row]] = defaultdict(list)
        for old_row in old:
            if not old_row["source_key"]:
                by_fingerprint[old_row["fingerprint"]].append(old_row)
        counts = Counter(row["fingerprint"] for row in rows if not row["key"])
        offsets: Counter[str] = Counter()
        decisions = {
            row["id"]: row for row in connection.execute("SELECT * FROM changes WHERE source_id=?", (source_id,))
        }
        used: set[str] = set()
        keep: set[str] = set()
        uncertain: list[tuple[dict[str, Any], str, sqlite3.Row | None]] = []
        for incoming in rows:
            fingerprint = incoming["fingerprint"]
            if incoming["key"]:
                signature = f"key:{incoming['key']}:{fingerprint}"
            else:
                ordinal = offsets[fingerprint]
                offsets[fingerprint] += 1
                signature = f"content:{fingerprint}:{counts[fingerprint]}:{ordinal}"
            change_id = _change_id(source_id, signature)
            decision = decisions.get(change_id)
            matched = by_key.get(incoming["key"]) if incoming["key"] else None
            if not matched and not incoming["key"] and decision and decision["status"] == "resolved":
                chosen = by_id.get(decision["requirement_id"])
                if chosen and chosen["fingerprint"] == fingerprint and chosen["id"] not in used:
                    matched = chosen
                    keep.add(change_id)
            if not matched and not incoming["key"] and counts[fingerprint] == 1:
                exact = [item for item in by_fingerprint[fingerprint] if item["id"] not in used]
                if len(exact) == 1:
                    matched = exact[0]
            if matched:
                used.add(matched["id"])
                if matched["fingerprint"] == fingerprint:
                    connection.execute(
                        "UPDATE requirements SET data=?,source_state='current' WHERE id=?",
                        (_json(incoming["data"]), matched["id"]),
                    )
                else:
                    uncertain.append((incoming, change_id, matched))
            else:
                uncertain.append((incoming, change_id, None))
        unmatched = [row for row in old if row["id"] not in used]
        candidates = [{"id": row["id"], "title": json.loads(row["data"])["title"]} for row in unmatched]

        def put_change(
            change_id: str, kind: str, incoming: dict[str, Any] | None,
            requirement_id: str, choices: list[dict[str, str]],
        ) -> str:
            keep.add(change_id)
            connection.execute(
                "INSERT INTO changes(id,source_id,project_id,kind,requirement_id,incoming,source_key,candidates,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "kind=excluded.kind,candidates=excluded.candidates,incoming=excluded.incoming",
                (change_id, source_id, project_id, kind, requirement_id,
                 _json(incoming["data"]) if incoming else None,
                 incoming["key"] if incoming else "", _json(choices), _now()),
            )
            status_row = connection.execute("SELECT status FROM changes WHERE id=?", (change_id,)).fetchone()
            return status_row["status"]

        for incoming, change_id, matched in uncertain:
            kind = "changed" if matched else ("ambiguous" if not incoming["key"] and candidates else "new")
            choices = [{"id": matched["id"], "title": json.loads(matched["data"])["title"]}] if matched else candidates
            status = put_change(change_id, kind, incoming, matched["id"] if matched else "", choices)
            if matched:
                connection.execute(
                    "UPDATE requirements SET source_state=? WHERE id=?",
                    ("ignored" if status == "ignored" else "changed", matched["id"]),
                )
        for old_row in unmatched:
            change_id = _change_id(source_id, f"missing:{old_row['id']}")
            status = put_change(
                change_id, "missing", None, old_row["id"],
                [{"id": old_row["id"], "title": json.loads(old_row["data"])["title"]}],
            )
            connection.execute(
                "UPDATE requirements SET source_state=? WHERE id=?",
                ("ignored" if status == "ignored" else "missing", old_row["id"]),
            )
        for old_change in decisions:
            if old_change not in keep:
                connection.execute("DELETE FROM changes WHERE id=?", (old_change,))

    def bind(
        self, requirement_id: str, project_id: str, task_id: str, expected_revision: Any = None
    ) -> dict[str, Any]:
        _project(project_id)
        requirement_id = _text(requirement_id, "需求标识", 500)
        task_id = _text(task_id, "任务标识", 500)
        with self._write(project_id, expected_revision) as connection:
            requirement = connection.execute(
                "SELECT project_id FROM requirements WHERE id=?", (requirement_id,)
            ).fetchone()
            if requirement is None:
                raise ManagerError("需求不存在。", 404)
            if requirement["project_id"] != project_id:
                raise ManagerError("只能关联该需求所属项目的任务。")
            if task_id:
                relation = connection.execute(
                    "SELECT record FROM shared_deliveries WHERE project_id=? AND requirement_id=? ORDER BY revision DESC LIMIT 1",
                    (project_id, requirement_id)).fetchone()
                if relation and json.loads(relation["record"])["status"] != "revoked":
                    raise ManagerError("请先核对并撤销共同交付关系，再改为直接关联。", 409)
                existing = connection.execute(
                    "SELECT requirement_id FROM bindings WHERE project_id=? AND task_id=?", (project_id, task_id)
                ).fetchone()
                if existing and existing["requirement_id"] != requirement_id:
                    raise ManagerError("该任务已经关联其他需求，请先解除原关联。", 409)
                connection.execute(
                    "INSERT INTO bindings VALUES(?,?,?) ON CONFLICT(requirement_id) DO UPDATE SET "
                    "project_id=excluded.project_id,task_id=excluded.task_id",
                    (requirement_id, project_id, task_id),
                )
            else:
                connection.execute("DELETE FROM bindings WHERE requirement_id=?", (requirement_id,))
        return self.state(project_id)

    def set_progress(
        self, requirement_id: str, project_id: str, status: str, note: str = "",
        evidence: str = "", expected_revision: Any = None,
    ) -> dict[str, Any]:
        """Record a local requirement assessment without changing workflow state."""
        _project(project_id)
        requirement_id = _text(requirement_id, "需求标识", 500)
        status = _text(status, "需求进度", 80)
        note = _text(note, "进度说明", 4000)
        evidence = _text(evidence, "进度依据", 8000)
        if status and status not in PROGRESS_STATUSES:
            raise ManagerError("请选择有效的需求进度。")
        if expected_revision is None:
            raise ManagerError("请提供当前管理数据修订号，刷新页面后重试。")
        with self._write(project_id, expected_revision) as connection:
            requirement = connection.execute(
                "SELECT project_id FROM requirements WHERE id=?", (requirement_id,)
            ).fetchone()
            if requirement is None or requirement["project_id"] != project_id:
                raise ManagerError("该项目中不存在这条需求。", 404)
            if status:
                connection.execute(
                    "INSERT INTO requirement_progress(requirement_id,status,note,evidence,updated_at) "
                    "VALUES(?,?,?,?,?) ON CONFLICT(requirement_id) DO UPDATE SET "
                    "status=excluded.status,note=excluded.note,evidence=excluded.evidence,"
                    "updated_at=excluded.updated_at",
                    (requirement_id, status, note, evidence, _now()),
                )
            else:
                connection.execute(
                    "DELETE FROM requirement_progress WHERE requirement_id=?", (requirement_id,)
                )
        return self.state(project_id)

    def resolve_change(
        self, change_id: str, action: str, requirement_id: str = "", expected_revision: Any = None
    ) -> dict[str, Any]:
        change_id = _text(change_id, "变更标识", 500)
        action = _text(action, "变更处理方式", 80)
        requirement_id = _text(requirement_id, "需求标识", 500)
        if action not in {"update", "new", "ignore"}:
            raise ManagerError("变更处理方式无效。")
        with self._connection() as connection:
            change = connection.execute("SELECT * FROM changes WHERE id=?", (change_id,)).fetchone()
            if change is None:
                raise ManagerError("待确认变更不存在。", 404)
            project_id = change["project_id"]
        with self._write(project_id, expected_revision) as connection:
            change = connection.execute("SELECT * FROM changes WHERE id=?", (change_id,)).fetchone()
            if change is None or change["status"] != "pending":
                raise ManagerError("该变更已经处理或来源已变化，请刷新。", 409)
            self._resolve_change(connection, change, action, requirement_id)
        return self.state(project_id)

    def _resolve_change(
        self, connection: sqlite3.Connection, change: sqlite3.Row, action: str, requirement_id: str = ""
    ) -> None:
        """Shared transaction-local resolution for manual and deterministic updates."""
        change_id = change["id"]
        project_id = change["project_id"]
        if action == "ignore":
            connection.execute("UPDATE changes SET status='ignored' WHERE id=?", (change_id,))
            if change["requirement_id"]:
                connection.execute(
                    "UPDATE requirements SET source_state='ignored' WHERE id=?", (change["requirement_id"],)
                )
        else:
            if not change["incoming"]:
                raise ManagerError("未找到来源的需求只能保留并忽略提示，不能凭空更新或新增。")
            data = json.loads(change["incoming"])
            row = {"key": change["source_key"], "data": data, "fingerprint": _fingerprint(data)}
            choices = json.loads(change["candidates"])
            if action == "update":
                requirement_id = requirement_id or change["requirement_id"]
                if requirement_id not in {item["id"] for item in choices}:
                    raise ManagerError("请选择该来源中待确认的原需求。")
                target = connection.execute(
                    "SELECT * FROM requirements WHERE id=? AND source_id=? AND detached=0",
                    (requirement_id, change["source_id"]),
                ).fetchone()
                if target is None:
                    raise ManagerError("原需求已变化，请刷新后重新确认。", 409)
                connection.execute(
                    "UPDATE requirements SET source_key=?,data=?,fingerprint=?,source_state='current',updated_at=? "
                    "WHERE id=?",
                    (row["key"], _json(data), row["fingerprint"], _now(), requirement_id),
                )
            else:
                if change["requirement_id"]:
                    # Explicitly treating an existing record as a new need
                    # retains the old local need and its binding as history.
                    connection.execute(
                        "UPDATE requirements SET detached=1,source_key='',source_state='ignored' WHERE id=?",
                        (change["requirement_id"],),
                    )
                requirement_id = self._insert_requirement(connection, change["source_id"], project_id, row)
            connection.execute(
                "UPDATE changes SET status='resolved',requirement_id=? WHERE id=?", (requirement_id, change_id)
            )
            connection.execute(
                "DELETE FROM changes WHERE source_id=? AND kind='missing' AND requirement_id=?",
                (change["source_id"], requirement_id),
            )
            # A second pending incoming row cannot silently reuse a need
            # that the user has just assigned to this one.
            for other in list(connection.execute(
                "SELECT id,candidates FROM changes WHERE source_id=? AND status='pending' AND id!=?",
                (change["source_id"], change_id),
            )):
                choices = [item for item in json.loads(other["candidates"]) if item["id"] != requirement_id]
                connection.execute("UPDATE changes SET candidates=? WHERE id=?", (_json(choices), other["id"]))

    def set_version(self, project_id: str, version: str, status: str) -> dict[str, Any]:
        _project(project_id)
        version = _text(version, "版本", 500)
        status = _text(status, "版本状态", 80)
        if not version or status not in {"current", "planned", "archived"}:
            raise ManagerError("请选择有效版本和版本状态。")
        with self._write(project_id) as connection:
            if status == "current":
                connection.execute(
                    "UPDATE version_prefs SET status='planned' WHERE project_id=? AND status='current'", (project_id,)
                )
            connection.execute(
                "INSERT INTO version_prefs VALUES(?,?,?) ON CONFLICT(project_id,version) DO UPDATE SET status=excluded.status",
                (project_id, version, status),
            )
        return self.state(project_id)
