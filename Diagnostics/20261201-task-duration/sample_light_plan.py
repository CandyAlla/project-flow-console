"""Read the first post-reload local Pawdoku director task. Run with python3 sample_light_plan.py."""
import json
import subprocess
from datetime import datetime
from pathlib import Path

from measure_cohort import ROOT, timestamp
import handoff_power_history
import handoff_timing_view
import knowledge_usage

HERE = Path(__file__).resolve().parent
RUNTIME = ROOT / ".runtime/pawdoku"
DIRECT = {
    "澄清已完成；已生成本地轻量执行单，跳过完整 Plan，等待创建 Worktree。",
    "澄清已完成；跳过完整 Plan，已有 Worktree 复检通过，等待直接执行。",
}
COMMIT_GATE = {
    "实施与 Review 完成，进入 Commit；真机验收将在打包后执行。",
    "快速修改与自检完成，进入 Commit；真机验收将在打包后执行。",
    "已恢复 Commit 阶段；原问题将在打包后真机复验。",
    "人工验收已确认通过，进入 Commit 门禁。",
}
CLARIFIED = {"discussion-only / ask-first 已返回澄清结果。", "补充讨论已返回新的口径。"}


def scope_status(task):
    result = (task.get("discussion") or {}).get("result") or {}
    route = result.get("plan_routing") or {}
    if not result.get("ready_for_plan") or result.get("questions") or result.get("blocking_issues"):
        return "awaiting_clarification"
    if route.get("scope") == "full":
        return "full_scope"
    evidence = [c for c in result.get("technical_checks") or [] if c.get("id") == route.get("scope_check_id")
                and c.get("status") == "verified" and c.get("finding") and any(c.get("evidence") or [])]
    if route.get("scope") == "local" and len(evidence) == 1 and any(result.get("confirmed_facts") or []):
        required = [c for c in (result.get("rule_contract") or {}).get("checks") or [] if c.get("required")]
        return "local_verified" if required and all(c.get("pass_criteria") for c in required) else "criteria_unconfirmed"
    return "scope_unconfirmed"


def power_intervals():
    previous = handoff_power_history._load(RUNTIME / "handoff-power-history.json")
    try:
        at = datetime.now().astimezone()
        log = subprocess.check_output(["/usr/bin/pmset", "-g", "log"], timeout=8, text=True, errors="replace")
        recent = handoff_power_history._snapshot(log, at)
    except (OSError, ValueError, subprocess.SubprocessError):
        recent = {"coverage": [], "sleep": []}
    return [knowledge_usage._intervals(previous[k] + recent[k]) for k in ("coverage", "sleep")]


def observe(task, power):
    result = task["discussion"]["result"]
    route = result["plan_routing"]
    plan = task.get("plan") or {}
    events = task.get("events") or []
    runs = sorted((task.get("knowledgeUsage") or {}).get("runs") or [], key=lambda r: timestamp(r["createdAt"]))

    def by_stage(stage):
        return [r for r in runs if r.get("stage") == stage]

    def times(messages, kind="ok"):
        return sorted([e["time"] for e in events if (not kind or e["kind"] == kind) and e["message"] in messages],
                      key=timestamp)

    def interval(start, end):
        return handoff_timing_view._segment(knowledge_usage._parse_time(start), knowledge_usage._parse_time(end), *power)

    direct = next(iter(times(DIRECT)), None)
    gate = next(iter(times(COMMIT_GATE)), None)
    plan_calls = times({"开始执行：plan"}, kind=None) + [r["createdAt"] for r in by_stage("plan")]
    draft = next(iter(times({"Plan Markdown 草案与逻辑验收 HTML 已生成。"})), None)
    sheet = RUNTIME / "tasks" / task["id"] / "direct-execution.md"
    markdown = sheet.read_text() if sheet.is_file() else ""
    criteria = (plan.get("result") or {}).get("acceptance") or []
    checks = [c for c in (result.get("rule_contract") or {}).get("checks") or [] if c.get("required")]
    exec_runs = by_stage("execution")
    authors = {r["threadId"] for r in exec_runs if r.get("threadId")}
    execution = task.get("execution") or {}
    evidence_only = {(r.get("receipt") or {}).get("runId") for r in execution.get("evidenceReviewRuns") or []}
    receipts = {r["runId"]: r for r in (execution.get("lastCodexRun") or {},
                (execution.get("reviewReuseReceipt") or {}).get("run") or {}) if r.get("runId")}
    reviews = []
    for r in by_stage("review"):
        if r["id"] in evidence_only:
            continue
        distinct = bool(authors and r.get("threadId") and r["threadId"] not in authors)
        receipt = receipts.get(r["id"], {})
        finished = r.get("updatedAt") if r.get("status") in {"completed", "failed"} else None
        reviews.append({"runId": r["id"], "threadId": r.get("threadId"), "finishedAt": finished,
                        "status": r.get("status"), "outputApplied": r.get("outputApplied"),
                        "toolCompletions": receipt.get("toolCompletions"), "outputPath": receipt.get("outputPath"),
                        "independentCompleted": bool(distinct and r.get("status") == "completed" and r.get("outputApplied")),
                        "byFirstCommitGate": timestamp(finished) <= timestamp(gate) if gate and finished else None})
    commit = next((e for e in events if e["kind"] == "ok" and e["message"].startswith("Commit 完成：")), None)
    confirmed = next((e for e in events if e["kind"] == "ok" and
                      (e["message"].startswith("Commit 完成：") or
                       e["message"].startswith("已暂存当前选择的 ") and e["message"].endswith(" 个文件；未执行 Commit。"))), None)
    clarified = next((t for t in reversed(times(CLARIFIED)) if direct and timestamp(t) <= timestamp(direct)), None)
    return {
        "taskId": task["id"], "title": task["title"], "taskRecord": str((sheet.parent / "task.json").relative_to(ROOT)),
        "createdAt": task["createdAt"], "stage": task.get("stage"), "scopeCheckId": route["scope_check_id"],
        "scopeEvidence": next(c for c in result["technical_checks"] if c["id"] == route["scope_check_id"]),
        "selectedBy": plan.get("selectedBy"), "planMode": plan.get("mode"),
        "firstFullPlanStartAt": min(plan_calls, key=timestamp, default=None), "fullPlanGeneratedAt": draft,
        "directSheetAt": direct, "sheetMatchesSavedPlan": bool(markdown and markdown.strip() == (plan.get("markdown") or "").strip()),
        "clarificationReturnedAt": clarified, "clarificationToDirectSheet": interval(clarified, direct),
        "requiredChecks": [
            {"checkId": c["check_id"], "scope": c["scope"], "phase": c["phase"], "passCriteria": c["pass_criteria"],
             "inApprovedAcceptance": bool(plan.get("approved") and c["pass_criteria"] in criteria),
             "inDirectSheet": bool(c["pass_criteria"] and c["pass_criteria"] in markdown)} for c in checks],
        "requiredDeviceCases": [
            {**c, "actionAndEvidenceInDirectSheet": bool(c.get("action") and c["action"] in markdown
                                                         and c.get("evidence") and c["evidence"] in markdown)}
            for c in route.get("device_cases") or []],
        "implementationStartedAt": exec_runs[0]["createdAt"] if exec_runs else None,
        "implementationThreads": sorted(authors), "independentReviews": reviews,
        "firstCommitGateAt": gate, "creationToCommitGate": interval(task["createdAt"], gate),
        "firstSuccessfulStageOrCommit": confirmed,
        "creationToConfirmedReadiness": interval(task["createdAt"], confirmed["time"] if confirmed else None),
        "firstRegisteredCommit": commit, "currentRegisteredCommitId": (task.get("git") or {}).get("commitId") or None,
    }


def main():
    after = json.loads((HERE / "light-plan-reload.json").read_text())["after"]
    if after["capabilities"].get("directorLightweightPlan") is not True:
        raise SystemExit("重载记录缺少轻量分流能力。")
    start = after["worker"]["startedAt"]
    tasks = []
    for path in (RUNTIME / "tasks").glob("*/task.json"):
        task = json.loads(path.read_text())
        intake = task.get("intake") or {}
        if (timestamp(task["createdAt"]) >= timestamp(start) and task.get("directorRequirementId")
                and intake.get("mode") == "new" and intake.get("deliveryKind") == "implementation"):
            tasks.append(task)
    tasks.sort(key=lambda t: (timestamp(t["createdAt"]), t["id"]))
    intakes = [{"taskId": t["id"], "title": t["title"], "createdAt": t["createdAt"], "scope": scope_status(t)} for t in tasks]
    index = next((i for i, row in enumerate(intakes) if row["scope"] == "local_verified"), None)
    unresolved = [row["taskId"] for row in intakes[:index] if row["scope"] not in {"full_scope", "local_verified"}]
    report = {
        "observedAt": datetime.now().astimezone().isoformat(timespec="seconds"), "workerStartedAt": start,
        "selection": "按重载后总监新建实施任务的建单顺序，取澄清已收敛、局部范围有技术证据、必需检查有通过标准的首项。包括走完整方案、失败和未交接的候选。前序范围尚未确认时标为暂定。",
        "status": "awaiting_sample" if index is None else ("provisional_earlier_scope_unresolved" if unresolved else "sample_observed"),
        "intakes": intakes, "earlierUnresolved": unresolved,
        "sample": None if index is None else observe(tasks[index], power_intervals()),
        "timingDefinition": "建单到首次进入 Commit 门禁单列。成功暂存或提交是控制台已核过提交条件的回执，含用户操作前的间隔。缺少端点或电源覆盖时，对应时长为空。单位毫秒。",
        "historicalEstimate": "12 项完整方案阶段清醒中位 23 分 11 秒，另 6 项轻量任务从澄清返回到落单的墙钟中位 1 分 13 秒；约 22 分钟是两组历史阶段中位差。",
        "baseline": "任务耗时分类.html#estimate-title", "reloadReceipt": "light-plan-reload.json",
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
