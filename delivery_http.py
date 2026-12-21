"""Shared local Hub and standalone delivery routes."""
from pathlib import Path
import sqlite3
import threading
from urllib.parse import parse_qs, urlparse

import delivery_console as console
import delivery_intake
import release_evidence
import task_manager

ASSETS = {"/delivery": "delivery.html", "/delivery/": "delivery.html",
          "/office": "office.html", "/office/": "office.html",
          "/office/meeting": "meeting.html", "/office/meeting/": "meeting.html",
          **{"/" + name: name for name in (
              "meeting.js", "meeting-stage.js", "meeting.css", "meeting-page.css",
              "delivery.js", "delivery.css", "release-evidence.js", "release-evidence.css",
              "animal-office.js", "office-art.js", "office-state.js", "office-team.js", "office-page.js", "office.css")}}
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
_WRITE = threading.RLock()


def handles(path):
    return path in ASSETS or path.startswith(("/api/delivery/", "/api/office/meeting/")) or path == "/api/hub/inbox"


def _field(data, name):
    value = data.get(name, "")
    if not isinstance(value, str) or len(value) > 255 or "\0" in value:
        raise ValueError("参数格式无效。")
    return value


def _visible_release(runtime, release):
    """Keep the unfiltered ledger and its basis private for revalidation."""
    if task_manager.enabled(task_manager.manager_root(runtime)):
        return release
    hidden = set()
    for row in release["history"]:
        data = row["data"]
        if (row["scope"].get("requirementId") or data.get("requirementId")
                or data.get("eventId") in hidden or hidden.intersection(row.get("depends", []))):
            hidden.add(row["id"])
    if not hidden:
        return release
    return {**release, "history": [r for r in release["history"] if r["id"] not in hidden],
            "platforms": [{**p, "active": [r for r in p["active"] if r["id"] not in hidden]}
                          for p in release["platforms"]]}


def handle(handler, method, runtime, projects, token, *, hub=False, slots=(None, 1)):
    parsed = urlparse(handler.path)
    path = parsed.path
    if path in ASSETS and method == "GET":
        handler.serve_file(Path(__file__).parent / ASSETS[path], CSP)
        return
    context = method == "GET" and path == "/api/delivery/context"
    if not context and not handler.token_allowed():
        handler.send_error_json("控制令牌无效，请重新打开本地控制台。", 403)
        return
    try:
        known, errors = projects()
        if context:
            handler.send_json({"ok": True, "token": token, "hub": hub, "errors": len(errors),
                               "projects": [{"id": p["id"], "name": p["name"]} for p in known]})
            return
        if path == "/api/hub/inbox" and hub and method == "GET":
            result = console.inbox(runtime, known)
            result["errors"].extend(errors)
            handler.send_json(result)
            return
        if method == "POST":
            data = handler.read_json()
            if hub:
                data = data[0]
        else:
            values = parse_qs(parsed.query, keep_blank_values=True)
            if any(len(v) != 1 for v in values.values()):
                raise ValueError("请勿重复指定查询参数。")
            data = {k: v[0] for k, v in values.items()}
        if not isinstance(data, dict):
            raise ValueError("请求格式无效。")
        key, task, branch = (_field(data, name) for name in ("project", "task", "branch"))
        project = next((p for p in known if p["id"] == key), None)
        if not project:
            raise ValueError("未找到当前项目。")
        console.project_dir(runtime, key)
        repo = project["repoRoot"]
        if path.startswith("/api/office/meeting/"):
            import office_meeting
            action = path.removeprefix("/api/office/meeting/")
            result = {"ok": True, **office_meeting.request(runtime, project, method, action, data, slots)}
        elif method == "GET" and path == "/api/delivery/board":
            result = console.board(runtime, key, repo, _field(data, "version"),
                                   show_archived=data.get("archived") == "1")
        elif method == "GET" and path == "/api/delivery/detail":
            _, item = console.detail(runtime, key, repo, task, branch)
            item["release"] = _visible_release(runtime, item["release"])
            result = {"ok": True, "item": item}
        elif method == "GET" and path == "/api/delivery/worktrees":
            result = {"ok": True, "worktrees": delivery_intake.sources(repo)}
        elif method == "GET" and path == "/api/delivery/draft":
            result = {"ok": True, "draft": delivery_intake.draft(runtime, key, repo, _field(data, "id"))}
        elif method == "POST" and path == "/api/delivery/preview":
            result = {"ok": True, "preview": delivery_intake.preview(runtime, key, repo, data)}
        elif method == "POST" and path == "/api/delivery/intake":
            with _WRITE:
                result = {"ok": True, "record": delivery_intake.record(runtime, key, repo, data)}
        elif method == "POST" and path == "/api/delivery/evidence":
            with _WRITE:
                original, item = console.detail(runtime, key, repo, task, branch)
                if item["archivedAt"] or item["workflowMode"] == "analysis":
                    raise ValueError("归档或只分析任务仅可查看。")
                if item["queueState"] in {"running", "queued"}:
                    raise ValueError("任务正在更新，请稍后刷新依据。")
                view = release_evidence.record(runtime, key, original, item["candidate"], data.get("payload"))
                result = {"ok": True, "release": _visible_release(runtime, view)}
        else:
            handler.send_error_json("未找到交付操作。", 404)
            return
        handler.send_json(result)
    except task_manager.ManagerError as exc:
        handler.send_error_json(str(exc), exc.status)
    except (ValueError, RuntimeError) as exc:
        handler.send_error_json(str(exc), 400)
    except (sqlite3.Error, OSError, TypeError, AttributeError, KeyError, IndexError):
        handler.send_error_json("本地记录不可用，请重新核对数据。", 409)
