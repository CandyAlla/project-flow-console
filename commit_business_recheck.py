"""Read-only business verification and independent review of an existing commit.

Current controller-issued evidence may avoid identical model runs. No previous
pass or review is rebound to a new revision, and this workflow never grants acceptance.
"""
from __future__ import annotations

from contextlib import nullcontext
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import uuid

import blocker_recovery
import commit_check_recheck
import commit_merge_context
import commit_repair_scope
import evidence_reuse
import external_chain_review
import handoff_review
import review_evidence_dispatch
import task_rules
import verification_results


JOB = "commit_business_recheck"
FIELD = "commitBusinessRecheck"
ACTIVE = {"queued", "running"}


def state(task):
    return (task.get("execution") or {}).get(FIELD) or {}


def signature(task):
    values = {"delivery": commit_check_recheck.source_signature(task),
              "rules": task.get("ruleContract"), "verification": task.get("verification"),
              "source": task.get("source"), "acceptanceMode": task.get("acceptanceMode"),
              "stage": task.get("stage"), "bugfixStatus": (task.get("bugfix") or {}).get("status"),
              "userInputs": blocker_recovery.latest_user_inputs(task, limit=40),
              "feedback": (task.get("execution") or {}).get("feedback")}
    if task.get("checkTimingAmendments"):
        values["checkTimingAmendments"] = task["checkTimingAmendments"]
    return hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def requirement_revision(c, task):
    """Bind original material bytes, including documents outside the checkout."""
    requirement = c.source_prompt(task) if task.get("source") or task.get("supplementalMaterials") else ""
    source = task.get("source") or {}
    if source.get("type") in {"file", "existing_file"}:
        requirement += "\ncontent-sha256:" + hashlib.sha256(Path(source["filePath"]).read_bytes()).hexdigest()
    snapshot = (task.get("sourceRead") or {}).get("snapshot") or {}
    # source_prompt validates imported bytes against this digest, but its
    # human-readable prompt contains a path and metadata rather than the body.
    if snapshot.get("digest"):
        requirement += "\nimported-content-sha256:" + str(snapshot["digest"])
    return hashlib.sha256(requirement.encode()).hexdigest()


def basis(c, task, *, include_merge=None, working=None):
    root = Path(task["worktree"]["path"])
    status = c.git_status(root)
    context = c.execution_recheck_context(task, status)
    evidence = c.verification_evidence_context(task, root, context)
    if not evidence or not evidence.get("source_revision"):
        raise c.WorkflowError("无法核对当前源码和规则版本，未启动业务复核。")
    result = {**context, **evidence, "full_source_revision": verification_results.source_fingerprint(root),
              "requirement_revision": requirement_revision(c, task)}
    is_working = working if working is not None else state(task).get("mode") == "working_tree"
    if is_working:
        # Git request digests still protect each write action. A read-only
        # working-content review is not invalidated merely by staging its bytes.
        result["code_digest"] = result["full_source_revision"]
        result["branch"] = status["branch"]
        result["changed_files"] = sorted(result["changed_files"])
    # Existing completed receipts retain their original inputs. Every new run
    # binds approved merge context for both checks and the independent review.
    bind_merge = include_merge if include_merge is not None else bool(state(task).get("mergeContext"))
    if bind_merge:
        result["merge_context_revision"] = commit_merge_context.revision(c, task)
    return result


def registered_chain(task, record):
    registered = (task.get("git") or {}).get("externalChainReview") or {}
    return bool(registered and record.get("externalChain") and registered.get("digest") == record["externalChain"]["digest"]
                      and registered.get("runId") == (record.get("reviewRun") or {}).get("runId")
                      and registered.get("head") == record.get("head") and registered.get("authorizedBy") == "user")


def matched_signature(task):
    """A device transition can continue only the exact business receipt it received."""
    record = state(task)
    if record.get("status") != "complete":
        return ""
    registered = registered_chain(task, record)
    expected_signature = record.get("registeredSignature") if registered else record.get("resultSignature")
    observed = signature(task)
    device = record.get("deviceAcceptanceTransition") or {}
    manual = record.get("manualAcceptanceTransition") or {}
    if (record.get("mode") == "handoff" and manual and expected_signature
            and task.get("stage") in {"bugfix", "knowledge"} and (task.get("verification") or {}).get("approved")
            and (task.get("git") or {}).get("committed") and manual.get("commitId") == task["git"].get("commitId")
            and manual.get("origin") == expected_signature and manual.get("signature") == signature({**task, "stage": "bugfix"})):
        return expected_signature
    # Moving from the accepted delivery to knowledge capture changes no review input.
    if (task.get("stage") == "knowledge" and (task.get("verification") or {}).get("approved")
            and (task.get("verification") or {}).get("source") == "device_acceptance"):
        observed_device = signature({**task, "stage": "bugfix"})
    else:
        observed_device = observed
    if expected_signature and (expected_signature == observed or (
            (task.get("git") or {}).get("committed") and device.get("commitId") == task["git"].get("commitId")
            and device.get("origin") == expected_signature and device.get("signature") in (observed, observed_device))):
        return expected_signature
    return ""


def current(c, task):
    record = state(task)
    if not matched_signature(task):
        return False
    registered = registered_chain(task, record)
    try:
        if record.get("mode") == "handoff":
            if not handoff_review.registered(c, task, record):
                return False
        elif record.get("externalChain"):
            if external_chain_review.inspect(c, task, record["externalOrigin"], registered=registered) != record["externalChain"]:
                return False
            external_chain_review.validate_review(c, task, record)
        if record.get("mergeContext"):
            commit_merge_context.validate_packet(c, task, record["mergeContext"])
        if record.get("mode") == "working_tree":
            commit_repair_scope.validate(c, task, record["repairScope"], allow_adopted=True)
        return record.get("basis") == basis(c, task)
    except (KeyError, OSError, ValueError, c.WorkflowError, subprocess.SubprocessError):
        return False


def require_current(c, task):
    record = state(task)
    if record and not current(c, task):
        raise c.WorkflowError("当前提交的业务检查与独立 Review 尚未通过或依据已变化；请重新核实业务检查并 Review。")


def recover(task, now, c=None):
    record = state(task)
    if record.get("status") in ACTIVE:
        record.update({"status": "interrupted", "finishedAt": now,
                       "error": "服务在业务复核期间重启；已有报告保留，请重新核实当前版本。"})
        return True
    # One compatibility repair only: older validation rejected harmless
    # acceptance/skipped reminders before exposing the actual business failure.
    # This is not a retry, an evidence refresh, or permission to adopt a pass.
    old_error = "业务复核未逐项覆盖全部必需检查，原结果保留。"
    if (c is None or record.get("status") != "error" or record.get("phase") != "checks"
            or record.get("error") != old_error or not isinstance(record.get("checksReport"), dict)
            or task.get("activeJob") or task.get("archivedAt") or (task.get("git") or {}).get("committed")):
        return False
    try:
        c.ensure_task_open(task)
        c.ensure_flow_action_allowed(task, "commit/confirm-manual")
        run = record.get("checksRun") or {}
        completed = next((item for item in (task.get("knowledgeUsage") or {}).get("runs", [])
                          if isinstance(item, dict) and item.get("id") == run.get("runId")), None)
        if (run.get("sessionSlot") != "commitBusinessChecks" or not run.get("runId") or not run.get("finishedAt")
                or type(run.get("toolCompletions")) is not int or run["toolCompletions"] <= 0
                or not completed or completed.get("status") != "completed" or completed.get("outputApplied") is not True
                or completed.get("transport") != "cli"
                or Path(str(completed.get("cwd") or "")).resolve() != Path(task["worktree"]["path"]).resolve()):
            return False
        root = c.task_dir(task["id"]).resolve()
        output = Path(str(run.get("outputPath") or ""))
        if (not output.is_absolute() or output.is_symlink() or output.resolve().parent != root
                or not output.name.startswith("commit-business-checks-") or output.name.endswith(".schema.json")
                or output.suffix != ".json" or not output.is_file() or output.stat().st_size > 4_000_000):
            return False
        payload, _ = c.codex_output.parse_structured_output(output.read_text(encoding="utf-8"))
        if (json.dumps(payload, sort_keys=True, ensure_ascii=False)
                != json.dumps(record["checksReport"], sort_keys=True, ensure_ascii=False)
                or record.get("sourceSignature") != signature(task) or record.get("basis") != basis(c, task)):
            return False
        business = _check_output(c, task, payload)
        failed_count = sum(item["status"] != "passed" for item in business)
        if not failed_count:
            return False
    except (KeyError, TypeError, OSError, ValueError, c.WorkflowError, subprocess.SubprocessError):
        return False
    record.update({"status": "needs_attention",
                   "summary": f"业务检查仍有 {failed_count} 项未通过，原报告已恢复。",
                   "error": f"本次业务检查仍有 {failed_count} 项未通过；未启动 Review 或确认提交。",
                   "validationRecovery": {"previousError": old_error, "at": now}})
    return True


def _targets(task):
    return [copy.deepcopy(item) for item in (task_rules.view(task) or {}).get("checks", [])
            if item.get("phase") == "implementation" and item.get("required") is True]


def _allowed(c, task, *, running=False, working=False, handoff=None):
    c.ensure_task_open(task)
    # A confirmed task can receive later commits before manual acceptance.
    # Refresh its read-only evidence without reopening implementation, changing
    # the registered commit, or granting permission for Git/acceptance writes.
    committed_review = (not working and task.get("stage") == "verify"
                        and task.get("acceptanceMode") == "device_after_commit"
                        and (task.get("git") or {}).get("committed") is True
                        and bool((task.get("git") or {}).get("commitId"))
                        and (task.get("bugfix") or {}).get("status") not in {"running", "review"})
    if handoff:
        handoff_review.require_scope(c, task, handoff, running=running)
    elif not committed_review:
        c.ensure_flow_action_allowed(task, "commit/confirm-manual")
    if task.get("archivedAt") or task.get("activeJob") not in ({None, JOB} if running else {None}):
        raise c.WorkflowError("任务正在执行或已归档，不能启动业务复核。")
    if c.checkout_execution_owner(task):
        raise c.WorkflowError("同一个 Worktree 正在执行或操作 Git，请等待完成后再核实。")
    if not handoff and (task.get("execution") or {}).get("status") != "complete":
        raise c.WorkflowError("请先完成实施，再核实当前提交的业务检查与 Review。")
    c.require_plan_unblocked(task)
    errors = task_rules.validate_binding(task)
    if errors or not task_rules.current_digest(task) or not _targets(task):
        raise c.WorkflowError("当前任务缺少已确认的业务检查规则，不能启动提交阶段业务复核。")
    root = Path(task["worktree"]["path"])
    status = c.git_status(root)
    if (status["entries"] and not working and not (
            handoff and handoff.get("retainedPlan")
            and handoff["retainedPlan"] == handoff_review.retained_plan(task, root.resolve(), status["entries"]))):
        raise c.WorkflowError("当前 Worktree 仍有未提交改动，请先处理后再核实已提交版本。")
    if c.unfinished_git_operation(root):
        raise c.WorkflowError("存在未完成的 Git 操作，不能核实已提交版本。")
    return status


def _retry_review(c, task, record):
    """Carry only the successful check transport across an interrupted review.

    The preview pins the previous attempt. Re-read its artifact and keep its
    run ID and time, even though the reviewer gets a new request and thread.
    """
    prior = state(task)
    if (record.get("mode") != "handoff" or prior.get("mode") != "handoff"
            or prior.get("status") != "error" or prior.get("phase") != "review"
            or not prior.get("runId") or not prior.get("checksRun")
            or prior.get("previousFailures") or prior.get("previousReviewFindings")
            or (prior.get("review") or {}).get("findings")
            or any(prior.get(key) != record[key] for key in
                   ("head", "basis", "mergeContext", "sourceSignature", "externalChain"))):
        raise c.WorkflowError("上轮检查依据已变化或仍有未核实项，请重新执行完整补审。")
    handoff_review.require_checks(c, task)
    record.update(checksRun=copy.deepcopy(prior["checksRun"]), checksReport=copy.deepcopy(prior["checksReport"]),
                  retryOf=prior["runId"], summary="已核实同一版本的原始检查回执，等待全新独立补审。")


def start(c, task_id, payload, *, working=False, handoff=None, retry_review=False):
    # Queue registration and the receipt are one task-lock operation. Nothing
    # touches Git; launch_job reserves this checkout against other workers.
    with c.LOCK:
        task = c.get_task_state_copy(task_id) if handoff else c.get_task_copy(task_id)
        if handoff and payload.get("preview") != handoff_review._preview_id(task, handoff):
            raise c.WorkflowError("已有新的补审记录，请刷新后重新确认。")
        status = _allowed(c, task, working=working, handoff=handoff)
        if (status["digest"] != str(payload.get("digest") or "")
                or payload.get("head") and status["head"] != payload["head"]):
            raise c.WorkflowError("Git 状态已变化，请刷新后重新核实业务检查。")
        repair = commit_repair_scope.capture(c, task, payload.get("repairPaths"), status=status) if working else None
        external_origin = None
        if "chainDigest" in payload:
            if working or not payload["chainDigest"]:
                raise c.WorkflowError("多笔提交补审需要已核对的干净提交链。")
            external_origin = external_chain_review.origin(c, task)
            chain = external_chain_review.inspect(c, task, external_origin)
            if chain["digest"] != payload["chainDigest"] or payload.get("head") != chain["head"]:
                raise c.WorkflowError("多笔提交清单已变化，请重新核对。")
        input_task = copy.deepcopy(task)
        input_task["execution"][FIELD] = {"mode": "working_tree", "repairScope": repair} if working else {}
        provenance = commit_merge_context.capture_provenance(task) if not working else None
        if provenance:
            # Replacing the current receipt must not reattribute adopted paths.
            # Mirror the imminent archive so the private input resolves the exact
            # same source as the queued live record, including repeated rechecks.
            input_task["execution"].setdefault(FIELD + "History", []).append(copy.deepcopy(state(task)))
            input_task["execution"][FIELD]["provenanceSource"] = provenance
        packet = commit_merge_context.snapshot(c, input_task)
        input_basis = basis(c, input_task, include_merge=True, working=working)
        if input_basis["merge_context_revision"] != packet["digest"]:
            raise c.WorkflowError("合并复核依据已变化，请刷新后重试。")
        record = {"status": "queued", "phase": "checks", "runId": str(uuid.uuid4()),
                  "head": status["head"], "basis": input_basis, "mergeContext": packet,
                  "sourceSignature": signature(task), "startedAt": c.now_iso(),
                  "error": "", "summary": "等待核实当前提交的业务检查。"}
        if provenance:
            record["provenanceSource"] = provenance
        if external_origin:
            record.update(externalChain=chain, externalOrigin=external_origin)
        if handoff:
            previous = (task["execution"].get("lastCodexRun") or {})
            record.update(mode="handoff", externalChain=handoff,
                          priorTransport={k: previous.get(k) for k in ("runId", "threadId")},
                          summary="已确认已有提交范围，等待只读检查与独立补审。")
        if working:
            record.update({"mode": "working_tree", "repairScope": repair,
                           "summary": "等待检查所选工作区修复；通过后才能 Stage/Commit，未执行 Git 写入。"})
        previous_record = state(task)
        if retry_review:
            _retry_review(c, task, record)
        if previous_record.get("checksEvidence"):
            record["checksEvidence"] = copy.deepcopy(previous_record["checksEvidence"])
        report = previous_record.get("checksReport") or {}
        identities = {(row["check_id"], row["scope"]) for row in _targets(task)}
        prior = {(row.get("check_id"), row.get("scope")): copy.deepcopy(row)
                 for row in previous_record.get("previousFailures", []) if isinstance(row, dict)}
        for row in report.get("verification", []):
            if isinstance(row, dict):
                key = (row.get("check_id"), row.get("scope"))
                if row.get("status") == "passed":
                    if previous_record.get("status") in {"complete", "needs_attention"}:
                        prior.pop(key, None)
                elif key in identities:
                    prior[key] = copy.deepcopy(row)
        record["previousFailures"] = [row for key, row in prior.items() if key in identities]
        previous_review = previous_record.get("review") or {}
        findings = list(previous_record.get("previousReviewFindings") or [])
        for finding in previous_review.get("findings") or []:
            if finding not in findings:
                findings.append(finding)
        record["previousReviewFindings"] = [] if previous_record.get("status") == "complete" else copy.deepcopy(findings)
        if handoff:
            execution = task["execution"]
            for finding in (execution.get("review") or execution.get("previousReview") or {}).get("findings") or []:
                if finding not in record["previousReviewFindings"]:
                    record["previousReviewFindings"].append(copy.deepcopy(finding))
        with c.mutate_task(task_id) as live:
            previous = state(live)
            if previous:
                live["execution"].setdefault(FIELD + "History", []).append(copy.deepcopy(previous))
            live["execution"][FIELD] = record
        try:
            c.launch_job(task_id, JOB, lambda: run(c, task_id, record["runId"]))
        except Exception as exc:
            with c.mutate_task(task_id) as live:
                state(live).update({"status": "error", "error": c.safe_log(exc, 2000), "finishedAt": c.now_iso()})
            raise
    return c.get_task_copy(task_id)


def _guard(c, task_id, run_id):
    task = c.get_task_copy(task_id)
    record = state(task)
    if (record.get("runId") != run_id or record.get("status") not in ACTIVE
            or task_id in c.CANCEL_REQUESTED or c.SERVER_SHUTTING_DOWN.is_set()):
        raise c.WorkflowError("业务复核已停止或被替换，未采用本轮报告。")
    handoff = record.get("mode") == "handoff"
    if handoff:
        task = c.get_task_state_copy(task_id)
        record = state(task)
        if record.get("runId") != run_id or record.get("status") not in ACTIVE:
            raise c.WorkflowError("本次补审已停止或被替换。")
    _allowed(c, task, running=True, working=record.get("mode") == "working_tree",
             handoff=record["externalChain"] if handoff else None)
    if not handoff and record.get("externalChain") and external_chain_review.inspect(c, task, record["externalOrigin"]) != record["externalChain"]:
        raise c.WorkflowError("外部提交链或审查依据已变化，未采用补审结果。")
    if record.get("mode") == "working_tree":
        commit_repair_scope.validate(c, task, record["repairScope"])
    if record.get("mergeContext"):
        commit_merge_context.validate_packet(c, task, record["mergeContext"])
    if record["sourceSignature"] != signature(task) or record["basis"] != basis(c, task):
        raise c.WorkflowError("复核期间代码、HEAD、Plan、规则或任务结果发生变化；报告保留但未采用，请重新核实。")
    return task


def _check_output(c, task, payload, *, targets=None):
    if not isinstance(payload, dict) or payload.get("rule_contract_digest") != task_rules.current_digest(task):
        raise c.WorkflowError("业务复核未绑定当前规则版本，原结果保留。")
    updates = payload.get("verification")
    expected = {(item["check_id"], item["scope"]) for item in (_targets(task) if targets is None else targets)}
    acceptance = {(item["check_id"], item["scope"]) for item in (task_rules.view(task) or {}).get("checks", [])
                  if item.get("phase") == "acceptance"}
    if not isinstance(updates, list):
        raise c.WorkflowError("业务复核未逐项覆盖全部必需检查，原结果保留。")
    observed = set()
    business = []
    for item in updates:
        if not isinstance(item, dict):
            raise c.WorkflowError("业务复核的检查记录无效。")
        identity = (item.get("check_id"), item.get("scope"))
        if (not all(isinstance(value, str) for value in identity) or identity in observed
                or item.get("status") not in {"passed", "failed", "skipped"}
                or not isinstance(item.get("evidence"), str)
                or not isinstance(item.get("result"), str) or not item["result"].strip()):
            raise c.WorkflowError("业务复核含未知、重复或缺少真实证据的检查，原结果保留。")
        observed.add(identity)
        if identity in expected:
            if not item["evidence"].strip():
                raise c.WorkflowError("业务复核含缺少真实证据的实施检查，原结果保留。")
            business.append(item)
        elif identity not in acceptance or item["status"] != "skipped":
            raise c.WorkflowError("业务复核含未声明检查或超出本轮范围的验收结论，原结果保留。")
        # A declared acceptance item reported as skipped is a reminder, not a
        # new business result. Empty evidence truthfully means it was not run;
        # retain it only in the original checksReport, never in the ledger.
    if not expected <= observed:
        raise c.WorkflowError("业务复核未逐项覆盖全部必需检查，原结果保留。")
    return business


def _checks(c, task, *, targets=None):
    targets = _targets(task) if targets is None else targets
    root = Path(task["worktree"]["path"])
    working = state(task).get("mode") == "working_tree"
    target = ("当前工作树的未提交修复（HEAD " + state(task)["head"] + " 仅是比较起点）" if working
              else "当前已提交版本 " + state(task)["head"])
    output = c.structured_output_path(task["id"], "commit-business-checks")
    original_schema = json.loads((c.SCHEMA_ROOT / "execution.schema.json").read_text())
    schema = {"type": "object", "properties": {
        "summary": {"type": "string"},
        "rule_contract_digest": {"type": "string"},
        "verification": original_schema["properties"]["verification"],
    }, "required": ["summary", "rule_contract_digest", "verification"], "additionalProperties": False}
    schema["properties"]["verification"]["items"]["properties"]["check_id"]["enum"] = sorted(
        {item["check_id"] for item in targets})
    schema_path = output.with_suffix(".schema.json")
    schema_path.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
    prompt = f"""只读核实{target}的业务检查；这不是实施或修复任务。
工作区 Plan 参考文件（可能含实施后补充）：{task['plan'].get('finalPath')}；批准范围与原检查标准以本轮服务端提供的 approved-plan-authority 为准，不能凭追加文档扩大义务。
项目验证政策：{c.VERIFICATION_POLICY}
严格不修改任何文件、不暂存、不 Commit/Push/Merge，不执行未经授权的编译、Unity、设备或外部写操作。
必须实际使用工具读取当前源码、核对 owner/调用链，运行已获授权的只读自检；不要把旧 passed 换成新版本，也不要仅重述历史结果。
以下每个 check_id+scope 必须原样出现一次；不能遗漏、合并范围、添加无关检查或把人工待验写成通过。
verification 仅输出下表实施必需项；acceptance 项已在原任务保留，无需重复输出。
{json.dumps(targets, ensure_ascii=False, indent=2)}
未列入上表的实施项已有服务端核对的当前执行证据；不要重跑、重新报告或改变其通过结论。发现关联的新缺陷仍须在本轮结果中如实报告。
{task_rules.prompt(task)}
原始需求：
{c.source_prompt(task) if task.get('source') else '按已批准 Plan 与规则核对。'}
最近用户已提交的补充（按时间核对，不以历史 Agent 结论替代）：
{json.dumps(blocker_recovery.latest_user_inputs(task, limit=40), ensure_ascii=False, indent=2)}
本轮执行反馈：{task['execution'].get('feedback') or '无'}
{commit_merge_context.prompt(state(task)['mergeContext']) if state(task).get('mergeContext') else ''}
{commit_repair_scope.prompt(state(task)['repairScope']) if working else ''}
上次提交复核未通过项（调查线索；逐项查明原因是否仍存在，不能复用或直接清除结论）：
{json.dumps(state(task).get('previousFailures') or [], ensure_ascii=False, indent=2)}
上次独立 Review 未关闭发现（调查线索；在对应原检查范围内核对实际修复及反例，不能仅复述修复说明）：
{json.dumps(state(task).get('previousReviewFindings') or [], ensure_ascii=False, indent=2)}
历史验证只作为调查线索：
{json.dumps((task['execution'].get('result') or {}).get('verification') or [], ensure_ascii=False, indent=2)}
每项 result/evidence 写本次实际观察、源码位置或命令和真实输出；未执行必须 skipped，发现问题 failed。
result 使用简短结论，evidence 保留可追溯的源码位置、实际命令结果和边界；不要重复粘贴 Plan 或历史报告长段落。
保留原需求规定的多平台、边界、异常路径。{'必须检查当前文件和所选路径的 git diff HEAD，不能用 git show HEAD 代替尚未提交的修复。' if working else '已有提交内容需读取 git show HEAD:<path> / 当前文件，不能把空 git diff 当作检查通过。'}
输出只包含 summary、rule_contract_digest、verification，使用给定 Schema。"""
    if state(task).get("mode") == "handoff":
        packet = state(task)["externalChain"]
        prompt += ("\n逐项核实当前提交的完整实现，所有检查需给出真实调用的完整命令，不能用旧结论代替。"
                   "每个实施检查的 command 必须逐字对应本轮一次工具调用的完整命令。"
                   "原检查若为复合命令，先核实每一步均获授权且只读，再保留原换行、参数和顺序，"
                   "在工作树根目录用一次工具调用完整执行并原样填写。不要将分开调用的命令拼成一份回执。"
                   "多行独立命令还须逐条核实退出码，必要时另行逐条运行。逐条结果写入 evidence，"
                   "不得仅凭最后一条成功判定整项通过。失败或未执行须如实报告。"
                   "独立审查项由下一轮审查员单独核实，不能替它登记结果。"
                   "核对以下提交及原阻塞，如仍未解决须在对应检查中报告。\n" +
                   json.dumps({"base": packet["base"], "commits": [row["sha"] for row in packet["commits"]],
                               "blockers": packet["handoffBlockers"]}, ensure_ascii=False))
    command = [c.CODEX_BIN, "exec", "--json", "--sandbox", "read-only", "-C", str(root),
               "--output-schema", str(schema_path), "-o", str(output), prompt]
    return c.run_codex_structured(task["id"], "execution", command, root, output, "commitBusinessChecks",
                                  timeout_seconds=c.REVIEW_IDLE_TIMEOUT_SECONDS,
                                  timeout_label="提交业务复核", progress_timeout=True,
                                  hard_timeout_seconds=c.REVIEW_HARD_TIMEOUT_SECONDS)[0]


def _observe_maintenance(c, candidate, *, working=None):
    """Re-run fixed scanners against this candidate, without changing ownership.

    The previous maintenance receipt includes the previous result/review in
    its signature. A new business report cannot inherit that receipt. Freshly
    observe committed bytes and use the existing assessors on this candidate.
    """
    root = Path(candidate["worktree"]["path"])
    execution = candidate["execution"]
    result = execution["result"]
    context = c.execution_recheck_context(candidate, c.git_status(root))
    supported = commit_check_recheck._supported_checks(c, result.get("verification") or [], root)
    if supported:
        is_working = working if working is not None else state(candidate).get("mode") == "working_tree"
        if is_working:
            execution["commitCheckRecheck"] = commit_check_recheck.working_receipt(
                candidate, context, state(candidate)["repairScope"], at=c.now_iso())
        else:
            observed = commit_check_recheck.committed_fingerprints(candidate, context)
            execution["commitCheckRecheck"] = {
                "kind": commit_check_recheck.KIND, "taskId": candidate["id"], "at": c.now_iso(),
                "basis": context, "sourceSignature": commit_check_recheck.source_signature(candidate),
                "fingerprints": observed,
            }
    return c.blocking_verification_checks(candidate, result)


def run(c, task_id, run_id):
    try:
        task = _guard(c, task_id, run_id)
        working = state(task).get("mode") == "working_tree"
        target = "工作区修复" if working else "当前提交"
        with c.mutate_task(task_id) as live:
            state(live).update({"status": "running", "phase": "checks", "summary": f"正在只读核实{target}的业务检查。"})
            c.add_event(live, f"开始{target}的业务复核；先核对已有检查和 Review 凭证，再补缺失或失效项。", "info")
        handoff = state(task).get("mode") == "handoff"
        reused, pending = (([], handoff_review.local_targets(task)) if handoff else
                           evidence_reuse.select_checks(c, task, _targets(task), state(task)["basis"]))
        retry_review = handoff and state(task).get("retryOf")
        if retry_review:
            handoff_review.require_checks(c, task)
            fresh_payload = state(task)["checksReport"]
        else:
            fresh_payload = (_checks(c, task, targets=pending) if pending else {
                "summary": "本次必需检查均由独立审查员执行。" if handoff else "全部必需实施检查的原执行证据仍有效，本轮未重复执行。",
                "rule_contract_digest": task_rules.current_digest(task), "verification": []})
        fresh_updates = _check_output(c, task, fresh_payload, targets=pending)
        payload = copy.deepcopy(fresh_payload)
        payload["verification"].extend(copy.deepcopy(reused))
        with c.mutate_task(task_id) as live:
            if state(live).get("runId") == run_id:
                state(live)["checksReport"] = copy.deepcopy(payload)
                state(live)["reusedChecks"] = copy.deepcopy(reused)
        task = _guard(c, task_id, run_id)
        updates = _check_output(c, task, payload, targets=pending if handoff else None)
        record = state(task)
        result = copy.deepcopy(task["execution"].get("result") or {})
        context = copy.deepcopy(record["basis"])
        context.update({"run_id": (record.get("checksRun") or {}).get("runId") or run_id,
                        "recorded_at": record["checksRun"]["finishedAt"] if retry_review else c.now_iso()})
        result["verification"], result["verification_history"] = verification_results.merge_verification(
            result.get("verification"), fresh_updates, context=context, history=result.get("verification_history"))
        result["verification"], result["verification_history"] = evidence_reuse.merge_reused(
            result["verification"], reused, result["verification_history"])
        result["rule_contract_digest"] = task_rules.current_digest(task)
        candidate = copy.deepcopy(task)
        candidate["execution"]["result"] = result
        evidence_reuse.carry_check_receipts(task, candidate, reused)
        evidence_reuse.capture_checks(c, candidate, result.get("verification") or [], context,
                                      record.get("checksRun") or {})
        with c.mutate_task(task_id) as live:
            _guard(c, task_id, run_id)
            evidence_reuse.save_pending_checks(live, candidate)
        if working:
            commit_repair_scope.adopt(candidate, record["repairScope"], c.now_iso())
        # Keep skipped results blocking even if merge retains a prior passed
        # row; source checks that were not performed cannot renew its evidence.
        blocked = _observe_maintenance(c, candidate)
        if handoff:
            # Wait for the independent reviewer only for exact obligations
            # assigned to this run. Re-evaluate every blocker before adoption.
            review_checks = record["externalChain"]["reviewChecks"]
            assigned = {(row["check_id"], row["scope"]) for row in review_checks}
            blocked = [row for row in blocked if (row.get("check_id"), row.get("scope")) not in assigned]
        if blocked or any(item["status"] != "passed" for item in updates):
            with c.mutate_task(task_id) as live:
                _guard(c, task_id, run_id)
                state(live).update({"status": "needs_attention", "finishedAt": c.now_iso(),
                                   "summary": str(payload.get("summary") or "业务检查仍有待处理项。"),
                                   "error": "业务检查仍未全部通过；本次报告已保留，原检查和 Review 未替换。"})
            return
        review_paths = (record["repairScope"]["paths"] if working else
                        task["execution"].get("taskChangedFiles") or result.get("changed_files") or [])
        if handoff:
            handoff_review.require_checks(c, task)
        if record.get("externalChain"):
            chain = record["externalChain"]
            prior = {finding.get("file") for finding in record.get("previousReviewFindings") or []}
            review_paths = sorted(set(chain["reviewPaths"]) | {row["path"] for row in chain["files"] if row["path"] in prior})
        cached_review = (None if record.get("previousReviewFindings") or record.get("externalChain") else
                         evidence_reuse.reusable_review(c, task, review_paths, record["basis"], result))
        with c.mutate_task(task_id) as live:
            _guard(c, task_id, run_id)
            summary = (f"{target}的完整 Review 凭证仍有效，复用原审查结论。" if cached_review else
                       f"{target}的业务检查已完成，开始新的独立 Review。")
            state(live).update({"phase": "review", "summary": summary})
            c.add_event(live, summary + "尚未确认提交或人工验收。", "info")
        with review_evidence_dispatch.review_scope(task_id, review_checks) if handoff else nullcontext():
            review = copy.deepcopy(cached_review["review"]) if cached_review else c.run_review(
                task_id, changed_files=sorted(review_paths),
                committed_head="" if working else record["head"], verification_result=result,
                working_tree_recheck=record.get("repairScope") if working else None,
                merge_context=record.get("mergeContext"),
                prior_commit_findings=record.get("previousReviewFindings"))
        with c.mutate_task(task_id) as live:
            if state(live).get("runId") == run_id:
                state(live)["review"] = copy.deepcopy(review)
                state(live)["reviewRun"] = copy.deepcopy(cached_review["run"] if cached_review else
                                                        live["execution"].get("lastCodexRun") or {})
                if cached_review:
                    state(live)["reusedReview"] = True
                    state(live)["reviewReuseComparison"] = copy.deepcopy(cached_review["reuseComparison"])
        task = _guard(c, task_id, run_id)
        errors = c.current_review_binding(task, review)
        if (not isinstance(review, dict) or review.get("verdict") != "pass"
                or review.get("findings") or errors):
            with c.mutate_task(task_id) as live:
                _guard(c, task_id, run_id)
                state(live).update({"status": "needs_attention", "finishedAt": c.now_iso(),
                                   "summary": str(review.get("summary") or "独立 Review 尚未通过。"),
                                   "error": "独立 Review 尚未通过；请处理本轮发现后重新复核，原交付记录保留。"})
            return
        if record.get("externalChain"):
            external_chain_review.validate_review(c, task, state(task))
        if handoff:
            handoff_review.finish(c, task, result, run_id)
            return
        # The final Review is part of the maintenance receipt signature too.
        # Re-observe fixed checks for the exact result/review being adopted.
        candidate["execution"]["review"] = copy.deepcopy(review)
        # Fetch the completed transport metadata before minting a new receipt.
        candidate["knowledgeUsage"] = copy.deepcopy(task.get("knowledgeUsage") or {})
        if not cached_review:
            evidence_reuse.capture_review(c, candidate, review, state(task).get("reviewRun") or {},
                                          review_paths, record["basis"], result)
        if _observe_maintenance(c, candidate):
            raise c.WorkflowError("独立 Review 后仍有当前维护或业务检查阻塞；报告保留，未采用通过结论。")
        with c.mutate_task(task_id) as live:
            _guard(c, task_id, run_id)
            execution = live["execution"]
            receipt = state(live)
            if working:
                commit_repair_scope.adopt(live, receipt["repairScope"], c.now_iso())
            receipt["previousResult"] = copy.deepcopy(execution.get("result"))
            receipt["previousReview"] = copy.deepcopy(execution.get("review"))
            execution["result"] = result
            execution["review"] = copy.deepcopy(review)
            execution["reviewStatus"] = "complete"
            for field in (evidence_reuse.CHECKS, evidence_reuse.REVIEW):
                if field in candidate["execution"]:
                    execution[field] = copy.deepcopy(candidate["execution"][field])
            execution["checkResults"] = candidate["execution"]["checkResults"]
            if candidate["execution"].get("commitCheckRecheck"):
                if execution.get("commitCheckRecheck"):
                    execution.setdefault("commitCheckRecheckHistory", []).append(copy.deepcopy(execution["commitCheckRecheck"]))
                execution["commitCheckRecheck"] = candidate["execution"]["commitCheckRecheck"]
            for field, _, _, _ in c.BASELINE_CHECK_ASSESSORS:
                execution.pop(field, None)
                if candidate["execution"].get(field):
                    execution[field] = candidate["execution"][field]
            receipt.update({"status": "complete", "phase": "complete", "finishedAt": c.now_iso(),
                            "summary": ("当前工作区修复的业务检查与独立 Review 已通过；可选择所审文件 Stage/Commit，尚未提交或批准运行验收。"
                                        if working else "当前提交的业务检查与独立 Review 已通过，可确认已人工提交；运行验收仍待完成。"),
                            "error": "", "resultSignature": signature(live)})
            if working:
                live["git"] = {**c.decorate_git_status_for_task(live, c.git_status(Path(live["worktree"]["path"]))),
                               "committed": False, "commitId": ""}
            c.add_event(live, receipt["summary"], "ok")
    except Exception as exc:
        with c.mutate_task(task_id) as live:
            if state(live).get("runId") == run_id:
                state(live).update({"status": "interrupted" if task_id in c.CANCEL_REQUESTED else "error",
                                   "finishedAt": c.now_iso(), "error": c.safe_log(exc, 2000)})
                c.add_event(live, "提交业务复核未完成：" + c.safe_log(exc, 1000), "warning")
