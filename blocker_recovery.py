"""Evidence for blocker rechecks; never changes execution or acceptance gates."""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any

import check_dependencies
from codex_output import parse_structured_output
import recheck_evidence
import recheck_rejections
import recovery_issue_identity
import recovery_inputs
import verification_results

from recovery_issue_identity import RowIndex


_RECHECK_SCHEMA = json.loads((Path(__file__).parent / "schemas/blocker-recheck-v2.schema.json").read_text(encoding="utf-8"))


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)


def skill_warning_scope_conflict(text: str, *, about_warnings: bool = False) -> bool:
    """A later, conflicting user instruction can withdraw a warning-only decision."""
    for clause in re.split(r"[，,。；;！？!?\n]", text):
        clause = clause.strip()
        if not clause or (re.match(r"(?:至于|对于|针对)?(?:其他|其余|新增错误|新的错误)", clause)
                          and not re.search(r"这\s*\d+\s*[项条]", clause)):
            continue
        cleanup = r"(?:先|必须|务必|要求|优先|仍需|请先).{0,18}(?:治理|清理|清零|修复)"
        refusal = r"(?:暂不|不再|不予|不同意|尚未|不|拒绝|撤回).{0,5}(?:接受|同意|批准|放行|豁免|继续)"
        if (about_warnings or re.search(r"告警|警告|技能|skill|cursor|工具治理|这\s*\d+\s*[项条]", clause, re.I)
                or re.fullmatch(r"(?:请|暂时|这次)?(?:先治理|先清理|暂不接受|不接受|撤回接受)", clause)):
            treatment = re.sub(r"(?:不要|无需|不用|不需要|不必|不要求)先(?:治理|清理|清零|修复)", "", clause)
            changed = (r"(?:告警|警告).{0,12}(?:已变|有变|增加|不同)|与(?:起点|基线).{0,5}(?:不符|不一致|不同)"
                       r"|(?:不是|并非).{0,6}(?:历史|既有)|(?:由|来自)本次(?:改动|实现)|新增了.{0,8}(?:警告|告警)")
            if re.search(rf"{cleanup}|{refusal}|仍(?:须|需|要)阻塞|{changed}", treatment):
                return True
    return False


def confirms_skill_warning_scope(note: str) -> bool:
    return bool(not skill_warning_scope_conflict(note, about_warnings=True)
                and not re.search(r"是否|尚待|待确认|不确定", note)
                and (re.search(r"接受|同意|确认按|不阻塞|不作为.{0,16}门禁|另行治理|允许.{0,12}继续", note)
                     or re.fullmatch(r"(?:是的?|可以|好[的]?|确认|OK)[。.!！]?", note.strip(), re.I)))


def record_user_input(
    task: dict[str, Any], *, source: str, note: str = "", answers: dict[str, str] | None = None,
    created_at: str = "", context: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Record actual submitted input, not Agent conclusions, under the caller's lock.

    Context describes the checkout when the input was submitted; it does not prove
    that an attached/manual test was performed against that checkout.
    """
    cleaned_answers = {
        key: value.strip() for key, value in (answers or {}).items()
        if isinstance(key, str) and isinstance(value, str) and value.strip()
    }
    note = _text(note)
    if not note and not cleaned_answers:
        return None
    supplied = context or {}
    event = {
        "role": "user", "source": _text(source), "note": note, "answers": cleaned_answers,
        "time": _text(created_at) or datetime.now(timezone.utc).isoformat(),
        "context": {
            "worktree": _text(supplied.get("worktree")) or _text((task.get("worktree") or {}).get("path")),
            "head": _text(supplied.get("head")), "code_digest": _text(supplied.get("code_digest")),
        },
    }
    event["id"] = "user-" + hashlib.sha256(_json(event).encode("utf-8")).hexdigest()[:20]
    history = task.setdefault("userInputHistory", [])
    if not any(item.get("id") == event["id"] for item in history if isinstance(item, dict)):
        history.append(copy.deepcopy(event))
        del history[:-40]
    choice = (task.get("execution") or {}).get("skillWarningScopeChoice")
    if (isinstance(choice, dict) and not choice.get("withdrawnBy")
            and any(skill_warning_scope_conflict(value) for value in [note, *cleaned_answers.values()])):
        choice["withdrawnBy"] = copy.deepcopy(event)
    return copy.deepcopy(event)


def latest_user_inputs(task: dict[str, Any], limit: int = 12) -> list[dict[str, Any]]:
    """Newest actual user input first, including compatible legacy discussion input.

    Never stamp today's checkout onto old messages or promote an Agent's summary
    into a user decision. Mirrored discussion/history messages are shown once.
    """
    if limit <= 0:
        return []
    legacy = [
        {**message, "role": "user"}
        if isinstance(message, dict) and "role" not in message and isinstance(message.get("answers"), dict)
        else message
        for message in ((task.get("discussion") or {}).get("messages") or [])
    ]
    execution = task.get("execution") or {}
    feedback = _text(execution.get("feedback"))
    choice_records = [execution.get("lastRecoveryChoice"), *(execution.get("recoveryChoiceHistory") or [])]
    generated_feedback = bool(feedback) and any(
        isinstance(item, dict) and _text(item.get("instruction")) == feedback
        for item in choice_records
    )
    # Acceptance repair stores the generated execution instruction in feedback.
    # Its original user note and selected label are already in userInputHistory;
    # do not promote the controller's wrapper into a second user statement.
    fallback = [{"role": "user", "source": "execution", "note": feedback,
                 "time": _text(execution.get("feedbackAt"))}] if feedback and not generated_feedback else []
    events: dict[str, dict[str, Any]] = {}
    for message in fallback + list(legacy) + list(task.get("userInputHistory") or []):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        answers = message.get("answers") or {}
        if not isinstance(answers, dict):
            answers = {}
        answers = {key: value.strip() for key, value in answers.items()
                   if isinstance(key, str) and isinstance(value, str) and value.strip()}
        note = _text(message.get("note"))
        if not note and not answers:
            continue
        event = {
            "role": "user", "source": _text(message.get("source")) or "discussion",
            "note": note, "answers": answers, "time": _text(message.get("time")),
            "context": copy.deepcopy(message.get("context")) if isinstance(message.get("context"), dict) else {},
        }
        if _text(message.get("id")):
            event["id"] = message["id"]
        identity = _json([event["time"], note, answers])
        events[identity] = event

    def timestamp(event: dict[str, Any]) -> float:
        try:
            value = datetime.fromisoformat(event["time"].replace("Z", "+00:00"))
            return value.replace(tzinfo=value.tzinfo or timezone.utc).timestamp()
        except (ValueError, OverflowError):
            return 0.0

    # Old execution feedback has no reliable timestamp in legacy tasks. Keep it
    # as explicitly undated context, never assign updatedAt or today's checkout.
    dated_feedback = any(item["note"] == feedback and item["time"] for item in events.values())
    values = [item for item in events.values() if not (
        dated_feedback and item["source"] == "execution" and not item["time"] and item["note"] == feedback
    )]
    ordered = sorted(reversed(values), key=timestamp, reverse=True)
    selected = ordered[:limit]
    undated_feedback = next((item for item in ordered if item["source"] == "execution"
                             and not item["time"] and item["note"] == feedback), None)
    if undated_feedback and undated_feedback not in selected and limit > 1:
        selected[-1] = undated_feedback
    return selected


_PREFIX = re.compile(r"^(?:(?:[-*•]\s+)|(?:(?:BLOCKING|BLOCKED|BLOCKER|实施阻塞|阻塞项)\s*[:：]\s*))", re.I)
_EXPLICIT_ID = re.compile(r"^([A-Za-z][A-Za-z0-9_.-]{0,255})\s*[:：]\s*(.+)$", re.S)
_WRAPPER_FINDINGS = {"Agent明确报告实施被阻塞", "Agent尚未完成全部实施"}


_DISPLAY_FIELDS = ("title", "plain_finding")
_CHECK_FIELDS = {"id", "status", "finding", "evidence", "next_action"}


def schema_for_recheck(schema: dict[str, Any], *, native: bool) -> dict[str, Any]:
    """Ask for plain-language display text without making it a workflow gate.

    Native strict output needs every property listed as required, so the model
    always returns the two fields there. Prompt-mode and stored reports keep them
    optional: a missing headline falls back in the page and never rejects a check.
    """
    result = copy.deepcopy(schema)
    check = result.get("properties", {}).get("checks", {}).get("items", {})
    fields = [name for name in _DISPLAY_FIELDS if name in check.get("properties", {})]
    if native and fields:
        check["required"] = list(dict.fromkeys([*check.get("required", []), *fields]))
    return result


def audience_prompt() -> str:
    return """阻塞说明的读者与写法（只影响表达，不改变任何状态、证据或门禁）：
读者是不读代码的产品或策划，页面默认只显示 title、plain_finding 和 next_action，其余内容折叠在“技术详情”里。
- title：40 字以内的人话标题，说清是什么事卡住了，例如“控制台还没确认这项检查归谁处理”。不写问题 ID、哈希、检查编号、文件名或英文状态词。
- plain_finding：100 字以内，一两句话说明现在卡在哪、对这个任务有什么影响。先说结论，不堆砌限定条件。
- next_action：先写“谁来做”（你 / 控制台维护者 / 系统自动），再写要做的一件具体的事；用户什么都不用做时直接写“你无需操作”。不超过两句，不写内部流程约束。
- 不出现 open、resolved、blocking、failed、scope、HEAD、check_id 等内部词，改用“未解决”“已解决”“阻塞”“失败”“范围”等说法；必须提到的专有名称先用一句话解释。
- 完整技术说明、ID、数量、命令、路径和保留约束照旧写入 finding 与 evidence，不得因为简化表达而删减事实或弱化未解决的问题。"""


def _clean_finding(value: Any) -> str:
    text = _text(value)
    while True:
        cleaned = _PREFIX.sub("", text, count=1).strip()
        if cleaned == text:
            return text
        text = cleaned


def normalize_blockers(blocking_issues: Any, technical_checks: Any = None, *,
                       check_rows: Any = None) -> list[dict[str, Any]]:
    """Give legacy strings deterministic IDs; use known technical IDs to coalesce.

    No fuzzy matching and no inferred closure: distinct unkeyed findings remain
    distinct, and a resolved technical check cannot silently erase legacy text.
    """
    issues = [blocking_issues] if isinstance(blocking_issues, str) else list(blocking_issues or [])
    technical = [item for item in (technical_checks or []) if isinstance(item, dict)]
    known_ids = {_text(item.get("id")) for item in technical + [item for item in issues if isinstance(item, dict)]} - {""}
    # Reports often repeat a keyed finding in a plain-text completion list.
    # Bind that exact duplicate to its existing ID before hashing the prose.
    # This also preserves identity after the keyed report updates its wording.
    # Ambiguous equal descriptions from independent IDs remain independent;
    # a closed row never supplies an alias capable of erasing a fresh blocker.
    descriptions: dict[str, set[str]] = {}
    active_sources = [item for item in issues if isinstance(item, dict)] + [
        item for item in technical if item.get("status") in {"blocked", "open"}]
    for item in active_sources:
        # A normalized historical blocker omits status and may already have a
        # resolved check elsewhere. Only explicitly open rows own new aliases.
        if item.get("status") not in {"blocked", "open", "actionable"}:
            continue
        identity, finding = _text(item.get("id")), _clean_finding(item.get("finding"))
        if identity and finding:
            descriptions.setdefault(re.sub(r"\s+", " ", finding), set()).add(identity)
    by_id: dict[str, dict[str, Any]] = {}
    for item, is_technical in [(item, False) for item in issues] + [(item, True) for item in technical]:
        if is_technical and item.get("status") not in {"blocked", "open"}:
            continue
        data = item if isinstance(item, dict) else {}
        finding = _clean_finding(data.get("finding") if data else item)
        if not finding:
            continue
        identity = _text(data.get("id"))
        if not identity and finding in known_ids:
            identity = finding
        matched = _EXPLICIT_ID.match(finding)
        if matched and (matched[1] in known_ids or re.search(r"[\d_.-]", matched[1])):
            identity = identity or matched[1]
            finding = matched[2].strip()
        if not identity:
            canonical = re.sub(r"\s+", " ", finding)
            candidates = descriptions.get(canonical) or set()
            identity = (next(iter(candidates)) if len(candidates) == 1 else
                        "legacy-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:20])
        evidence = data.get("evidence") if isinstance(data.get("evidence"), list) else []
        entry = {
            "id": identity, "finding": finding,
            "evidence": list(dict.fromkeys(_text(value) for value in evidence if _text(value))),
            "next_action": _text(data.get("next_action")),
        }
        # Display-only text travels with the issue; it never decides status.
        entry.update({name: _text(data.get(name)) for name in _DISPLAY_FIELDS if _text(data.get(name))})
        existing = by_id.get(identity)
        if existing is None:
            by_id[identity] = entry
        else:
            existing["evidence"] = list(dict.fromkeys(existing["evidence"] + entry["evidence"]))
            if is_technical:
                existing["finding"] = entry["finding"]
            existing["next_action"] = entry["next_action"] or existing["next_action"]
            existing.update({name: entry[name] for name in _DISPLAY_FIELDS if name in entry})
    values = list(by_id.values())
    facts = [item for item in values if re.sub(r"\s+", "", item["finding"]).rstrip("。.!！") not in _WRAPPER_FINDINGS]
    normalized = facts or values
    return (recovery_issue_identity.reconcile(normalized, check_rows)
            if check_rows is not None else normalized)


def reconcile_check_issues(issues: Any, check_rows: Any, *, close_current: bool = False) -> list[dict[str, Any]]:
    """Use freshly observed server rows, preserving unknown issues and all gates.

    Callers must retain the original report/history before replacing active
    issues. Cached task projections and model-provided rows are not authority.
    """
    return recovery_issue_identity.reconcile(issues, check_rows, close_current=close_current)


def build_blocker_recheck_prompt(
    task: dict[str, Any], *, blockers: list[dict[str, Any]], code_context: dict[str, Any],
    user_feedback: str = "", policy: str = "",
) -> str:
    """Build a fresh read-only check, with current user evidence ahead of old findings."""
    plan = task.get("plan") or {}
    plan_result = plan.get("result") if isinstance(plan.get("result"), dict) else {}

    def excerpt_list(value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        return [_text(item)[:240] for item in value if _text(item)][:6]

    plan_reference = {
        "approved": plan.get("approved"), "finalPath": plan.get("finalPath"),
        "summary": _text(plan_result.get("summary"))[:600],
        "delivery_kind": _text(plan_result.get("delivery_kind"))[:40],
        "scope": excerpt_list(plan_result.get("scope")),
        "non_scope": excerpt_list(plan_result.get("non_scope")),
        "acceptance": excerpt_list(plan_result.get("acceptance")),
    }
    compound_guidance = ""
    if code_context.get("baseline_c210_compound_assessment"):
        compound_guidance = (
            "\n   对 C210-MAINTENANCE-LOG，服务端已复核同一条复合命令中的日志扫描和配套脚本断言。"
            "请引用观察证据，仅解除该条维护诊断对当前任务的阻塞，保留原 failed 和历史日志错误。"
            "其他业务检查、独立 Review 和人工验收仍须各自取得证据。"
        )
    daily3_guidance = ""
    if code_context.get("baseline_daily3_assessment"):
        daily3_guidance = (
            "\n   对 Daily3 回归，引用服务端 baseline_daily3_assessment 中的起点和当前套件结果，"
            "分别核对旧阻塞 ID 对应的检查及完整范围。只有证据覆盖的历史失败可解除其实施阻塞，"
            "原测试仍为 failed；共享注册和快捷操作检查分别按当前候选的证据判断。"
        )
    return f"""只读核实当前任务阻塞，使用独立的新会话。禁止修改业务文件、修改其他任务、提交或合并 Git、启动实施、编译、Unity 或真机运行。
本次输出只是是否可以继续原工作流的复核依据，不是实施完成、Review 通过或人工验收通过；禁止清空旧错误、把原 failed 改成 passed 或直接标记 completed。

核实要求：
1. 按最新用户规则重算旧阻塞的前提；只替代被明确更新的旧规则，其余批准范围仍有效。已有信息先查明，不能反复索要已给决定。
2. 编译或其他通过证据必须核对所指 worktree、HEAD、相关代码摘要、平台和时间；不能把提交反馈时的上下文当作测试本身的版本证明。代码变化或证据不匹配时保留缺口。真实失败仍须保留。能从工具取得的代码信息自行读取，用户已说明的环境不重复索要；仍缺运行信息时，只提出能区分原因的最小验证动作。
3. 已授权关联依赖可以只读定位其任务和 worktree，核实代码及接口是否存在。上游代码存在不等于当前消费侧完成；有明确且已授权的定向集成下一步时标记 actionable，不再当成缺产品决定，也不得写入上游或自动 merge。
4. 未完成的实现不能写 resolved；可继续在原批准范围内实施的具体缺口标记 actionable，说明位置和下一步。确实缺少必要外部证据、产品决定或权限且无法在已有范围继续时标记 open。
   尚未执行独立 Review、人工验收或 Commit 是后续流程步骤，不是代码待修问题；只在 summary/next_action 说明，由服务端续接，不要为这些步骤新增 open/actionable 问题。Review 已报告的真实缺陷仍逐项保留，不能以此规则忽略 needs_fix 或失败检查。
   若已有必需实施检查的批准通过标准明确要求独立审查，且现在已具备派审条件，该检查的 next_action 写“安排独立审查。”，在 finding/evidence 交代审查范围及留待验收的事项。若必须先取得产品决定、权限或设备证据，写明真实先决条件并保持 open。继续逐项报告其他失败。
5. 按项目策略应由用户运行且尚未运行的编译、设备、SDK/后台验证，若没有已知真实失败或实现缺口，标记 pending_verification 并给出验收动作；不伪造通过，也不把常规待验收重复当作实施前阻塞。既有或无关失败须给出对照证据，不能仅凭声称就忽略。
   已知人工编译或运行失败若已有可定位的修前、修后证据，能核实对应源码修正已经具备，且剩余复测按策略须由用户执行、不影响继续其他实施检查和 Review，可归为 pending_verification。这里只转移流程归属，不关闭故障：原样保留错误、文件、候选版本、修正证据及复测步骤，必须生成必测人工用例，实际通过前不得批准验收或声称已修复验证完成。修正依据不明、当前同版本仍有失败、实现尚未修正或必需实施 verification 仍 failed 时，不得借此降级或解除检查门禁。
   用户报告的现象与已确认违反需求的缺陷应分开判断。若最新澄清表明测试样本是否属于批准范围尚不确定，先引用原需求与对应实现核对适用前提；没有独立缺陷证据且不影响继续实施/Review 时，可保留原反馈为 pending_verification，明确未复现、未关闭，并给出范围内/范围外各自预期。不得把“可能不适用”写成 resolved，也不得仅因用户要求继续就降级已有失败证据或明确实现缺口。待验证项仍须进入后续验收，不得丢弃。
   若当前代码摘要含服务端 baseline_log_assessment：这是服务端实际重跑并与 HEAD 对照的无关维护日志证据，不是 Agent 自报通过。仅对其中明确覆盖的检查，可将“阻塞本任务”的适用性标记 resolved，finding 必须说明“历史日志问题仍未修复，不阻塞本任务”，引用服务端证据。本任务日志已有效、原批准范围不含其他任务日志维护时，不再要求用户另建维护任务或等全库修复才能验收。原 verification.failed 保持 failed，其他实现缺口和实际运行失败仍分别保留；不得用此证据解除不相干的检查，也不得将其添加为当前业务任务的必测人工用例。
   若含服务端 baseline_skill_assessment：当前与隔离 HEAD 的严格技能检查已实际对照，明确覆盖的旧 Cursor 入口或已跟踪缓存告警与本任务无关，且批准范围明确另行治理。仅关闭它们阻塞当前业务任务的适用性，保留严格检查 failed 和未修复治理事项，不要求用户再次授权、修复其他技能目录或把治理作为必测用例。本任务新引入的错误、真实业务失败、Review 和运行验收仍按原门禁处理；默认检查通过不能覆盖严格检查失败。
   若含服务端 baseline_ending_assessment：固定版本的原检查仍 failed，独立诊断保留六个 idle 缺失并执行其余断言，预填检查已实际通过，资源/消费者及最新用户范围已核对。仅对其中覆盖的检查解除当前任务阻塞适用性，保留资源缺陷和原 failed；不要把所属其它功能的资源修复新增为当前预填任务的必测人工用例，也不能免除当前业务的独立 Review、编译或运行验收。
6. 输出 can_continue、summary、checks。checks 每项必须有 id、status、finding、evidence（字符串数组）、next_action，以及给非技术读者看的 title 和 plain_finding；status 仅 open/resolved/actionable/pending_verification。每个输入阻塞 ID 原样输出且只出现一次；复核问题 ID 与 verification 的检查 ID 不同，同一检查 ID 多个范围不能产生重复问题 ID，新增缺口优先使用服务端 recovery_issue_id。resolved 必须提供可定位的关闭证据；pending_verification 也需非空证据，引用已核实的静态实现、明确未运行的事实及对应人工用例，不得伪造运行通过。open 或 actionable 必须给出具体下一步。发现新问题可新增唯一 ID，不能漏掉任何输入阻塞 ID。
   若含服务端 baseline_host_projection_assessment：固定宿主投影检查在当前、HEAD 与批准任务起点重现相同首错，40 个源码和 4 个检查器输入相同。仅解除该精确检查阻塞当前任务的适用性，保留原 failed、全部历史差异及首错后未执行断言；不得修改无关宿主、把未执行断言写成通过或绕过独立 Review 和人工验收。
   若含服务端 baseline_hrx_structure_assessment：固定历史 p12 检查器重跑保留原失败与未执行断言；服务端核对任务起点、未变的历史偏差及 10 个任务接缝余部和反例。仅对该精确历史检查解除当前任务阻塞适用性，不把全套历史检查写成通过；实际生命周期缺陷、HRX-C07 独立源码复核和后续 Review 仍须完成。
   若含 baseline_country_floor_assessment，仅对其中列出的八项旧广告检查解除实施阻塞。保留原 failed、首错后未执行的断言、当前业务独立 Review 和 iOS 设备、事件、MAX 后台验收。
   若含 baseline_r4h_legacy_assessment，仅对其中列出的旧 V4 和首通检查解除实施阻塞。保留旧 failed 和首错后未验证的路径；当前 R4H 业务、双端真实升级和独立 Review 按各自门禁处理。
7. 可在本轮只读授权内实际重跑或读取仍缺证据的必需实施检查，将结果放入 verification；没有实际新检查或没有当前已批准检查契约则填 null。精确沿用已批准的 check_id 和 scope，command 填本轮工具实际执行的完整命令（可省略外层 shell 包装，不改写、截取或拼接），evidence 引用本轮输出或实际源码观察，supersedes 必须为空数组，不在只读复核中迁移其它检查身份。服务端会核对本轮命令完成回执及当前输入，再登记新结果；复述旧报告、只把问题标记 resolved 或沿用旧 PASS 不能刷新账本。不得回填验收阶段、Unity/真机或后台运行的 passed；原失败必须实际复测，不能用另一范围结果覆盖。尚未重查的项保留缺口，不编造证据。
   历史阶段的只读或授权义务应读取对应阶段原始工具记录、当时规则和后续授权核对；后续已授权实施发生修改，不等于此前只读阶段违规。须提供实际读取原记录的本轮命令和依据，不自动排除该项，也不把它当成永久禁止已批准实施。
8. 已查明旧检查与批准方案冲突时，保留 open 和真实 failed；finding 逐字引用旧 check_id、完整 scope 及与其冲突的批准规则 ID，给出明确取舍的来源，并记录本轮实际复测的原检查证据。已有授权交总监办理更正，只有需要新的产品决定才向用户提问。
9. 存在 open 时 can_continue 必须为 false；没有 open 时必须为 true。无法继续的原因必须明确列为 open，不能只写在 summary。can_continue=true 仅允许进入原实施/Review 门禁，不代表已完成交付或已通过人工验收。仅按给定 JSON Schema 返回。
{compound_guidance}
{daily3_guidance}

本次用户反馈（最高优先级；空白不表示撤回此前决定）：
{user_feedback.strip() or '无新增反馈'}

最近真实用户输入（最新在前；由用户明确提出，禁止把 Agent 的旧总结冒充用户决定）：
{_json(latest_user_inputs(task))}

任务：{_json({'id': task.get('id'), 'title': task.get('title'), 'stage': task.get('stage')})}
当前代码摘要（仅用于定位和判断证据是否适用，未证明代码已通过运行）：
{_json(code_context)}
保存的 Plan 有限摘要（完整批准正文见服务端 approved-plan-authority；按需只读定位原批准条目，finalPath 可能含后追加补证或验收记录）：
{_json(plan_reference)}
验证与授权策略：
{policy.strip() or '遵守当前任务已有验证和操作授权，不因本次核实扩大权限。'}

旧阻塞清单（只是待核实的历史主张，不能当作新证据；必须逐个覆盖这些 ID）：
{_json(blockers)}

""".strip()


RECHECK_ROUTING_REPAIR = "已按完整阻塞列表补齐 can_continue。"


def parse_recheck_output(content, schema, blockers, *, expected_rule_contract_digest):
    """Recover a missing routing boolean from a complete, valid check list."""
    try:
        return parse_structured_output(content, schema)
    except ValueError as original:
        try:
            report, notes = parse_structured_output(content)
            if "can_continue" in report or not isinstance(report.get("checks"), list):
                raise ValueError
            report["can_continue"] = not any(isinstance(row, dict) and row.get("status") == "open"
                                             for row in report["checks"])
            restored = parse_structured_output(json.dumps(report, ensure_ascii=False), schema)[0]
            validate_recheck_result(restored, blockers, expected_rule_contract_digest=expected_rule_contract_digest)
        except ValueError:
            raise original from None
        return restored, [*notes, RECHECK_ROUTING_REPAIR]


def combine_repeated_checks(payload):
    """Combine only complete rows identical except for their evidence lists.

    Keep the raw source and strict validator separate. No competing status,
    different finding or missing evidence may disappear behind a duplicate.
    """
    checks = payload.get("checks") if isinstance(payload, dict) else None
    if not isinstance(checks, list):
        return None
    unique = {}
    for row in checks:
        if not isinstance(row, dict) or not _CHECK_FIELDS <= row.keys():
            return None
        identity = _text(row["id"])
        evidence = row["evidence"]
        if (not identity or identity != row["id"] or not isinstance(evidence, list)
                or any(not _text(item) for item in evidence)
                or row["status"] == "resolved" and not evidence):
            return None
        if identity not in unique:
            unique[identity] = copy.deepcopy(row)
            continue
        existing = unique[identity]
        if _json({**row, "evidence": []}) != _json({**existing, "evidence": []}):
            return None
        existing["evidence"] = list(dict.fromkeys([*existing["evidence"], *evidence]))
    if len(unique) != len(checks):
        return {**payload, "checks": list(unique.values())}
    return None


def validate_recheck_result(
    result: Any, blockers: list[dict[str, Any]], *, expected_rule_contract_digest: str = "",
) -> dict[str, Any]:
    """Reject incomplete or contradictory evidence instead of repairing it to pass."""
    if (not isinstance(result, dict) or not set(_RECHECK_SCHEMA["required"]) <= set(result)
            or set(result) - set(_RECHECK_SCHEMA["properties"])):
        raise ValueError("阻塞复核结果必须包含 can_continue、summary、checks，且不得包含 Schema 以外的字段。")
    if expected_rule_contract_digest and result.get("rule_contract_digest") != expected_rule_contract_digest:
        raise ValueError("阻塞复核未核对当前需求规则摘要；请按当前规则重新核实。")
    if type(result["can_continue"]) is not bool:
        raise ValueError("can_continue 必须为布尔值。")
    if not _text(result["summary"]):
        raise ValueError("阻塞复核 summary 不能为空。")
    if not isinstance(result["checks"], list):
        raise ValueError("阻塞复核 checks 必须为数组。")
    seen: set[str] = set()
    has_open = False
    for check in result["checks"]:
        if (not isinstance(check, dict) or not _CHECK_FIELDS <= set(check)
                or set(check) - _CHECK_FIELDS - set(_DISPLAY_FIELDS)):
            raise ValueError("每项复核必须包含 id、status、finding、evidence、next_action，且不得有额外字段。")
        if any(not isinstance(check.get(name, ""), str) for name in _DISPLAY_FIELDS):
            raise ValueError("复核的 title 和 plain_finding 必须为文本。")
        identity = _text(check["id"])
        if not identity or identity != check["id"] or identity in seen:
            raise ValueError("复核 ID 不能为空、重复或包含首尾空白。")
        seen.add(identity)
        if not isinstance(check["status"], str) or check["status"] not in {"open", "resolved", "actionable", "pending_verification"}:
            raise ValueError(f"复核 {identity} 的 status 无效。")
        if not _text(check["finding"]) or not isinstance(check["next_action"], str):
            raise ValueError(f"复核 {identity} 缺少 finding 或 next_action。")
        evidence = check["evidence"]
        if not isinstance(evidence, list) or any(not _text(item) for item in evidence):
            raise ValueError(f"复核 {identity} 的 evidence 必须为非空字符串组成的数组。")
        if check["status"] == "resolved" and not evidence:
            raise ValueError(f"复核 {identity} 不能在没有关闭证据时 resolved。")
        if check["status"] in {"open", "actionable", "pending_verification"} and not check["next_action"].strip():
            raise ValueError(f"复核 {identity} 必须说明下一步。")
        has_open |= check["status"] == "open"
    required = {_text(item.get("id")) for item in blockers if isinstance(item, dict)} - {""}
    if required - seen:
        raise ValueError("复核遗漏阻塞 ID：" + "、".join(sorted(required - seen)))
    if has_open and result["can_continue"]:
        raise ValueError("仍有 open 阻塞时不能 can_continue。")
    if not has_open and not result["can_continue"]:
        raise ValueError("can_continue 为 false 时必须明确列出 open 阻塞。")
    # Keep the stored schema as the envelope contract, including typed metadata.
    # Request-specific required fields are also checked by the transport. Do not
    # strip metadata: continuation uses it to bind evidence to the current rules.
    return parse_structured_output(json.dumps(result, ensure_ascii=False), _RECHECK_SCHEMA)[0]


def recovery_state(checks: Any, *, unchanged: bool = False) -> dict[str, Any]:
    """A navigation decision, never approval of implementation or manual tests."""
    issues = [copy.deepcopy(item) for item in (checks or []) if isinstance(item, dict)]
    statuses = {item.get("status") for item in issues}
    if "open" in statuses:
        status, action = "waiting_for_input", "补充下面列出的必要输入后继续；已有实现和验收记录保留。"
    elif "actionable" in statuses:
        status, action = "actionable", "继续处理已授权范围内的具体问题，完成后进入复验。"
    elif issues and statuses <= {"resolved", "pending_verification"}:
        status, action = "ready_for_verification", "核对实现与 Review 条件后恢复验收；待复验问题仍保留，尚未验收通过。"
    else:
        status, action = "blocked", "先核实尚未分类的问题及其具体下一步。"
    return {"status": status, "issues": issues, "next_action": action, "unchanged": unchanged}


def _recheck_inputs(task: dict[str, Any], context: dict[str, Any], feedback: str) -> dict[str, Any]:
    inputs = recovery_inputs.meaningful_user_inputs(task)
    # The same note may already be persisted by prepare_execution_request.
    choices = [(task.get("execution") or {}).get("lastRecoveryChoice"),
               *((task.get("execution") or {}).get("recoveryChoiceHistory") or [])]
    generated = any(isinstance(item, dict) and item.get("instruction") == feedback for item in choices)
    if (not generated and not recovery_inputs.operational_note(feedback)
            and not any(item["note"] == feedback.strip() for item in inputs)):
        inputs.insert(0, {"note": feedback.strip(), "answers": {}})
    basis = {key: context.get(key, "") for key in ("worktree", "head", "code_digest", "plan_digest", "attachment_digest")}
    if context.get("baseline_log_assessment"):
        basis["baseline_log_assessment"] = context["baseline_log_assessment"]
    if context.get("baseline_skill_assessment"):
        basis["baseline_skill_assessment"] = context["baseline_skill_assessment"]
    if context.get("baseline_host_projection_assessment"):
        basis["baseline_host_projection_assessment"] = context["baseline_host_projection_assessment"]
    if context.get("baseline_country_floor_assessment"):
        basis["baseline_country_floor_assessment"] = context["baseline_country_floor_assessment"]
    if context.get("baseline_ic50_assessment"):
        basis["baseline_ic50_assessment"] = context["baseline_ic50_assessment"]
    if context.get("baseline_r4h_legacy_assessment"):
        basis["baseline_r4h_legacy_assessment"] = context["baseline_r4h_legacy_assessment"]
    if context.get("baseline_hrx_structure_assessment"):
        basis["baseline_hrx_structure_assessment"] = context["baseline_hrx_structure_assessment"]
    if context.get("baseline_daily3_assessment"):
        basis["baseline_daily3_assessment"] = context["baseline_daily3_assessment"]
    if context.get("baseline_c210_compound_assessment"):
        basis["baseline_c210_compound_assessment"] = context["baseline_c210_compound_assessment"]
    if context.get("save_upgrade_assessment"):
        basis["save_upgrade_assessment"] = context["save_upgrade_assessment"]
    execution = task.get("execution") or {}
    if execution.get("historicalCheckSources"):
        basis["historicalCheckSources"] = execution["historicalCheckSources"]
    result = execution.get("result") or {}
    problems = {"blockers": execution.get("completionBlockers") or [], "issues": result.get("issues") or [],
                "failed_checks": [item for item in result.get("verification") or [] if item.get("status") == "failed"],
                "review": execution.get("review") or execution.get("previousReview") or {}}
    return {"routing_revision": "unproven-closure-stays-open-v1",
            "basis": basis, "inputs": inputs, "problems": problems,
            "attachments": execution.get("attachments") or []}


def _recheck_digest(value: Any) -> str:
    return hashlib.sha256(_json(value).encode()).hexdigest()


def recheck_fingerprint(task: dict[str, Any], context: dict[str, Any], feedback: str = "") -> str:
    """Ignore resubmission timestamps; only changed facts justify another check."""
    return _recheck_digest(_recheck_inputs(task, context, feedback))


def new_local_evidence_gaps(execution, context):
    ledger = execution.get("checkResults") or {}
    previous = execution.get("blockerRecheck") or {}
    assigned = set()
    if same_recheck_basis(previous, context):
        dispatch = previous.get("dispatch") or {}
        for issue in [*(dispatch.get("issues") or []), *(dispatch.get("reusedIssues") or [])]:
            check = issue.get("check") or {}
            if issue.get("responsibility") == "local_check":
                assigned.add((check.get("check_id"), check.get("scope")))
    return [row for row in ledger.get("items") or [] if row.get("route") == "blocking"
            and row.get("next_step") == "refresh_evidence" and (row.get("binding") or {}).get("executor") == "local_check"
            and (row.get("check_id"), row.get("scope")) not in assigned]


def _source_claims(execution, rows):
    """Observe individual claims, including independent claims sharing a check ID."""
    claims = {}
    result = execution.get("result") or {}
    for field, values in (("blockers", execution.get("completionBlockers")), ("issues", result.get("issues"))):
        for raw in ([values] if isinstance(values, str) else values or []):
            if field == "issues" and (not isinstance(raw, dict) or raw.get("status") not in {"open", "actionable"}):
                continue
            for claim in normalize_blockers([raw], check_rows=rows):
                # Canonicalizing the prefix of an old string does not change its facts.
                digest = _recheck_digest([field, claim if isinstance(raw, str) else raw])
                claims.setdefault(claim["id"], {})[digest] = claim
    return claims


def additional_claims(execution, previous):
    """An existing receipt cannot settle a later counterexample under the same ID."""
    prior = previous.get("dispatch") or {}
    recorded = {item.get("canonicalIssueId", item["issueId"]): item["claimDigests"]
                for item in [*(prior.get("issues") or []), *(prior.get("reusedIssues") or [])]
                if isinstance(item, dict) and item.get("issueId") and isinstance(item.get("claimDigests"), list)}
    rows = RowIndex((execution.get("checkResults") or {}).get("items"))
    old = {item["id"]: item for item in normalize_blockers(previous.get("blockers"), check_rows=rows)}
    output = []
    for identity, claims in _source_claims(execution, rows).items():
        if identity not in recorded and identity not in old:
            continue
        for digest, claim in claims.items():
            if (digest in recorded.get(identity, [])
                    or identity not in recorded and claim == old.get(identity)):
                continue
            # Preserve the original ID in the finding, not as a ledger alias.
            # Ordinary reconciliation may close the check, never this assertion.
            output.append({**claim, "id": "new-claim-" + digest,
                           "finding": f"需单独核实与 {identity} 关联的新情况。{claim['finding']}"})
    return output


def recheck_dispatch(task: dict[str, Any], context: dict[str, Any], feedback: str,
                     blockers: list[dict[str, Any]], previous: dict[str, Any], *,
                     force_requested: bool, rejected_checks: list[dict[str, Any]],
                     invalid_previous_report: bool) -> dict[str, Any]:
    """Explain the current dispatch without changing the cached request contract."""
    inputs = _recheck_inputs(task, context, feedback)
    basis = {
        **{key: _recheck_digest(value) for key, value in inputs["basis"].items()},
        **{key: _recheck_digest(value) for key, value in inputs["problems"].items()},
        **{key: _recheck_digest(inputs[key]) for key in ("inputs", "attachments", "routing_revision")},
    }
    prior_dispatch = previous.get("dispatch") or {}
    prior_basis = prior_dispatch.get("basis")
    changed = sorted(key for key in basis.keys() | prior_basis.keys()
                     if basis.get(key) != prior_basis.get(key)) if isinstance(prior_basis, dict) else None
    reasons = []
    if not previous:
        reasons.append("first_request")
    elif changed is None:
        reasons.append("previous_basis_unavailable")
    elif changed:
        reasons.append("inputs_changed")
    if force_requested:
        reasons.append("fresh_recheck_requested")
    if rejected_checks:
        reasons.append("rejected_report_findings")
    if invalid_previous_report:
        reasons.append("invalid_previous_report")
    if previous.get("consumedAt"):
        reasons.append("previous_request_consumed")
    if not reasons:
        reasons.append("previous_request_incomplete" if previous.get("status") != "complete"
                       else "issue_evidence_changed")
    rejected_ids = {_text(item.get("id")) for item in rejected_checks}
    prior_issues = {item["issueId"]: item for item in
                    [*(prior_dispatch.get("issues") or []), *(prior_dispatch.get("reusedIssues") or [])]
                    if isinstance(item, dict) and item.get("issueId")}
    execution = task.get("execution") or {}
    review_defect_ids = {item["id"] for item in review_blockers(execution) if item["id"].startswith("review-finding-")}
    check_results = execution.get("checkResults") or {}
    index = RowIndex(check_results.get("items"))
    rows = index.rows
    # Compare incoming obligations, not the wording from a later AI report.
    # A new or changed assertion under an existing ID must never inherit an
    # older classification just because its check command stayed the same.
    claims = _source_claims(execution, index)
    issues = []
    for blocker in blockers:
        identity = blocker["id"]
        normalized = reconcile_check_issues([blocker], index)
        canonical_id = normalized[0]["id"] if normalized else identity
        matches = [row for row in rows if row["recovery_issue_id"] == canonical_id]
        issue = {"issueId": identity, "claimDigests": sorted(claims.get(canonical_id, {}))}
        if matches:
            row = matches[0]
            if canonical_id != identity:
                issue["canonicalIssueId"] = canonical_id
            issue["check"] = {"check_id": row.get("check_id"), "scope": row.get("scope"),
                              "record_ids": sorted({item["record_id"] for item in matches if item.get("record_id")})}
            try:
                paths = check_dependencies.declaration(row.get("binding")) if len(matches) == 1 else None
            except ValueError:
                paths = None
            issue["inputScope"] = {"mode": "approved_paths", "paths": paths} if paths else {"mode": "whole_candidate"}
            steps = {item.get("next_step") for item in matches}
            if len(steps) == 1:
                step = next(iter(steps))
                issue["nextStep"] = step
                responsibility = {"independent_review": "independent_reviewer", "repair": "implementation",
                                  "acceptance": "acceptance"}.get(step)
                if step == "refresh_evidence" and all(
                        (item.get("binding") or {}).get("executor") == "local_check" for item in matches):
                    responsibility = "local_check"
                if responsibility:
                    issue["responsibility"] = responsibility
        if canonical_id in review_defect_ids:
            issue["responsibility"] = "implementation"
        prior_issue = prior_issues.get(identity)
        issue["changedBasis"] = changed
        issue["reasons"] = [reason for reason in reasons if reason != "rejected_report_findings"]
        if identity in rejected_ids or canonical_id in rejected_ids:
            issue["reasons"].append("rejected_report_finding")
        if prior_issue is None and isinstance(prior_basis, dict):
            issue["reasons"].append("new_issue")
        elif prior_issue and prior_issue.get("check") != issue.get("check"):
            issue["reasons"].append("check_record_changed")
        issues.append(issue)
    return {"schemaVersion": 1, "basis": basis, "changedInputs": changed, "reasons": reasons,
            "previousRequestFingerprint": previous.get("requestFingerprint", ""),
            "previousRequestStatus": previous.get("status", ""), "issues": issues}


def recheck_dispatch_message(dispatch: dict[str, Any]) -> str:
    labels = {"first_request": "首次复核", "previous_basis_unavailable": "旧轮次无分项依据",
              "inputs_changed": "请求依据有变化", "fresh_recheck_requested": "明确要求重新核实",
              "rejected_report_findings": "被拒报告有待核实发现", "invalid_previous_report": "旧报告校验未通过",
              "previous_request_consumed": "前一轮结果已用于后续处理",
              "previous_request_incomplete": "前一轮未完成", "issue_evidence_changed": "问题依据已更新"}
    input_labels = {"worktree": "工作树", "head": "基准提交", "code_digest": "代码",
                    "plan_digest": "Plan 或规则", "attachment_digest": "附件内容", "attachments": "附件",
                    "inputs": "用户说明或答案", "blockers": "完成门禁", "issues": "问题账本",
                    "failed_checks": "失败检查", "review": "Review", "routing_revision": "复核规则"}
    reasons = [labels[reason] for reason in dispatch["reasons"]]
    if dispatch["changedInputs"]:
        reasons += list(dict.fromkeys(input_labels.get(key, "检查基线") for key in dispatch["changedInputs"]))
    reused = len(dispatch.get("reusedIssues", []))
    message = f"只读复核 {len(dispatch['issues'])} 项阻塞（" + "、".join(reasons) + "）。"
    return message + (f"另有 {reused} 项沿用依据未变化的原结论与证据。" if reused else "")


def reusable_recheck_issues(task, blockers, previous, dispatch, evidence_context):
    """Select prior resolved issues backed by an exact, current check receipt."""
    changed = dispatch.get("changedInputs")
    if changed is None or set(changed) - {"code_digest", "failed_checks", "blockers", "issues"}:
        return {}
    if not evidence_context.get("approved_plan_revision") or not evidence_context.get("reuse_context_revision"):
        return {}
    execution = task.get("execution") or {}
    rows = (execution.get("checkResults") or {}).get("items") or []
    ledger = (execution.get("result") or {}).get("verification") or []
    previous_resolved = {issue["id"]: issue for issue in (previous.get("result") or {}).get("checks", [])
                         if issue.get("status") == "resolved"}
    prior_dispatch = previous.get("dispatch") or {}
    old_claims = {item["issueId"]: item.get("claimDigests") for item in
                  [*(prior_dispatch.get("issues") or []), *(prior_dispatch.get("reusedIssues") or [])]
                  if isinstance(item, dict) and isinstance(item.get("issueId"), str)}
    claims = {item["issueId"]: item.get("claimDigests") for item in dispatch.get("issues") or []}
    rounds = [*(execution.get("blockerRecheckHistory") or []), previous]
    completed = {(record.get("run") or {}).get("runId"): record for record in rounds
                 if isinstance(record, dict) and record.get("status") == "complete"}
    for record in rounds:
        if not isinstance(record, dict) or record.get("status") != "complete":
            continue
        recovery = (record.get("run") or {}).get("reportRecovery") or {}
        child = recovery.get("run") or {}
        if (recovery.get("status") == "validated" and recovery.get("kind") == "reportSupplement"
                and child.get("runId") and child.get("finishedAt") and child.get("toolCompletions")):
            completed[child["runId"]] = record
    # One receipt may cover many distinct scopes, including a supplement.
    # Validate the full report once in this call. Still check each original
    # row, scope, freshness and its exact occurrence count separately.
    verified_by_report = {}
    selected = {}
    for blocker in blockers:
        identity = blocker["id"]
        prior = previous_resolved.get(identity)
        if not prior or (set(changed) & {"blockers", "issues"}
                         and (not claims.get(identity) or old_claims.get(identity) != claims[identity])):
            continue
        # Restrict reuse to exact server check identities. Historical text
        # aliases and other semantic findings still get their own review.
        matches = [row for row in rows if row.get("recovery_issue_id") == identity]
        if len(matches) != 1:
            continue
        row = matches[0]
        pair = row.get("check_id"), row.get("scope")
        if not all(isinstance(value, str) and value for value in pair):
            continue
        if recovery_issue_identity.check_identity(*pair) != identity:
            continue
        if sum((other.get("check_id"), other.get("scope")) == pair for other in rows) != 1:
            continue
        binding = row.get("binding") or {}
        if (row.get("route") != "passed" or row.get("status") != "passed"
                or row.get("source") != "reported" or binding.get("required") is not True
                or binding.get("phase") != "implementation"):
            continue
        try:
            paths = check_dependencies.declaration(binding)
            if paths:
                manifest = check_dependencies.manifest(evidence_context["worktree"], paths)
                if not manifest or any(value[0] == "missing" for value in manifest.values()):
                    continue
            elif ("code_digest" in changed or "input_dependencies" in binding
                  or not claims.get(identity) or old_claims.get(identity) != claims[identity]
                  or not evidence_context.get("source_revision")
                  or previous.get("dependencyObservation") != {
                      "revision": evidence_context["reuse_context_revision"],
                      "checks": evidence_context.get("check_dependencies") or {}}):
                continue
        except (KeyError, OSError, ValueError):
            continue
        index = row.get("verification_index")
        if type(index) is not int or not 0 <= index < len(ledger):
            continue
        original = ledger[index]
        recorded = original.get("verification_context") or {}
        current = verification_results.context_for_check(evidence_context, original, binding=binding)
        if (not recorded.get("reuse_context_revision")
                or recorded["reuse_context_revision"] != current.get("reuse_context_revision")
                or verification_results.evidence_freshness(recorded, current, require_run=True)["status"] != "current"):
            continue
        report = completed.get(recorded["run_id"]) or {}
        if list(pair) not in (report.get("adoptedVerification") or {}).get("checks", []):
            continue
        key = id(report)
        if key not in verified_by_report:
            raw = report.get("reportedResult") or {}
            verified_by_report[key] = recheck_evidence.partition_updates(task, raw, report.get("run"))["verified"]
        verified = verified_by_report[key]
        payload = {key: value for key, value in original.items() if key != "verification_context"}
        if sum(item == payload and item.get("status") == "passed" for item in verified) != 1:
            continue
        selected[identity] = {
            "issue": copy.deepcopy(prior), "check_id": pair[0], "scope": pair[1],
            "runId": recorded["run_id"], "recordId": row["record_id"],
            "dependencyRevision": current.get("dependency_revision") or current["source_revision"],
            "reuseKind": "verified_receipt" if paths else "whole_candidate_receipt",
        }
    return selected


def _whole_basis_issue_snapshot(blocker, matches, dispatch, evidence_context):
    """Retain a negative classification without pretending its scope is known.

    Legacy issues may not have an approved dependency inventory. They can only
    reuse a prior classification when the *whole* candidate and all request
    inputs are unchanged. Never infer a smaller input set from finding prose.
    A malformed/failed declared observation is not eligible for this fallback.
    """
    required = ("worktree", "source_revision", "rule_contract_digest", "plan_revision",
                "reuse_context_revision", "approved_plan_revision")
    basis = dispatch.get("basis")
    if (not isinstance(basis, dict) or not basis
            or any(not evidence_context.get(key) for key in required)):
        return None
    # These values contain the approved observation set, including unknowns.
    # An error in any observation leaves the candidate basis incomplete.
    observations = evidence_context.get("check_dependencies")
    if (not isinstance(observations, dict)
            or any(not isinstance(value, dict) or value.get("error")
                   for value in observations.values())):
        return None
    payload = {
        "basis": basis,
        "context": {key: evidence_context[key] for key in required},
        "observations": observations,
        "issue": {key: copy.deepcopy(blocker.get(key)) for key in
                  ("id", "finding", "evidence", "next_action")},
        "rows": matches,
    }
    return {"version": 2, "digest": _recheck_digest(payload), "basisKind": "whole_candidate"}


def incremental_recheck_issues(task, blockers, previous, dispatch, evidence_context):
    """Retain negative classifications only with complete, unchanged dependencies.

    Snapshots are controller-owned observations, not model claims. Positive
    closures still require reusable_recheck_issues' original execution receipt.
    Missing/legacy declarations use the whole candidate; any source or input
    change invalidates them. Invalid declared observations always recheck.
    The caller stores dispatch even on forced rounds and merges every retained
    issue back before evaluating can_continue and the full completion gates.
    """
    rows = recovery_issue_identity.annotate_rows(
        (task.get("execution") or {}).get("checkResults", {}).get("items") or [])
    global_basis = {key: value for key, value in (dispatch.get("basis") or {}).items()
                    if key not in {"code_digest", "head", "blockers", "issues", "failed_checks"}}
    snapshots = {}
    descriptions = {item["issueId"]: item for item in dispatch.get("issues") or []}
    for blocker in blockers:
        identity = blocker["id"]
        matches = [row for row in rows if row.get("recovery_issue_id") == identity]
        if not matches:
            fallback = _whole_basis_issue_snapshot(blocker, matches, dispatch, evidence_context)
            if fallback:
                snapshots[identity] = fallback
            continue
        try:
            declarations = [check_dependencies.declaration(row.get("binding")) for row in matches]
        except ValueError:
            continue
        if len(matches) != 1:
            # Independent records cannot borrow a sibling's declared scope.
            # They may only keep their negative classification on an exact
            # whole-candidate match, never obtain a positive closure here.
            if not any(declarations):
                fallback = _whole_basis_issue_snapshot(blocker, matches, dispatch, evidence_context)
                if fallback:
                    snapshots[identity] = fallback
            continue
        row = matches[0]
        binding = row.get("binding") or {}
        paths = declarations[0]
        if not paths:
            fallback = _whole_basis_issue_snapshot(blocker, matches, dispatch, evidence_context)
            if fallback:
                snapshots[identity] = fallback
            continue
        current = verification_results.context_for_check(evidence_context, row, binding=binding)
        required = ("worktree", "rule_contract_digest", "plan_revision", "reuse_context_revision",
                    "input_paths_digest", "dependency_revision")
        if (current.get("dependency_error") or any(not current.get(key) for key in required)
                or not evidence_context.get("approved_plan_revision")):
            continue
        try:
            observed = check_dependencies.manifest(current["worktree"], paths)
            if not observed or any(value[0] == "missing" for value in observed.values()):
                continue
        except (OSError, ValueError):
            continue
        # Content-addressed ledger IDs include the original command/result.
        # Derived text and global freshness may change after an unrelated edit;
        # neither narrows the approved dependency inventory used above.
        local = {key: copy.deepcopy(row.get(key)) for key in
                 ("check_id", "scope", "record_id", "status", "source", "binding",
                  "route", "next_step", "reason_category")}
        snapshots[identity] = {"version": 3, "digest": _recheck_digest({
            "global": global_basis, "context": {key: current[key] for key in required}, "row": local,
            "claimDigests": descriptions.get(identity, {}).get("claimDigests")}),
            "check_id": row.get("check_id"), "scope": row.get("scope")}
    dispatch["issueEvidence"] = snapshots
    # Current dispatch reasons, not the historical request, own force/rejection.
    if (previous.get("status") != "complete" or previous.get("consumedAt")
            or {"fresh_recheck_requested", "invalid_previous_report"} & set(dispatch.get("reasons") or [])):
        return {}
    old_snapshots = (previous.get("dispatch") or {}).get("issueEvidence") or {}
    old_checks = (previous.get("result") or {}).get("checks") or []
    checks_by_id = {}
    for item in old_checks:
        if isinstance(item, dict):
            checks_by_id.setdefault(item.get("id"), []).append(item)
    selected = {}
    for identity, snapshot in snapshots.items():
        checks = checks_by_id.get(identity) or []
        item_reasons = set(descriptions.get(identity, {}).get("reasons") or [])
        if (len(checks) != 1 or checks[0].get("status") not in {"open", "actionable", "pending_verification"}
                or {"rejected_report_finding", "new_issue"} & item_reasons
                or old_snapshots.get(identity) != snapshot):
            continue
        selected[identity] = {"issue": copy.deepcopy(checks[0]), **snapshot,
                              "reuseKind": "unchanged_classification",
                              "runId": (previous.get("run") or {}).get("runId", "")}
    return selected


def recheck_batch_prompt(execution, dispatch):
    """Cross-reference assigned issues only. No new scope or gate authority."""
    issues = dispatch.get("issues") or []
    if not issues:
        return ""
    groups = {}
    for issue in issues:
        check = issue.get("check") or {}
        pair = check.get("check_id"), check.get("scope")
        if all(isinstance(part, str) and part.strip() for part in pair):
            group = groups.setdefault(pair, {"check_id": pair[0], "scope": pair[1], "issue_ids": []})
            group["issue_ids"].append(issue["issueId"])

    # Point to superseded failures separately from the active ledger. Do not
    # copy historical commands, output, rejected passes or free-form errors.
    result = execution.get("result") or {}
    for i, archived in enumerate(result.get("verification_history") or []):
        row = archived.get("item") if isinstance(archived, dict) else None
        if not isinstance(row, dict) or row.get("status") != "failed":
            continue
        pair = row.get("check_id"), row.get("scope")
        if all(isinstance(part, str) for part in pair) and pair in groups:
            groups[pair].setdefault("historical_failures", []).append(i)
    diagnostic = execution.get("recheckDiagnostics") or {}
    rejected = {item["issueId"] for item in issues if "rejected_report_finding" in (item.get("reasons") or [])}
    if rejected and diagnostic.get("status") == "rejected":
        for entry in diagnostic.get("negative_findings") or []:
            if not isinstance(entry, dict) or entry.get("status") != "failed" or not entry.get("requires_recheck"):
                continue
            pending = recheck_rejections.pending_checks({"recheckDiagnostics": {"negative_findings": [entry]}})
            if not pending:
                continue
            issue_id = pending[0]["id"]
            pair = entry.get("check_id"), entry.get("scope")
            if issue_id in rejected and all(isinstance(part, str) for part in pair) and pair in groups:
                linked = groups[pair].setdefault("rejected_ids", [])
                if issue_id not in linked:
                    linked.append(issue_id)
    selected = [group for group in groups.values()
                if len(group["issue_ids"]) > 1 or group.get("historical_failures") or group.get("rejected_ids")]
    notes = []
    if selected:
        notes.append("同一检查范围的关联问题和历史失败索引（historical_failures 指 verification_history 下标）。"
                     "请对照当前账本，一并核实原失败及共享范围内的影响。不同问题、命令和失败仍须逐项说明，"
                     "旧失败只供定位，不能充当本轮证据。\n" + json.dumps(selected, ensure_ascii=False))
    if diagnostic.get("status") == "rejected":
        reason = {"source_changed": "候选代码变化", "material_changed": "原材料变化",
                  "input_changed": "批准输入或检查记录变化", "state_changed": "任务状态变化",
                  "structured_output": "回执结构无效", "report_invalid": "报告校验未通过",
                  "execution_interrupted": "执行中断", "legacy_rejection": "旧回执未被采用"}.get(
                      _text(diagnostic.get("kind")), "旧回执未被采用")
        notes.append("最近一次拒收原因是" + reason + "。禁止采用被拒报告的通过结论。")
        if rejected:
            notes.append("请在本轮同时核对原阻塞和已派发的拒收线索，分别保留身份和反例。\n"
                         + json.dumps(sorted(rejected), ensure_ascii=False))
    notes.append("在本次批准范围和只读授权内，一次列齐各项缺口并逐项给证据。若涉及跨日或重启恢复，"
                 "同轮对照当天与次日、失败后恢复与正常路径，说明各自实际核实到哪一步。"
                 "不新增无关测试，不合并检查结果，未执行项仍须保留。")
    return "\n" + "\n".join(notes) + "\n"


def same_recheck_basis(previous: dict[str, Any], context: dict[str, Any]) -> bool:
    baseline = previous.get("baseline") or {}
    return bool(baseline.get("code_digest") and context.get("code_digest")) and all(
        baseline.get(key, "") == context.get(key, "")
        for key in ("worktree", "head", "code_digest", "plan_digest", "attachment_digest")
    )


def readonly_verification(execution: dict[str, Any]) -> bool:
    """Intent belongs to one explicitly selected recovery generation."""
    return (execution.get("automaticRecovery") or {}).get("readOnlyVerification") is True


def review_blockers(execution: dict[str, Any]) -> list[dict[str, Any]]:
    """Expose retained Review defects to the explicit, read-only verify route.

    A stable identity is based on the finding itself, not its array position or
    moving line number. The full Review is separately bound by the fingerprint.
    These observations never supersede the original independent Review.
    """
    if not readonly_verification(execution):
        return []
    return review_finding_issues(execution.get("review") or execution.get("previousReview") or {})


def review_finding_issues(review):
    if review.get("verdict") != "needs_fix":
        return []
    findings = review.get("findings") or []
    entries = []
    for finding in findings:
        if not isinstance(finding, dict):
            continue
        title, detail, path = (_text(finding.get(key)) for key in ("title", "detail", "file"))
        if not title or not detail or not path:
            continue
        identity = {"title": title, "detail": detail, "file": path,
                    "severity": finding.get("severity") or finding.get("priority")}
        entries.append({
            "id": "review-finding-" + hashlib.sha256(_json(identity).encode()).hexdigest()[:20],
            "finding": title + "：" + detail,
            "evidence": [f"原独立 Review：{path}:{finding.get('line', '?')}；尚未由新 Review 关闭。"],
            "next_action": "只读核对当前修复和受影响检查，再通过正常独立 Review。",
        })
    if len(entries) != len(findings) or not entries:
        entries.append({"id": "review-report-incomplete", "finding": "原 Review 要求修复，但发现记录不完整。",
                        "evidence": ["保留原 needs_fix 报告，未将缺失信息当作已解决。"],
                        "next_action": "核实原 Review 记录并补齐具体发现；不得跳过审查。"})
    return normalize_blockers(entries)


def current_recheck_blockers(execution: dict[str, Any], context: dict[str, Any], *, check_rows: Any = None) -> list[dict[str, Any]]:
    """Keep resolved/pending history out of the active queue on the same basis.

    Old completion strings retain their original IDs. New unclassified items
    are never erased by a differently worded resolved item.
    """
    previous = execution.get("blockerRecheck") or {}
    if previous.get("consumedAt"):
        previous = {}
    checks = (previous.get("result") or {}).get("checks") or []
    sources = list(previous.get("blockers") or []) + list(execution.get("completionBlockers") or [])
    sources += [item for item in (execution.get("result") or {}).get("issues") or []
                if isinstance(item, dict) and item.get("status") in {"open", "actionable"}]
    sources += review_blockers(execution)
    if check_rows is not None:
        check_rows = RowIndex(check_rows)
    entries = {item["id"]: item for item in normalize_blockers(sources, check_rows=check_rows)}
    current = previous.get("status") == "complete" and same_recheck_basis(previous, context)
    for check in checks:
        if check_rows is not None:
            normalized = reconcile_check_issues([check], check_rows)
            if not normalized:
                continue
            check = normalized[0]
        identity = _text(check.get("id"))
        if not identity:
            continue
        if current and check.get("status") in {"resolved", "pending_verification"}:
            entries.pop(identity, None)
        else:
            normalized = normalize_blockers([check])
            if normalized:
                entries[identity] = normalized[0]
    return list(entries.values())


def merge_recheck_checks(previous: Any, updates: Any) -> list[dict[str, Any]]:
    identities = [item.get("id") for item in updates or [] if isinstance(item, dict)]
    if len(identities) != len(set(identities)):
        raise ValueError("同一轮问题 ID 重复；不能用后一个状态覆盖尚未解决的问题。")
    entries = {item["id"]: copy.deepcopy(item) for item in previous or [] if isinstance(item, dict) and item.get("id")}
    for item in updates or []:
        entries[item["id"]] = copy.deepcopy(item)
    return list(entries.values())


def execution_issue_errors(issues: Any) -> list[str]:
    errors = []
    seen = set()
    for issue in issues or []:
        if not isinstance(issue, dict) or not _text(issue.get("id")) or not _text(issue.get("finding")):
            errors.append("实施问题分类缺少有效 ID 或说明，需核实后继续。")
            continue
        identity = issue["id"]
        if identity in seen:
            errors.append(f"{identity}: 同一轮问题 ID 重复，不能覆盖未解决状态。")
        seen.add(identity)
        status = issue.get("status")
        evidence = issue.get("evidence")
        if status not in {"open", "actionable", "pending_verification", "resolved"}:
            errors.append(f"{identity}: 问题分类无效。")
        elif status in {"pending_verification", "resolved"} and (
            not isinstance(evidence, list) or not evidence or any(not _text(value) for value in evidence)
        ):
            errors.append(f"{identity}: 缺少有效关闭/待复验证据。")
        if status in {"open", "actionable", "pending_verification"} and not _text(issue.get("next_action")):
            errors.append(f"{identity}: 尚缺具体下一步。")
    return errors


def pending_manual_cases(checks: Any, existing: Any) -> list[dict[str, Any]]:
    """Preserve the original incident and every required case until a real test."""
    cases = copy.deepcopy(existing or [])
    for check in checks or []:
        if check.get("status") != "pending_verification":
            continue
        case = {
            "issue_id": check["id"], "title": "待复验：" + check["finding"][:160],
            "priority": "P0", "required": True,
            "precondition": "使用本任务当前代码；原问题尚未经过本轮运行复验，未关闭。",
            "steps": [check["next_action"]],
            "expected": "按批准规则复验原反馈；确认实际结果符合要求后才能勾选通过。",
            "log_filters": [], "expected_logs": [],
            "failure_signals": ["原问题再次出现，或实际结果不符合批准规则；记录当次错误及操作后定向返修。"],
        }
        index = next((index for index, old in enumerate(cases) if old.get("issue_id") == check["id"]), None)
        if index is None:
            cases.append(case)
        else:
            cases[index] = case
    return cases
