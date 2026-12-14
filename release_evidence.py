"""Optional local release register. Reading it never writes workflow state.

The task's existing acceptance is authoritative for its own workflow. This
projection asks a stricter question: which exact binary did a device run test?
A matching version string or an operator-entered release is never attestation.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import device_acceptance as device
import device_case_platforms
import task_manager


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _digest(value):
    return sha256(_json(value).encode()).hexdigest()


def _now():
    return datetime.now(timezone.utc)


def _date(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo:
            return stamp.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    raise ValueError("请使用含时区的 ISO 日期时间，如 2026-01-01T08:00:00+08:00。")


def _safe_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,119}", value)


def _sha(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", value)


def _path(runtime_base, project, task):
    if not _safe_id(project) or not _safe_id(task.get("id")) or task.get("projectId") not in (None, "", project):
        raise ValueError("项目或任务身份不匹配。")
    path = Path(runtime_base).resolve() / project / "release-evidence.sqlite3"
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("不能通过符号链接访问交付记录。")
    return path


def _history(db, project, key):
    if db.execute("PRAGMA user_version").fetchone()[0] != 1:
        raise ValueError("交付记录格式不兼容，需核对备份后再用。")
    rows = []
    for text, checksum in db.execute(
            "SELECT event,checksum FROM events WHERE task=? ORDER BY seq", (key,)):
        event = json.loads(text)
        if (not isinstance(event, dict) or event.get("schema") != 1 or _digest(event) != checksum
                or event.get("seq") != len(rows) + 1 or event.get("scope", {}).get("taskId") != key
                or event.get("scope", {}).get("projectId") != project):
            raise ValueError("交付历史内容异常，请先核对原始回执。")
        rows.append(event)
    return rows


def _receipt(root, scope, platform, kind, data, build=None, run=None):
    """Compare with independent, administrator-provisioned immutable receipts.

    The browser cannot supply a receipt path, a 'verified' flag or device metadata.
    No key or raw device identifier is returned, logged or added to the ledger.
    """
    identity = data.get("buildId") if kind == "build" else data.get("runId")
    if not root or not _safe_id(identity):
        return False
    root = Path(root)
    path = root / scope["projectId"] / platform / kind / (identity + ".json")
    expected = {"schema": 1, "projectId": scope["projectId"], "platform": platform,
                "kind": kind, "data": data}
    if kind == "install":
        if not run or not run.get("deviceId"):
            return False
        expected.update(taskId=scope["taskId"], caseDigest=run.get("caseDigest"),
                        deviceSha256=sha256(run["deviceId"].encode()).hexdigest(),
                        build=build, startedAt=run.get("startedAt"), finishedAt=run.get("finishedAt"))
    try:
        if (not root.is_absolute() or path.resolve() != path or not path.is_file()
                or path.stat().st_size > 32768):
            return False
        doc = json.loads(path.read_text(encoding="utf-8"))
        return _json(doc) == _json(expected)
    except (OSError, ValueError, RuntimeError):
        return False


def _scope(project, task, candidate):
    git = task.get("git") or {}
    source = {k: candidate.get(k) or "" for k in
              ("version", "requirementId", "ruleDigest", "branch", "head", "commit")}
    source.update(projectId=project, taskId=task["id"], included=candidate.get("included"),
                  caseDigest=device.case_digest(task), mode=task.get("acceptanceMode") or device.MANUAL,
                  platforms=device.required_platforms(task),
                  registered=bool(git.get("committed") is True and source["commit"]
                                  and git.get("commitId") == source["commit"]))
    return source


def _device(path, task, platform, scope):
    """Reuse the original case applicability, failure and screenshot checks."""
    run = device.latest_runs(task).get(platform) or {}
    emulator = device.latest_runs(task, "emulator").get(platform) or {}
    failures = [title for (p, _), title in device.unresolved_device_failures(task).items()
                if p in ("", platform)]
    indexes = device_case_platforms.indexes(device_case_platforms.matrix(task), platform)
    required, cases = [], []
    rows = {row["index"]: row for row in run.get("cases", []) if type(row.get("index")) is int}
    task_dir = path.parent / "tasks" / task["id"]
    artifacts = SimpleNamespace(task_dir=lambda tid: task_dir)
    for n, case in enumerate(device.cases_for(task)):
        if n not in indexes:
            continue
        case = case if isinstance(case, dict) else {}
        row = rows.get(n, {})
        if case.get("required") is not False:
            required.append(n)
        image = bool(row and task_dir.resolve() == task_dir
                     and device.has_review_screenshot(artifacts, task["id"], run, row))
        cases.append({"index": n, "title": str(case.get("title") or f"用例 {n + 1}")[:180],
                      "status": row.get("status") or "not_run", "evidence": image,
                      "readiness": (case.get("automation") or {}).get("readiness", "")})
    required = required or indexes
    passed = bool(scope["registered"] and indexes and not failures and run.get("id")
                  and len(rows) == len(run.get("cases", []))
                  and all(i in rows for i in indexes)
                  and run.get("deviceKind") == "real" and run.get("applicableCaseIndexes") == indexes
                  and device.run_passes(run, required)
                  and all(item["evidence"] for item in cases if item["index"] in required))
    return {"runId": run.get("id") or "", "caseDigest": scope["caseDigest"],
            "subset": device.partial_run(run), "passed": passed, "failures": failures,
            "status": run.get("status") or "not_run", "cases": cases,
            "installedVersion": run.get("packageVersion") or "", "appId": run.get("appId") or "",
            "emulatorStatus": emulator.get("status") or "", "startedAt": run.get("startedAt") or "",
            "finishedAt": run.get("finishedAt") or ""}


def _same_install(run, build, install):
    if not run or not build or not install:
        return False
    app = run.get("installedApp") or {}
    try:
        return bool(run.get("id") == install["runId"] and run.get("deviceKind") == "real"
                    and run.get("buildIdentitySource") == "device_observed"
                    and app.get("deviceId") == run.get("deviceId")
                    and app.get("platform") == run.get("platform") and app.get("deviceKind") == "real"
                    and app.get("appId") == run.get("appId") == build["appId"]
                    and app.get("version") == build["version"] and app.get("build") == build["buildNumber"]
                    and build["artifactSha256"] == install["artifactSha256"]
                    and _date(build["at"]) <= _date(install["at"]) <= _date(app.get("observedAt"))
                    <= _date(run.get("startedAt")) <= _date(run.get("finishedAt")) <= _now())
    except ValueError:
        return False


# Multiple distinct scenarios and published channels remain visible simultaneously.
# Updating the same slot never mutates an older record, even on revocation.
_SCENARIOS = {"regression": ("scenario",),
              "upgrade": ("oldVersion", "oldBuild", "sample", "scenario")}
_KEYS = {"build": (), "install": (),
         **{kind: (*fields, "method") for kind, fields in _SCENARIOS.items()},
         "backend": ("event", "side"), "release": ("channel",),
         "observation": ("channel", "experiment", "metric", "arm"),
         "applicability": ("area",), "followup": ("parentId",)}
_FIELDS = {
    "build": "commit buildId appId version buildNumber artifactSha256 at",
    "install": "runId artifactSha256 at",
    "upgrade": "oldVersion oldBuild sample scenario method expected actual result at",
    "regression": "scenario method expected actual result at",
    "backend": "event side result at",
    "release": "channel published enabled rollout at",
    "observation": "channel experiment metric arm group value samples at",
    "applicability": "area reason",
    "followup": "parentId action note",
    "revoke": "eventId reason",
}
_OPTIONAL = {"observation": "eligibility exposure sampling unit currency denominator start end timezone minimum",
             "followup": "requirementId knowledgeId"}
_ENUM = {"side": ("client", "server"), "published": ("yes", "no", "unknown"),
         "enabled": ("yes", "no", "unknown"), "arm": ("test", "control"),
         "action": ("observe", "investigate", "propose"),
         "area": ("upgrade", "regression", "backend", "release", "observation"),
         "method": ("device", "simulation", "manual")}


def _clean(kind, form):
    fields = set(_FIELDS[kind].split())
    if kind != "revoke":
        fields.add("source")
    if not isinstance(form, dict) or fields - form.keys() or form.keys() - fields - set(_OPTIONAL.get(kind, "").split()):
        raise ValueError("导入字段缺失或多余，请核对表单。")
    data = {}
    for key, raw in form.items():
        if key not in fields and raw in ("", None):
            continue
        if key in {"value", "rollout", "samples", "minimum"}:
            if type(raw) not in (int, float) or abs(raw) > 10**16 or not math.isfinite(raw):
                raise ValueError("数值必须为有效数字。")
            if key == "rollout" and not 0 <= raw <= 100:
                raise ValueError("发布比例需在 0 到 100 之间。")
            if key in ("samples", "minimum") and (type(raw) is not int or raw < (key == "minimum")):
                raise ValueError("样本量和最低样本必须是有效整数。")
            data[key] = raw
            continue
        if (not isinstance(raw, str) or not raw.strip() or len(raw) > 500
                or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in raw)):
            raise ValueError("文本不能为空，最长 500 字且不能包含控制字符。")
        value = raw.strip()
        if key == "source" and (re.search(r"[?#]|://[^/]*@|(?i:bearer |token=|password=)", value)):
            raise ValueError("请使用不含密钥、账号、查询参数的报表编号或出处。")
        if key in _ENUM and value not in _ENUM[key]:
            raise ValueError("字段取值错误，请核对 " + key)
        if key == "result":
            choices = ("observed", "missing", "unknown") if kind == "backend" else ("passed", "failed", "unknown")
            if value not in choices:
                raise ValueError("结果取值无效。")
        if key in ("buildId", "runId", "eventId", "parentId") and not _safe_id(value):
            raise ValueError("构建、运行或记录编号不合法。")
        if key == "artifactSha256" and not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError("产物摘要应为小写 SHA-256。")
        if key in ("at", "start", "end"):
            parsed = _date(value)
            if key == "at" and parsed > _now():
                raise ValueError("记录发生或刷新时间不能在未来。")
        if key == "timezone":
            try:
                ZoneInfo(value)
            except (ValueError, ZoneInfoNotFoundError) as exc:
                raise ValueError("请使用 IANA 时区，例如 Asia/Shanghai。") from exc
        data[key] = value
    if data.get("start") and data.get("end") and _date(data["start"]) >= _date(data["end"]):
        raise ValueError("观察开始时间须早于结束时间。")
    return data


def _comparisons(events, releases):
    """Report deltas only, without a significance or experiment decision."""
    pairs = {}
    for row in events:
        key = (row["channel"], row["experiment"], row["metric"])
        pairs.setdefault(key, {})[row["arm"]] = row
    result = []
    for (channel, experiment, metric), groups in pairs.items():
        issues = []
        release = next((row for row in releases if row["channel"] == channel), None)
        if not release or release["enabled"] != "yes" or release["published"] != "yes" or not release["rollout"]:
            issues.append("该渠道的发布与开关范围待核对")
        if len(groups) < 2:
            issues.append("缺少同一渠道的实验组或对照组")
        fields = _OPTIONAL["observation"].split()
        for row in groups.values():
            if any(k not in row for k in fields):
                issues.append("观察窗、样本门槛或统计口径不完整")
            if row["samples"] < row.get("minimum", 1):
                issues.append("样本不足")
            if row.get("end") and _date(row["at"]) < _date(row["end"]):
                issues.append("报表未覆盖完整观察期")
            if release and row.get("start") and _date(row["start"]) < _date(release["at"]):
                issues.append("观察窗早于当前发布记录")
        test, control = groups.get("test", {}), groups.get("control", {})
        if test and control:
            if test["group"] == control["group"]:
                issues.append("实验与对照分组重复")
            if any(test.get(field) != control.get(field) for field in fields):
                issues.append("两组的窗口、采样或统计口径不同")
        result.append({"channel": channel, "experiment": experiment, "metric": metric,
                       "issues": list(dict.fromkeys(issues)), "groups": groups,
                       "delta": None if issues else test["value"] - control["value"]})
    return result


def _slot(kind, data):
    return (kind, *(data[k] for k in _KEYS[kind]))


def _active(history, scope, platform):
    """Resolve current records without reviving old evidence on revoke or rollback."""
    current = {}
    for event in history:
        if event["platform"] != platform:
            continue
        if event["scope"] != scope:
            event["state"] = "依据变化"
            continue
        kind, data = event["kind"], event["data"]
        if kind == "revoke":
            for key, item in list(current.items()):
                if data["eventId"] == item["id"]:
                    item["state"] = "已撤销"
                    del current[key]
            event["state"] = "撤销记录"
            continue
        key = _slot(kind, data)
        if kind in _SCENARIOS:
            # An inconclusive retest remains visible alongside a known
            # failure. Only a definitive result for this exact method can
            # supersede it. Replaying old ledgers uses the same rule.
            failed = (*key, "failed")
            if data["result"] == "failed":
                if key in current:
                    current.pop(key)["state"] = "已更新"
                key = failed
            elif data["result"] == "passed" and failed in current:
                current.pop(failed)["state"] = "已更新"
        if key in current:
            current[key]["state"] = "已更新"
        current[key] = event
        event["state"] = "当前"
    valid = set()
    for row in sorted(current.values(), key=lambda r: r["seq"]):
        if not set(row["depends"]).issubset(valid):
            row["state"] = "关联记录已变更"
            continue
        valid.add(row["id"])
    return [row for row in current.values() if row["id"] in valid]


def _scenario_status(area, rows):
    scenarios = {}
    for row in rows:
        identity = tuple(row[field] for field in _SCENARIOS[area])
        scenarios.setdefault(identity, []).append(row)
    failed = any(row["result"] == "failed" for row in rows)
    for observations in scenarios.values():
        passed = next((row for row in observations
                       if row["method"] == "device" and row["result"] == "passed"), None)
        if not passed or any(row["result"] == "unknown" and _date(row["at"]) > _date(passed["at"])
                             for row in observations):
            return failed, True
    return failed, failed


def _platform(path, scope, task, history, platform):
    active = _active(history, scope, platform)
    groups = {key: [e for e in active if e["kind"] == key] for key in _KEYS}
    values = {key: [r["data"] for r in rows] for key, rows in groups.items()}
    build = next(iter(values["build"]), None)
    install = next(iter(values["install"]), None)
    root = os.environ.get("PROJECT_FLOW_RECEIPT_ROOT")
    run = device.latest_runs(task).get(platform)
    observed = _device(path, task, platform, scope)
    build_ok = bool(build and _receipt(root, scope, platform, "build", build))
    same = _same_install(run, build, install)
    install_ok = bool(build_ok and same and _receipt(root, scope, platform, "install", install, build, run))
    issues = []
    if scope["included"] is not True or not scope["registered"]:
        issues.append("整合负责人核对任务登记与候选分支包含关系")
    if not build_ok:
        issues.append("出包负责人核对构建来源" if build else "出包负责人补构建回执")
    if not install_ok:
        issues.append("验收人核对实际安装来源" if not install or same else "验收人核对错包、轮次变化或设备身份缺失")
    if observed["failures"]:
        issues.append("开发处理真机失败，验收人复测")
    if observed["subset"]:
        issues.append("局部重测不覆盖整套验收")
    if not observed["passed"] and device.enabled(task):
        issues.append("验收人核对真机必测项及截图")
    excluded = {row["area"] for row in values["applicability"]}
    scenario_pending = False
    for area, label in (("upgrade", "覆盖升级"), ("regression", "交叉回归")):
        failed, pending = _scenario_status(area, values[area])
        scenario_pending |= pending
        if failed:
            issues.append(label + "失败，需处理")
        if pending and (not failed or any(row["result"] == "unknown" for row in values[area])):
            issues.append(label + "待核实，需同场景真机复测")
        elif area not in excluded and not values[area]:
            issues.append("验收人补" + label + "范围或注明不适用")
    receipts = values["backend"]
    for event in sorted({r["event"] for r in receipts}):
        found = {r["side"] for r in receipts if r["event"] == event and r["result"] == "observed"}
        if found != {"client", "server"}:
            issues.append("数据负责人核对客户端与后台两端记录 · " + event)
    if "backend" not in excluded and not receipts:
        issues.append("数据负责人补事件记录或注明不适用")
    if "release" not in excluded and not values["release"]:
        issues.append("发布负责人补渠道回执")
    if any(r["enabled"] == "unknown" or r["published"] == "unknown" for r in values["release"]):
        issues.append("发布负责人核对上架范围与开关")
    if "observation" not in excluded and not values["observation"]:
        issues.append("产品核对实验数据授权及报表可用性")
    observations = _comparisons(values["observation"], values["release"])
    for row in observations:
        if row["issues"]:
            issues.append("产品核对 " + row["metric"] + " · " + "、".join(row["issues"]))
    return {"platform": platform, "issues": issues, "device": observed, "build": build, "install": install,
            "scenarioPending": scenario_pending,
            "buildVerified": build_ok, "installVerified": install_ok, "identityMatches": same,
            "packageTested": bool(install_ok and observed["passed"] and scope["registered"] and
                                  scope["included"] is True and not task.get("directorDecisionPending")),
            "releases": values["release"], "comparisons": observations, "active": active}


def _project(path, task, scope, rows):
    history = [{**event, "state": "范围已变更"} for event in rows]
    platforms = [_platform(path, scope, task, history, p) for p in scope["platforms"]]
    knowledge = [{"id": row["id"], "title": str(row.get("title") or row["id"])[:140],
                  "status": row.get("status", "")} for row in (task.get("knowledge") or {}).get("candidates") or []
                 if isinstance(row, dict) and row.get("id")]
    result = {**scope, "platforms": platforms, "knowledge": knowledge, "history": history,
              "receiptConfigured": bool(os.environ.get("PROJECT_FLOW_RECEIPT_ROOT")),
              "approved": (task.get("verification") or {}).get("approved") is True,
              "pendingDecision": bool(task.get("directorDecisionPending"))}
    result["basis"] = _digest(result)
    return result


def _require_link(path, scope, requirement_id):
    root = task_manager.manager_root(path.parent.parent)
    db = root / "manager.sqlite3"
    if not task_manager.enabled(root) or not db.is_file() or requirement_id == scope["requirementId"]:
        raise ValueError("请选择当前项目中已确认的新需求，个人版本管理须可用。")
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=2)) as con:
        if not con.execute("SELECT 1 FROM requirements WHERE project_id=? AND id=? "
                           "AND detached=0 AND source_state='current'",
                           (scope["projectId"], requirement_id)).fetchone():
            raise ValueError("关联需求未核实，请检查项目、需求 ID 和来源状态。")


def _dependencies(path, task, scope, snapshot, platform, kind, data):
    panel = next(p for p in snapshot["platforms"] if p["platform"] == platform)
    active = panel["active"]
    if kind == "revoke":
        if not any(row["id"] == data["eventId"] for row in active):
            raise ValueError("只能撤销当前平台仍生效的记录。")
        return []
    previous = max((row for row in active if _slot(row["kind"], row["data"]) == _slot(kind, data)),
                   key=lambda row: row["seq"], default=None)
    if previous and data.get("at") and _date(data["at"]) < _date(previous["data"]["at"]):
        raise ValueError("较早的回执不能覆盖新结果，请核对时间或先撤销错误记录。")
    if kind == "applicability":
        if any(row["kind"] == data["area"] for row in active):
            raise ValueError("已有该类证据，不能用不适用覆盖已知结果。")
        return []
    if any(row["kind"] == "applicability" and row["data"]["area"] == kind for row in active):
        raise ValueError("此项已注明不适用，请确认后撤销该说明。")
    if kind == "followup":
        if not any(row["id"] == data["parentId"] and row["kind"] in
                   {"observation", "release", "backend", "regression", "upgrade"} for row in active):
            raise ValueError("须关联本平台当前有效的异常或观察记录。")
        if data.get("knowledgeId") and not any(row["id"] == data["knowledgeId"] for row in snapshot["knowledge"]):
            raise ValueError("经验条目不属于本任务。")
        if data.get("requirementId"):
            _require_link(path, scope, data["requirementId"])
        return [data["parentId"]]
    if not (_sha(scope["head"]) and _sha(scope["commit"]) and scope["branch"] and scope["included"] is True):
        raise ValueError("需先核对目标分支和任务提交包含关系。")
    if kind == "build":
        if data["commit"] != scope["head"]:
            raise ValueError("构建来源与所选候选提交不一致。")
        return []
    build = next((row for row in active if row["kind"] == "build"), None)
    if not build or _date(data["at"]) < _date(build["data"]["at"]):
        raise ValueError("请先关联正确的构建，回执不能早于出包时间。")
    if kind == "install" and not _same_install(device.latest_runs(task).get(platform), build["data"], data):
        raise ValueError("实装摘要、设备读数、时间或真机轮次与当前构建不一致。")
    depends = [build["id"]]
    if kind == "observation":
        release = next((r for r in active if r["kind"] == "release" and r["data"]["channel"] == data["channel"]), None)
        if not release:
            raise ValueError("请先记录当前渠道的发布与开关状态。")
        depends.append(release["id"])
    return depends


def view(runtime_base: Path, project_id: str, task: dict, candidate: dict) -> dict:
    path = _path(runtime_base, project_id, task)
    scope = _scope(project_id, task, candidate)
    try:
        rows = []
        if path.exists():
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
                rows = _history(db, project_id, task["id"])
        return _project(path, task, scope, rows)
    except (sqlite3.Error, OSError) as exc:
        raise ValueError("交付记录暂时不可读，请核对项目数据目录。") from exc


def record(runtime_base, project_id, task, candidate, payload: dict) -> dict:
    """Atomically append a correction, a revocation or a new record. No task writes."""
    path = _path(runtime_base, project_id, task)
    scope = _scope(project_id, task, candidate)
    if not isinstance(payload, dict):
        raise ValueError("缺少交付记录。")
    platform, kind = payload.get("platform"), payload.get("kind")
    if platform not in scope["platforms"] or not isinstance(kind, str) or kind not in _FIELDS:
        raise ValueError("平台不在任务验收范围内或记录类别无效。")
    data = _clean(kind, payload.get("data"))
    basis = payload.get("basis")
    if not isinstance(basis, str) or not re.fullmatch(r"[0-9a-f]{64}", basis):
        raise ValueError("缺少当前版本依据，请刷新后再试。")
    try:
        if not path.exists():
            empty = _project(path, task, scope, [])
            if empty["basis"] != basis:
                raise ValueError("版本、规则或设备轮次已变更，请刷新核对。")
            _dependencies(path, task, scope, empty, platform, kind, data)
        path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
        with closing(sqlite3.connect(path, isolation_level=None, timeout=3)) as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM sqlite_master").fetchone():
                if db.execute("PRAGMA user_version").fetchone()[0] != 0:
                    raise ValueError("无法初始化其他版本的交付记录。")
                db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY, task TEXT, event TEXT, checksum TEXT)")
                db.execute("CREATE INDEX task_events ON events(task,seq)")
                db.execute("PRAGMA user_version=1")
                db.execute("COMMIT")
                db.execute("BEGIN IMMEDIATE")
            rows = _history(db, project_id, task["id"])
            snapshot = _project(path, task, scope, rows)
            if snapshot["basis"] != basis:
                if (rows and rows[-1]["basis"] == basis and rows[-1]["kind"] == kind
                        and rows[-1]["platform"] == platform and rows[-1]["scope"] == scope
                        and rows[-1]["data"] == data):
                    return snapshot
                raise ValueError("版本、规则、设备轮次或交付记录已变更，请刷新核对。")
            depends = _dependencies(path, task, scope, snapshot, platform, kind, data)
            if any(event["platform"] == platform and event["kind"] == kind
                   and event["state"] == "当前" and event["data"] == data for event in snapshot["history"]):
                return snapshot
            row = {"schema": 1, "id": uuid4().hex, "seq": len(rows) + 1, "scope": scope, "basis": basis,
                   "kind": kind, "platform": platform, "data": data, "depends": depends,
                   "recordedAt": _now().isoformat(timespec="milliseconds")}
            db.execute("INSERT INTO events(task,event,checksum) VALUES(?,?,?)",
                       (task["id"], _json(row), _digest(row)))
            result = _project(path, task, scope, [*rows, row])
            db.execute("COMMIT")
            return result
    except (sqlite3.Error, OSError) as exc:
        raise ValueError("无法保存本地交付记录，原有任务与验收结果未修改。") from exc
