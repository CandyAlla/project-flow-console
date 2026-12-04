"""Explicit, task-local preparation of device cases with lossless source audit.

No heuristic deduplication runs on ordinary tasks. A caller supplies a reviewed
mapping, and the server preserves every original requirement and prior result.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import re


def digest(cases: list) -> str:
    return hashlib.sha256(json.dumps(cases, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _text(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 16000 or "\x00" in value:
        raise ValueError(f"用例整理的 {label} 无效。")
    return value.strip()


def _strings(value, label: str, *, required=False) -> list:
    if not isinstance(value, list) or len(value) > 100 or required and not value:
        raise ValueError(f"用例整理的 {label} 需提供具体条目。")
    return [_text(item, label) for item in value]


def validate(payload: dict, originals: list) -> list:
    if (not isinstance(payload, dict) or type(payload.get("schemaVersion")) is not int
            or payload["schemaVersion"] != 1 or payload.get("sourceDigest") != digest(originals)):
        raise ValueError("原用例已变化或整理版本无效，请刷新后重新整理；未覆盖原记录。")
    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases or len(cases) > 250:
        raise ValueError("整理后的用例不能为空，且不能超过 250 条。")
    seen_ids, covered, required_covered = set(), set(), set()
    result = []
    for row in cases:
        if not isinstance(row, dict):
            raise ValueError("整理后的用例格式无效。")
        identity = row.get("id")
        if (not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", identity)
                or identity in seen_ids):
            raise ValueError("整理后的用例需有唯一稳定编号。")
        seen_ids.add(identity)
        sources = row.get("sourceIndexes")
        if (not isinstance(sources, list) or not sources or len(set(map(str, sources))) != len(sources)
                or any(type(i) is not int or not 0 <= i < len(originals) for i in sources)):
            raise ValueError(f"{identity} 的原用例映射无效。")
        if type(row.get("required")) is not bool:
            raise ValueError(f"{identity} 必须明确保留是否必测。")
        covered.update(sources)
        if row["required"]:
            required_covered.update(sources)
        case = {"id": identity, "sourceIndexes": sorted(sources), "required": row["required"]}
        for field in ("title", "priority", "precondition", "expected"):
            case[field] = _text(row.get(field), field)
        for field in ("steps", "log_filters", "expected_logs", "failure_signals"):
            case[field] = _strings(row.get(field), field, required=field == "steps")
        automation = row.get("automation")
        if not isinstance(automation, dict) or automation.get("readiness") not in {"ready", "needs_setup", "external"}:
            raise ValueError(f"{identity} 缺少有效的自动执行条件分类。")
        readiness = automation["readiness"]
        missing = _strings(automation.get("missingPrerequisites"), "缺失前置条件", required=readiness != "ready")
        if readiness == "ready" and missing:
            raise ValueError(f"{identity} 仍有缺失前提，不能标为可自动执行。")
        target = automation.get("target")
        if not isinstance(target, dict):
            raise ValueError(f"{identity} 缺少明确测试目标。")
        case["automation"] = {"readiness": readiness, "missingPrerequisites": missing, "target": {
            "description": _text(target.get("description"), "目标说明"),
            "requiredTexts": _strings(target.get("requiredTexts"), "目标定位文字", required=readiness == "ready"),
            "forbiddenTargets": _strings(target.get("forbiddenTargets"), "排除目标"),
        }}
        # Issue identity comes from retained server records, never invented by
        # the proposed replacement. Grouping cannot close these issues by itself.
        issue_ids = set()
        for i in sources:
            original = originals[i]
            if not isinstance(original, dict):
                continue
            if isinstance(original.get("issue_id"), str) and original["issue_id"]:
                issue_ids.add(original["issue_id"])
            issue_ids.update(value for value in original.get("issue_ids", [])
                             if isinstance(value, str) and value)
        case["issue_ids"] = sorted(issue_ids)
        result.append(case)
    if covered != set(range(len(originals))):
        missing = sorted(set(range(len(originals))) - covered)
        raise ValueError("整理遗漏原用例：" + ", ".join(str(i + 1) for i in missing))
    required = {i for i, row in enumerate(originals) if not isinstance(row, dict) or row.get("required") is not False}
    if not required.issubset(required_covered):
        raise ValueError("整理不能把原必测要求全部降为可选。")
    return result


def selection(task: dict, payload: dict) -> tuple[list, bool]:
    cases = ((task.get("execution") or {}).get("result") or {}).get("manual_cases") or []
    plan = (task.get("deviceAcceptance") or {}).get("casePlan")
    prepared = isinstance(plan, dict) and plan.get("schemaVersion") == 1
    if prepared and plan.get("preparedCaseDigest") != digest(cases):
        raise ValueError("测试用例在整理后发生变化，请重新核对前置条件和用例映射再开始。")
    import device_case_platforms
    platform = payload.get("platform")
    applicable = (device_case_platforms.indexes(device_case_platforms.matrix(task), platform)
                  if platform in device_case_platforms.PLATFORMS else list(range(len(cases))))
    ready = [i for i in applicable if (cases[i].get("automation") or {}).get("readiness") == "ready"]
    selected = payload.get("caseIndexes", ready if prepared else applicable)
    if (not isinstance(selected, list) or not selected
            or any(type(i) is not int or not 0 <= i < len(cases) for i in selected)
            or len(set(selected)) != len(selected)):
        raise ValueError("当前没有可执行的选择，请先补齐前置条件或选择有效且不重复的用例编号。")
    if any(i not in applicable for i in selected):
        raise ValueError("所选用例不适用于当前设备平台，请刷新用例清单。")
    if prepared:
        missing = [cases[i] for i in selected if i not in ready]
        if missing:
            detail = "；".join(row["title"] + "：" + "、".join(row["automation"]["missingPrerequisites"]) for row in missing)
            raise ValueError("以下用例尚不可自动执行，未连接设备或创建测试轮次：" + detail)
    full_prepared = payload.get("caseScope") == "all" and platform in device_case_platforms.PLATFORMS and ready == applicable
    return sorted(selected), "caseIndexes" in payload or prepared and not full_prepared


def maintenance_recheck_required(task: dict) -> bool:
    import commit_check_recheck
    plan = (task.get("deviceAcceptance") or {}).get("casePlan")
    receipt = (task.get("execution") or {}).get("commitCheckRecheck") or {}
    return bool(isinstance(plan, dict) and plan.get("schemaVersion") == 1 and receipt
                and receipt.get("sourceSignature") != commit_check_recheck.source_signature(task))


def apply(c, task_id: str, payload: dict) -> dict:
    import device_acceptance
    import external_commit_registration
    task = c.get_task_state_copy(task_id)
    if (not device_acceptance.enabled(task) or task.get("archivedAt") or task.get("activeJob")
            or not (task.get("git") or {}).get("committed") or task.get("stage") != "verify"
            or task.get("jobState") in {"running", "queued"}
            or any(run.get("status") in device_acceptance.ACTIVE
                   for run in (task.get("deviceAcceptance") or {}).get("runs", []))):
        raise c.WorkflowError("只能整理已提交、待验收、空闲且未归档的设备验收任务；运行中记录不会被改写。")
    originals = device_acceptance.cases_for(task)
    try:
        cases = validate(payload, originals)
    except ValueError as exc:
        raise c.WorkflowError(str(exc)) from exc
    registered_cases = None
    if task["git"].get("commitSource") == "reviewed_external":
        registered_cases = external_commit_registration.case_preparation_source(c, task)
    prepared_at = c.now_iso()
    with c.mutate_task(task_id) as live:
        if live != task:
            raise c.WorkflowError("整理期间任务或验收记录已变化，请刷新后重试。")
        if registered_cases:
            status = c.git_status(Path(live["worktree"]["path"]))
            if (status.get("entries") != [] or status["head"] != live["git"]["commitId"]
                    or status["digest"] != live["git"]["digest"]):
                raise c.WorkflowError("整理期间 Git 状态已变化，请核对当前提交。")
        state = live.setdefault("deviceAcceptance", {"runs": []})
        if state.get("casePlan"):
            state.setdefault("casePlanHistory", []).append(copy.deepcopy(state["casePlan"]))
        state["casePlan"] = {
            "schemaVersion": 1, "sourceDigest": digest(originals), "preparedCaseDigest": digest(cases),
            "preparedAt": prepared_at, "originalCount": len(originals), "caseCount": len(cases),
            "originalCases": copy.deepcopy(originals), "previousVerification": copy.deepcopy(live.get("verification") or {}),
            "mapping": [{"id": row["id"], "sourceIndexes": row["sourceIndexes"]} for row in cases],
        }
        live["execution"]["result"]["manual_cases"] = cases
        if registered_cases:
            external_commit_registration.record_case_preparation(live, registered_cases)
        device_acceptance.recompute(c, live)
        ready = sum(row["automation"]["readiness"] == "ready" for row in cases)
        c.add_event(live, f"已整理设备用例：{len(originals)} 条归并为 {len(cases)} 项，{ready} 项可自动执行。"
                    "全部原要求、问题和历史运行证据保留；缺少前置条件的项目仍待验，未自动改判任何结果。"
                    + (" 原维护核实证据已过期，开始前需核实并关联当前提交。" if maintenance_recheck_required(live) else ""))
    return c.get_task_copy(task_id)
