"""Choose a local execution sheet from the current clarification and its rule contract."""

import re

import device_acceptance
import recovery_inputs
import task_rules


_IOS = r"(?:iOS|iPhone|iPad|苹果)"
_ANDROID = r"(?:Android|安卓)"
_BOTH = re.compile(rf"(?:{_IOS}\s*(?:和|与|及|、|[+/&])\s*{_ANDROID}|"
                   rf"{_ANDROID}\s*(?:和|与|及|、|[+/&])\s*{_IOS})", re.I)

# Only veto a lighter route. Matching text never grants an approval.
_SIGNOFF = re.compile(
    r"(?:先|请|需要|必须|务必|要求|等我|让我).{0,14}(?:出|给|看|过目|确认|批准|审批|签核|审阅|审核|评审|审查|提交|提供|写)"
    r".{0,8}(?:方案|计划|plan)|"
    r"(?:方案|计划|plan).{0,12}(?:交[给由]|给我|等我|需|要|待|由我|我来|先).{0,8}(?:确认|批准|审批|签核|审阅|审核|评审|通过|过目)|"
    r"(?:等|待|先让|未经).{0,5}(?:我|本人).{0,5}(?:确认|批准|同意|审批|签核|过目)|"
    r"(?:确认|批准|审批|审核|签核|同意)(?:通过)?(?:后|前|了|完).{0,8}(?:改|执行|写|实施|开发|做|动工|开工)|"
    r"(?:手动|人工)(?:批准|审批|签核)|(?:先|暂时|现在|还)?(?:不要|别|禁止|不要直接).{0,6}(?:改代码|写代码|动代码|动工|实施|开发)|"
    r"\b(?:plan first|(?:show|send|give|share|review|approve|submit|draft|prepare)\b.{0,30}\bplan|"
    r"(?:wait for|requires?|needs?|without|before|until)\b.{0,25}\b(?:approval|sign[- ]?off|i approve|review)|"
    r"(?:approval|sign[- ]?off|review)\s+(?:first|before|required)|"
    r"(?:do not|don['’]t|no)\s+(?:start\s+)?(?:cod(?:e|ing)|implement\w*|edit\w*|write code))\b", re.I)
_FULL_PLAN = re.compile(
    r"完整(?:的)?(?:方案|计划)|覆盖升级|跨模块|"
    r"(?:存档|存盘).{0,20}(?:升级|迁移|兼容|恢复|序列化|格式|老版本|旧版)|"
    r"(?:升级|迁移|兼容|恢复|序列化|旧版|老版本|老玩家).{0,16}(?:存档|存盘)|"
    r"回调.{0,10}(?:归属|所有权)|(?:归属|所有权).{0,10}回调|"
    r"(?:跨端|双端|跨平台|iOS.{0,6}安卓|安卓.{0,6}iOS|iOS.{0,6}Android|Android.{0,6}iOS).{0,10}(?:差异|不同|不一致)|"
    r"数据格式.{0,8}(?:变化|变更|修改|迁移|调整)|(?:变化|变更|修改|迁移|调整).{0,8}数据格式|"
    r"\b(?:full (?:implementation )?plan|cross[- ]module|(?:cross[- ]platform|platform[- ]specific) differences?|"
    r"callback ownership|ownership of (?:the )?callbacks?|"
    r"save(?:s| data| files?)?\b.{0,20}\b(?:migrat\w*|upgrad\w*|compatib\w*|format|restor\w*)|"
    r"(?:migrat\w*|upgrad\w*|compatib\w*|restor\w*|legacy|old)\b.{0,20}\bsaves?)\b", re.I)


def _request_text(task):
    source = task.get("source") or {}
    snapshot = (task.get("sourceRead") or {}).get("snapshot") or {}
    texts = [task.get("title"), source.get("text"), source.get("directorDescription"), snapshot.get("body")]
    for item in recovery_inputs.meaningful_user_inputs(task):
        texts.extend([item["note"], *item["answers"].values()])
    return "\n".join(" ".join(text.split()) for text in texts if isinstance(text, str))


INSTRUCTION = """
控制台将在本轮澄清后选择执行单。plan_routing.scope 按实际修改及验收影响填写。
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
    return bool(schedule.get("planReviewAt") or schedule.get("requirePlanApproval")
                or (task.get("intake") or {}).get("requirePlanApproval")
                or (adaptive(task) or managed(task)) and _SIGNOFF.search(_request_text(task)))


def adaptive(task):
    return (task.get("intake") or {}).get("workflowMode") == "adaptive"


def analysis_only(task):
    return (task.get("intake") or {}).get("workflowMode") == "analysis"


def managed(task):
    # Admission pins dispatchCommit on previously created tasks as well.
    return bool(task.get("directorRequirementId") or (task.get("worktree") or {}).get("dispatchCommit"))


def sheet(task):
    """Director routing never grants a manual task permission to execute."""
    if not task.get("directorRequirementId") or analysis_only(task):
        return None
    return _local_sheet(task)


def manual_sheet(task):
    if not adaptive(task) or managed(task):
        return None
    return _local_sheet(task)


def _local_sheet(task):
    """A positive scope finding and checkable requirements must both be present."""
    if (manual_approval_requested(task)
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
    # A "local" label cannot override an explicit migration, ownership or
    # approval obligation. Ambiguous impact takes the existing Plan path.
    source = task.get("source") or {}
    # Uploaded files without a verified text snapshot cannot establish a
    # narrowly scoped grant. Never follow the path supplied by the task here.
    if source.get("type") in {"file", "existing_file", "link"}:
        body = ((task.get("sourceRead") or {}).get("snapshot") or {}).get("body")
        if not isinstance(body, str) or not body.strip():
            return None
    stated_scope = "\n".join(str(value) for value in (
        _request_text(task), result.get("summary"),
        result.get("confirmed_facts"), result.get("assumptions"), matched[0].get("finding"),
        *[rule.get("statement") for rule in contract.get("rules") or []],
        *[rule.get("expected_behavior") for rule in contract.get("rules") or []],
        *[row.get("scope") for row in checks], *[row.get("pass_criteria") for row in checks]))
    if _FULL_PLAN.search(stated_scope) or _SIGNOFF.search(stated_scope):
        return None
    steps = _device_steps(task, routing, checks) if device_acceptance.enabled(task) else []
    if device_acceptance.enabled(task) and not steps:
        return None
    rules = {rule["id"] for rule in contract.get("rules") or []}
    covered = {rule_id for check in checks if check["required"] for rule_id in check["rule_ids"]}
    if not rules or covered != rules:
        return None
    return {"acceptance": list(dict.fromkeys(check["pass_criteria"] for check in checks)), "deviceSteps": steps}
