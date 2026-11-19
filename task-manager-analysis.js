(function (root, factory) {
  "use strict";
  const exported = factory();
  if (typeof module === "object" && module.exports) module.exports = exported;
  if (root && root.document) {
    root.PersonalTaskAnalysis = exported;
    root.document.addEventListener("DOMContentLoaded", () => exported.mount(root));
  }
})(typeof window !== "undefined" ? window : null, function () {
  "use strict";

  const ACTIVE = new Set(["queued", "reading", "analyzing"]);
  const STATUS = { queued: "等待分析", reading: "读取资料中", analyzing: "正在分析需求与代码", completed: "分析完成", partial: "部分材料分析", error: "分析失败", cancelled: "已取消" };
  const STAGES = { first: "先拍板", before_integration: "联合验收前确认", needs_material: "先补材料" };
  const CERTAINTY = { confirmed: "有明确依据", inferred: "分析推断", needs_confirmation: "待确认" };
  const KINDS = { rule_conflict: "规则冲突", potential_overlap: "潜在交叉", code_overlap: "代码交叉", decision_needed: "需要决策" };
  const URGENCY = { high: "高", medium: "中", low: "低", undetermined: "待确认" };
  const list = value => Array.isArray(value) ? value.filter(item => item !== null && item !== undefined) : [];
  const records = value => list(value).filter(item => typeof item === "object" && !Array.isArray(item));
  const text = value => typeof value === "string" || typeof value === "number" || typeof value === "boolean" ? String(value) : "";
  const strings = value => list(value).map(text).filter(Boolean);
  const number = value => Number.isFinite(Number(value)) && Number(value) >= 0 ? Number(value) : 0;
  const escapeHTML = value => text(value).replace(/[&<>"']/g, character => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[character]);
  const versionName = version => text(version) || "未归属版本";

  function safeExternalURL(value) {
    try {
      const raw = text(value).trim();
      const markdown = /^\[[^\]]*\]\((https?:\/\/[^\s]+)\)$/.exec(raw);
      const url = new URL(markdown ? markdown[1] : raw);
      return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password ? url.href : "";
    } catch (_) { return ""; }
  }

  function externalLink(url, label) {
    const href = safeExternalURL(url);
    return href ? `<a href="${escapeHTML(href)}" target="_blank" rel="noopener noreferrer">${escapeHTML(label)}</a>` : escapeHTML(label);
  }

  function formatTime(value) {
    if (!value) return "未记录";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "时间未核实" : date.toLocaleString("zh-CN", { hour12: false });
  }

  function errorText(value) {
    return text(value) || text(value?.message) || text(value?.error) || "服务返回了未描述的错误，请重新读取报告。";
  }

  function parseScope(href) {
    const query = new URL(href, "http://localhost").searchParams;
    if (query.getAll("project").length !== 1 || !query.get("project") || query.getAll("version").length !== 1 || query.getAll("runId").length > 1 || (query.has("runId") && !query.get("runId"))) {
      throw new Error("报告链接缺少项目或版本，或包含重复参数。请从我的版本任务重新打开。");
    }
    return { projectId: query.get("project"), version: query.get("version"), runId: query.get("runId") || "" };
  }

  function managerHref(scope) {
    return scope?.projectId ? `/manager?project=${encodeURIComponent(scope.projectId)}&version=${encodeURIComponent(scope.version || "")}` : "/manager";
  }

  function analysisURL(scope) {
    return `/api/task-manager/analysis?project=${encodeURIComponent(scope.projectId)}&version=${encodeURIComponent(scope.version)}${scope.runId ? `&runId=${encodeURIComponent(scope.runId)}` : ""}`;
  }

  function usableBrief(report) {
    const brief = report?.decisionBrief;
    return brief && typeof brief === "object" && Array.isArray(brief.agenda) && brief.agenda.every(item => item && typeof item.title === "string" && item.title.trim() && STAGES[item.discussionStage]) ? brief : null;
  }

  // Only explicit presentation fields are read below. Never serialize a run, document body,
  // context token, command output, or model activity into either the live page or the export.
  function renderReport(run, options = {}) {
    const projectName = text(options.projectName) || text(run?.projectId) || "版本任务";
    const title = `${projectName} · ${versionName(run?.version)} · 需求交叉与拍板清单`;
    if (!run) return `<main class="wrap empty"><h1>尚无分析记录</h1><p>这个版本没有可读取的分析记录。请返回我的版本任务查看。</p></main>`;
    const report = run.report && typeof run.report === "object" ? run.report : null;
    const requirements = records(run.requirements), documents = records(run.documents);
    const requirementMap = new Map(requirements.map((item, index) => [item.id, { ...item, anchor: `requirement-${index + 1}` }]));
    const documentMap = new Map(documents.map(item => [item.id, item]));
    const priorityMap = new Map(records(report?.priorities).map(item => [item.requirementId, item]));
    const findingMap = new Map(records(report?.findings).map(item => [item.id, item]));
    const brief = usableBrief(report);
    const agenda = brief ? records(brief.agenda) : records(report?.findings).map(finding => ({ title: finding.title, requirementIds: finding.requirementIds, findingIds: [finding.id], reason: finding.impact || finding.explanation, fallback: finding }));
    const agendaMap = new Map(agenda.map((item, index) => [item.id, `decision-${index + 1}`]));
    const sourcePriority = requirement => text(priorityMap.get(requirement?.id)?.sourcePriority ?? requirement?.priority) || "未填写";
    function ref(id, withPriority = true) {
      const requirement = requirementMap.get(id);
      if (!requirement) return `<span class="requirement-ref">${escapeHTML(id || "需求来源待核实")}</span>`;
      return `<span class="requirement-ref"><a href="#${requirement.anchor}">${escapeHTML(requirement.title || "未命名需求")}</a>${withPriority ? `<span class="priority-label">原 ${escapeHTML(sourcePriority(requirement))}</span>` : ""}</span>`;
    }
    const refs = (ids, withPriority = true) => strings(ids).map(id => ref(id, withPriority)).join(" ");
    const bullets = values => strings(values).length ? `<ul>${strings(values).map(value => `<li>${escapeHTML(value)}</li>`).join("")}</ul>` : "";
    function evidence(values, label = "查看技术与原文依据") {
      const evidenceItems = records(values);
      if (!evidenceItems.length) return "";
      return `<details class="evidence"><summary>${escapeHTML(label)}（${evidenceItems.length}）</summary><div>${evidenceItems.map(item => {
        let location = "证据来源待核实";
        if (item.kind === "requirement") location = `需求表：${ref(item.sourceId, false)}`;
        else if (item.kind === "document") {
          const document = documentMap.get(item.sourceId);
          location = document ? externalLink(document.url, document.title || "PRD 文档") : "文档来源未匹配";
        } else if (item.kind === "code") location = `<code>${escapeHTML(item.sourceId || "代码文件")}${number(item.lineStart) ? `:${number(item.lineStart)}${number(item.lineEnd) > number(item.lineStart) ? `–${number(item.lineEnd)}` : ""}` : ""}</code>`;
        return `<div class="evidence-item"><p>${location}</p>${item.quote ? `<blockquote>${escapeHTML(item.quote)}</blockquote>` : '<p class="subtle">没有提供原文摘录。</p>'}</div>`;
      }).join("")}</div></details>`;
    }
    function findingContent(finding) {
      return `<p class="subtle">${escapeHTML(KINDS[finding.kind] || "分析发现")} · ${escapeHTML(CERTAINTY[finding.certainty] || "依据待确认")}</p><p class="copy">${escapeHTML(finding.explanation)}</p>${finding.impact ? `<p class="copy"><strong>影响：</strong>${escapeHTML(finding.impact)}</p>` : ""}${finding.recommendation ? `<p class="proposal"><strong>建议 · 尚未确认为产品决定</strong>${escapeHTML(finding.recommendation)}</p>` : ""}${evidence(finding.evidence)}`;
    }
    const coverage = run.coverage || {}, scope = run.scope || {}, code = run.codeContext || {};
    const total = coverage.totalRequirements === undefined ? requirements.length : number(coverage.totalRequirements);
    const missing = strings(coverage.missingPrdRequirementIds), failed = strings(coverage.failedDocumentIds), partial = strings(coverage.partialDocumentIds);
    const attachmentCount = documents.reduce((sum, document) => sum + list(document.missingAttachments).length, 0);
    const incomplete = run.status === "partial" || missing.length || failed.length || partial.length || attachmentCount || number(coverage.requirementsWithReadPrd) < total;
    const staleReasons = strings(run.staleReasons);
    if (run.stale && !staleReasons.length) staleReasons.push("分析所用资料已变化，需要重新核对结论。");
    if (code.changedDuringAnalysis && !staleReasons.length) staleReasons.push("分析期间代码发生变化，需要重新核对结论。");
    const lead = brief ? text(brief.lead) || text(report?.summary) : text(report?.summary);
    let html = `<header class="report-header"><div class="wrap"><p class="eyebrow">${escapeHTML(projectName)} / ${escapeHTML(versionName(run.version))} / 版本协调</p><h1>需求交叉与拍板清单</h1>${lead ? `<p class="lead">${escapeHTML(lead)}</p>` : `<p class="lead">${ACTIVE.has(run.status) ? "分析仍在进行，尚未生成可用结论。" : "本次尚未生成可用结论。"}</p>`}<p class="subtle">讨论顺序和建议紧急度供协调使用；原优先级按来源保留。共享代码说明需要协调，不等于已确认规则冲突。</p><p class="meta"><span class="status-label">${escapeHTML(STATUS[run.status] || "状态待核实")}</span>快照更新于 ${escapeHTML(formatTime(run.updatedAt || run.createdAt))} · ${total} 项需求 · ${number(coverage.readDocuments)} / ${number(coverage.totalDocuments)} 份 PRD 已读取${code.evidenceFileCount !== undefined ? ` · ${number(code.evidenceFileCount)} 个代码文件的引用核对` : ""}</p>`;
    if (options.readError) html += `<p class="error-note">最近读取未成功，以下保留上次快照：${escapeHTML(errorText(options.readError))}</p>`;
    if (run.error) html += `<p class="error-note" role="alert">${escapeHTML(errorText(run.error))}</p>`;
    if (staleReasons.length) html += `<div class="warning"><strong>报告已过期或需要复核</strong>${bullets(staleReasons)}</div>`;
    if (incomplete) html += `<div class="warning"><strong>材料未全部覆盖</strong><p>没有列出冲突不代表不存在冲突。${missing.length ? `${missing.length} 项需求缺少 PRD；` : ""}${failed.length ? `${failed.length} 份文档读取失败；` : ""}${partial.length ? `${partial.length} 份文档读取不完整；` : ""}${attachmentCount ? `${attachmentCount} 个附件未读取；` : ""}请结合<a href="#scope">资料范围与限制</a>判断结论。</p></div>`;
    if (code.evidenceFileCount !== undefined && number(code.evidenceFileCount) === 0) html += '<p class="warning">本次没有可核对的代码引用；代码实现仍需检查。</p>';
    if (number(scope.pendingChangesCount)) html += `<p class="warning">已导入来源有 ${number(scope.pendingChangesCount)} 项变化待确认；本报告使用分析时的本地需求快照。</p>`;
    if (ACTIVE.has(run.status)) html += `<p class="snapshot-note">PRD 读取进度 ${Math.min(number(run.progress?.completed), number(run.progress?.total))} / ${number(run.progress?.total)} 份${run.status === "analyzing" ? "，正在分析需求与代码" : ""}。本页只读取分析记录，可点击“刷新报告”查看后续结果。</p>`;
    if (report) html += '<p class="snapshot-note">本页建议尚未成为产品决定，不会写回优先级、修改任务或启动开发。已定部分可并行；涉及待决规则的实现，应先确认对应规则。</p>';
    html += `</div></header><nav class="wrap report-nav" aria-label="报告目录">${report ? '<a href="#agenda">讨论清单</a><a href="#delivery">推进建议</a><a href="#priorities">原优先级与建议</a>' : ""}<a href="#scope">资料范围</a></nav><main class="wrap">`;
    if (report) {
      html += `<section id="agenda"><p class="section-label">01 / 先看结论</p><h2>${brief ? "建议先讨论什么" : "报告列出的交叉与待确认事项"}</h2><p class="section-intro">${brief ? "以下编号表示报告建议的讨论顺序，不是开发任务的硬依赖；“先补材料”可立即开展。" : "这个历史报告没有单独的拍板清单。以下按原报告顺序展示解释、影响和建议，没有补造场景、已定规则或讨论优先级。"}</p>${agenda.length ? `<div class="table-scroll" role="region" tabindex="0" aria-label="讨论事项一览"><table class="agenda-table"><thead><tr><th>${brief ? "讨论阶段" : "原报告顺序"}</th><th>需要协调的事项</th><th>影响 / 讨论理由</th></tr></thead><tbody>${agenda.map((item, index) => `<tr><th scope="row">${String(index + 1).padStart(2, "0")} · ${brief ? escapeHTML(STAGES[item.discussionStage]) : "分析发现"}</th><td><a href="#decision-${index + 1}">${escapeHTML(item.title || "待确认事项")}</a></td><td>${escapeHTML(item.reason || "原报告未说明排序理由。")}</td></tr>`).join("")}</tbody></table></div>` : '<p>本报告没有列出交叉发现；请继续查看待确认问题和材料覆盖，不能据此认定不存在冲突。</p>'}</section>`;
      html += '<section aria-label="逐项讨论内容">';
      const usedFindings = new Set();
      agenda.forEach((item, index) => {
        const linkedFindings = strings(item.findingIds).map(id => findingMap.get(id)).filter(Boolean);
        linkedFindings.forEach(finding => usedFindings.add(finding.id));
        html += `<article class="decision" id="decision-${index + 1}"><div class="decision-heading"><span class="number">${String(index + 1).padStart(2, "0")}</span><div><p class="stage">${brief ? `${escapeHTML(STAGES[item.discussionStage])} · 建议讨论顺序` : "沿用原报告结论"}</p><h3>${escapeHTML(item.title || "待确认事项")}</h3></div><a class="back" href="#agenda">返回清单 ↑</a></div><p class="related">涉及需求：${refs(item.requirementIds) || "原报告未关联具体需求"}</p>`;
        if (item.fallback) {
          html += findingContent(item.fallback);
          const relatedQuestions = records(report.questions).filter(question => strings(question.requirementIds).some(id => strings(item.requirementIds).includes(id)));
          if (relatedQuestions.length) html += `<div class="decide"><h4>相关待确认问题</h4>${bullets(relatedQuestions.map(question => question.question))}</div>`;
        } else {
          if (item.scenario) html += `<div class="scenario"><strong>具体场景</strong><p class="copy">${escapeHTML(item.scenario)}</p></div>`;
          if (records(item.knownFacts).length) html += `<div class="known"><h4>已核对的规则与现状</h4>${records(item.knownFacts).map(fact => `<div><p class="copy">${escapeHTML(fact.text)}</p>${evidence(fact.evidence, "查看这条陈述的依据")}</div>`).join("")}</div>`;
          if (strings(item.decisions).length) html += `<div class="decide"><h4>还需要拍板</h4>${bullets(item.decisions)}</div>`;
          if (item.proposal) html += `<p class="proposal"><strong>建议方案 · 待确认</strong>${escapeHTML(item.proposal)}</p>`;
          if (item.deliverable) html += `<p class="deliver"><strong>拍完应留下什么：</strong>${escapeHTML(item.deliverable)}</p>`;
          if (linkedFindings.length) html += `<details class="evidence"><summary>查看原分析及技术依据（${linkedFindings.length} 项）</summary><div>${linkedFindings.map(finding => `<div class="compact"><h4>${escapeHTML(finding.title)}</h4>${findingContent(finding)}</div>`).join("")}</div></details>`;
        }
        html += "</article>";
      });
      const remainingFindings = records(report.findings).filter(finding => !usedFindings.has(finding.id));
      if (remainingFindings.length) html += `<details class="compact"><summary>拍板清单之外的原分析发现（${remainingFindings.length}）</summary><div>${remainingFindings.map(finding => `<article><h3>${escapeHTML(finding.title)}</h3><p class="related">${refs(finding.requirementIds)}</p>${findingContent(finding)}</article>`).join("")}</div></details>`;
      html += "</section>";
      html += '<section id="delivery"><p class="section-label">02 / 规则确认后如何推进</p><h2>协调顺序与实施边界</h2>';
      const steps = records(brief?.deliverySteps);
      if (steps.length) html += `<ol class="sequence">${steps.map(step => `<li><strong>${escapeHTML(step.title)}</strong><p class="copy">${escapeHTML(step.description)}</p>${strings(step.agendaIds).filter(id => agendaMap.has(id)).map(id => `<a href="#${agendaMap.get(id)}">${escapeHTML(agenda.find(item => item.id === id)?.title || "相关议题")}</a>`).join(" · ")}</li>`).join("")}</ol>`;
      else html += '<p class="subtle">本报告未提供独立推进步骤；以下保留原依赖建议，不据此新增前置任务。</p>';
      const dependencies = records(report.dependencies);
      if (dependencies.length) html += `<details class="compact"><summary>查看原依赖关系（${dependencies.length}）</summary><div>${dependencies.map(dependency => `<article class="requirement-review"><p>${ref(dependency.prerequisiteId, false)} → ${ref(dependency.dependentId, false)}</p><p class="subtle">${dependency.strength === "hard" && dependency.certainty === "confirmed" ? "已确认硬依赖" : dependency.strength === "hard" ? "待核实的硬依赖声明" : "建议协调顺序"} · ${escapeHTML(CERTAINTY[dependency.certainty] || "依据待确认")}</p><p>${escapeHTML(dependency.reason)}</p>${evidence(dependency.evidence)}</article>`).join("")}</div></details>`;
      if (strings(report.cycleIds).length) html += `<p class="warning">存在循环依赖，需要先确认：${refs(report.cycleIds, false)}</p>`;
      if (strings(report.blockedIds).length) html += `<p class="warning">受循环依赖影响的后续需求：${refs(report.blockedIds, false)}</p>`;
      if (list(report.executionBatches).length) html += `<details class="compact"><summary>查看按已确认硬依赖整理的批次</summary><div><p class="subtle">同批次仅表示没有已确认的先后依赖，不代表可以跳过待决规则、共享代码协调或资源安排。</p><ol>${list(report.executionBatches).map(batch => `<li>${refs(batch, false)}</li>`).join("")}</ol></div></details>`;
      if (records(report.questions).length) html += `<details class="compact"><summary>查看报告中的全部待确认问题（${records(report.questions).length}）</summary><div><ul>${records(report.questions).map(question => `<li><p>${escapeHTML(question.question)}</p><p class="related">${refs(question.requirementIds, false)}</p></li>`).join("")}</ul></div></details>`;
      html += "</section>";
    }
      html += `<section id="priorities"><p class="section-label">${report ? "03" : "01"} / 保留原始优先级</p><h2>各项需求的原值与分析建议</h2><p class="section-intro">原优先级不改写。建议紧急度来自本次报告，下面保持需求快照顺序，不能把 P00、P1.5 等未定义标签自行换算为开发顺序。</p><div class="table-scroll" role="region" tabindex="0" aria-label="需求原优先级与建议"><table class="coverage-table"><thead><tr><th>需求 / PRD</th><th>原优先级</th><th>建议紧急度与理由</th></tr></thead><tbody>${requirements.map(requirement => {
        const priority = priorityMap.get(requirement.id), mapped = requirementMap.get(requirement.id);
        return `<tr id="${mapped.anchor}"><th scope="row">${externalLink(requirement.prdUrl, requirement.title || "未命名需求")}</th><td>${escapeHTML(sourcePriority(requirement))}</td><td>${priority ? `<strong>${escapeHTML(URGENCY[priority.urgency] || "待确认")}</strong><p>${escapeHTML(priority.reason)}</p>` : "本报告未提供建议"}</td></tr>`;
      }).join("")}</tbody></table></div>`;
      if (records(report?.requirementReviews).length) html += `<details class="compact"><summary>查看逐项需求审阅（${records(report.requirementReviews).length}）</summary><div>${records(report.requirementReviews).map(review => `<article class="requirement-review"><h3>${ref(review.requirementId, false)}</h3><p class="subtle">${escapeHTML(({ sufficient: "材料足够", partial: "材料部分可用", insufficient: "材料不足" })[review.materialSufficiency] || "材料待核实")}</p><p class="copy">${escapeHTML(review.summary)}</p>${review.conditions ? `<p><strong>适用条件：</strong>${escapeHTML(review.conditions)}</p>` : ""}${evidence(review.evidence)}</article>`).join("")}</div></details>`;
      html += "</section>";
    html += `<section id="scope"><p class="section-label">${report ? "04" : "02"} / 覆盖与限制</p><h2>结论依据哪些材料</h2><div class="coverage-stats"><span><strong>${total}</strong>项本地版本需求</span><span><strong>${number(coverage.requirementsWithReadPrd)} / ${total}</strong>项有已读 PRD</span><span><strong>${number(coverage.readDocuments)} / ${number(coverage.totalDocuments)}</strong>份独立文档已读取</span></div><p class="subtle">范围来自分析时本地已导入的来源，不代表远端表格的全部需求。PRD 使用读取快照；读取后远端是否更新未再次检查。</p>`;
    if (missing.length) html += `<p class="warning">缺少 PRD：${refs(missing, false)}</p>`;
    const documentName = id => documentMap.get(id)?.title || id;
    if (failed.length) html += `<p class="error-note">读取失败：${escapeHTML(failed.map(documentName).join("、"))}</p>`;
    if (partial.length) html += `<p class="warning">材料读取不完整：${escapeHTML(partial.map(documentName).join("、"))}</p>`;
    if (documents.length) html += `<details class="compact"><summary>查看逐份文档及附件缺口（${documents.length}）</summary><div><ul class="document-list">${documents.map(document => `<li><strong>${externalLink(document.url, document.title || "PRD 文档")}</strong><p class="subtle">${document.readAt ? `读取于 ${escapeHTML(formatTime(document.readAt))}` : "没有成功读取时间"} · ${document.coverage === "complete" ? "正文完整读取" : "正文覆盖需核实"}</p>${document.error ? `<p class="error-note">${escapeHTML(errorText(document.error))}</p>` : ""}${strings(document.missingSections).length ? `<p>缺失章节：${escapeHTML(strings(document.missingSections).join("、"))}</p>` : ""}${strings(document.missingAttachments).length ? `<p class="warning">未读取附件：${escapeHTML(strings(document.missingAttachments).join("、"))}</p>` : ""}</li>`).join("")}</ul></div></details>`;
    if (strings(report?.limitations).length) html += `<div class="warning"><strong>本次分析的限制</strong>${bullets(report.limitations)}</div>`;
    const sources = list(scope.sources).map(source => typeof source === "string" ? source : text(source?.name || source?.id)).filter(Boolean);
    html += `<details class="compact"><summary>查看快照和代码参考范围</summary><div><dl class="scope-meta"><dt>分析记录</dt><dd>${escapeHTML(run.runId)}</dd><dt>需求来源</dt><dd>${escapeHTML(sources.join("、") || "未记录")}</dd><dt>代码分支</dt><dd>${escapeHTML(code.branch || "未记录")}</dd><dt>代码提交</dt><dd>${escapeHTML(code.commit || "未记录")}</dd><dt>工作区</dt><dd>${code.dirty === true ? "包含本地未提交修改，不是纯净提交快照" : code.dirty === false ? "读取时没有未提交修改" : "未核实"}</dd><dt>引用核对</dt><dd>${code.evidenceFileCount !== undefined ? `${number(code.evidenceFileCount)} 个代码文件` : "未记录文件数"}</dd></dl><p class="subtle">代码引用不代表逐文件审计整个仓库，也不代表编译、Unity、设备或线上行为已经验证。</p></div></details></section></main><footer class="foot"><div class="wrap">${escapeHTML(title)} · 本页只呈现分析快照；建议及讨论顺序尚未写回任务。</div></footer>`;
    return html;
  }

  function downloadHTML(run, options = {}, css = "") {
    const title = `${text(options.projectName) || text(run?.projectId)} ${versionName(run?.version)} · 需求交叉与拍板清单`;
    return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"><title>${escapeHTML(title)}</title><style>${text(css).replace(/</g, "\\3c ")}</style></head><body>${renderReport(run, options)}</body></html>`;
  }

  function downloadFilename(run, projectName) {
    const base = `${text(projectName) || text(run?.projectId) || "项目"}-${versionName(run?.version)}-需求交叉与拍板清单`;
    return `${base.replace(/[<>:"/\\|?*\u0000-\u001f]/g, "_").slice(0, 150)}.html`;
  }

  function createPageController(fetcher, scope, onChange = () => {}) {
    const model = { scope, projectName: scope.projectId, run: null, loading: false, error: "", loaded: false };
    let token = "", contextLoaded = false, sequence = 0, disposed = false;
    async function get(path, authenticated = false) {
      const response = await fetcher(path, { method: "GET", cache: "no-store", credentials: "same-origin", headers: authenticated ? { "X-Requirement-Flow-Token": token } : {} });
      let body;
      try { body = await response.json(); } catch (_) { throw new Error("分析服务没有返回有效数据，请刷新或检查本机服务。"); }
      if (!response.ok || body?.ok === false) throw new Error(errorText(body?.error || `读取失败（${response.status}）`));
      return body;
    }
    async function refresh() {
      if (disposed || model.loading) return;
      const requestSequence = ++sequence;
      model.loading = true; model.error = ""; onChange();
      try {
        if (!contextLoaded) {
          const context = await get("/api/task-manager/context");
          if (disposed || requestSequence !== sequence) return;
          const project = records(context?.projects).find(item => item.id === scope.projectId);
          if (!project || !text(context?.token)) throw new Error("本地尚未配置该项目，或控制令牌不可用。请返回我的版本任务。");
          token = context.token; model.projectName = text(project.name) || scope.projectId; contextLoaded = true;
        }
        const response = await get(analysisURL(scope), true);
        if (disposed || requestSequence !== sequence) return;
        if (!response || !Object.prototype.hasOwnProperty.call(response, "analysis")) throw new Error("分析服务返回不完整，已保留原报告。");
        const run = response.analysis;
        if (run && (run.projectId !== scope.projectId || text(run.version) !== scope.version || !run.runId || (scope.runId && run.runId !== scope.runId))) throw new Error("返回的分析与链接中的项目、版本或快照不一致，已保留原报告。");
        if (!run && scope.runId) throw new Error("指定分析快照不存在或不可读取，未切换为其他报告。");
        model.run = run || null; model.loaded = true;
      } catch (error) {
        if (!disposed && requestSequence === sequence) model.error = errorText(error);
      } finally {
        if (!disposed && requestSequence === sequence) { model.loading = false; onChange(); }
      }
      return model.run;
    }
    return { model, refresh, dispose() { disposed = true; ++sequence; token = ""; } };
  }

  function mount(win) {
    const doc = win.document, $ = id => doc.getElementById(id);
    let scope;
    try { scope = parseScope(win.location.href); } catch (error) {
      $("page-error").textContent = errorText(error); $("page-error").hidden = false;
      $("page-status").textContent = "报告链接不可用。"; $("report-root").setAttribute("aria-busy", "false");
      $("refresh-report").disabled = true; return null;
    }
    $("back-manager").href = managerHref(scope);
    let lastMarkup = "", downloading = false, cssText = "";
    const controller = createPageController(win.fetch.bind(win), scope, render);
    function render() {
      const model = controller.model;
      $("page-error").hidden = !model.error; $("page-error").textContent = model.error ? `${model.run ? "读取未成功，当前保留上次快照。" : ""}${model.error}` : "";
      $("page-status").textContent = model.loading ? "正在读取分析快照…" : model.loaded ? scope.runId ? "正在查看指定分析快照。刷新只重新读取这份记录。" : "正在查看这个版本最近的分析记录。刷新只读取已有结果。" : "尚未成功读取报告。";
      $("refresh-report").disabled = model.loading; $("refresh-report").textContent = model.loading ? "正在刷新…" : "刷新报告";
      $("download-report").disabled = downloading || !model.run?.report; $("print-report").disabled = !model.run?.report;
      $("report-root").setAttribute("aria-busy", String(model.loading));
      if (!model.loaded && !model.run) return;
      const markup = renderReport(model.run, { projectName: model.projectName });
      if (markup !== lastMarkup) {
        const opened = [...$("report-root").querySelectorAll("details")].map(detail => detail.open);
        $("report-root").innerHTML = markup; lastMarkup = markup;
        $("report-root").querySelectorAll("details").forEach((detail, index) => { if (opened[index]) detail.open = true; });
      }
      doc.title = `${model.projectName} ${versionName(scope.version)} · 需求交叉与拍板清单`;
    }
    $("refresh-report").addEventListener("click", () => controller.refresh());
    $("print-report").addEventListener("click", () => { if (controller.model.run?.report) win.print(); });
    $("download-report").addEventListener("click", async () => {
      if (downloading || !controller.model.run?.report) return;
      downloading = true; render();
      const { run, projectName, error } = controller.model;
      try {
        if (!cssText) {
          const response = await win.fetch("/task-manager-analysis.css", { method: "GET", credentials: "same-origin", cache: "no-cache" });
          if (!response.ok) throw new Error("无法读取报告样式，下载未完成，请重试。");
          cssText = await response.text();
        }
        const blob = new win.Blob([downloadHTML(run, { projectName, readError: error }, cssText)], { type: "text/html;charset=utf-8" });
        const url = win.URL.createObjectURL(blob), link = doc.createElement("a");
        link.href = url; link.download = downloadFilename(run, projectName);
        doc.body.appendChild(link); link.click(); link.remove();
        win.setTimeout(() => win.URL.revokeObjectURL(url), 1000);
      } catch (error) { controller.model.error = errorText(error); }
      finally { downloading = false; render(); }
    });
    win.addEventListener("pagehide", () => controller.dispose());
    controller.refresh();
    return controller;
  }

  return { parseScope, managerHref, analysisURL, safeExternalURL, escapeHTML, usableBrief, renderReport, downloadHTML, downloadFilename, createPageController, mount };
});
