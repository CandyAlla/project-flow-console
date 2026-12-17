"""Local version catalog, analysis and opt-in director controls."""
from __future__ import annotations

import copy
import json
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse


ASSETS = {
    "/manager": "task-manager.html",
    "/manager/": "task-manager.html",
    "/manager/analysis": "task-manager-analysis.html",
    "/manager/analysis/": "task-manager-analysis.html",
    "/task-manager.js": "task-manager.js",
    "/task-manager.css": "task-manager.css",
    "/task-manager-analysis.js": "task-manager-analysis.js",
    "/task-manager-analysis.css": "task-manager-analysis.css",
}
API_PREFIX = "/api/task-manager/"
_CACHE_LOCK = threading.Lock()
_PREVIEWS: dict[str, dict[str, Any]] = {}
_REFRESHING: set[tuple[str, str]] = set()
_PREVIEW_TTL = 15 * 60
_MAX_PREVIEWS = 8
_PROJECT = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_TASK = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def handles(path: str) -> bool:
    return path in ASSETS or path.startswith(API_PREFIX)


def _preview_key(root: Path, project_id: str, token: str) -> tuple[str, str, str]:
    return str(root.resolve()), project_id, token


def _analysis_profile(root, profile, version):
    from director_store import active_versions
    if (profile["id"], version) in active_versions(root, profile["id"]):
        from director_scheduler import analysis_profile
        return analysis_profile(profile, version)
    return profile


def _director_snapshot(root: Path, state: dict, repo_root: str) -> dict:
    from manager_delivery import attach_director_delivery
    from task_manager_analysis import director_progress
    attach_director_delivery(root.parent.parent, state, repo_root)
    return {**state, "analysisProgress": director_progress(root, state)}


def handle(
    handler: Any,
    *,
    runtime_base: Path,
    method: str,
    mode: str,
    token: str,
    projects: Callable[[], list[dict[str, Any]]],
    task_lookup: Callable[[str, str], dict[str, Any]],
    single_project: str = "",
    analysis_slot_dir: Path | None = None,
    analysis_max_jobs: int = 16,
) -> None:
    # Imported only for manager requests, never from the ordinary startup path.
    from task_manager import Manager, ManagerError, enabled, manager_root

    parsed = urlparse(handler.path)
    path = parsed.path
    root = manager_root(runtime_base)
    if not enabled(root):
        handler.send_error_json("个人版本任务管理未在本机启用。", 404)
        return
    if method == "GET" and path in ASSETS:
        handler.serve_file(
            Path(__file__).resolve().parent / ASSETS[path],
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "connect-src 'self'; img-src 'self' data:; base-uri 'none'; "
            "frame-ancestors 'none'; form-action 'self'",
        )
        return
    # Like /api/health, this same-origin bootstrap contains no personal records.
    if path != API_PREFIX + "context" and not handler.token_allowed():
        handler.send_error_json("控制令牌无效，请刷新本地管理页。", 403)
        return
    try:
        project_configs = {item["id"]: item for item in projects()}
        known_projects = [
            {"id": item["id"], "name": item.get("name", item["id"])}
            for item in project_configs.values()
        ]
        project_ids = {item["id"] for item in known_projects}

        def valid_project(value: Any) -> str:
            value = str(value or "")
            if not _PROJECT.fullmatch(value) or value not in project_ids:
                raise ManagerError("本地尚未配置该项目。", 404)
            return value

        def decision_analysis(project_id, version, run_id, catalog, *, named_snapshot=False):
            from task_manager_analysis import get_service

            if not isinstance(version, str) or not version.strip() or not isinstance(run_id, str) or not _TASK.fullmatch(run_id):
                raise ManagerError("请选择有版本号的分析报告。")
            service = get_service(root, runtime_base, slot_dir=analysis_slot_dir, max_jobs=analysis_max_jobs)
            profile = _analysis_profile(root, project_configs[project_id], version)
            run = service.get(project_id, version, catalog, profile, **({"run_id": run_id} if named_snapshot else {}))
            if (not run or run.get("runId") != run_id or run.get("projectId") != project_id
                    or run.get("version") != version or run.get("status") not in {"completed", "partial"}
                    or not run.get("report") or (not named_snapshot and run.get("stale"))):
                raise ManagerError("这份报告已过期或未完成，请打开当前版本的最新有效报告再同步。", 409)
            return run

        if method == "GET" and path == API_PREFIX + "context":
            from task_manager_browser import native_focus_enabled

            handler.send_json({
                "ok": True, "mode": mode, "token": token,
                "projectId": single_project, "projects": known_projects,
                "nativeBrowserFocus": native_focus_enabled(root),
                "htmlAnalysisReports": True,
                "requirementProgress": True,
                "sharedDelivery": True,
                "staticTaskState": True,
                "versionDirector": True,
                "directorQueueUpdate": True,
                "directorAnalysisProgress": True,
            })
            return
        if method == "GET" and path in {API_PREFIX + "state", API_PREFIX + "tasks"}:
            query = parse_qs(parsed.query)
            values = query.get("project", [])
            if len(values) != 1:
                raise ManagerError("请选择一个项目。")
            if path.endswith("/tasks"):
                from manager_delivery import task_states
                project_id = valid_project(values[0])
                handler.send_json(task_states(runtime_base, project_id, project_configs[project_id].get("repoRoot", "")))
            else:
                handler.send_json(Manager(root).state(valid_project(values[0])))
            return
        if method == "GET" and path == API_PREFIX + "shared-delivery":
            from manager_delivery import preview
            values = parse_qs(parsed.query)
            if any(len(values.get(field, [])) != 1 for field in ("projectId", "requirementId", "taskId")):
                raise ManagerError("请指定项目、目标需求及来源任务。")
            project_id = valid_project(values["projectId"][0])
            handler.send_json(preview(Manager(root), project_id, values["requirementId"][0], values["taskId"][0],
                                      project_configs[project_id].get("repoRoot", "")))
            return
        if method == "GET" and path == API_PREFIX + "director":
            from director_store import DirectorStore

            query = parse_qs(parsed.query, keep_blank_values=True)
            if len(query.get("projectId", [])) != 1 or len(query.get("version", [])) != 1:
                raise ManagerError("请选择一个项目和版本。")
            project_id = valid_project(query["projectId"][0])
            state = DirectorStore(root).state(project_id, query["version"][0])
            handler.send_json(_director_snapshot(root, state, project_configs[project_id].get("repoRoot", "")))
            return
        if method == "GET" and path == API_PREFIX + "director/resolutions":
            from director_store import DirectorStore

            query = parse_qs(parsed.query, keep_blank_values=True)
            if len(query.get("projectId", [])) != 1 or len(query.get("version", [])) != 1:
                raise ManagerError("请选择一个项目和版本。")
            project_id = valid_project(query["projectId"][0])
            version = query["version"][0]
            store = DirectorStore(root)
            handler.send_json({"ok": True, "resolutions": list(store.resolutions(project_id, version).values()),
                               "publication": store.publication(project_id, version)})
            return
        if method == "GET" and path == API_PREFIX + "analysis":
            from director_decisions import decision_digest, scheduling_finding
            from task_manager_analysis import get_service

            query = parse_qs(parsed.query, keep_blank_values=True)
            if len(query.get("project", [])) != 1 or len(query.get("version", [])) != 1:
                raise ManagerError("请选择项目和版本。")
            run_options = {}
            if "runId" in query:
                if len(query["runId"]) != 1 or not _TASK.fullmatch(query["runId"][0]):
                    raise ManagerError("分析运行标识无效。")
                run_options["run_id"] = query["runId"][0]
            project_id = valid_project(query["project"][0])
            service = get_service(root, runtime_base, slot_dir=analysis_slot_dir, max_jobs=analysis_max_jobs)
            version = query["version"][0]
            result = service.get(project_id, version, Manager(root).state(project_id),
                                 _analysis_profile(root, project_configs[project_id], version), **run_options)
            if result and result.get("report"):
                result = {**result, "decisionDigest": decision_digest(result["report"]),
                          "findingBases": {row["id"]: scheduling_finding(row).get("basis", "")
                                           for row in result["report"].get("findings", [])
                                           if row.get("id") and row.get("certainty") == "confirmed"
                                           and row.get("kind") in {"code_overlap", "rule_conflict"}}}
            handler.send_json({"ok": True, "analysis": result})
            return
        if method != "POST":
            handler.send_error_json("未知管理器接口。", 404)
            return
        if "application/json" not in handler.headers.get("Content-Type", ""):
            raise ManagerError("API 只接受 application/json。")
        raw = handler.read_json()
        payload = raw[0] if isinstance(raw, tuple) else raw
        if not isinstance(payload, dict):
            raise ManagerError("请求 JSON 必须是对象。")
        if path in {API_PREFIX + "director/settings", API_PREFIX + "director/select", API_PREFIX + "director/queue"}:
            from director_store import DirectorStore

            project_id = valid_project(payload.get("projectId"))
            version = payload.get("version")
            store = DirectorStore(root)
            if path.endswith("/queue"):
                result = store.update_queue(project_id, version, payload.get("changes"))
            elif path.endswith("/select"):
                if type(payload.get("selected")) is not bool:
                    raise ManagerError("请选择加入或移出派活队列。")
                result = store.select(project_id, version, payload.get("requirementId"), payload["selected"])
            else:
                fields = {"enabled", "autoEnroll", "owner"} & payload.keys()
                if not fields or any(type(payload[k]) is not bool for k in fields - {"owner"}):
                    raise ManagerError("请提供有效的总监托管设置。")
                if "owner" in fields and not isinstance(payload["owner"], str):
                    raise ManagerError("负责人应为文本。")
                result = store.configure(project_id, version, enabled=payload.get("enabled"),
                                         auto_enroll=payload.get("autoEnroll"), owner=payload.get("owner"))
            handler.send_json(_director_snapshot(root, result, project_configs[project_id].get("repoRoot", "")))
            return
        if path == API_PREFIX + "director/resolve":
            from director_store import DirectorStore

            project_id = valid_project(payload.get("projectId"))
            if not isinstance(payload.get("choice"), str) or not isinstance(payload.get("note", ""), str):
                raise ManagerError("请选择一种排期方式。")
            order = payload.get("orderIds") or []
            if not isinstance(order, list) or any(not isinstance(i, str) for i in order):
                raise ManagerError("先后顺序应为需求标识列表。")
            store = DirectorStore(root)
            version, ids = payload.get("version"), payload.get("requirementIds")
            source = {}
            if "runId" in payload:
                from director_decisions import covers_finding, decision_digest, scheduling_finding, scheduling_findings

                catalog = store.manager.state(project_id)
                run = decision_analysis(project_id, version, payload["runId"], catalog, named_snapshot=True)
                findings = scheduling_findings(run["report"], ids)
                if not findings:
                    raise ManagerError("当前报告没有这组需求的已确认冲突或代码交叉，请刷新后核对。", 409)
                saved = store.resolutions(project_id, version).get("|".join(sorted(ids)))
                if run.get("stale") and not saved:
                    raise ManagerError("这份报告的需求或代码已经变化，请在最新报告中核对新增的排期。", 409)
                if "decisionDigest" in payload and payload["decisionDigest"] != decision_digest(run["report"]):
                    raise ManagerError("报告中的排期依据已变化，请刷新后核对。", 409)
                if "findingId" in payload:
                    clicked = next((row for row in run["report"]["findings"] if row.get("id") == payload["findingId"]
                                    and row.get("certainty") == "confirmed" and row.get("kind") in {"rule_conflict", "code_overlap"}
                                    and set(row["requirementIds"]) == set(ids)), None)
                    if not clicked:
                        raise ManagerError("所选冲突不属于这组需求，请刷新版本分析。", 409)
                    findings = [scheduling_finding(row) for row in run["report"]["findings"]
                                if set(row.get("requirementIds", [])) == set(ids) and row.get("certainty") == "confirmed"
                                and row.get("kind") in {"rule_conflict", "code_overlap"}
                                and (row is clicked or covers_finding(saved or {}, row))]
                source = {"run_id": payload["runId"], "findings": findings, "catalog_revision": catalog["revision"]}
            result = store.resolve(project_id, version, ids, payload["choice"], order, payload.get("note", ""), **source)
            handler.send_json({"ok": True, "resolutions": list(result.values())})
            return
        if path == API_PREFIX + "director/decisions":
            from director_decisions import decision_digest, resolve_answers
            from director_store import DirectorStore

            project_id = valid_project(payload.get("projectId"))
            version, run_id = payload.get("version"), payload.get("runId")
            store = DirectorStore(root)
            catalog = store.manager.state(project_id)
            report = decision_analysis(project_id, version, run_id, catalog)["report"]
            if "decisionDigest" in payload and payload["decisionDigest"] != decision_digest(report):
                raise ManagerError("这份报告的问题或选项已经更新，请刷新核对后再同步。", 409)
            answers = resolve_answers(report, payload.get("answers"))
            result = store.publish_decisions(project_id, version, run_id, answers, expected_revision=payload.get("expectedRevision"),
                                             catalog_revision=catalog["revision"])
            handler.send_json({"ok": True, "publication": result})
            return
        if path in {API_PREFIX + "analysis/start", API_PREFIX + "analysis/cancel", API_PREFIX + "analysis/materials"}:
            from task_manager_analysis import get_service

            project_id = valid_project(payload.get("projectId"))
            service = get_service(root, runtime_base, slot_dir=analysis_slot_dir, max_jobs=analysis_max_jobs)
            if not path.endswith("/cancel"):
                if not isinstance(payload.get("version"), str):
                    raise ManagerError("请选择要分析的版本。")
                version = payload["version"]
                catalog = Manager(root).state(project_id)
                profile = project_configs[project_id]
                from director_store import active_versions
                options = {}
                if (project_id, version) in active_versions(root, project_id) and sum(
                        row.get("version") == version for row in catalog["requirements"]) > 1:
                    from director_scheduler import dispatch_baseline
                    profile, commit = dispatch_baseline(profile, version)
                    options["dispatch_commit"] = commit
                else:
                    profile = _analysis_profile(root, profile, version)
                if path.endswith("/materials"):
                    if not isinstance(payload.get("runId"), str) or not payload["runId"] or payload.get("choice") not in ("reread", "table_code"):
                        raise ManagerError("请选择需恢复的材料记录和处理方式。")
                    options.update(material_run_id=payload["runId"], material_action=payload["choice"])
                result = service.start(profile, catalog, version, **options)
            else:
                result = service.cancel(project_id, str(payload.get("runId") or ""))
            handler.send_json({"ok": True, "analysis": result})
            return
        if path == API_PREFIX + "browser/focus":
            from task_manager_browser import focus_chrome_tab, native_focus_enabled, validate_focus_url

            if not native_focus_enabled(root):
                raise ManagerError("本机尚未启用自动切换浏览器标签页。", 403)
            project_id = valid_project(payload.get("projectId"))
            server_port = getattr(getattr(handler, "server", None), "server_port", None)
            href = validate_focus_url(payload.get("href"), handler.headers.get("Host", ""), project_id, server_port)
            handler.send_json(focus_chrome_tab(href))
            return
        if path == API_PREFIX + "source/preview":
            from task_manager_lark import read_source

            project_id = valid_project(payload.get("projectId"))
            result = read_source(str(payload.get("url") or ""))
            if result.get("complete") is not True:
                raise ManagerError("飞书返回不完整，未保存此次读取。")
            now = time.monotonic()
            with _CACHE_LOCK:
                for key, item in list(_PREVIEWS.items()):
                    if now - item["created"] > _PREVIEW_TTL:
                        del _PREVIEWS[key]
                while len(_PREVIEWS) >= _MAX_PREVIEWS:
                    del _PREVIEWS[min(_PREVIEWS, key=lambda key: _PREVIEWS[key]["created"])]
                preview_id = secrets.token_urlsafe(24)
                _PREVIEWS[preview_id] = {
                    "scope": _preview_key(root, project_id, token),
                    "created": now, "data": copy.deepcopy(result),
                }
            handler.send_json({"ok": True, **result, "previewId": preview_id})
            return
        manager = Manager(root)
        if path == API_PREFIX + "shared-delivery":
            from manager_delivery import save
            project_id = valid_project(payload.get("projectId"))
            result = save(manager, project_id, payload, project_configs[project_id].get("repoRoot", ""))
        elif path == API_PREFIX + "source/connect":
            project_id = valid_project(payload.get("projectId"))
            preview_id = str(payload.get("previewId") or "")
            with _CACHE_LOCK:
                preview = _PREVIEWS.get(preview_id)
                if (
                    not preview or preview["scope"] != _preview_key(root, project_id, token)
                    or time.monotonic() - preview["created"] > _PREVIEW_TTL
                ):
                    raise ManagerError("预览已过期，请重新读取飞书表格。", 409)
                material = copy.deepcopy(preview["data"])
            result = manager.connect_source(
                project_id, material, payload.get("mapping") or {}, payload.get("options") or {},
            )
            with _CACHE_LOCK:
                _PREVIEWS.pop(preview_id, None)
        elif path in {API_PREFIX + "source/refresh", API_PREFIX + "source/update"}:
            from task_manager_lark import read_source

            project_id = valid_project(payload.get("projectId"))
            source_id = str(payload.get("sourceId") or "")
            source = manager.get_source(source_id)
            if source["projectId"] != project_id:
                raise ManagerError("该来源不属于当前项目。", 404)
            lock_key = (str(root.resolve()), source_id)
            with _CACHE_LOCK:
                if lock_key in _REFRESHING:
                    raise ManagerError("该来源正在刷新，请稍候。", 409)
                _REFRESHING.add(lock_key)
            try:
                # Never hold a database transaction or task/job lock over CLI I/O.
                material = read_source(source["url"], version_field=source["mapping"].get("version", ""))
                result = manager.refresh_source(
                    source_id, material, apply_changes=path == API_PREFIX + "source/update"
                )
                if "updateSummary" in result and "versionSync" in material:
                    result["updateSummary"]["versionSync"] = material["versionSync"]
            finally:
                with _CACHE_LOCK:
                    _REFRESHING.discard(lock_key)
        elif path == API_PREFIX + "bind":
            project_id = valid_project(payload.get("projectId"))
            task_id = str(payload.get("taskId") or "")
            if task_id:
                if not _TASK.fullmatch(task_id):
                    raise ManagerError("执行任务标识无效。")
                target = task_lookup(project_id, task_id)
                if not isinstance(target, dict) or target.get("id") != task_id:
                    raise ManagerError("对应的执行任务不存在，请重新选择。", 404)
            result = manager.bind(
                str(payload.get("requirementId") or ""), project_id, task_id,
                expected_revision=payload.get("revision"),
            )
        elif path == API_PREFIX + "progress":
            project_id = valid_project(payload.get("projectId"))
            result = manager.set_progress(
                payload.get("requirementId"), project_id, payload.get("status"),
                note=payload.get("note", ""), evidence=payload.get("evidence", ""),
                expected_revision=payload.get("revision"),
            )
        elif path == API_PREFIX + "change/resolve":
            project_id = valid_project(payload.get("projectId"))
            change_id = str(payload.get("changeId") or "")
            visible = any(
                change.get("id") == change_id
                for change in manager.state(project_id).get("pendingChanges", [])
            )
            if not visible:
                raise ManagerError("该变更不属于当前项目。", 404)
            result = manager.resolve_change(
                change_id, str(payload.get("action") or ""),
                str(payload.get("requirementId") or ""),
                expected_revision=payload.get("revision"),
            )
        elif path == API_PREFIX + "version":
            result = manager.set_version(
                valid_project(payload.get("projectId")),
                str(payload.get("version") or ""), str(payload.get("status") or ""),
            )
        else:
            handler.send_error_json("未知管理器接口。", 404)
            return
        handler.send_json(result)
    except ManagerError as exc:
        handler.send_error_json(str(exc), getattr(exc, "status", 400))
    except (OSError, sqlite3.Error) as exc:
        handler.send_error_json("个人管理数据暂不可用，原有任务流程不受影响。", 503)
    except Exception as exc:
        # ReaderError lives in the optional reader. Never echo raw credential/CLI
        # errors or let a manager request affect the controller's task lifecycle.
        from task_manager_lark import ReaderError

        if isinstance(exc, ReaderError):
            handler.send_error_json(str(exc), 502)
        else:
            handler.send_error_json("管理页操作未完成，请刷新重试；已有任务关联已保留。", 400)
