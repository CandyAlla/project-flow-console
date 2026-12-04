"""Choose a local execution sheet from the current clarification and its rule contract."""

import re

import device_acceptance
import task_rules


_IOS = r"(?:iOS|iPhone|iPad|苹果)"
_ANDROID = r"(?:Android|安卓)"
_BOTH = re.compile(rf"(?:{_IOS}\s*(?:和|与|及|、|[+/&])\s*{_ANDROID}|"
                   rf"{_ANDROID}\s*(?:和|与|及|、|[+/&])\s*{_IOS})", re.I)


INSTRUCTION = """
总监将在本轮澄清后选择执行单。plan_routing.scope 按实际修改及验收影响填写。
只有范围已确认、修改限于一个现有职责、直接回归和通过标准已经明确，才填 local。
以 verified 技术核实项说明具体修改位置、已查调用者与影响边界，scope_check_id 引用该项；
用规则契约覆盖每项行为和可观察的通过标准。局部参数调整可以符合这些条件。
涉及存档升级、跨端差异、回调归属、跨模块设计或需求明确要求完整方案时填 full；
尚不能核定的填 uncertain。full/uncertain 的 scope_check_id 填空字符串。
提交后真机验收时，逐项写明必测用例的操作、预期及取证方式，将其列入规则契约的必需 acceptance 检查。
device_cases 为每个必需验收检查逐项引用准确的 check_id 和 scope，列出适用平台、实际操作和需留存的证据。
双端轻量单的每项验收均须在两端可执行。若各端适用的行为不同，应走完整方案。无真机用例则返回空数组。
"""


def _device_steps(task, routing, checks):
    targets = set(device_acceptance.required_platforms(task))
    expected = {(check["check_id"], check["scope"]): check["pass_criteria"] for check in checks
                if check["required"] and check["phase"] == "acceptance"}
    covered = set()
    steps = []
    for case in routing.get("device_cases") or []:
        key = case["check_id"], case["scope"]
        platforms = set(case["platforms"])
        action, evidence = case["action"].strip(), case["evidence"].strip()
        if key not in expected or not platforms or platforms - targets or not action or not evidence:
            return []
        for platform in sorted(platforms):
            if (key, platform) in covered:
                return []
            # A label on a new case cannot widen its bound check. A check or
            # action explicitly describing just the other OS needs a full plan.
            for field in (case["scope"], expected[key], action, evidence):
                if re.search(_ANDROID if platform == "ios" else _IOS, _BOTH.sub("", field), re.I):
                    return []
            covered.add((key, platform))
            label = "iOS" if platform == "ios" else "Android"
            steps.append(f"{label} · {key[0]} · {key[1]}：{action} 通过标准：{expected[key]} 取证：{evidence}")
    return steps if covered == {(key, platform) for key in expected for platform in targets} else []


def manual_approval_requested(task):
    schedule = task.get("handoffSchedule") or {}
    return bool(schedule.get("planReviewAt") or schedule.get("requirePlanApproval"))


def managed(task):
    # Admission pins dispatchCommit on previously created tasks as well.
    return bool(task.get("directorRequirementId") or (task.get("worktree") or {}).get("dispatchCommit"))


def sheet(task):
    """A positive scope finding and checkable requirements must both be present."""
    if (not task.get("directorRequirementId") or manual_approval_requested(task)
            or (task.get("plan") or {}).get("status") != "idle"):
        return None
    discussion = task.get("discussion") or {}
    result = discussion.get("result") or {}
    routing = result.get("plan_routing")
    if (not isinstance(routing, dict) or routing.get("scope") != "local"
            or not str(routing.get("scope_check_id") or "").strip()
            or not any(isinstance(fact, str) and fact.strip() for fact in result.get("confirmed_facts") or [])):
        return None
    matched = [check for check in result.get("technical_checks") or []
               if check.get("id") == routing["scope_check_id"]]
    if (len(matched) != 1 or matched[0].get("status") != "verified" or not str(matched[0].get("finding") or "").strip()
            or not any(str(e).strip() for e in matched[0].get("evidence") or [])):
        return None
    contract = task_rules.view(task) or {}
    checks = contract.get("checks") or []
    steps = _device_steps(task, routing, checks) if device_acceptance.enabled(task) else []
    if device_acceptance.enabled(task) and not steps:
        return None
    rules = {rule["id"] for rule in contract.get("rules") or []}
    covered = {rule_id for check in checks if check["required"] for rule_id in check["rule_ids"]}
    if not rules or covered != rules:
        return None
    return {"acceptance": list(dict.fromkeys(check["pass_criteria"] for check in checks)), "deviceSteps": steps}
