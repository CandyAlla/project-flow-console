"""Accept a director delivery only against approved tests observed in its independent review."""
from __future__ import annotations

import copy
from pathlib import Path
import re
import shlex
import subprocess

import approved_plan
import check_dependencies
import check_results
import device_acceptance
import task_rules
import verification_results


# This protocol names a concrete test file, never invokes shell text or a repository executable.
TEST = re.compile(r"python3 -B -m unittest discover -s ([\w-]+(?:/[\w-]+)*) -p (test_[A-Za-z0-9_]+\.py)", re.ASCII)
MARKER = " [自动测试: "
SUMMARY = re.compile(r"^Ran ([1-9][0-9]{0,6}) tests? in [0-9.]+s\r?\n\s*OK\s*\Z", re.MULTILINE)
AUTOMATED_POLICIES = {
    "Run available automated checks and clearly separate them from manual verification.",
    "按项目规则区分自动验证与人工验证。",
    "按项目规则完成逻辑验证，并明确区分自动验证与人工验证。",
    "默认 AI 只做逻辑验证；编译和 Unity 运行由用户执行。",
}
MANUAL_OBLIGATION = re.compile(r"真机|人工[验检测确观]|实机|手动验|human (?:approval|review|verification)|"
                               r"manual (?:approval|acceptance|test)|physical device", re.I)


def _permitted(policy):
    if isinstance(policy, dict):
        if "directorUnitTests" in policy:
            return policy["directorUnitTests"] is True
        policy = policy.get("policy")
    return isinstance(policy, str) and policy.strip() in AUTOMATED_POLICIES


def planning_instruction(task, policy=""):
    if (device_acceptance.enabled(task) and isinstance(policy, dict)
            and policy.get("directorAcceptanceMode") == device_acceptance.DEVICE):
        platforms = "、".join("iOS" if item == "ios" else "Android" for item in device_acceptance.required_platforms(task))
        return f"\n任务选择了提交后真机自动验收。请在方案中为 {platforms} 写出必测用例的操作、预期结果及取证方式。"
    if not task.get("directorRequirementId") or not _permitted(policy):
        return ""
    return (
        "\n仅当需求所有验收条件均可由项目允许的只读 Python unittest 精确覆盖时，可使用自动验收。"
        "核实测试、依赖及夹具实际运行的内容。仅允许逻辑验证的项目只能选择离线逻辑用例，"
        "不得经测试间接启动编译、Unity 或设备。每一项 check 的 pass_criteria 末尾注明"
        "‘ [自动测试: python3 -B -m unittest discover -s tests -p test_feature.py]’（替换为实际目录和具体文件名）。"
        "input_dependencies.complete=true 仅用于确实完整的实现、测试及配置输入清单。Plan.acceptance 原样收录这些通过标准。"
        "任何真机、体验、人工判断、项目限制或外部条件都应照实列入规则与方案；不得为使用自动验收而删改标准。"
    )


def _checks(task):
    plan = task.get("plan") or {}
    if (not task.get("directorRequirementId") or device_acceptance.enabled(task) or not plan.get("approved")
            or approved_plan.context(task)["status"] != "approved_saved_body" or task_rules.validate_binding(task)):
        return {}
    contract = task_rules.view(task) or {}
    if contract.get("status") != "confirmed" or not contract.get("rules") or not contract.get("checks"):
        return {}
    accepted = set()
    covered = set()
    result = {}
    for check in contract["checks"]:
        criteria = check["pass_criteria"]
        text, separator, suffix = criteria.rpartition(MARKER)
        if (not separator or not text.strip() or not suffix.endswith("]") or check["phase"] != "implementation"
                or check["required"] is not True):
            return {}
        command = suffix[:-1]
        test = TEST.fullmatch(command)
        dependencies = check_dependencies.declaration(check)
        if not test or not dependencies or MANUAL_OBLIGATION.search(text):
            return {}
        file = Path(*test.groups())
        if not any(Path(path) in (*file.parents, file) for path in dependencies):
            return {}
        accepted.add(criteria)
        covered.update(check["rule_ids"])
        result[check_dependencies.identity(check["check_id"], check["scope"])] = (command, dependencies)
    if set((plan.get("result") or {}).get("acceptance") or []) != accepted or covered != {r["id"] for r in contract["rules"]}:
        return {}
    if any(MANUAL_OBLIGATION.search(rule["statement"] + " " + rule["expected_behavior"]) for rule in contract["rules"]):
        return {}
    return result


def allows_empty_cases(task, policy=""):
    return _permitted(policy) and bool(_checks(task))


def execution_instruction(task, policy=""):
    if not allows_empty_cases(task, policy):
        return ""
    return "\n本任务的批准标准声明了自动测试。按实际执行逐项记录结果。确无人工义务时 manual_cases 可为空，outcome 可为 completed。"


def review_instruction(task, policy=""):
    if not _permitted(policy):
        return ""
    checks = _checks(task)
    if not checks:
        return ""
    root = shlex.quote(str(Path(task["worktree"]["path"]).resolve()))
    commands = sorted({command for command, _ in checks.values()})
    return ("\n本任务申请自动验收。独立检查每条用例的断言、源码及适用人群是否覆盖对应批准标准，"
            "阅读测试、夹具和间接调用，按项目政策核对允许执行的检查。仅允许逻辑验证时不得直接或间接启动编译、Unity 或设备。"
            "测试只覆盖配置或静态结构时不得据此确认运行行为。需要人工、设备或仍有覆盖缺口时写入 verification_gaps。"
            "项目允许且测试能在只读沙箱运行时，逐条执行下列原始命令，不拼接其他命令；"
            "服务端只从命令完成事件取证，引用旧输出或自行复述不是本轮复跑。\n"
            + "\n".join(f"cd {root} && {command}" for command in commands))


def fallback_cases(task):
    """Keep each approved check actionable when its independent receipts are insufficient."""
    result = (task.get("execution") or {}).get("result") or {}
    if not task.get("directorRequirementId") or result.get("manual_cases") != []:
        return []
    checks = list((task_rules.view(task) or {}).get("checks") or [])
    plan = task.get("plan") or {}
    plan_items = (plan.get("result") or {}).get("acceptance") or [] if plan.get("approved") else []
    review_gaps = (task.get("execution", {}).get("review") or {}).get("verification_gaps") or []
    included = {check["pass_criteria"] for check in checks}
    for label, values in (("批准的验收标准", plan_items), ("审查保留的验证缺口", review_gaps)):
        for value in values:
            if isinstance(value, str) and value.strip() and value not in included:
                included.add(value)
                checks.append({"check_id": label, "scope": value, "pass_criteria": value, "rule_ids": [], "required": True})
    cases = []
    for check in checks:
        identity, scope = check["check_id"], check["scope"]
        text, sep, suffix = check["pass_criteria"].rpartition(MARKER)
        command = suffix[:-1] if sep and suffix.endswith("]") and TEST.fullmatch(suffix[:-1]) else ""
        expected = text.strip() if command else check["pass_criteria"]
        steps = ([f"在任务工作树中按项目授权执行 {command}，保留命令、实际测试数量和输出。"] if command else [])
        steps += [f"在「{scope}」范围按已批准的通过标准核实实际结果：{expected}",
                  "保存本次结果和可复核的输出或日志；有跳过、失败或覆盖缺口时保留待验证状态。"]
        cases.append({
            "case_id": "director-" + check_dependencies.identity(identity, scope)[:20],
            "title": f"{identity} · {scope}", "required": check["required"], "priority": "P0" if check["required"] else "P2",
            "precondition": f"使用当前任务工作树与批准方案；总监尚未取得「{scope}」的完整自动验收依据。",
            "steps": steps, "expected": expected, "rule_ids": list(check["rule_ids"]),
            "log_filters": [], "expected_logs": [],
            "failure_signals": ["结果与批准标准不一致，或所需运行证据无法重现。"],
        })
    return cases


def _command(command, root, cwd):
    """Recognize the exact review command and its checkout, including a transport shell wrapper."""
    if not isinstance(command, str) or len(command) > 8192:
        return ""
    try:
        words = shlex.split(command)
        if len(words) == 3 and words[0] in {"/bin/zsh", "/bin/bash", "/bin/sh"} and words[1] in {"-lc", "-c"}:
            words = shlex.split(words[2])
        if words[:1] == ["cd"] and len(words) > 3 and words[2] == "&&" and words[1] == str(root):
            words = words[3:]
        elif not cwd or Path(cwd).resolve() != root:
            return ""
        normalized = " ".join(words)
        return normalized if words == normalized.split(" ") and TEST.fullmatch(normalized) else ""
    except (TypeError, ValueError, OSError):
        return ""


def observe(task, run_id, event, policy=""):
    if not task.get("directorRequirementId") or not _permitted(policy):
        return
    run = next((r for r in reversed((task.get("knowledgeUsage") or {}).get("runs") or []) if r["id"] == run_id), {})
    if run.get("stage") != "review" or not run.get("cwd"):
        return
    if event.get("method") == "item/completed":
        params = event.get("params") or {}
        if not run.get("turnId") or params.get("turnId") != run["turnId"] or params.get("threadId") != run.get("threadId"):
            return
        item = params.get("item") or {}
    elif event.get("type") == "item.completed":
        item = event.get("item") or {}
    else:
        return
    if item.get("type") not in {"commandExecution", "command_execution"} or not item.get("id"):
        return
    root = Path(run["cwd"]).resolve()
    if root != Path((task.get("worktree") or {}).get("path") or "").resolve():
        return
    command = _command(item.get("command"), root, item.get("cwd"))
    if not command:
        return
    checks = {key: paths for key, (expected, paths) in _checks(task).items() if expected == command}
    if not checks:
        return
    output = item.get("aggregated_output", item.get("aggregatedOutput", ""))
    code = item.get("exit_code", item.get("exitCode"))
    summary = SUMMARY.search(output[-4000:]) if type(code) is int and code == 0 and isinstance(output, str) else None
    observations = run.setdefault("directorTests", {})
    if all(observations.get(key, {}).get("eventId") == item["id"] for key in checks):
        return
    for key in checks:
        previous = observations.get(key)
        if previous and not previous.get("count"):
            continue  # A failed attempt stays visible for this review round.
        observations[key] = {
            "eventId": item["id"], "command": command, "exitCode": code, "count": int(summary[1]) if summary else 0,
            "summary": summary[0].strip() if summary else "",
            "contract": task_rules.current_digest(task), "plan": approved_plan.context(task).get("sha256"),
        }


def seal(task, review_evidence, review_requirement):
    """Called exclusively after the controller has matched review's before/after input versions."""
    execution = task["execution"]
    run_id = (execution.get("lastCodexRun") or {}).get("runId")
    if not task.get("directorRequirementId") or not run_id:
        return
    run = next((r for r in reversed((task.get("knowledgeUsage") or {}).get("runs") or []) if r["id"] == run_id), {})
    if run.get("directorTests") and run.get("stage") == "review" and review_requirement:
        execution["directorReviewBasis"] = {"runId": run_id, "requirement": review_requirement,
                                            "evidence": copy.deepcopy(review_evidence)}


def assess(c, task):
    """Read-only result for the queue. Human verification and Git gates remain independent."""
    execution = task.get("execution") or {}
    result = execution.get("result") or {}
    review = execution.get("review") or {}
    policy = (getattr(c, "PROJECT_PROFILE", {}) or {}).get("verification") or getattr(c, "VERIFICATION_POLICY", "")
    if (not task.get("directorRequirementId") or not _permitted(policy)
            or task.get("stage") != "verify" or task.get("activeJob")
            or task.get("archivedAt") or (task.get("bugfix") or {}).get("status") not in {None, "", "idle"}
            or execution.get("status") != "complete" or execution.get("reviewStatus") != "complete"
            or execution.get("flowMode") == "fast" or review.get("verdict") != "pass" or review.get("findings") != []
            or review.get("verification_gaps") != [] or (review.get("challenge") or {}).get("limitations")
            or result.get("outcome") != "completed" or result.get("manual_cases") != [] or result.get("blockers")
            or result.get("risks") or execution.get("completionBlockers")
            or any(i.get("status") != "resolved" for i in result.get("issues", []))
            or (task.get("verification") or {}).get("issues") or (task.get("deviceAcceptance") or {}).get("status") in {"failed", "running", "queued"}
            or (task.get("plan", {}).get("result") or {}).get("blocking_issues")):
        return ""
    checks = _checks(task)
    if not checks or task_rules.review_binding(task) or c.pilot_delivery_errors(task):
        return ""
    last = execution.get("lastCodexRun") or {}
    runs = (task.get("knowledgeUsage") or {}).get("runs") or []
    run = next((r for r in reversed(runs) if r["id"] == last.get("runId")), {})
    implementers = {r.get("threadId") for r in runs if r.get("stage") == "execution"
                    and r.get("status") == "completed" and r.get("outputApplied") is True}
    if (last.get("sessionSlot") != "review" or run.get("stage") != "review" or run.get("status") != "completed"
            or run.get("outputApplied") is not True or not last.get("threadId")
            or last["threadId"] != run.get("threadId") or not implementers or not all(implementers)
            or last["threadId"] in implementers):
        return ""
    receipts = run.get("directorTests") or {}
    seal_record = execution.get("directorReviewBasis") or {}
    if (set(receipts) != set(checks) or any(not receipt.get("count") for receipt in receipts.values())
            or seal_record.get("runId") != last["runId"] or not seal_record.get("requirement")):
        return ""
    root = Path(task["worktree"]["path"]).resolve()
    try:
        if (run.get("cwd") != str(root) or c.manual_completion_active(task) or not c.task_change_ownership_known(task)
                or not c.task_changed_files(task)
                or c.task_mixed_changed_files(task) or execution.get("taskUnattributedChangedFiles")):
            return ""
        owned = set(c.task_changed_files(task))
        if set(c.execution_delivery_paths(task, c.worktree_change_snapshot(root), [])) != owned:
            return ""
        with verification_results.source_snapshot_scope():
            context = c.verification_evidence_context(task, root)
            projection = check_results.build(task, result, {}, verification_context=context)
        if (not all(context.get(field) for field in ("worktree", "source_revision", "plan_revision", "rule_contract_digest",
                                                     "reuse_context_revision"))
                or context != seal_record.get("evidence")):
            return ""
        if not projection["items"] or any(r["route"] != "passed" or r["freshness"]["status"] != "current" for r in projection["items"]):
            return ""
        if {check_dependencies.identity(r["check_id"], r["scope"]) for r in projection["items"]} != set(checks):
            return ""
        for key, (command, _) in checks.items():
            basis = (context.get("check_dependencies") or {}).get(key) or {}
            stored = receipts[key]
            if (not basis.get("dependency_revision") or stored["command"] != command or stored["contract"] != task_rules.current_digest(task)
                    or stored["plan"] != approved_plan.context(task).get("sha256")):
                return ""
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        return ""
    counts = {r["command"]: r["count"] for r in receipts.values()}
    return f"独立审查通过，已在当前工作树复跑 {len(counts)} 个测试文件、通过 {sum(counts.values())} 条测试，覆盖全部 {len(checks)} 项批准检查。"
