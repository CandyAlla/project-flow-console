"""Repair one owned report in place, without granting a fresh investigation."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import codex_output
import read_only_report_recovery as recovery


def observed_basis(c, task_id, slot):
    if slot not in {"review", "blockerRecheck"}:
        return {}
    try:
        task = c.get_task_state_copy(task_id)
        basis = c.review_obligation_basis(task)
        observed = c.check_dependencies.observe(task, Path(task["worktree"]["path"]))
        if any(not isinstance(row, dict) or row.get("error") for row in observed.values()):
            return {}
        return {**basis, "checkInputs": observed}
    except (OSError, ValueError, KeyError, c.WorkflowError, c.subprocess.SubprocessError):
        return {}


def _run(task, slot):
    execution = task.get("execution") or {}
    return ((execution.get("blockerRecheck") or {}).get("run")
            if slot == "blockerRecheck" else execution.get("lastCodexRun")) or {}


def _lifecycle(task):
    execution = task.get("execution") or {}
    automatic = execution.get("automaticRecovery") or {}
    return [task.get("stage"), task.get("activeJob"), task.get("archivedAt"),
            execution.get("phase"), execution.get("status"), execution.get("result"),
            {key: automatic.get(key) for key in ("enabled", "generation", "status")},
            execution.get("reviewObligationRequest")]


def _same_report(candidates):
    """CLI file and final message may differ only in JSON pretty-printing."""
    if len({content.strip() for _, content in candidates}) == 1:
        return True
    try:
        canonical = {json.dumps(codex_output.parse_structured_output(content)[0],
                                sort_keys=True, ensure_ascii=False) for _, content in candidates}
    except ValueError:
        return False
    return len(canonical) == 1


def recover(c, task_id, operation, slot, candidates, schema, cwd, *, error="报告缺少逐项覆盖"):
    """Return None for unknown corruption; try at most one targeted correction."""
    if slot not in {"review", "blockerRecheck"} or not schema or not candidates:
        return None
    if any(len(content.encode("utf-8")) > recovery.syntax.MAX_CONTENT_BYTES for _, content in candidates):
        return None
    if not _same_report(candidates):
        return None  # Never choose between disagreeing report sources.
    task = c.get_task_state_copy(task_id)
    original_run = copy.deepcopy(_run(task, slot))
    if not (original_run.get("runId") and original_run.get("finishedAt")
            and original_run.get("toolCompletions") and not original_run.get("reportRecovery")):
        return None
    source, raw = candidates[0]
    execution = task.get("execution") or {}
    blockers = (execution.get("blockerRecheck") or {}).get("modelBlockers",
        (execution.get("blockerRecheck") or {}).get("blockers", []))
    checks = execution.get("pendingReviewChecks") or c.review_evidence_dispatch.active_checks(task_id)
    try:
        parsed, _ = codex_output.parse_repairable_object(raw)
    except ValueError:
        parsed = None
    plan = recovery.gap_plan(parsed, schema, slot, blockers=blockers,
        request=execution.get("reviewObligationRequest"), review_checks=checks)
    record = None if plan else recovery.format_record(raw, schema, error)
    if not plan and not record:
        return None
    if plan and slot == "blockerRecheck":
        digest = c.task_rules.current_digest(task)
        if digest and plan["original"].get("rule_contract_digest") != digest:
            return None
        retained = (execution.get("blockerRecheck") or {}).get("retainedChecks") or []
        if {row["id"] for row in retained} & {row["id"] for row in plan["original"].get("checks", [])}:
            return None
    basis = observed_basis(c, task_id, slot)
    if (not basis or original_run.get("reportBasis") != basis
            or original_run.get("reportLifecycle") != _lifecycle(task)):
        return None
    lifecycle = copy.deepcopy(_lifecycle(task))
    def request_identity(live):
        if slot != "blockerRecheck":
            return None
        request = live["execution"].get("blockerRecheck") or {}
        return [request.get(key) for key in ("handoffId", "requestFingerprint", "blockers", "modelBlockers",
                                              "retainedChecks", "status")]

    original_request = request_identity(task)

    def guard():
        live = c.get_task_state_copy(task_id)
        if (task_id in c.CANCEL_REQUESTED or c.SERVER_SHUTTING_DOWN.is_set()
                or live.get("archivedAt") or (live.get("verification") or {}).get("approved")
                or (live.get("git") or {}).get("committed")
                or (live.get("execution", {}).get("automaticRecovery") or {}).get("status") == "paused"
                or _lifecycle(live) != lifecycle or request_identity(live) != original_request
                or _run(live, slot).get("runId") != original_run["runId"]
                or observed_basis(c, task_id, slot) != basis):
            raise c.WorkflowError("报告恢复期间输入、源码或任务状态变化，原报告保留，未采纳旧结论。")
        return live

    guard()
    recovery_slot = "reportSupplement" if plan else "readOnlyReportRepair"
    output = c.structured_output_path(task_id, recovery_slot)
    input_schema = plan["schema"] if plan else schema
    schema_path = output.with_name(output.stem + ".input-schema.json")
    schema_path.write_text(json.dumps(input_schema, ensure_ascii=False), encoding="utf-8")
    prompt = recovery.gap_prompt(plan) if plan else recovery.format_prompt(record)
    if plan:
        prompt += "\n" + c.approved_plan_context_prompt(task) + "\n" + c.task_rules.prompt(task)
        prompt += "\n验证运行政策：" + c.VERIFICATION_POLICY
        if slot == "blockerRecheck":
            ids = {row["id"] for row in plan["missing"]["checks"]}
            prompt += "\n" + c.check_results.recheck_evidence_prompt(task, issue_ids=ids)
            prompt += "\n" + c.check_results.approved_criteria_instruction()
        if slot == "review":
            prompt += ("\n原独立审查的只读范围和限制继续有效。范围外的原发现不能擅自扩大读取；"
                       "缺少证据时记录 needs_review 或 skipped。只补遗漏项，输出本次增量 Schema。\n"
                       + json.dumps(original_run.get("reviewReadScope") or {}, ensure_ascii=False))
    command = [c.CODEX_BIN, "exec", "--disable", "multi_agent", "--json",
               "--sandbox", "read-only", "-C", str(cwd),
               "--output-schema", str(schema_path), "-o", str(output), prompt]
    receipt = {"kind": recovery_slot, "status": "running", "sourceRunId": original_run["runId"],
               "basis": basis, "rawSource": source, "outputPath": str(output),
               "rawSha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
               "schemaSha256": hashlib.sha256(json.dumps(schema, ensure_ascii=False).encode("utf-8")).hexdigest(),
               "gapArguments": {"blockers": blockers, "request": execution.get("reviewObligationRequest"),
                                "review_checks": checks} if plan else None,
               "missing": copy.deepcopy(plan["missing"]) if plan else {}, "startedAt": c.now_iso()}
    with c.mutate_task(task_id) as live:
        guard()
        _run(live, slot)["reportRecovery"] = copy.deepcopy(receipt)
    c.add_job_log(task_id, operation, "保留原报告与回执，只补查遗漏项。" if plan else
                  "保留全部原文，只修复报告格式；本次不重新调查。")
    delta = None
    try:
        delta, _ = c.run_codex_structured(task_id, recovery_slot, command, Path(cwd), output, recovery_slot,
            timeout_seconds=300 if plan else 180, timeout_label="报告局部恢复")
        live = guard()
        child = copy.deepcopy((live["execution"].get("reportRecoveryCalls") or {}).get(str(output)) or {})
        if not child.get("runId") or not child.get("finishedAt"):
            raise ValueError("局部恢复缺少本次调用回执。")
        if plan:
            if not child.get("toolCompletions"):
                raise ValueError("遗漏项补查没有真实工具完成记录。")
            missing_ids = {row["id"] for row in plan["missing"].get("checks", [])}
            allowed_pairs = {(row.get("check_id"), row.get("scope"))
                             for row in (execution.get("checkResults") or {}).get("items", [])
                             if row.get("recovery_issue_id") in missing_ids}
            if any(row.get("status") != "failed" and (row.get("check_id"), row.get("scope")) not in allowed_pairs
                   for row in delta.get("verification") or []):
                raise ValueError("补查的正面检查证据超出了本次遗漏项。")
            result = recovery.merge_gap(plan, delta, schema)
        else:
            if child.get("toolCompletions"):
                raise ValueError("格式恢复调用了调查工具，未按纯格式修复采纳。")
            recovery.syntax.validate_correction(record, delta)
            result = delta
        codex_output.parse_structured_output(json.dumps(result, ensure_ascii=False), schema)
        if slot == "blockerRecheck":
            c.blocker_recovery.validate_recheck_result(result, blockers,
                expected_rule_contract_digest=c.task_rules.current_digest(task))
        elif c.review_obligations.semantic_errors(result):
            raise ValueError("补查后的 Review 结论与具体发现不一致。")
        receipt.update(status="validated", finishedAt=c.now_iso(), run=child,
                       originalVerification=copy.deepcopy((parsed or {}).get("verification") or []),
                       addedVerification=copy.deepcopy(delta.get("verification") or []) if plan else [],
                       originalCheckReviews=copy.deepcopy((parsed or {}).get("check_reviews") or []),
                       addedCheckReviews=copy.deepcopy(delta.get("check_reviews") or []) if plan else [])
        receipt["childSha256"] = hashlib.sha256(output.read_bytes()).hexdigest()
        guard()
        with c.mutate_task(task_id) as live:
            guard()
            _run(live, slot)["reportRecovery"] = receipt
        output.with_name(output.stem + ".merged.json").write_text(
            json.dumps({"receipt": receipt, "result": result}, ensure_ascii=False, indent=2), encoding="utf-8")
        return result
    except Exception as exc:
        with c.mutate_task(task_id) as live:
            if _run(live, slot).get("runId") == original_run["runId"]:
                _run(live, slot)["reportRecovery"].update(status="failed", error=str(exc)[:2000])
                if slot == "review":
                    live["execution"]["requiresFreshReviewSession"] = True
        preserved = list(candidates)
        if isinstance(delta, dict):
            preserved.append(("局部补查输出", json.dumps(delta, ensure_ascii=False)))
        for rejected in getattr(exc, "candidate_reports", []):
            preserved.append(("局部恢复：" + str(rejected.get("source") or "输出"),
                              json.dumps(rejected["report"], ensure_ascii=False)))
        # Missing-tool and transport failures can happen before the runner
        # returns/parses its final output. Keep their negatives as candidates,
        # never as accepted evidence or a passing result.
        for artifact in (output, output.with_name(output.stem + ".message.txt")):
            try:
                if (artifact.is_file() and not artifact.is_symlink()
                        and artifact.parent.resolve() == c.task_dir(task_id).resolve()
                        and artifact.stat().st_size <= recovery.syntax.MAX_CONTENT_BYTES):
                    text = artifact.read_text(encoding="utf-8")
                    if text.strip() and not any(text == value for _, value in preserved):
                        preserved.append(("未采纳的局部恢复输出", text))
            except (OSError, UnicodeError):
                pass
        failure = c.structured_result_error("局部报告恢复未通过；原报告和缺口已保留，等待核对：" + str(exc), preserved, repairable=True)
        original_sources = {source for source, _ in candidates}
        for candidate in failure.candidate_reports:
            candidate["supplementary"] = candidate.get("source") not in original_sources
        failure.local_recovery_exhausted = True
        raise failure from exc
