// Read-only adapter for the Hub inbox and single-project task summaries.
(() => {
  "use strict";
  const CAT = 0, DOG = 1, BEAR = 2, RABBIT = 3, FOX = 4;
  const text = value => typeof value === "string" ? value.trim() : "";
  const deviceJobs = ["deviceAcceptance", "device_acceptance"];
  const failed = ["blocked", "error", "failed", "interrupted", "partial", "needs_attention"];

  // executionPhase survives after a job ends. Interpret it as activity only
  // within a live execution job, never during Ask, commit or device work.
  function active(row) {
    switch (row.activeJob) {
      case "source_read": case "sourceRead": return [CAT, "读取需求"];
      case "discussion": return [CAT, row.workflowMode === "analysis" ? "只读分析" : "讨论需求"];
      case "plan": return [CAT, "生成方案"];
      case "ask": return [CAT, "只读问答"];
      case "knowledge": return [CAT, "提炼经验"];
      case "worktree": return [DOG, "准备工作树"];
      case "execution":
        switch (row.executionPhase) {
          case "review": return [BEAR, row.automaticRecoveryStatus === "repairing" ? "复审返修结果" : "独立审查"];
          case "blocker_recheck": return [BEAR, "核实阻塞"];
          case "implementation":
            if (row.automaticRecoveryStatus === "repairing") return [DOG, "自动返修"];
            return [DOG, row.stage === "bugfix" ? "修复问题" : "实施与自检"];
          case "stopping": return [FOX, "安全停止"];
          default: return [FOX, "执行任务"];
        }
      case "commit_business_recheck": return [BEAR, "复核提交"];
      case "commitOperation": return [DOG, "处理提交"];
      case "deviceAcceptance": case "device_acceptance": return [RABBIT, "真机验收"];
      case "directorDecisionImpact": return [FOX, "核对决定影响"];
      default:
        if (["queued", "running"].includes(row.deviceAcceptanceStatus)) return [RABBIT, "真机验收"];
        return [FOX, "处理任务"];
    }
  }

  function stageRole(row) {
    switch (row.stage) {
      case "input": case "discuss": case "plan": case "knowledge": return CAT;
      case "worktree": case "commit": return DOG;
      case "execute": case "bugfix":
        return ["review", "blocker_recheck"].includes(row.executionPhase) ? BEAR : DOG;
      case "verify": return RABBIT;
      default: return FOX;
    }
  }

  function describe(input) {
    const row = input || {};
    const d = row.deliveryStatus || {};
    const next = text(d.next) || text(row.reason) || text(row.nextActionView?.reason);
    const owner = text(d.owner) || text(row.owner) || text(row.nextActionView?.owner);
    const view = (role, kind, label) => ({ role, kind, label, next, owner });
    const queue = d.queueState || row.queueState || row.state;
    if (row.archivedAt || queue === "archived") return view(FOX, "archived", "已归档");
    const device = !row.activeJob || deviceJobs.includes(row.activeJob);
    const queued = queue === "queued" || row.jobState === "queued" || device && row.deviceAcceptanceStatus === "queued";
    if (queued || queue === "running" || row.jobState === "running" || row.activeJob ||
        device && row.deviceAcceptanceStatus === "running") {
      const [role, job] = active(row);
      return queued ? view(role, "queued", job + "排队中") : view(role, "working", "正在" + job);
    }
    if (text(row.manualCompletion?.at)) return view(FOX, "done", "已人工标记完成");
    if (d.action === "analysis") return view(CAT, "done", "只读分析完成");
    if (queue === "done") return view(FOX, "done", "已完成");

    // A pending test can be held for a missing review or commit. The server's
    // next action takes precedence over the queue bucket and old failures.
    const progress = text(d.progress);
    const role = stageRole(row);
    switch (d.action) {
      case "clarify": return view(CAT, "waiting", progress || "待答复");
      case "plan": return view(CAT, d.category === "idle" ? "idle" : "waiting", progress || "待批准方案");
      case "decision": return view(FOX, "waiting", progress || "业务决定待核对");
      case "budget": return view(FOX, "waiting", progress || "待核对预算");
      case "pause": return view(FOX, "waiting", progress || "执行已暂停");
      case "upstream": return view(FOX, "idle", progress || "已同步前置提交");
      case "retry": return view(role, "retry", progress || "等待自动续接");
      case "external": return view(FOX, "external", progress || "等待外部输入");
      case "repair_device": return view(RABBIT, "blocked", "真机验收受阻");
      case "preflight": return view(DOG, "blocked", "验收前待核对");
      case "inspect_commit": return view(DOG, "waiting", "提交或工作树待核对");
      case "reconcile": return view(DOG, "waiting", progress || "待登记提交");
      case "integrate": return view(FOX, "waiting", "待核对合入情况");
      case "review_device": return view(RABBIT, "waiting", "待复核验收结果");
      case "device": return view(RABBIT, "external", progress || (row.deviceAcceptanceStatus === "waiting_build" ? "待出包" : "待真机验收"));
      case "verify": return view(RABBIT, "waiting", progress || "待人工验收");
      case "commit": return view(DOG, "waiting", progress || "待提交");
    }
    if (d.category === "exception" || d.action === "repair") {
      if (row.reviewVerdict === "needs_fix") return view(DOG, "blocked", "审查待返修");
      return view(role, "blocked", progress || "执行受阻");
    }
    if (d.category === "external") return view(role, "external", progress || "等待外部处理");
    if (d.category === "mine") return view(role, "waiting", progress || "待核对");
    if (d.category === "idle") return view(role, "idle", progress || "暂无动作");

    // Earlier services and locally projected detail rows may lack deliveryStatus.
    if (row.pendingDecision?.stage === "discuss") return view(CAT, "waiting", "待答复");
    if (row.pendingDecision?.stage === "plan" || row.awaitingPlanApproval) return view(CAT, "waiting", "待批准方案");
    if (["execute", "bugfix"].includes(row.stage) && !row.committed && !row.verificationApproved) {
      switch (row.automaticRecoveryStatus) {
        case "retry_scheduled": case "retrying": case "continuation_scheduled": return view(role, "retry", "等待自动续接");
        case "paused": return view(FOX, "waiting", "执行已暂停");
        case "retry_exhausted": return view(FOX, "blocked", "自动重试已用完");
        case "waiting_for_change": return view(FOX, "waiting", "等待新证据");
      }
      if (row.reviewVerdict === "needs_fix") return view(DOG, "blocked", "审查待返修");
    }
    if (row.deviceAcceptanceStatus === "waiting_implementation") return view(DOG, "blocked", "实施与审查待复核");
    if (failed.includes(row.deviceAcceptanceStatus)) return view(RABBIT, "blocked", "真机验收受阻");
    if (row.state === "error" || row.hasExecutionBlockers || failed.includes(row.executionStatus)) return view(role, "blocked", "执行受阻");
    if (row.deviceAcceptanceStatus === "waiting_build") return view(RABBIT, "external", "待出包");
    if (queue === "pendingTesting" || row.stage === "verify" && !row.verificationApproved) {
      return row.acceptanceMode === "device_after_commit" ? view(RABBIT, "external", "待真机验收") : view(RABBIT, "waiting", "待人工验收");
    }
    if (row.stage === "commit") return view(DOG, "waiting", "待提交");
    return view(role, "idle", progress || (row.stage === "input" ? "尚未开始" : "暂无动作"));
  }

  // Only animate edges actually observed on the same task. A different actor
  // doing an unrelated read, a stale response or a queue change is not a handoff.
  function transition(prev, row) {
    if (!text(prev?.id) || prev.id !== row?.id || prev.projectId !== row.projectId ||
        prev.stale || row.stale || Date.parse(prev.updatedAt) > Date.parse(row.updatedAt)) return null;
    const before = describe(prev), after = describe(row);
    const from = before.role, to = after.role;
    if (before.kind !== "working" || from === to) return null;
    const activeWriter = row.activeJob === "execution" && row.executionPhase === "implementation";
    const reviewer = prev.activeJob === "execution" && prev.executionPhase === "review";
    if (after.kind === "working") {
      if (["discussion", "plan"].includes(prev.activeJob) && (activeWriter || row.activeJob === "worktree")) return { from, to };
      if (prev.activeJob === "execution" && prev.executionPhase === "implementation" &&
          row.activeJob === "execution" && row.executionPhase === "review") return { from, to };
      if (activeWriter && (reviewer || deviceJobs.includes(prev.activeJob) && row.stage === "bugfix")) return { from, to };
    }
    if ((reviewer || prev.activeJob === "commit_business_recheck" || prev.activeJob === "execution" && from === DOG) &&
        to === RABBIT && ["working", "waiting", "external"].includes(after.kind)) return { from, to };
    return null;
  }

  const api = Object.freeze({ describe, transition });
  if (typeof window !== "undefined") window.OfficeState = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})();
