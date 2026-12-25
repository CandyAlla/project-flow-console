"""Bounded discussion report correction; never a fresh requirements investigation."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path

import ask_first
import codex_output
import discussion_report_recovery as recovery


def input_basis(c, task, context):
    snapshot = copy.deepcopy(task)
    snapshot.setdefault("discussion", {})["generation"] = None
    # Verification policy is an input too, even when material/code are unchanged.
    material = [c.discussion_input_basis(snapshot, context), c.PROJECT_PROFILE.get("verification"),
                task.get("acceptanceMode"), task.get("acceptancePlatforms"),
                (task.get("discussion") or {}).get("result")]
    return hashlib.sha256(json.dumps(material, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def retry_block(c, task, context=None):
    record = (task.get("discussion") or {}).get("reportRecovery") or {}
    if not record or record.get("status") == "validated":
        return ""
    context = context or c.planning_code_context(task)
    if record.get("basis") != input_basis(c, task, context):
        return ""
    return ("这份输入的报告已保留；定向修复已尝试或被安全校验拦截，不会重新全量调查。"
            "请核对报告中的具体错误后继续：" + str(record.get("error") or "定向修复尚未完成。"))


def _read(path, limit):
    try:
        if path.is_symlink() or not path.is_file():
            return None
        with path.open("rb") as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            return None
        return raw.decode("utf-8")
    except (OSError, UnicodeError):
        return None


def _schema(c, output):
    path = output.with_name(output.stem + ".schema.json")
    content = _read(path, 256 * 1024)
    # Real runners always save the effective schema. The fallback also supports
    # isolated transports without loosening the production runner's validation.
    if content is None and not path.exists():
        content = (c.SCHEMA_ROOT / "discussion.schema.json").read_text(encoding="utf-8")
    if content is None:
        raise c.WorkflowError("原报告的有效 Schema 无法读取；保留原报告，不重做讨论。")
    return json.loads(content)


def _record(c, task, context, output, error, basis, *, repairable=True):
    candidates = [output, output.with_name(output.stem + ".message.txt")]
    contents = [_read(path, recovery.MAX_CONTENT_BYTES) for path in candidates]
    available = [(path, raw) for path, raw in zip(candidates, contents) if raw and raw.strip()]
    schema_error = None
    try:
        schema = _schema(c, output)
    except (OSError, UnicodeError, ValueError, c.WorkflowError) as exc:
        # A missing/corrupt validation receipt cannot make the next attempt
        # silently discard this report and start another investigation.
        schema, schema_error = {}, str(exc)
    raw_path, raw = available[0] if available else (output, "")
    record = recovery.build_record(raw, schema, str(error))
    if schema_error is not None:
        record.update(repairable=False, reason="原报告的有效 Schema 无法读取；保留原文与错误，不自动重做。",
                      schemaError=schema_error[:2000])
    if not available:
        record.update(repairable=False, reason="原始报告为空、不可读或超过定向修复大小上限。")
    if any(raw is None and (path.exists() or path.is_symlink()) for path, raw in zip(candidates, contents)):
        record.update(repairable=False, reason="至少一份原始输出不可完整读取或超过大小上限，不能丢弃它后修复另一份。")
    if len({raw.strip() for _, raw in available}) > 1:
        record.update(repairable=False, reason="输出文件与最终消息不一致，不能丢弃其中一份并自动修复。")
    if not repairable:
        record.update(repairable=False, reason="讨论内容或规则校验未通过，不能通过格式修复改变业务结论或检查范围。")
    record.update(basis=input_basis(c, task, context), taskId=task["id"], outputPath=str(raw_path),
                  schema=schema, schemaHash=hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest())
    receipt = output.with_name(output.stem + ".report-rejected.json")
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt_text = json.dumps(record, ensure_ascii=False, indent=2)
    receipt.write_text(receipt_text, encoding="utf-8")
    state = {"basis": record["basis"], "receiptPath": str(receipt), "outputPath": str(raw_path),
             "receiptHash": hashlib.sha256(receipt_text.encode()).hexdigest(),
             "contentHash": record.get("contentHash"), "status": "rejected", "attempted": False,
             "error": str(error)[:2000]}
    with c.mutate_task(task["id"]) as live:
        c.require_current_discussion(live, basis)
        live["discussion"]["reportRecovery"] = state
    return record, receipt


def _set_state(c, task, basis, **values):
    with c.mutate_task(task["id"]) as live:
        c.require_current_discussion(live, basis)
        live["discussion"]["reportRecovery"].update(values)


def normalize_paths(c, task, context, payload):
    """Use the same checkout and historical references for initial and local validation."""
    worktree = task.get("worktree") or {}
    start = next((value for value in (worktree.get("dispatchCommit"), worktree.get("preparedCommit"),
                 (task.get("execution") or {}).get("initialCheckHead"), worktree.get("base"), context["head"])
                 if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value)), None)
    return c.task_rules.normalize_discussion_paths(payload,
        repository=context["cwd"] if context["mode"] == "worktree" else str(c.REPO_ROOT),
        revision=None if context["mode"] == "worktree" else context["head"], task_start=start)


def _validate(c, task, context, payload, output, basis):
    c.require_current_discussion(c.get_task_copy(task["id"]), basis)
    payload = normalize_paths(c, task, context, payload)
    payload = c.prepare_discussion_result(task, context, payload, output, basis)
    # Check every contract gate before any accepted task state is changed.
    c.task_rules.update_from_discussion(copy.deepcopy(task), payload, c.now_iso())
    c.validate_worktree_slug(payload.get("worktree_slug"))
    return payload


def run(c, task, context, output, prompt, basis, *, resume=True):
    """Check a suspect JamBus question once, before publishing any answer form."""
    draft, thread = _read_report(c, task, context, output, prompt, basis, resume=resume)
    if c.PROJECT_ID != "jambus" or not thread:
        return draft, thread
    candidates = ask_first.review_candidates(task, draft)
    if not candidates:
        return draft, thread
    c.require_current_discussion(c.get_task_copy(task["id"]), basis)
    c.add_job_log(task["id"], "discussion", "正在对照项目约定、原文和已有答复复核待提问题，本轮只复核一次。")
    # Resume the model's own read-only discussion. Do not publish the draft,
    # mutate user answers, or give a format-repair session decision authority.
    resumed = {**task, "discussion": {**task["discussion"], "threadId": thread, "codeContext": context}}
    revised, next_thread = _read_report(
        c, resumed, context, c.structured_output_path(task["id"], "discussion-followup"),
        prompt + ask_first.reread_prompt(candidates), basis, resume=True)
    if not ask_first.keeps_open_issues(draft, revised, candidates):
        c.add_job_log(task["id"], "discussion", "复核稿遗漏其他待决项或缺少解除阻塞的依据，保留原稿。", "warning")
        return draft, thread
    return revised, next_thread


def _read_report(c, task, context, output, prompt, basis, *, resume):
    blocked = retry_block(c, task, context)
    if blocked:
        raise c.WorkflowError(blocked)
    # The invocation receipt is controller-owned. A later retry must never infer
    # input identity from a filename, mtime, or rejected model conclusion.
    output.parent.mkdir(parents=True, exist_ok=True)
    output.with_name(output.stem + ".inputs.json").write_text(json.dumps({
        "taskId": task["id"], "basis": input_basis(c, task, context),
        "generationBasis": basis, "context": context,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        payload, thread_id = c.run_planning_read(task, context, "discussion", "discussion.schema.json",
                                                output, prompt, resume=resume)
    except Exception as error:
        if getattr(error, "code", "") != "structured_output":
            raise
        c.require_current_discussion(c.get_task_copy(task["id"]), basis)
        record, receipt = _record(c, task, context, output, error, basis)
        thread_id = (c.get_task_copy(task["id"]).get("discussion") or {}).get("threadId")
    else:
        try:
            return _validate(c, task, context, payload, output, basis), thread_id
        except (ValueError, c.WorkflowError) as error:
            # Cancellation and changed inputs are not rejected reports. Nor is
            # a transport interruption in the existing provenance check.
            c.require_current_discussion(c.get_task_copy(task["id"]), basis)
            if isinstance(error, c.ExecutionServiceError) and error.code != "structured_output":
                raise
            # Preserve deterministic validation failures too, without letting
            # a formatting repair choose business policy or a different scope.
            _record(c, task, context, output, error, basis, repairable=False)
            _set_state(c, task, basis, status="unrepairable")
            raise
    if not record.get("repairable"):
        message = record.get("reason") or record["error"]
        _set_state(c, task, basis, status="unrepairable", error=message)
        raise c.WorkflowError("讨论报告已保留，未自动重做：" + message)
    repair_output = c.structured_output_path(task["id"], "discussion-report-repair")
    schema_path = repair_output.with_name(repair_output.stem + ".input-schema.json")
    schema_path.write_text(json.dumps(record["schema"], ensure_ascii=False), encoding="utf-8")
    command = [c.CODEX_BIN, "exec", "--json", "--sandbox", "read-only", "-C", context["cwd"],
               "--output-schema", str(schema_path), "-o", str(repair_output), recovery.correction_prompt(record)]
    _set_state(c, task, basis, status="repairing", attempted=True, repairOutputPath=str(repair_output))
    c.add_job_log(task["id"], "discussion", "原报告未通过格式校验；保留全部内容并定向修复一次，不重新调查代码。")
    try:
        corrected, _ = c.run_codex_structured(task["id"], "discussionReportRepair", command,
            Path(context["cwd"]), repair_output, timeout_seconds=180, timeout_label="讨论报告定向修复")
        c.require_current_discussion(c.get_task_copy(task["id"]), basis)
        codex_output.parse_structured_output(json.dumps(corrected, ensure_ascii=False), record["schema"])
        recovery.validate_correction(record, corrected)
        corrected = _validate(c, task, context, corrected, repair_output, basis)
    except Exception as error:
        # Cancellation/staleness is still checked before storing any new state.
        _set_state(c, task, basis, status="failed", error=str(error)[:2000])
        raise
    _set_state(c, task, basis, status="validated", error="")
    repair_output.with_name(repair_output.stem + ".validated.json").write_text(json.dumps({
        "basis": record["basis"], "rejectedReceipt": str(receipt), "payload": corrected,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    c.add_job_log(task["id"], "discussion", "报告定向修复已通过结构、原始内容保护及讨论规则校验。", "ok")
    return corrected, thread_id
