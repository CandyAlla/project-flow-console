(function (root, factory) {
  "use strict";
  const exported = factory();
  if (typeof module === "object" && module.exports) module.exports = exported;
  if (root && root.document) {
    root.PersonalTaskManager = exported;
    root.document.addEventListener("DOMContentLoaded", () => exported.mount(root));
  }
})(typeof window !== "undefined" ? window : null, function () {
  "use strict";

  const UNASSIGNED = "__unassigned__";
  const STAGES = { input: "需求输入", discuss: "讨论澄清", plan: "方案确认", worktree: "准备执行", execute: "开发中", verify: "待验收", commit: "待提交", bugfix: "问题修复", knowledge: "经验整理" };
  const PROGRESS = {
    not_started: { label: "未开始", tone: "neutral", next: "安排开发", attention: true },
    needs_confirmation: { label: "待确认", tone: "orange", next: "确认需求与方案", attention: true },
    in_progress: { label: "开发中", tone: "blue", next: "继续开发" },
    partial: { label: "部分实现", tone: "orange", next: "补齐剩余实现", attention: true },
    implemented: { label: "已实现待核对", tone: "blue", next: "核对实现与合入范围", attention: true },
    pending_merge: { label: "待合入版本", tone: "blue", next: "合入目标版本", attention: true },
    merged: { label: "已合入待验证", tone: "blue", next: "完成版本回归与验收", attention: true },
    merged_inactive: { label: "已合入未启用", tone: "orange", next: "确认启用安排并验证", attention: true },
    partially_merged: { label: "部分合入", tone: "orange", next: "核对并补齐未合入部分", attention: true },
    not_found: { label: "未发现实现", tone: "orange", next: "确认实现位置或安排开发", attention: true },
    verifying: { label: "验证中", tone: "blue", next: "跟进验证结果" },
    verification_failed: { label: "验证未通过", tone: "red", next: "修复并重新验证", attention: true },
    completed: { label: "已完成", tone: "green", next: "查看完成记录" },
    blocked: { label: "阻塞中", tone: "orange", next: "解决阻塞", attention: true },
    deferred: { label: "暂缓", tone: "neutral", next: "等待重新安排" },
    cancelled: { label: "已取消", tone: "neutral", next: "保留取消记录" },
    needs_check: { label: "待核实", tone: "orange", next: "核对当前实现与验证情况", attention: true },
  };
  const SOURCE_LABELS = { changed: "来源有变化", missing: "来源记录未找到", ambiguous: "来源待确认", ignored: "已保留本地内容" };
  const MAPPING_FIELDS = [
    ["title", "需求名称", ["需求名称", "需求标题", "任务名称", "标题", "文本", "需求", "name", "title"]],
    ["version", "版本", ["所属版本", "版本", "版本号", "version", "release"]],
    ["priority", "优先级", ["优先级", "priority"]],
    ["owner", "负责人", ["对应同学", "负责人", "开发负责人", "责任人", "owner", "assignee"]],
    ["description", "需求说明", ["需求说明", "需求描述", "详细说明", "描述", "说明", "description"]],
    ["prdUrl", "需求文档链接", ["prd", "prd链接", "需求文档", "需求链接", "文档链接", "prdurl"]],
  ];

  function text(value) {
    if (value === null || value === undefined) return "";
    if (Array.isArray(value)) return value.map(text).join("、");
    if (typeof value === "object") return String(value.text || value.name || value.url || "");
    return String(value);
  }

  function escapeHTML(value) {
    return text(value).replace(/[&<>"']/g, character => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[character]);
  }

  const PEOPLE_STORAGE_PREFIX = "devconductor.manager.people.v1:";
  function personName(value) {
    const name = typeof value === "string" ? value.trim().replace(/^@/, "").trim() : "";
    if (!name || name.length > 80 || /[,，、;；/|\x00-\x1f\x7f]/.test(name)) throw new Error("请填写一位人员的飞书姓名（最多 80 个字符）。");
    return name;
  }

  function ownerMatches(owner, person) {
    if (!person) return true;
    const name = text(person).trim().toLowerCase();
    return text(owner).split(/[,，、;；/|\r\n]/).some(part => part.trim().replace(/^@/, "").trim().toLowerCase() === name);
  }

  function createPeopleStore(getStorage) {
    const key = projectId => PEOPLE_STORAGE_PREFIX + encodeURIComponent(projectId);
    function load(projectId) {
      try {
        const stored = JSON.parse(getStorage()?.getItem(key(projectId)) || "null");
        if (stored && Array.isArray(stored.names) && stored.names.length && stored.names.length <= 100) {
          const names = stored.names.map(personName);
          if (new Set(names.map(name => name.toLowerCase())).size !== names.length) throw new Error("duplicate");
          return { names, selected: stored.selected === "" || names.includes(stored.selected) ? stored.selected : names[0] };
        }
      } catch (_) { /* Missing or unreadable browser preferences use the initial person. */ }
      return { names: ["张岚"], selected: "张岚" };
    }
    function save(projectId, value) {
      if (!projectId) throw new Error("请先选择项目。");
      try {
        const storage = getStorage();
        if (!storage) throw new Error("Storage unavailable");
        storage.setItem(key(projectId), JSON.stringify(value));
      } catch (_) { throw new Error("浏览器无法保存人员设置，请允许此站点使用本地存储后重试。"); }
      return value;
    }
    function add(projectId, value) {
      const name = personName(value), current = load(projectId);
      if (current.names.some(item => item.toLowerCase() === name.toLowerCase())) throw new Error("该人员已存在，请从顶部人员列表中选择。");
      if (current.names.length >= 100) throw new Error("当前项目最多可添加 100 位人员。");
      return save(projectId, { names: [...current.names, name], selected: name });
    }
    function select(projectId, name) {
      const current = load(projectId);
      if (name !== "" && !current.names.includes(name)) throw new Error("该人员尚未添加，请重新选择。");
      return save(projectId, { ...current, selected: name });
    }
    return { load, add, select };
  }

  function safeExternalURL(value) {
    try {
      const raw = text(value).trim();
      const markdown = /^\[[^\]]*\]\((https?:\/\/[^\s]+)\)$/.exec(raw);
      const url = new URL(markdown ? markdown[1] : raw);
      return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password ? url.href : "";
    } catch (_) { return ""; }
  }

  const SHARE_LABELS = { proposed: "待核对关系", partial: "部分覆盖", confirmed: "已确认共同实现", stale: "依据已变化", revoked: "已撤销" };
  const HANDOFF_LABELS = { mine: "我能处理", external: "等待外部", automatic: "自动处理中", exception: "异常" };
  const PLATFORM_NAMES = { android: "Android", ios: "iOS", manual: "人工" };
  const platformLabel = id => PLATFORM_NAMES[id] || text(id);
  const sha = value => text(value).slice(0, 10);

  function deliveryHref(project, row) {
    const shared = row.sharedDelivery;
    const task = row.binding?.taskId || (shared && ["partial", "confirmed"].includes(shared.status) ? shared.taskId : "");
    return "/delivery?" + new URLSearchParams({project, task, version: row.version || "", requirement: row.id});
  }

  function deliveryFacts(row) {
    const delivery = row.delivery || {}, code = delivery.candidate || {};
    const events = delivery.release?.platforms || [];
    const flags = {yes: "是", no: "否", unknown: "未知"};
    const verification = events.map(r => platformLabel(r.platform) + " " +
      (r.device?.failures?.length ? "有失败" : r.packageTested ? "实装包已测" :
        r.device?.passed ? "设备通过，包待核" : r.device?.runId ? "待核对" : "待测"));
    const publication = events.flatMap(r => (r.releases || []).map(e =>
      platformLabel(r.platform) + " · " + e.channel + "  发布 " + (flags[e.published] || "未知") +
      " · 启用 " + (flags[e.enabled] || "未知") + (Number.isFinite(e.rollout) ? " · " + e.rollout + "%" : "")));
    return {
      version: code.head ? [code.branch, sha(code.head)].join(" · ") : "分支待核",
      candidate: code.commit ? (code.registered ? "已登记 " : "未登记 ") + sha(code.commit) :
        row.binding?.taskId || row.sharedDelivery ? "提交待核" : "未直接关联",
      included: code.included === true ? "版本历史已包含" : code.included === false ? "版本历史未包含" : "合入未知",
      verification, publication, issues: code.issues || [],
    };
  }

  function deliveryCells(row) {
    const facts = deliveryFacts(row), shared = row.sharedDelivery;
    const lines = values => values.map(v => '<span class="row-note">' + escapeHTML(v) + '</span>').join("");
    const ref = shared && shared.status !== "revoked" ? SHARE_LABELS[shared.status] : "";
    return '<td class="delivery-cell">' + lines([ref, facts.version, facts.candidate, facts.included].filter(Boolean)) +
      (row.deliveryError || facts.issues[0] ? '<span class="row-note sync-warning">' + escapeHTML(row.deliveryError || facts.issues[0]) + '</span>' : "") +
      '</td><td class="delivery-cell">' + lines([...facts.verification, ...(facts.publication.length ? facts.publication : ["发布与开关未知"])]) + '</td>';
  }

  function deliveryActions(row, project, busy) {
    if (!row.deliveryEnabled || !row.id) return "";
    return '<div class="delivery-actions"><a class="small-link" href="' + escapeHTML(deliveryHref(project, row)) + '">' +
      (row.binding || row.sharedDelivery?.status === "confirmed" ? "核对交付" : "接入已有成果") +
      '</a>' + (row.version && (!row.binding || row.sharedDelivery) ?
        '<button type="button" class="quiet small" data-share="' + escapeHTML(row.id) + '"' + (busy ? " disabled" : "") + '>共同交付</button>' : "") + '</div>';
  }

  function deliveryDetail(row, project, busy, status) {
    if (!row.deliveryEnabled) return "";
    const s = row.sharedDelivery, facts = deliveryFacts(row);
    const fields = [["版本代码", facts.version], ["任务代码", facts.candidate], ["合入", facts.included],
      ["真机", facts.verification.join("、") || "未核对"], ["发布回执", facts.publication.join("、") || "未知"]];
    if (status?.handoff) fields.unshift(["当前负责人", status.handoff.owner], ["下一步", status.next],
      ["待核对", status.risks.join(" · ")]);
    if (s) fields.push(["共同交付", SHARE_LABELS[s.status]], ["任务 ID", s.taskId], ["范围", s.scope],
      ["剩余工作", s.gaps], ["关联规则", s.ruleIds?.join("、")], ["平台", s.platforms?.map(platformLabel).join("、")],
      ["用例序号", s.cases?.map(i => i + 1).join("、")], ["材料摘要", s.materialVersions?.map(sha).join(" · ")],
      ["经办记录", [s.actor, formatTime(s.at), s.evidence].join(" · ")], ["需核对", s.reason]);
    return '<section class="detail-section delivery-detail"><h3>版本交付依据</h3><dl class="detail-meta">' +
      fields.filter(([,v]) => v).map(([k,v]) => '<dt>' + escapeHTML(k) + '</dt><dd>' + escapeHTML(v) + '</dd>').join("") +
      '</dl><p class="muted small-copy">合入仅核对本地提交历史。发布和开关来自导入记录。</p>' +
      (row.deliveryError ? '<p class="inline-error">' + escapeHTML(row.deliveryError) + '</p>' : "") +
      deliveryActions(row, project, busy) + '</section>';
  }

  function changedDelivery(board, local) {
    if (!board || !local) return false;
    if (board.updatedAt && board.updatedAt !== local.updatedAt || board.stage && board.stage !== local.stage) return true;
    // Git can move without touching task.json. Avoid reusing a receipt
    // fetched for a different revision even when both timestamps match.
    const saved = board.deliveryStatus, live = local.deliveryStatus;
    if (!saved || !live) return false;
    if (saved.registered !== live.registered || saved.commit && live.commit && saved.commit !== live.commit) return true;
    return ["taskHead", "checkoutHead", "head"].some(field => live[field] && saved[field] !== live[field]);
  }

  function attachDelivery(model, project, version, data, error = "") {
    if (model.projectId !== project || model.selectedVersion !== version) return;
    if (data && (data.projectId && data.projectId !== project || data.version && data.version !== version)) {
      data = null; error = "版本清单与当前项目或版本不一致";
    }
    if (data?.revision != null && model.state.revision != null && data.revision !== model.state.revision) {
      data = null; error = "需求关联已变化，请刷新后核对交付清单。";
    }
    const tasks = new Map((data?.tasks || []).filter(t => (!t.projectId || t.projectId === project) &&
      (!t.version || t.version === version)).map(t => [t.id, t]));
    const rows = new Map((data?.requirements || []).filter(r => (!r.projectId || r.projectId === project) &&
      versionKey(r) === version).map(r => [r.id, r]));
    for (const row of model.state.requirements) {
      if (versionKey(row) !== version) continue;
      row.deliveryEnabled = true;
      const latest = rows.get(row.id)?.sharedDelivery;
      if (latest && latest.revision === row.sharedDelivery?.revision) row.sharedDelivery = latest;
      else if (row.sharedDelivery && row.sharedDelivery.status !== "revoked")
        row.sharedDelivery = {...row.sharedDelivery, status:"stale", accepted:false};
      const related = row.sharedDelivery && ["confirmed","partial"].includes(row.sharedDelivery.status);
      row.delivery = tasks.get(row.binding?.taskId || (related && row.sharedDelivery.taskId)) || null;
      row.deliveryError = error || (!row.delivery && row.binding?.taskId ? "未能核对版本代码和回执" : "");
      if (changedDelivery(row.delivery, model.entries?.get?.(row.binding?.taskId)?.task)) {
        row.delivery = null;
        row.deliveryError = "执行任务或分支已变化，请刷新交付依据。";
      }
    }
  }

  function shareEvidence(view, source, prior) {
    const picked = prior?.basis === view.basis ? prior : {};
    const boxes = (kind, rows, checked = []) => rows.map(([value, label]) =>
      '<label><input type="checkbox" name="' + kind + '" value="' + escapeHTML(value) + '"' +
      (checked.includes(value) ? " checked" : "") + '>' + escapeHTML(label) + '</label>').join("") ||
      '<p class="muted small-copy">无可核对记录</p>';
    const facts = deliveryFacts({delivery:{candidate:view.candidate}});
    return '<p class="small-copy">来源需求 ' + escapeHTML(source.title) + ' · ' + prdLink(source) + '</p>' +
      '<p class="small-copy">' + escapeHTML(source.description) + '</p><p class="small-copy">任务 ' + escapeHTML(view.taskId) +
      ' · ' + escapeHTML(facts.version + " · " + facts.candidate + " · " + facts.included) +
      '</p><p class="small-copy">两份本地材料摘要 ' + escapeHTML(view.materialVersions.map(sha).join(" · ")) + '</p>' +
      (view.overlapHints?.length ? '<p class="small-copy">已有交叉线索 · ' + escapeHTML(view.overlapHints.join("、")) +
        '。请逐项核对两份需求的实际范围。</p>' : "") +
      (facts.issues.length ? '<p class="source-notice">' + escapeHTML(facts.issues.join("、")) + '</p>' : "") +
      (!view.ready ? '<p class="source-notice">还需核对规则、独立审查、提交及版本分支。当前可保存待确认关系。</p>' : "") +
      '<fieldset><legend>共同实现的规则</legend>' + boxes("rules",view.rules.map(r=>[r.id, r.id+" · "+r.statement]),picked.ruleIds) +
      '</fieldset><fieldset><legend>适用平台</legend>' + boxes("platforms",view.platforms.map(p=>[p,platformLabel(p)]),picked.platforms) +
      '</fieldset><fieldset><legend>必测用例</legend>' + boxes("cases",view.cases.map(c=>[c.index,(c.index+1)+" · "+c.title+" · "+c.ruleIds.join("、")]),picked.cases) +
      '</fieldset>' + (view.history?.length ? '<details><summary>查看历次确认与撤销</summary>' + view.history.map(h=>'<p class="small-copy">' +
        escapeHTML([formatTime(h.at), h.actor, h.action==="accept" ? "核验验收" : SHARE_LABELS[h.status], h.scope, h.evidence].join(" · ")) +
        '</p>').join("") + '</details>' : "");
  }

  function taskHref(projectId, taskId) {
    if (!projectId || !taskId) return "";
    return `/?project=${encodeURIComponent(projectId)}&task=${encodeURIComponent(taskId)}`;
  }

  function newTaskHref(projectId, requirementId) {
    if (!projectId || !requirementId) return "";
    return `/?project=${encodeURIComponent(projectId)}&newRequirement=${encodeURIComponent(requirementId)}`;
  }

  function createTaskNavigator(win, onBindingUpdated = () => {}, options = {}) {
    let channel = null, opening = false, openedWindow = null;
    const pending = new Map();
    try { channel = new win.BroadcastChannel("dev-conductor-task-navigation-v1"); } catch (_) { /* Ordinary links remain available. */ }
    if (channel) channel.onmessage = ({ data }) => {
      if (data?.type === "binding-updated") {
        // Notifications are hints only; the controller reads trusted local state.
        Promise.resolve().then(() => onBindingUpdated(data)).catch(() => {});
        return;
      }
      const request = pending.get(data?.requestId);
      if (!request) return;
      if (data.type === "available" && request.peers) request.peers.set(data.tabId, data);
      if (data.type === "opened" && request.finish && data.tabId === request.tabId) request.finish(data);
    };
    async function navigate(projectId, targetId, isNew = false) {
      if (opening) throw new Error("正在定位任务，请稍候。");
      const href = isNew ? newTaskHref(projectId, targetId) : taskHref(projectId, targetId);
      if (!href) throw new Error(isNew ? "需求链接不完整，请重新读取需求。" : "任务链接不完整，请检查关联。");
      opening = true;
      try {
        // A window created by this page can be focused during the click gesture.
        if (openedWindow && !openedWindow.closed) openedWindow.focus();
        const requestId = `${Date.now()}-${Math.random().toString(36).slice(2)}`;
        const peers = new Map();
        if (channel) {
          pending.set(requestId, { peers });
          channel.postMessage({ type: "discover", requestId, href });
          await new Promise(resolve => win.setTimeout(resolve, 350));
          pending.delete(requestId);
        }
        const matches = peer => peer.projectId === projectId && (isNew ? peer.requirementId === targetId : peer.taskId === targetId);
        const peer = [...peers.values()].filter(peer => !isNew || typeof peer.requirementId === "string").sort((a, b) =>
          Number(matches(b)) - Number(matches(a))
          || Number(b.projectId === projectId) - Number(a.projectId === projectId)
          || Number(b.lastActive || 0) - Number(a.lastActive || 0))[0];
        if (!peer) {
          // Keep a single reusable window when no existing task page responds.
          if (openedWindow && !openedWindow.closed) openedWindow.location.href = href;
          else openedWindow = win.open(href, "dev-conductor-execution");
          if (!openedWindow) throw new Error("浏览器阻止了任务页，请允许此站点打开标签页后重试。");
          openedWindow.focus();
          return { reused: false, focused: true };
        }
        const nativeFocus = options.nativeFocusEnabled?.() === true;
        const result = await new Promise((resolve, reject) => {
          const timer = win.setTimeout(() => {
            pending.delete(requestId);
            reject(new Error("已有任务页尚未确认打开结果，请切回原标签页检查后重试。"));
          }, 15000);
          pending.set(requestId, { tabId: peer.tabId, finish: value => {
            win.clearTimeout(timer); pending.delete(requestId); resolve(value);
          } });
          channel.postMessage({ type: "open", requestId, tabId: peer.tabId, href, ...(nativeFocus ? { nativeFocus: true } : {}) });
        });
        if (result.error) throw new Error(result.error);
        if (nativeFocus && result.focused !== true) {
          if (!result.focusUrl) return { reused: true, focused: false, focusError: result.focusError || "原任务页版本较旧，请刷新原任务页后重试自动切换前台。" };
          try {
            if (typeof options.focusExisting !== "function") throw new Error("本机浏览器控制尚未就绪，请刷新管理页后重试。");
            const focused = await options.focusExisting(projectId, result.focusUrl);
            if (focused?.focused !== true) throw new Error("本机浏览器未确认前台切换，请手动切换到原任务标签页。");
            return { reused: true, focused: true };
          } catch (error) {
            return { reused: true, focused: false, focusError: error.message || "本机浏览器控制失败，请手动切换到原任务标签页。" };
          }
        }
        return { reused: true, focused: result.focused === true };
      } finally { opening = false; }
    }
    return {
      open: (projectId, taskId) => navigate(projectId, taskId),
      openNew: (projectId, requirementId) => navigate(projectId, requirementId, true),
      close: () => channel?.close(),
    };
  }

  function taskAPI(mode, projectId, taskId) {
    const base = mode === "hub" ? `/api/projects/${encodeURIComponent(projectId)}/tasks` : "/api/tasks";
    return taskId ? `${base}/${encodeURIComponent(taskId)}` : base;
  }

  function formatTime(value, withSeconds = false) {
    if (!value) return "尚未更新";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "时间未知" : date.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: withSeconds ? "2-digit" : undefined, hour12: false });
  }

  function versionKey(requirement) { return text(requirement.version).trim() || UNASSIGNED; }
  function versionName(key) { return key === UNASSIGNED ? "未归属版本" : key; }

  function updatedVersion(versions, selectedVersion, requirements) {
    const available = new Set(requirements.map(versionKey));
    const candidates = [...new Set((versions || []).map(value => text(value).trim()).filter(value => value && available.has(value)))];
    const numeric = candidates.filter(value => /^\d+(?:\.\d+)*$/.test(value));
    if (numeric.length) return numeric.sort((left, right) => {
      const a = left.split(".").map(Number), b = right.split(".").map(Number);
      for (let i = 0; i < Math.max(a.length, b.length); i++) {
        if ((a[i] || 0) !== (b[i] || 0)) return (b[i] || 0) - (a[i] || 0);
      }
      return Number(right === selectedVersion) - Number(left === selectedVersion);
    })[0];
    return candidates.includes(selectedVersion) ? selectedVersion : candidates.length === 1 ? candidates[0] : selectedVersion;
  }

  function normalizeState(response, projectId) {
    const state = response.state || response;
    return {
      projectId,
      revision: state.revision,
      sources: Array.isArray(state.sources) ? state.sources : [],
      requirements: (Array.isArray(state.requirements) ? state.requirements : []).filter(item => !item.projectId || item.projectId === projectId),
      pendingChanges: Array.isArray(state.pendingChanges) ? state.pendingChanges : [],
      versionPrefs: state.versionPrefs && typeof state.versionPrefs === "object" ? state.versionPrefs : {},
    };
  }

  function suggestMapping(fields) {
    const normalized = (fields || []).map(field => ({ key: field.key, name: text(field.name).toLowerCase().replace(/[\s_\-（）()]/g, "") }));
    const mapping = {};
    for (const [key, , names] of MAPPING_FIELDS) {
      const match = names.map(name => normalized.find(field => field.name === name)).find(Boolean);
      mapping[key] = match ? match.key : "";
    }
    return mapping;
  }

  function sourceSettingsError(mapping, options) {
    if (!mapping.title) return "请选择需求名称字段。";
    if (options.ownerFilter && !mapping.owner) return "使用负责人筛选时，请先选择负责人字段。";
    return "";
  }

  function taskSummarySignature(summary) {
    // The existing service timestamps changes to the second. Include its live
    // workflow fields so a same-second transition cannot reuse old acceptance.
    return JSON.stringify([
      summary.id, summary.updatedAt, summary.stage, summary.maxStageIndex,
      summary.activeJob, summary.jobState, summary.executionPhase,
      summary.sourceReadStatus, summary.state, summary.archivedAt, summary.committed,
    ]);
  }

  function taskStatus(task, handoff = task.deliveryStatus) {
    const stage = text(task.stage);
    const execution = task.execution || {};
    const verification = task.verification || {};
    const accepted = verification.approved === true;
    const acceptance = accepted ? "已验收" : verification.approved === false ? (stage === "verify" || task.bugfix?.status === "verify" ? "待验收" : "未验收") : "验收未记录";
    const result = { progress: STAGES[stage] || "阶段未知", tone: "blue", acceptance, accepted, attention: false, next: "查看任务", blocked: false, reason: "" };
    if (handoff?.progress && handoff.next) {
      const risks = [...new Set([...(handoff.preflight?.blockers || []), ...(handoff.risks || [])].filter(Boolean))];
      const attention = handoff.category === "mine" || handoff.category === "exception";
      if (handoff.hold && accepted) Object.assign(result, {accepted:false, acceptance:"已有批准，当前依据待核对"});
      return { ...result, handoff, risks, progress:handoff.progress, next:handoff.next, attention,
        tone: handoff.category === "exception" ? "red" : attention ? "orange" : handoff.category === "idle" ? "neutral" : "blue",
        blocked: handoff.category === "exception", reason: text(risks[0]) };
    }
    if (task.archivedAt) return { ...result, progress: "已归档", tone: "neutral", next: "查看归档任务" };
    if (task.activeJob || ["running", "queued"].includes(execution.status)) {
      return { ...result, progress: task.jobState === "queued" || execution.status === "queued" ? "排队中" : execution.phase === "review" ? "代码审查中" : STAGES[stage] || "运行中", next: "等待执行结果" };
    }
    const blocking = stage === "plan" ? task.plan?.blockingIssues : stage === "discuss" ? task.discussion?.result?.blocking_issues : [];
    if ((Array.isArray(blocking) && blocking.length) || (["execute", "bugfix"].includes(stage) && ["needs_attention", "partial", "error", "interrupted", "blocked"].includes(execution.status))) {
      return { ...result, progress: execution.status === "partial" ? "待继续开发" : "需要处理", tone: "orange", attention: true, blocked: true, next: "查看并处理阻塞", reason: text(blocking?.[0]) || text(execution.error || execution.result?.summary) || "执行尚未完成，请到任务中查看原因。" };
    }
    if (stage === "verify" || task.bugfix?.status === "verify") return { ...result, progress: accepted ? "已验收" : "待验收", tone: accepted ? "green" : "orange", attention: !accepted, next: accepted ? "查看验收记录" : "进行人工验收" };
    if (stage === "bugfix" && task.bugfix?.status === "commit") return { ...result, progress: "待提交", tone: accepted ? "green" : "blue", attention: true, next: "检查并提交修复" };
    if (task.git?.committed) return { ...result, progress: "已提交", tone: accepted ? "green" : "blue", next: accepted ? "查看交付记录" : "核实验收记录" };
    if (stage === "discuss") return { ...result, attention: true, next: "继续讨论与确认" };
    if (stage === "plan") return { ...result, attention: !task.plan?.approved, next: task.plan?.approved ? "继续准备执行" : "确认实施方案" };
    if (stage === "worktree") return { ...result, attention: true, next: "准备执行环境" };
    if (stage === "execute") return { ...result, attention: true, next: "继续执行任务" };
    if (stage === "commit") return { ...result, tone: accepted ? "green" : "blue", attention: true, next: "检查并提交修改" };
    if (stage === "input") return { ...result, attention: true, next: "补充需求材料" };
    return result;
  }

  function executionStatus(requirement, entries, projectId) {
    const base = { progress: "未关联", tone: "neutral", acceptance: "", accepted: false, attention: false, next: "新建或关联任务", blocked: false, reason: "", unlinked: true, repair: false, stale: false, syncError: "" };
    if (!requirement.binding?.taskId) return base;
    if (requirement.binding.projectId !== projectId) return { ...base, unlinked: false, progress: "关联项目不匹配", next: "更换任务关联", attention: true, repair: true };
    const entry = entries instanceof Map ? entries.get(requirement.binding.taskId) : entries?.[requirement.binding.taskId];
    if (entry?.missing) return { ...base, unlinked: false, progress: "执行任务未找到", next: "修复任务关联", attention: true, repair: true, syncError: entry.error || "任务可能已删除，请重新关联。" };
    if (!entry?.task) return { ...base, unlinked: false, progress: entry?.error ? "任务状态不可用" : "正在读取任务", next: entry?.error ? "刷新任务状态" : "等待状态更新", syncError: entry?.error || "", stale: Boolean(entry?.error), attention: Boolean(entry?.error) };
    const board = requirement.delivery;
    const same = board?.id === requirement.binding.taskId && !changedDelivery(board, entry.task);
    const status = taskStatus(entry.task, entry.task.deliveryStatus || (!entry.error && same && board.deliveryStatus));
    if (entry.error && status.handoff) Object.assign(status, {accepted:false, acceptance:"验收状态待核对",
      next:"刷新任务状态", attention:true});
    return { ...base, ...status, unlinked: false, stale: Boolean(entry.error), syncError: entry.error || "" };
  }

  function requirementStatus(requirement, entries, projectId) {
    const execution = executionStatus(requirement, entries, projectId);
    const shared = requirement.sharedDelivery;
    if (shared && shared.status !== "revoked") {
      const valid = shared.status === "confirmed" && shared.accepted === true && !requirement.deliveryError;
      Object.assign(execution, {
        accepted: valid, acceptance: valid ? "本需求已单独核验" : "本需求待核验",
        progress: SHARE_LABELS[shared.status] || "待核对", stale: shared.status === "stale" || Boolean(shared.reason),
        blocked: shared.status === "stale" || execution.blocked, next: shared.reason ||
          (valid ? "查看验收依据" : shared.status === "partial" ? "核对剩余工作" : "核对共同交付"),
        attention: !valid, tone: valid ? "green" : "orange",
      });
    }
    const release = requirement.delivery?.release;
    const task = requirement.delivery;
    const local = entries instanceof Map ? entries.get(requirement.binding?.taskId)?.task : entries?.[requirement.binding?.taskId]?.task;
    const target = task || local;
    if (requirement.deliveryError || changedDelivery(task, local) ||
        (execution.accepted && target?.acceptanceMode === "device_after_commit" &&
        (!release?.platforms?.length || release.platforms.some(p => !p.packageTested) ||
          (target.acceptancePlatforms || []).some(id => !release.platforms.some(p => p.platform === id && p.packageTested))) &&
        (!shared || shared.status === "revoked"))) {
      if (execution.accepted) execution.acceptance = "已有任务批准，版本证据待核";
      execution.accepted = false;
      execution.stale = true;
    }
    const record = requirement.progress, definition = record && Object.hasOwn(PROGRESS, record.status) ? PROGRESS[record.status] : null;
    if (!definition) return execution;
    // A saved note belongs to its original author and time. It must remain
    // editable without replacing live progress, recovery or acceptance.
    if (execution.handoff || requirement.deliveryEnabled && (requirement.binding || shared && shared.status !== "revoked")) {
      return { ...execution, manualSnapshot: definition.label,
        progressNote: text(record.note), progressEvidence: text(record.evidence), progressUpdatedAt: text(record.updatedAt) };
    }
    return { ...execution, progress: definition.label, tone: definition.tone, next: definition.next,
      attention: execution.attention || Boolean(definition.attention), manual: true,
      taskProgress: execution.progress, taskNext: execution.next,
      progressNote: text(record.note), progressEvidence: text(record.evidence), progressUpdatedAt: text(record.updatedAt) };
  }

  function versionGroup(preferences, version) {
    if (version === UNASSIGNED) return "unassigned";
    const group = preferences?.[version];
    return group === "current" || group === "archived" ? group : "planned";
  }

  function deriveView(state, entries, projectId, selectedVersion, filter, search, person = "") {
    const requirements = state.requirements.filter(item => ownerMatches(item.owner, person));
    const versions = [];
    const seen = new Set();
    for (const item of state.requirements) {
      const key = versionKey(item);
      if (!seen.has(key)) { seen.add(key); versions.push(key); }
    }
    for (const key of Object.keys(state.versionPrefs || {})) {
      if (key && !seen.has(key)) { seen.add(key); versions.push(key); }
    }
    const groups = { current: [], planned: [], archived: [], unassigned: [] };
    for (const key of versions) {
      const category = versionGroup(state.versionPrefs, key);
      const items = requirements.filter(item => versionKey(item) === key);
      groups[category].push({ key, name: versionName(key), total: items.length, accepted: items.filter(item => requirementStatus(item, entries, projectId).accepted).length });
    }
    const selected = versions.includes(selectedVersion) ? selectedVersion : groups.current[0]?.key || versions[0] || UNASSIGNED;
    const versionRows = state.requirements.filter(item => versionKey(item) === selected).map(requirement => ({ requirement, status: requirementStatus(requirement, entries, projectId) }));
    const rows = versionRows.filter(row => ownerMatches(row.requirement.owner, person));
    const counts = { total: rows.length, accepted: rows.filter(row => row.status.accepted).length, attention: rows.filter(row => row.status.attention).length, unlinked: rows.filter(row => row.status.unlinked).length };
    const query = text(search).trim().toLowerCase();
    const visible = rows.filter(row => (filter !== "stale" || row.status.stale) && (filter !== "blocked" || row.status.blocked) && (filter !== "accepted" || row.status.accepted) && (filter !== "attention" || row.status.attention) && (filter !== "unlinked" || row.status.unlinked) && (!text(filter).startsWith("progress:") || row.status.progress === filter.slice(9)) && (!query || [row.requirement.title, row.requirement.description, row.requirement.priority, row.requirement.owner, row.status.progress, row.status.manualSnapshot, row.status.progressNote].map(text).join(" ").toLowerCase().includes(query)));
    return { groups, selected, rows, counts, visible, versionRows };
  }

  async function mapLimit(items, limit, callback) {
    const results = new Array(items.length);
    let cursor = 0;
    async function worker() {
      while (cursor < items.length) {
        const index = cursor++;
        results[index] = await callback(items[index], index);
      }
    }
    await Promise.all(Array.from({ length: Math.min(Math.max(1, limit), items.length) }, worker));
    return results;
  }

  function createHTTP(fetcher, getToken) {
    return async function request(path, options = {}) {
      const headers = { Accept: "application/json" };
      if (!options.unauthenticated) headers["X-Requirement-Flow-Token"] = getToken();
      if (options.body !== undefined) headers["Content-Type"] = "application/json";
      const response = await fetcher(path, { method: options.method || "GET", headers, credentials: "same-origin", cache: "no-store", ...(options.body !== undefined ? { body: JSON.stringify(options.body) } : {}) });
      let payload;
      try { payload = await response.json(); } catch (_) { throw new Error("服务没有返回可读取的数据，请检查本机服务是否在线。"); }
      if (!response.ok || payload.ok === false) {
        const error = new Error(text(payload.error?.message || payload.error || payload.message) || `请求失败（${response.status}）`);
        error.status = response.status;
        throw error;
      }
      return payload;
    };
  }

  function createController(request, onChange = () => {}, now = () => new Date().toISOString()) {
    const model = {
      context: { projects: [], mode: "single", token: "" }, projectId: "", generation: 0,
      state: normalizeState({}, ""), entries: new Map(), taskSummaries: [], selectedVersion: "", selectedRequirement: "", filter: "all", search: "",
      loading: true, busy: false, updatingSources: false, refreshingState: false, refreshingTasks: false, error: "", notice: "", stateError: "", taskError: "", lastTaskRefresh: "", stateSequence: 0, taskSequence: 0,
    };
    let stateRead = null;
    const emit = () => onChange(model);
    const current = (projectId, generation) => model.projectId === projectId && model.generation === generation;
    function applyState(response) {
      model.state = normalizeState(response, model.projectId);
      if (model.context.sharedDelivery) for (const row of model.state.requirements) row.deliveryEnabled = true;
      if (!model.state.requirements.some(item => item.id === model.selectedRequirement)) model.selectedRequirement = "";
    }
    async function initialize(preferredProject, focus = null) {
      try {
        model.context = await request("/api/task-manager/context", { unauthenticated: true });
        const projects = model.context.projects || [];
        const id = projects.find(project => project.id === preferredProject)?.id || model.context.projectId || projects[0]?.id;
        if (id) await selectProject(id, preferredProject === id ? focus : null);
        else { globalThis.AnimalOffice?.update({projects:[],rows:[]}); model.loading = false; emit(); }
      } catch (error) { globalThis.AnimalOffice?.fail(); model.loading = false; model.error = error.message; emit(); }
    }
    async function selectProject(projectId, focus = null) {
      if (model.busy) return;
      if (!(model.context.projects || []).some(project => project.id === projectId)) return;
      globalThis.AnimalOffice?.loading({projects:model.context.projects, projectId});
      model.projectId = projectId;
      const generation = ++model.generation;
      model.state = normalizeState({}, projectId);
      model.entries = new Map(); model.taskSummaries = []; model.lastTaskRefresh = "";
      model.selectedVersion = ""; model.selectedRequirement = ""; model.filter = "all"; model.search = "";
      model.loading = true; model.error = ""; model.notice = ""; model.stateError = ""; model.taskError = ""; model.refreshingState = false; model.refreshingTasks = false;
      emit();
      const sequence = ++model.stateSequence;
      try {
        const result = await request(`/api/task-manager/state?project=${encodeURIComponent(projectId)}`);
        if (!current(projectId, generation) || sequence !== model.stateSequence) return;
        applyState(result);
        const target = focus && model.state.requirements.find(row => row.id === focus.requirement);
        model.selectedVersion = focus?.version || target?.version || "";
        model.loading = false; emit();
        await refreshTasks(true);
      } catch (error) {
        if (current(projectId, generation) && sequence === model.stateSequence) {
          globalThis.AnimalOffice?.fail(); model.loading = false; model.error = error.message; emit();
        }
      }
    }
    async function refreshState(force = false) {
      if (!model.projectId || model.loading || model.busy) return;
      const projectId = model.projectId, generation = model.generation;
      if (!force && stateRead?.projectId === projectId && stateRead.generation === generation && stateRead.sequence === model.stateSequence) return stateRead.promise;
      const sequence = ++model.stateSequence;
      const operation = { projectId, generation, sequence, promise: null };
      stateRead = operation;
      model.refreshingState = true; emit();
      const isCurrent = () => current(projectId, generation) && sequence === model.stateSequence && !model.busy;
      operation.promise = (async () => {
        let refreshTaskStatus = false;
        try {
          const result = await request(`/api/task-manager/state?project=${encodeURIComponent(projectId)}`);
          if (!isCurrent()) return;
          const state = result.state || result;
          if (!Array.isArray(state.requirements) || !Array.isArray(state.sources)) throw new Error("本地需求列表返回不完整，保留上次状态，请稍后重试。");
          const bindings = value => JSON.stringify(value.requirements.map(item => [item.id, item.binding?.projectId || "", item.binding?.taskId || ""]));
          const previous = bindings(model.state);
          applyState(result);
          if (previous !== bindings(model.state)) { ++model.taskSequence; model.refreshingTasks = false; }
          model.stateError = ""; refreshTaskStatus = true; emit();
        } catch (error) {
          if (!isCurrent()) return;
          model.stateError = `本地需求状态更新失败：${error.message}`;
          refreshTaskStatus = true; emit();
        } finally {
          if (refreshTaskStatus && isCurrent()) await refreshTasks();
          if (stateRead === operation) {
            stateRead = null;
            if (current(projectId, generation)) { model.refreshingState = false; emit(); }
          }
        }
      })();
      return operation.promise;
    }
    async function refreshTasks(force = false) {
      if (!model.projectId || model.loading || model.refreshingTasks) return;
      const projectId = model.projectId, generation = model.generation, sequence = ++model.taskSequence;
      model.refreshingTasks = true; emit();
      try {
        const local = model.context.staticTaskState === true;
        const response = await request(local ? "/api/task-manager/tasks?project=" + encodeURIComponent(projectId)
          : taskAPI(model.context.mode, projectId));
        if (!current(projectId, generation) || sequence !== model.taskSequence) return;
        if (local && response.projectId !== projectId) throw new Error("任务快照不属于当前项目。");
        if (!Array.isArray(response.tasks)) throw new Error("任务列表返回不完整，保留上次状态，请稍后重试。");
        model.taskSummaries = response.tasks;
        globalThis.AnimalOffice?.update({projectId, projects:model.context.projects, rows:response.tasks,
          partial:!!response.unreadable?.length, ttl:45000});
        const summaryMap = new Map(model.taskSummaries.map(task => [task.id, task]));
        const ids = [...new Set(model.state.requirements.filter(item => item.binding?.projectId === projectId && item.binding?.taskId).map(item => item.binding.taskId))];
        const previousEntries = model.entries;
        const updated = await mapLimit(ids, 4, async taskId => {
          if (!current(projectId, generation)) return [taskId, null];
          const previous = previousEntries.get(taskId);
          const summary = summaryMap.get(taskId);
          if (local && response.unreadable?.includes(taskId)) {
            return [taskId, { error: "本地任务记录暂不可读，状态待核对。", missing: false }];
          }
          // This endpoint returns the complete list, including archived tasks.
          // Missing detail IDs produce HTTP 400 on the existing service, so use
          // the successful full list as the authoritative existence check.
          if (!summary) return [taskId, { ...previous, error: "当前项目中已找不到这个执行任务，请更换任务关联。", missing: true }];
          const summarySignature = taskSummarySignature(summary);
          if (local) return [taskId, {task:summary, summarySignature, fetchedAt:now(), error:"", missing:false}];
          // Bug-fix verification and commit share the same summary stage and
          // can change within one timestamp second. Read that detail each poll.
          if (!force && summary.stage !== "bugfix" && previous?.task && !previous.error && previous.summarySignature === summarySignature && Date.parse(now()) - Date.parse(previous.fetchedAt) < 60000) return [taskId, previous];
          try {
            const detail = await request(taskAPI(model.context.mode, projectId, taskId));
            if (!detail.task || detail.task.id !== taskId) throw new Error("任务详情与关联 ID 不一致，请重新读取。");
            return [taskId, { task: detail.task, summarySignature, fetchedAt: now(), error: "", missing: false }];
          } catch (error) {
            return [taskId, { ...previous, error: error.message, missing: error.status === 404 }];
          }
        });
        if (!current(projectId, generation) || sequence !== model.taskSequence) return;
        model.entries = new Map(updated.filter(([, value]) => value));
        const failures = updated.filter(([, value]) => value?.error).length;
        model.taskError = failures ? `${failures} 个执行任务状态暂时不可用；有缓存的任务保留上次状态。` : "";
        model.lastTaskRefresh = now();
      } catch (error) {
        if (current(projectId, generation) && sequence === model.taskSequence) {
          globalThis.AnimalOffice?.fail();
          model.taskError = error.message;
          model.entries = new Map([...model.entries].map(([id, entry]) => [id, { ...entry, error: error.message }]));
        }
      } finally {
        if (current(projectId, generation) && sequence === model.taskSequence) { model.refreshingTasks = false; emit(); }
      }
    }
    async function mutate(path, body) {
      if (model.busy) throw new Error("上一个操作仍在处理，请稍候。");
      const projectId = model.projectId, generation = model.generation;
      ++model.stateSequence;
      model.busy = true; model.error = ""; model.notice = ""; emit();
      try {
        const result = await request(path, { method: "POST", body: { projectId, ...body } });
        if (current(projectId, generation)) { ++model.stateSequence; applyState(result); emit(); }
        return result;
      } catch (error) {
        if (current(projectId, generation)) {
          model.error = error.message;
          if (error.status === 409) {
            try {
              const latest = await request(`/api/task-manager/state?project=${encodeURIComponent(projectId)}`);
              if (current(projectId, generation)) { applyState(latest); model.error = "列表已被更新，已读取最新数据。请检查后重试本次操作。"; }
            } catch (_) { /* Preserve both the visible data and the original error. */ }
          }
        }
        throw error;
      } finally {
        model.busy = false;
        emit();
      }
    }
    function bindingCandidates(query = "") {
      const search = text(query).trim().toLowerCase();
      const boundTaskIds = new Set(model.state.requirements
        .filter(requirement => requirement.binding?.projectId === model.projectId)
        .map(requirement => requirement.binding.taskId));
      return model.taskSummaries.filter(task =>
        !task.archivedAt && task.state !== "archived" && !boundTaskIds.has(task.id)
        && (!search || `${text(task.title)} ${text(task.id)}`.toLowerCase().includes(search)));
    }
    async function bind(requirementId, taskId) {
      if (taskId && !bindingCandidates().some(task => task.id === taskId)) throw new Error("请选择当前项目中未归档且未绑定的任务。");
      await mutate("/api/task-manager/bind", { requirementId, projectId: model.projectId, taskId, revision: model.state.revision });
      await refreshTasks(true);
    }
    async function updateSources() {
      if (model.busy || model.loading || !model.projectId || !model.state.sources.length) return;
      const projectId = model.projectId, generation = model.generation;
      const sources = [...model.state.sources], versions = [];
      const automaticVersions = [];
      let versionDiscoverySources = 0;
      const summary = { added: 0, updated: 0, retained: 0, pending: 0, succeeded: 0, failures: [] };
      ++model.stateSequence;
      model.busy = true; model.updatingSources = true; model.error = ""; model.notice = ""; emit();
      try {
        for (const source of sources) {
          if (!current(projectId, generation)) return;
          try {
            const result = await request("/api/task-manager/source/update", { method: "POST", body: { projectId, sourceId: source.id, revision: model.state.revision } });
            if (!current(projectId, generation)) return;
            applyState(result);
            const counts = result.updateSummary || {};
            for (const key of ["added", "updated", "retained"]) summary[key] += Number(counts[key]) || 0;
            versions.push(...(Array.isArray(counts.versions) ? counts.versions : []));
            if (counts.versionSync?.mode === "newer_versions") {
              versionDiscoverySources++;
              // Schema options may have no matching requirements. Only report
              // versions actually read and saved by this source update.
              automaticVersions.push(...(Array.isArray(counts.versions) ? counts.versions : []));
            }
            summary.succeeded++;
            emit();
          } catch (error) {
            if (!current(projectId, generation)) return;
            const message = /未知.*(?:接口|路由)|unknown.*(?:route|endpoint)/i.test(error.message)
              ? "一键更新接口尚未加载，请等后台任务结束后重启本机服务，再刷新管理页重试。"
              : error.message;
            summary.failures.push({ sourceId: source.id, name: source.name || source.id, error: message });
            // A conflict or lost response can mean the stored revision advanced.
            // Read back before processing the next source; never replay old edits.
            try {
              const latest = await request(`/api/task-manager/state?project=${encodeURIComponent(projectId)}`);
              if (!current(projectId, generation)) return;
              applyState(latest); emit();
            } catch (_) { /* Retain the last confirmed state and report this source. */ }
          }
        }
        if (!current(projectId, generation)) return;
        if (summary.succeeded) {
          model.selectedVersion = updatedVersion(versions, model.selectedVersion, model.state.requirements);
          model.selectedRequirement = ""; model.filter = "all"; model.search = "";
        }
        summary.pending = model.state.pendingChanges.length;
        // Supersede an older polling request, so this click completes with a
        // task refresh made after the latest source state has been applied.
        ++model.taskSequence; model.refreshingTasks = false;
        await refreshTasks(true);
        if (!current(projectId, generation)) return;
        const counts = `新增 ${summary.added} 条，更新 ${summary.updated} 条，保留 ${summary.retained} 条，待确认 ${summary.pending} 条。`;
        const latestAutomaticVersion = updatedVersion(automaticVersions, "", model.state.requirements);
        const versionResult = versionDiscoverySources ? ` 已检查 ${versionDiscoverySources} 个来源的新版本；${latestAutomaticVersion ? `本次同步的最新版本为 ${latestAutomaticVersion}` : "当前没有符合条件的需求"}。` : "";
        const completion = `飞书需求更新${summary.failures.length ? `：${summary.succeeded} 个来源成功，${summary.failures.length} 个来源失败` : "完成"}。${counts}${versionResult}`;
        if (summary.failures.length) model.error = `${completion} ${summary.failures.map(failure => `${failure.name}：${failure.error}`).join("；")}`;
        else model.notice = completion;
        return summary;
      } finally {
        if (current(projectId, generation)) { model.busy = false; model.updatingSources = false; emit(); }
      }
    }
    return { model, initialize, selectProject, refreshState, refreshTasks, mutate, updateSources, bindingCandidates, bind, emit, request };
  }

  function externalLink(url, label, title = "") {
    const safe = safeExternalURL(url);
    return safe ? `<a href="${escapeHTML(safe)}" target="_blank" rel="noopener noreferrer"${title ? ` title="${escapeHTML(title)}"` : ""}>${escapeHTML(label)} ↗</a>` : "";
  }

  function prdLink(requirement) {
    const title = text(requirement.prdTitle).trim() || "查看文档";
    return externalLink(requirement.prdUrl, title, title);
  }

  function newTaskLink(requirement, projectId, busy, className = "") {
    if (requirement.binding?.taskId || (requirement.sharedDelivery && requirement.sharedDelivery.status !== "revoked")) return "";
    const href = newTaskHref(projectId, requirement.id);
    if (!href) return "";
    return busy
      ? `<span class="button-link ${className} disabled" aria-disabled="true">新建任务</span>`
      : `<a class="button-link ${className}" href="${escapeHTML(href)}" data-new-task="${escapeHTML(requirement.id)}" target="_blank" rel="noopener">新建任务</a>`;
  }

  function createDirectorController(request, onChange, supportsQueueUpdate) {
    const entries = new Map();
    let current = null;
    function setScope(projectId, version) {
      const key = JSON.stringify([projectId, version]);
      if (current?.key === key || (!projectId && !current)) return false;
      if (!projectId) { current = null; return true; }
      if (!entries.has(key)) entries.set(key, { key, projectId, version, snapshot: null, items: new Map(), drafts: new Map(), reading: false, pending: null, sequence: 0, error: "", feedback: "" });
      current = entries.get(key);
      return true;
    }
    async function fetchSnapshot(target, action, body) {
      const { projectId, version } = target;
      const response = action
        ? await request(`/api/task-manager/director/${action}`, { method: "POST", body: { projectId, version, ...body } })
        : await request(`/api/task-manager/director?projectId=${encodeURIComponent(projectId)}&version=${encodeURIComponent(version)}`);
      if (response?.projectId !== projectId || response.version !== version || !Array.isArray(response.items)
          || typeof response.enabled !== "boolean" || typeof response.autoEnroll !== "boolean") {
        throw new Error("总监队列返回的版本或状态不完整，请重新读取。");
      }
      return response;
    }
    function acceptSnapshot(target, response) {
      target.snapshot = response;
      target.items = new Map(response.items.map(item => [item.requirementId, item]));
      let unavailable = 0;
      for (const [id, selected] of target.drafts) {
        const item = target.items.get(id);
        if (!item || (item.selected && !selected && item.canDeselect === false)) {
          target.drafts.delete(id);
          unavailable++;
        } else if (item.selected === selected) target.drafts.delete(id);
      }
      if (unavailable) target.feedback = `${unavailable} 项已被总监接手或已移出本版本，无法应用原选择。`;
    }
    function stage(requirementId, selected) {
      const target = current;
      const item = target?.items.get(requirementId);
      if (!item || target.pending || (item.selected && !item.canDeselect)) return;
      if (selected === item.selected) target.drafts.delete(requirementId);
      else target.drafts.set(requirementId, selected);
      target.error = ""; target.feedback = "";
      onChange();
    }
    async function perform(action = "", body = {}) {
      const target = current;
      if (!target || target.pending || (!action && target.reading) || (action && !target.snapshot)) return false;
      const seq = ++target.sequence;
      target.pending = action ? { action, ...body } : null;
      target.reading = !action;
      if (action) { target.error = ""; target.feedback = ""; onChange(); }
      const updating = action === "queue";
      let confirmed = 0;
      try {
        if (updating && body.changes.length && !supportsQueueUpdate()) {
          // An already-running service can save each edit through its existing single-item endpoint.
          for (const change of body.changes) {
            if (!target.drafts.has(change.requirementId)) continue;
            acceptSnapshot(target, await fetchSnapshot(target, "select", change));
            if (target.items.get(change.requirementId)?.selected === change.selected) confirmed++;
          }
        } else {
          const readOnly = updating && !body.changes.length;
          const response = await fetchSnapshot(target, readOnly ? "" : action, body);
          if (seq !== target.sequence) return false;
          acceptSnapshot(target, response);
        }
        if (updating && !target.feedback) {
          if (target.drafts.size) target.feedback = "队列中还有待更新的选择，请核对后重试。";
          else target.feedback = body.changes.length ? "队列已更新。" : "已同步当前队列。";
        }
        target.error = "";
        return true;
      } catch (error) {
        if (seq !== target.sequence) return false;
        if (updating && body.changes.length) {
          // A failed reply can follow a committed change or a worker taking the item.
          try {
            acceptSnapshot(target, await fetchSnapshot(target));
            confirmed = body.changes.filter(change => target.items.get(change.requirementId)?.selected === change.selected).length;
            if (confirmed === body.changes.length) {
              target.feedback = "已确认队列与本次勾选一致。";
              return true;
            }
          } catch (_) { /* Retain unconfirmed choices for retry. */ }
        }
        const reason = error.message || "无法更新总监队列。";
        target.error = confirmed ? `已确认更新 ${confirmed} 项。 ${reason}` : reason;
        return false;
      } finally {
        if (seq === target.sequence) {
          target.reading = false; target.pending = null;
          if (target === current) onChange();
        }
      }
    }
    function updateQueue() {
      if (!current?.snapshot || (!current.snapshot.enabled && !current.drafts.size)) return false;
      const changes = Array.from(current.drafts, ([requirementId, selected]) => ({ requirementId, selected }));
      return perform("queue", { changes });
    }
    return { setScope, current: () => current, refresh: () => perform(), settings: body => perform("settings", body), select: (requirementId, selected) => perform("select", { requirementId, selected }), stage, updateQueue };
  }

  const DIRECTOR_STATES = {
    queued: ["排队中", "neutral", "等待总监派发"], preparing: ["准备执行", "blue", "准备执行环境"],
    running: ["执行中", "blue", "等待执行结果"], review: ["审查中", "blue", "等待独立审查"],
    repair: ["返工中", "orange", "修复后重新审查"], waiting: ["等待中", "orange", "等待执行条件就绪"],
    blocked: ["受阻", "orange", "核对阻塞原因"], completed: ["已完成", "green", "查看验收结果"],
    archived_unverified: ["已归档 · 验收依据未齐", "neutral", "查看归档任务的审查与验收记录"],
  };

  const LEGACY_ANALYSIS_REASON = "正在核对版本需求的依赖与代码交叉。";
  const legacyAnalysisWait = item => item.selected && item.status === "waiting" && item.reason === LEGACY_ANALYSIS_REASON;

  function needsLegacyAnalysis(snapshot, context) {
    return Boolean(snapshot?.enabled && context.directorAnalysisProgress !== true
      && !Object.hasOwn(snapshot, "analysisProgress") && snapshot.items.some(legacyAnalysisWait));
  }

  function waitsForAnalysis(item) {
    return item.selected && item.status === "waiting" && (Object.hasOwn(item, "analysisRunId") ? Boolean(item.analysisRunId) : legacyAnalysisWait(item));
  }

  function analysisStopped(item, snapshot) {
    const run = snapshot.analysisProgress;
    return waitsForAnalysis(item) && item.analysisRunId && item.analysisRunId === run?.runId && ["error", "cancelled"].includes(run.status);
  }

  // Queue reasons can include raw tool errors. Keep connection details off the board.
  function directorReason(value) {
    const message = text(value).trim();
    if (/https?:\/\/|(?:token|password|secret|cookie|api[-_]?key|authorization|bearer|credential|令牌|密码|登录|密钥)|(?:^|\s)(?:git |fatal:|Traceback|\/Users\/|\/private\/)/i.test(message)) {
      return "请在原任务中核对连接或执行错误。";
    }
    return message;
  }

  function directorState(item, snapshot) {
    if (item.deliveryError) return ["任务状态不可读", "orange"];
    if (item.deliveryStatus?.category === "exception") return ["受阻", "red"];
    if (item.deliveryStatus?.hold) return ["等待核对", "orange"];
    if (analysisStopped(item, snapshot)) return ["分析已停止", "orange"];
    if (waitsForAnalysis(item)) {
      if (item.analysisRunId && item.analysisRunId === snapshot.analysisProgress?.runId && snapshot.analysisProgress?.status === "waiting_materials") {
        return ["等待恢复 PRD", "orange"];
      }
      return ["等待版本分析", "blue"];
    }
    return Object.hasOwn(DIRECTOR_STATES, item.status) ? DIRECTOR_STATES[item.status] : ["待同步", "neutral"];
  }

  function waitDuration(minutes) {
    if (minutes < 1) return "不足 1 分钟";
    if (minutes < 60) return minutes + " 分钟";
    return Math.floor(minutes / 60) + " 小时" + (minutes % 60 ? " " + minutes % 60 + " 分钟" : "");
  }

  // Project the entire version before applying person/search filters. Titles are never identifiers.
  function withDirectorWaits(entry, rows) {
    if (!entry?.snapshot || entry.error) return entry;
    const requirements = new Map(rows.map(({ requirement }) => [requirement.id, requirement]));
    const waits = new Map(), affected = new Map(), now = Date.now();
    for (const item of entry.items.values()) {
      if (!item.selected || item.status !== "waiting" || item.deliveryError || item.deliveryStatus?.hold) continue;
      const since = item.waitSince || item.updatedAt;
      const elapsed = typeof since === "string" ? Math.floor((now - Date.parse(since)) / 60000) : NaN;
      const wait = { minutes: elapsed >= 0 ? elapsed : null };
      waits.set(item.requirementId, wait);
      const key = item.waitForRequirementId;
      if (!key || key === item.requirementId || waitsForAnalysis(item) || !requirements.has(key)) continue;
      const peer = entry.items.get(key);
      if (!peer) continue;
      if (!affected.has(key)) {
        const requirement = requirements.get(key);
        const [label, tone] = peer.selected ? directorState(peer, entry.snapshot) : ["未入队", "neutral"];
        const binding = requirement.binding;
        const taskId = !peer.deliveryError && (!binding || (binding.projectId === entry.projectId && binding.taskId === peer.taskId)) && peer.taskId;
        const href = taskId ? taskHref(entry.projectId, taskId) : "/manager?" + new URLSearchParams({
          project: entry.projectId, version: entry.version, requirement: key,
        });
        const link = taskId ? `<a class="small-link" href="${escapeHTML(href)}" data-open-task="${escapeHTML(taskId)}">打开前置任务</a>`
          : `<a class="small-link" href="${escapeHTML(href)}" target="_blank" rel="noopener noreferrer">查看前置需求 ↗</a>`;
        const attention = !peer.selected || ["blocked", "archived_unverified"].includes(peer.status) ||
          peer.deliveryError || peer.deliveryStatus?.hold || peer.deliveryStatus?.category === "mine" ||
          tone === "red" || (waitsForAnalysis(peer) && tone === "orange");
        affected.set(key, { title: requirement.title || "未命名需求", label, attention, link, count: 0, longest: 0 });
      }
      wait.peer = affected.get(key);
      wait.peer.count++;
      wait.peer.longest = Math.max(wait.peer.longest, wait.minutes || 0);
    }
    return { ...entry, waits, affected };
  }

  // This threshold is a UI reminder only. Neither time nor an alert releases dependencies.
  const DIRECTOR_WAIT_REMINDER_MINUTES = 30;

  function directorWaitAlerts(entry) {
    if (!entry.snapshot.enabled || entry.error) return "";
    const lines = [];
    for (const peer of entry.affected.values()) {
      if (!peer.attention && peer.longest < DIRECTOR_WAIT_REMINDER_MINUTES) continue;
      const duration = peer.longest ? "，最长已等 " + waitDuration(peer.longest) : "";
      lines.push(`<li><strong>${escapeHTML(peer.title)}</strong> · ${escapeHTML(peer.label)} · ${peer.count} 项直接等待${duration}　${peer.link}</li>`);
    }
    return lines.length ? `<section class="director-wait-alerts" aria-label="前置任务提醒"><strong>前置任务需关注</strong> · 前置待处理或等待满 ${DIRECTOR_WAIT_REMINDER_MINUTES} 分钟时提醒，不改变派发顺序<ul>${lines.join("")}</ul></section>` : "";
  }

  function directorRow(requirement, entry, busy, status) {
    if (!entry) return { checkbox: "", progress: "" };
    const item = entry.items.get(requirement.id);
    const pending = entry.pending?.requirementId === requirement.id;
    const draft = entry.drafts.get(requirement.id);
    const selected = pending ? entry.pending.selected : draft ?? item?.selected;
    const locked = item?.selected && item.canDeselect === false;
    const label = locked ? "已派发，查看任务进度" : draft !== undefined ? "撤销本次勾选修改" : selected ? "从派活队列移出" : "加入派活队列";
    const disabled = busy || !item || entry.pending || locked;
    const checkbox = `<td class="director-select-cell"><input type="checkbox" data-director-select="${escapeHTML(requirement.id)}" title="${label}" aria-label="${label} · ${escapeHTML(requirement.title)}" ${selected ? "checked" : ""} ${disabled ? "disabled" : ""}></td>`;
    if (pending) return { checkbox, progress: '<span class="row-note">正在保存队列选择…</span>' };
    const draftNote = draft === undefined ? "" : `<span class="row-note">${draft ? "待加入队列" : "待移出队列"}</span>`;
    if (!item?.selected) return { checkbox, progress: draftNote };
    const origin = item.origin === "auto" ? '<span class="director-origin">自动入队</span>' : "";
    const [stateLabel, stateTone] = directorState(item, entry.snapshot);
    const fallback = Object.hasOwn(DIRECTOR_STATES, item.status) ? DIRECTOR_STATES[item.status][2] : "等待状态同步";
    const next = directorReason(item.deliveryError || item.reason) ||
      (item.status === "queued" && !entry.snapshot.enabled ? "等待开启托管" : fallback);
    const wait = entry.waits?.get(requirement.id);
    const affected = entry.affected?.get(requirement.id);
    const notes = [];
    const explain = !status.handoff?.hold && (item.status === "waiting" || item.status === "blocked");
    if (explain) notes.push(escapeHTML(next.length > 120 ? next.slice(0, 120) + "…" : next));
    if (wait?.peer) {
      const peer = wait.peer;
      const name = explain && next.slice(0, 120).includes(peer.title) ? "前置任务" : "前置「" + escapeHTML(peer.title) + "」";
      notes.push(`${name} · ${escapeHTML(peer.label)}　${peer.link}`);
    }
    if (affected) notes.push(`${affected.count} 项直接等待此需求`);
    const duration = wait?.minutes != null ? `<span class="director-wait-time">已等 ${waitDuration(wait.minutes)}</span>` : "";
    if (entry.error) notes.unshift("上次队列记录");
    const warning = entry.snapshot.enabled && (wait?.peer?.attention || wait?.minutes >= DIRECTOR_WAIT_REMINDER_MINUTES);
    const progress = `<div class="director-row-status"><span class="badge ${stateTone}">总监 · ${stateLabel}</span>${origin}${duration}${draftNote}
      ${notes.map(note => `<span class="row-note ${warning ? "sync-warning" : ""}">${note}</span>`).join("")}</div>`;
    return { checkbox, progress, next, record: directorReason(item.queueReason) };
  }

  function renderDirectorPanel(entry, busy) {
    const snapshot = entry.snapshot;
    const error = entry.error ? `<p class="inline-error" role="alert">${escapeHTML(entry.error)} <button class="small quiet" type="button" id="director-retry">重新读取</button></p>` : "";
    if (!snapshot) return `<h2>版本总监 · 全版本</h2>${error || '<p class="muted small-copy">正在读取派活队列…</p>'}`;
    const selected = snapshot.items.filter(item => item.selected);
    const counts = [
      [["queued"], "排队"], [["preparing", "running", "review", "repair"], "进行中"],
      [["completed"], "完成"], [["archived_unverified"], "已归档未验收"],
    ].map(([states, label]) => [selected.filter(item => states.includes(item.status)).length, label]);
    counts.push([selected.filter(item => waitsForAnalysis(item) && !analysisStopped(item, snapshot)).length, "等待版本分析"],
      [selected.filter(item => analysisStopped(item, snapshot)).length, "分析已停止"],
      [selected.filter(item => item.status === "waiting" && !waitsForAnalysis(item)).length, "等待条件"],
      [selected.filter(item => item.status === "blocked").length, "受阻"]);
    const summary = counts.filter(([count]) => count).map(([count, label]) => `${label} ${count}`).join(" · ");
    const disabled = entry.pending || busy ? "disabled" : "";
    const ruleLabel = snapshot.autoEnroll ? `自动入队 · ${escapeHTML(snapshot.owner)}` : "自动入队规则";
    const update = snapshot.enabled || entry.drafts.size
      ? `<button type="button" id="director-update" class="primary" ${disabled}>${entry.pending?.action === "queue" ? "正在更新…" : "更新队列"}</button>` : "";
    const policy = entry.drafts.size ? `${snapshot.enabled ? "托管中" : "托管已暂停"}，有 ${entry.drafts.size} 项勾选变更，点击「更新队列」后生效。`
      : snapshot.enabled ? (selected.some(item => analysisStopped(item, snapshot)) ? "托管已开启，版本分析失败，相关需求暂停派发。请恢复分析后继续。" : "托管中，现有队列会继续派发。调整勾选后，点击「更新队列」保存。") : "托管已暂停，可以先选好要派发的需求。";
    return `<div class="director-heading"><div><h2>版本总监 · 全版本</h2><p class="director-summary">${summary || "勾选下方需求加入派活队列"} </p></div>
      <div class="director-actions"><button type="button" id="director-rule" ${disabled}>${ruleLabel}</button>${update}<button type="button" id="director-toggle" class="${snapshot.enabled ? "" : "primary"}" aria-pressed="${snapshot.enabled}" ${disabled}>${snapshot.enabled ? "暂停托管" : "开启托管"}</button></div></div>
      <p class="director-policy" role="status">${policy} 队列操作应用于整个版本，包含其他人员的需求。${entry.feedback ? " " + escapeHTML(entry.feedback) : ""}</p>${error}`;
  }

  function renderDirectorActivity(entry, analysisEntry, context) {
    const snapshot = entry.snapshot;
    if (!snapshot) return "";
    const legacy = needsLegacyAnalysis(snapshot, context);
    let run = snapshot.analysisProgress;
    if (legacy) {
      const record = analysisEntry.run;
      if (record?.projectId === entry.projectId && record.version === entry.version && ANALYSIS_ACTIVE.has(record.status)) {
        run = { ...record.progress, runId: record.runId, status: record.status, phase: record.phase,
          updatedAt: record.updatedAt, createdAt: record.createdAt, modelActivity: record.modelProgress,
          requirementCount: record.coverage?.totalRequirements, failedDocuments: record.coverage?.failedDocumentIds?.length };
      }
    }
    const selected = snapshot.items.filter(item => item.selected);
    const matched = snapshot.enabled && run?.runId && (!run.projectId || run.projectId === entry.projectId)
      && (!run.version || run.version === entry.version) && selected.some(item => legacy ? legacyAnalysisWait(item)
      : item.status === "waiting" && item.analysisRunId === run.runId);
    const syncError = legacy && analysisEntry.error;
    let html = "";
    if (matched) {
      const validCount = value => Number.isSafeInteger(value) && value >= 0;
      const activity = run.modelActivity;
      const stale = entry.error || syncError;
      const stage = ANALYSIS_STATUS[run.status];
      const phase = ANALYSIS_ACTIVE.has(run.status) || run.phase === "interrupted" ? ANALYSIS_PHASE[run.phase] || stage : stage;
      const metadata = [];
      if (validCount(run.requirementCount)) metadata.push(`分析范围 ${run.requirementCount} 项需求`);
      const knownDocuments = validCount(run.completed) && validCount(run.total) && run.completed <= run.total;
      if (knownDocuments && run.total > 0) metadata.push(`已处理 ${run.completed} / ${run.total} 份 PRD`);
      if (validCount(run.failedDocuments) && run.failedDocuments > 0) metadata.push(`${run.failedDocuments} 份读取失败`);
      const reading = run.status === "reading" && run.phase === "reading" && knownDocuments && run.total > 0;
      const details = [];
      if (run.status === "analyzing" && activity) {
        if (run.phase === "analyzing") {
          const activityLabel = { thinking: "等待下一次模型活动", reading_code: "正在读取代码", generating: "模型正在输出" }[activity.phase];
          if (activityLabel) details.push(activityLabel);
        }
        if (validCount(activity.commandCount) && validCount(activity.completedCommandCount)) {
          details.push(`工具已发起 ${activity.commandCount} 次，已结束 ${activity.completedCommandCount} 次`);
        }
      }
      const modelTime = run.status === "analyzing" && run.phase === "analyzing" && activity?.lastActivityAt;
      const timestamp = modelTime || run.updatedAt || run.createdAt;
      if (timestamp) details.push(`${modelTime ? "模型最近活动" : "最近更新"} ${formatTime(timestamp, true)}`);
      if (ANALYSIS_ACTIVE.has(run.status)) details.push("页面每 15 秒自动刷新");
      const link = analysisReportHref(entry.projectId, entry.version, run.runId);
      html = `<section class="director-activity" aria-label="本次版本分析"><div class="director-activity-heading"><h3>${stale ? "上次记录 · " : ""}${escapeHTML(phase || "分析状态待核实")}</h3><a class="small-link" id="director-analysis-link" href="${escapeHTML(link)}" target="_blank" rel="noopener noreferrer">查看本次分析 ↗</a></div>
        ${run.status === "waiting_materials" ? '<button type="button" data-analysis-open>处理 PRD 读取失败</button>' : ""}
        ${metadata.length ? `<p>${metadata.join(" · ")}</p>` : ""}
        ${reading ? `<progress aria-label="PRD 处理进度" max="${run.total}" value="${run.completed}"></progress>` : ""}
        ${details.length ? `<p class="muted">${escapeHTML(details.join(" · "))}</p>` : ""}
        ${run.error ? `<p class="inline-error">${escapeHTML(directorReason(run.error))}</p>` : ""}
        ${["error", "cancelled"].includes(run.status) ? '<button class="quiet small" id="director-analysis-settings" type="button">打开分析设置，可重新分析</button>' : ""}</section>`;
    } else if (snapshot.enabled && selected.some(waitsForAnalysis) && !syncError && !entry.error) {
      const waiting = selected.filter(waitsForAnalysis);
      const lastUpdate = waiting.map(item => item.updatedAt).filter(Boolean).sort().pop();
      html = `<p class="director-policy">${legacy && analysisEntry.loading ? "正在读取本次分析进度…" : "等待本次分析的进度记录。"}${lastUpdate ? ` 上次队列更新 ${escapeHTML(formatTime(lastUpdate, true))}` : ""}</p>`;
    }
    if (syncError) html += `<p class="inline-error">分析进度同步失败 · ${escapeHTML(syncError)}</p>`;
    html += directorWaitAlerts(entry);
    const reasons = new Map();
    for (const item of selected) {
      if (item.status !== "blocked" && item.status !== "waiting") continue;
      if (waitsForAnalysis(item) && (!snapshot.enabled || item.reason === LEGACY_ANALYSIS_REASON
          || (matched && item.analysisRunId === run.runId))) continue;
      const label = item.status === "blocked" ? "受阻" : "等待";
      const reason = `${label} · ${directorReason(item.deliveryError || item.reason) || DIRECTOR_STATES[item.status][2]}`;
      reasons.set(reason, (reasons.get(reason) || 0) + 1);
    }
    if (reasons.size) {
      const lines = [...reasons].map(([reason, count]) => `<li>${count} 项${escapeHTML(reason)}</li>`).join("");
      const list = `<ul class="director-reasons">${lines}</ul>`;
      html += reasons.size > 2 ? `<details class="director-reason-list"><summary id="director-reasons-summary">查看等待和受阻原因（${reasons.size} 种）</summary>${list}</details>` : list;
    }
    return html;
  }

  function progressCell(requirement, status, busy, delivery) {
    const label = HANDOFF_LABELS[status.handoff?.category] ||
      (status.manual ? "手填快照" : requirement.binding ? "执行任务" : "需求清单");
    const parts = delivery ? ['<span class="row-note">' + escapeHTML(label) + '</span>'] : [];
    parts.push('<button type="button" class="progress-button" data-progress="' + escapeHTML(requirement.id) +
      '" title="更新需求进度" ' + (busy ? "disabled" : "") + '><span class="badge ' + escapeHTML(status.tone) +
      '">' + escapeHTML(status.progress) + '</span><span class="progress-edit">编辑</span></button>');
    if (status.acceptance) parts.push('<span class="row-note">' + escapeHTML(status.acceptance) + '</span>');
    if (status.stale) parts.push('<span class="row-note sync-warning">' +
      (status.syncError ? "状态更新失败 · 上次结果" : "版本依据待核对") + '</span>');
    if (status.manualSnapshot) parts.push('<span class="row-note">手填快照 · ' + escapeHTML(status.manualSnapshot) + '</span>');
    if (status.manual || status.manualSnapshot) {
      parts.push('<span class="row-note" title="' + escapeHTML(status.progressNote) + '">' +
        escapeHTML(status.progressNote.slice(0, 100)) + '</span><span class="row-note">记录于 ' +
        escapeHTML(formatTime(status.progressUpdatedAt)) + '</span>');
      if (status.manual) parts.push('<span class="row-note ' + (status.blocked || status.repair ? "sync-warning" : "") +
        '">执行任务：' + escapeHTML(status.taskProgress) + '</span>');
    }
    return parts.join("");
  }

  function nextCell(status, queueRow) {
    if (status.handoff || (!status.manual && (status.repair || status.syncError))) {
      const owner = status.handoff?.owner;
      const record = queueRow.record || queueRow.next;
      const condition = record && record !== status.next && !status.repair && !status.syncError;
      return (owner ? '<span class="row-note">' + escapeHTML(owner) + '</span>' : "") + escapeHTML(status.next) +
        (condition ? '<span class="row-note">托管记录 · ' + escapeHTML(record) + '</span>' : "");
    }
    return escapeHTML(queueRow.next || status.next) + (status.manual && (status.blocked || status.repair) ?
      '<span class="row-note sync-warning">任务仍需：' + escapeHTML(status.taskNext) + '</span>' : "");
  }

  function renderRows(rows, selectedId, projectId, busy, director = null) {
    const delivery = rows.some(row => row.requirement.deliveryEnabled);
    const queueHeader = director ? '<th class="director-select-cell" scope="col">入队</th>' : "";
    return `<div class="table-scroll"><table class="requirements-table"><thead><tr>${queueHeader}<th class="title-cell" scope="col">需求</th><th class="prd-cell" scope="col">PRD</th><th scope="col">优先级</th><th scope="col">当前进度</th>${delivery ? '<th scope="col">本地代码</th><th scope="col">验收与发布</th>' : ""}<th scope="col">下一步</th><th scope="col">操作</th></tr></thead><tbody>${rows.map(({ requirement, status }) => {
      const id = escapeHTML(requirement.id);
      const queueRow = directorRow(requirement, director, busy, status);
      const directorTask = director?.items.get(requirement.id)?.taskId;
      const taskId = !status.repair && (requirement.binding?.taskId || directorTask);
      let action;
      if (taskId) {
        action = `<a class="small-link" href="${escapeHTML(taskHref(projectId, taskId))}" data-open-task="${escapeHTML(taskId)}">打开任务</a>`;
      } else if (requirement.sharedDelivery && requirement.sharedDelivery.status !== "revoked") {
        action = "";
      } else if (queueRow.next && !status.repair) {
        action = `<button type="button" class="quiet small" data-select="${id}">查看需求</button>`;
      } else {
        action = `<div class="row-actions">${status.unlinked ? newTaskLink(requirement, projectId, busy, "small") : ""}<button type="button" class="quiet small" data-bind="${id}" ${busy ? "disabled" : ""}>${status.repair ? "修复关联" : "关联已有任务"}</button></div>`;
      }
      return `<tr class="${requirement.id === selectedId ? "selected" : ""}">${queueRow.checkbox}<td class="title-cell"><button type="button" class="requirement-title" data-select="${id}">${escapeHTML(requirement.title || "未命名需求")}</button>${delivery ? '<span class="row-note">' + escapeHTML(requirement.owner || "负责人未填") + '</span>' : ""}${queueRow.progress}${status.reason ? `<span class="row-note">${escapeHTML(directorReason(status.reason).slice(0, 110))}</span>` : ""}${SOURCE_LABELS[requirement.sourceState] ? `<span class="row-note sync-warning">${escapeHTML(SOURCE_LABELS[requirement.sourceState])}</span>` : ""}</td><td class="prd-cell">${prdLink(requirement) || '<span class="muted">—</span>'}</td><td><span class="priority ${/^(p0|p1|高|紧急)$/i.test(text(requirement.priority).trim()) ? "high" : ""}">${escapeHTML(requirement.priority || "—")}</span></td><td class="progress-cell">${progressCell(requirement, status, busy, delivery)}</td>${delivery ? deliveryCells(requirement) : ""}<td class="next-cell">${nextCell(status, queueRow)}</td><td class="operation-cell">${action}${deliveryActions(requirement,projectId,busy)}</td></tr>`;
    }).join("")}</tbody></table></div>`;
  }

  function renderDetail(requirement, status, entry, projectId, source, busy) {
    const task = entry?.task;
    const execution = executionStatus(requirement, new Map(requirement.binding ? [[requirement.binding.taskId, entry]] : []), projectId);
    const href = requirement.binding && !status.repair ? taskHref(projectId, requirement.binding.taskId) : "";
    return `<div class="detail-heading"><span>需求详情</span><button class="icon-button" type="button" data-close-detail aria-label="关闭需求详情">×</button></div><h2>${escapeHTML(requirement.title || "未命名需求")}</h2><div class="detail-tags"><span class="badge">${escapeHTML(versionName(versionKey(requirement)))}</span>${requirement.priority ? `<span class="badge">${escapeHTML(requirement.priority)}</span>` : ""}</div><dl class="detail-meta"><dt>负责人</dt><dd>${escapeHTML(requirement.owner || "未填写")}</dd><dt>来源</dt><dd>${escapeHTML(source?.name || "飞书需求")}</dd></dl><div class="detail-links">${externalLink(requirement.sourceUrl || source?.url, "飞书原文")}${prdLink(requirement)}</div>${SOURCE_LABELS[requirement.sourceState] ? `<p class="source-notice">${escapeHTML(SOURCE_LABELS[requirement.sourceState])}。来源变化独立确认，已有关联和执行状态保留。</p>` : ""}<section class="detail-section"><h3>需求说明</h3><div class="detail-description">${escapeHTML(requirement.description || "来源中尚未填写需求说明。")}</div></section><section class="detail-section"><h3>当前进度</h3><span class="badge ${escapeHTML(status.tone)}">${escapeHTML(status.progress)}</span>${status.manualSnapshot ? `<p class="muted">手填快照 · ${escapeHTML(status.manualSnapshot)}</p>` : ""}${status.manual || status.manualSnapshot ? `<p class="detail-description">${escapeHTML(status.progressNote || "未填写进度说明")}</p><details class="progress-evidence"><summary>核对依据</summary><div class="detail-description">${escapeHTML(status.progressEvidence || "未填写依据")}</div></details><p class="muted small-copy">记录于 ${escapeHTML(formatTime(status.progressUpdatedAt))}；后续变化需重新核对。</p>` : '<p class="muted small-copy">当前跟随执行任务，可独立记录版本实现和合入进度。</p>'}<button type="button" class="small" data-progress="${escapeHTML(requirement.id)}" ${busy ? "disabled" : ""}>更新进度</button></section>${deliveryDetail(requirement,projectId,busy,status)}<section class="detail-section"><h3>执行任务</h3>${requirement.binding ? `<div class="task-card"><strong>${escapeHTML(task?.title || requirement.binding.taskId)}</strong><span class="muted">${escapeHTML(requirement.binding.taskId)}</span></div><dl class="detail-meta"><dt>开发阶段</dt><dd><span class="badge ${escapeHTML(execution.tone)}">${escapeHTML(execution.progress)}</span></dd><dt>${task?.acceptanceMode === "device_after_commit" ? "真机验收" : "人工验收"}</dt><dd>${escapeHTML(status.acceptance || "尚未读取")}</dd><dt>下一步</dt><dd>${escapeHTML(execution.next)}</dd></dl>${status.reason ? `<p class="source-notice">${escapeHTML(status.reason)}</p>` : ""}${status.syncError ? `<p class="source-notice">状态读取提示：${escapeHTML(status.syncError)}</p>` : ""}` : '<p class="muted small-copy">可新建任务或关联已有任务。关联后会展示任务的开发阶段与验收结果。</p>'}<div class="detail-actions">${newTaskLink(requirement, projectId, busy, "primary")}${href ? `<a class="button-link primary" href="${escapeHTML(href)}" data-open-task="${escapeHTML(requirement.binding.taskId)}">打开执行任务</a>` : ""}<button type="button" class="${status.repair ? "primary" : "quiet"}" data-bind="${escapeHTML(requirement.id)}" ${busy ? "disabled" : ""}>${requirement.binding ? "更换任务关联" : "关联已有任务"}</button>${requirement.binding ? `<button type="button" class="quiet small" data-unbind="${escapeHTML(requirement.id)}" ${busy ? "disabled" : ""}>解除关联</button>` : ""}</div></section><section class="detail-section"><h3>更新时间</h3><dl class="detail-meta"><dt>飞书需求</dt><dd>${escapeHTML(formatTime(source?.refreshedAt || requirement.updatedAt))}</dd><dt>任务状态</dt><dd>${escapeHTML(formatTime(entry?.fetchedAt))}</dd></dl><p class="muted small-copy">已提交、已验收分别记录；本页不据此判断版本已发布。</p></section>`;
  }

  function renderChanges(state, busy) {
    if (!state.pendingChanges.length) return "";
    const labels = { new: "新需求", changed: "内容变更", missing: "记录未找到", ambiguous: "需要确认对应关系" };
    return `<details><summary>飞书来源有 ${state.pendingChanges.length} 项变化待确认</summary><p>确认后更新本地需求。已有任务关联会保留，执行进度独立同步。</p>${state.pendingChanges.map(change => {
      const incoming = change.incoming || {};
      const existing = state.requirements.find(item => item.id === change.requirementId);
      const id = escapeHTML(change.id);
      const fields = ["title", "version", "priority", "owner", "description", "prdUrl"];
      const fieldNames = { title: "需求", version: "版本", priority: "优先级", owner: "负责人", description: "说明", prdUrl: "文档链接" };
      const diff = fields.filter(key => text(incoming[key]) !== text(existing?.[key])).map(key => `<dt>${fieldNames[key]}</dt><dd>${existing ? `${escapeHTML(text(existing[key]) || "（空）")} → ` : ""}${escapeHTML(text(incoming[key]) || "（空）")}</dd>`).join("");
      const candidates = change.candidates || [];
      const canMatch = ["new", "ambiguous"].includes(change.kind) && candidates.length > 0;
      return `<article class="change-card"><span class="badge orange">${escapeHTML(labels[change.kind] || "来源变化")}</span><strong>${escapeHTML(incoming.title || existing?.title || "来源记录")}</strong>${change.kind === "missing" ? '<p>本次读取没有找到这条记录。保留本地需求与任务关联，避免误删仍在执行的工作。</p>' : `<dl class="change-fields">${diff}</dl>`}${canMatch ? '<p>如果这条记录由原需求重新建立，请选择原需求，保留已有执行任务关联。</p>' : ""}<div class="change-actions">${canMatch ? `<select data-change-target="${id}" aria-label="选择对应的本地需求"><option value="">选择已有需求…</option>${candidates.map(candidate => `<option value="${escapeHTML(candidate.id)}">${escapeHTML(candidate.title || candidate.id)}</option>`).join("")}</select>` : ""}${change.kind === "changed" || canMatch ? `<button type="button" class="small primary" data-resolve="${id}" data-action="update" ${busy ? "disabled" : ""}>${canMatch ? "匹配原需求" : "确认更新"}</button>` : ""}${["new", "ambiguous"].includes(change.kind) ? `<button type="button" class="small" data-resolve="${id}" data-action="new" ${busy ? "disabled" : ""}>加入为新需求</button>` : ""}<button type="button" class="small quiet" data-resolve="${id}" data-action="ignore" ${busy ? "disabled" : ""}>${change.kind === "missing" ? "保留本地需求" : "忽略本次变化"}</button></div></article>`;
    }).join("")}</details>`;
  }

  const ANALYSIS_ACTIVE = new Set(["queued", "reading", "analyzing"]);
  const ANALYSIS_STATUS = { waiting_materials: "等待恢复 PRD", queued: "等待分析", reading: "读取资料中", analyzing: "分析需求关系中", completed: "分析完成", partial: "部分材料分析", error: "分析失败", cancelled: "已取消" };
  const ANALYSIS_PHASE = { queued: "等待开始分析", checking_code: "正在核对工作区", reading: "正在读取 PRD", analyzing: "正在核对需求依赖与代码交叉", retry_wait: "模型服务繁忙，等待自动重试", validating: "正在复核分析结果", done: "本次处理已结束", interrupted: "分析已中断", cancelling: "正在取消", cancelled: "已取消", error: "发生错误" };
  const analysisVersion = value => value === UNASSIGNED ? "" : text(value);
  const analysisKey = (projectId, version) => JSON.stringify([projectId, analysisVersion(version)]);
  function analysisReportHref(projectId, version, runId = "") {
    if (!projectId) return "";
    return `/manager/analysis?project=${encodeURIComponent(projectId)}&version=${encodeURIComponent(analysisVersion(version))}${runId ? `&runId=${encodeURIComponent(runId)}` : ""}`;
  }
  const items = value => Array.isArray(value) ? value.filter(item => item !== null && item !== undefined) : [];

  function createAnalysisController(request, onChange = () => {}, timers = { setTimeout, clearTimeout }) {
    const model = { projectId: "", version: "", visible: false, pageVisible: true };
    const entries = new Map();
    let timer = null, timerEpoch = 0;
    const stopPoll = () => { if (timer !== null) timers.clearTimeout(timer); timer = null; ++timerEpoch; };
    const key = () => analysisKey(model.projectId, model.version);
    function entry(scopeKey = key()) {
      if (!entries.has(scopeKey)) entries.set(scopeKey, { run: null, error: "", loading: false, working: false, loaded: false, sequence: 0 });
      return entries.get(scopeKey);
    }
    function syncScope(projectId, version) {
      const normalized = analysisVersion(version);
      if (projectId === model.projectId && normalized === model.version) return false;
      stopPoll(); model.projectId = projectId; model.version = normalized; model.visible = false;
      return true;
    }
    function schedule(scopeKey) {
      stopPoll();
      if (!model.visible || !model.pageVisible || scopeKey !== key() || !ANALYSIS_ACTIVE.has(entry().run?.status) || entry().error) return;
      const epoch = timerEpoch;
      timer = timers.setTimeout(() => { timer = null; if (epoch === timerEpoch && model.visible && scopeKey === key()) refresh(); }, 2000);
    }
    async function perform(action) {
      if (!model.projectId) return;
      const scopeKey = key(), target = entry(scopeKey), projectId = model.projectId, version = model.version;
      if (target.working || (action === "load" && target.loading)) return;
      const materialChoice = ["reread", "table_code"].includes(action);
      if (materialChoice && (target.run?.status !== "waiting_materials" || target.run.stale)) return;
      if (action === "start" && ANALYSIS_ACTIVE.has(target.run?.status)) return;
      if (action === "cancel" && (!target.run?.runId || !ANALYSIS_ACTIVE.has(target.run.status))) return;
      stopPoll();
      const sequence = ++target.sequence;
      target.loading = action === "load"; target.working = action !== "load";
      if (target.working) target.error = "";
      onChange();
      try {
        const response = action === "load"
          ? await request(`/api/task-manager/analysis?project=${encodeURIComponent(projectId)}&version=${encodeURIComponent(version)}`)
          : await request(`/api/task-manager/analysis/${materialChoice ? "materials" : action}`, { method: "POST", body: materialChoice
            ? { projectId, version, runId: target.run.runId, choice: action } : action === "start" ? { projectId, version } : { projectId, runId: target.run.runId } });
        if (sequence !== target.sequence) return;
        if (!response || !Object.prototype.hasOwnProperty.call(response, "analysis")) throw new Error("分析服务返回不完整，请重新读取报告。");
        const run = response.analysis;
        if (run && (run.projectId !== projectId || analysisVersion(run.version) !== version || !run.runId)) throw new Error("分析报告与当前项目或版本不一致，已保留原报告。");
        target.run = run || null; target.loaded = true; target.error = "";
      } catch (error) {
        if (sequence === target.sequence) target.error = error.message || "暂时无法读取分析结果。";
      } finally {
        if (sequence === target.sequence) {
          target.loading = false; target.working = false;
          onChange();
          if (scopeKey === key()) schedule(scopeKey);
        }
      }
      return target.run;
    }
    const refresh = () => perform("load");
    async function open(projectId, version, startIfMissing = true) {
      syncScope(projectId, version); model.visible = true; onChange();
      const scopeKey = key();
      await refresh();
      if (startIfMissing && model.visible && scopeKey === key() && entry().loaded && !entry().run && !entry().error) return perform("start");
      return entry(scopeKey).run;
    }
    function close() { model.visible = false; stopPoll(); onChange(); }
    function setPageVisible(visible) {
      model.pageVisible = visible;
      if (!visible) stopPoll();
      else if (model.visible) return refresh();
    }
    return { model, entry, syncScope, open, close, refresh, start: () => perform("start"), cancel: () => perform("cancel"), recoverMaterials: choice => ["reread", "table_code"].includes(choice) && perform(choice), stopPoll, setPageVisible };
  }

  function analysisStaleReasons(run, requirements) {
    if (!run) return [];
    const reasons = items(run.staleReasons).map(text).filter(Boolean);
    if (run.stale && !reasons.length) reasons.push("分析所用资料已变化，请重新分析。");
    if (Array.isArray(run.requirements)) {
      const snapshot = list => JSON.stringify(list.map(item => ["id", "title", "version", "priority", "owner", "description", "prdUrl", "sourceId", "sourceState"].map(field => text(item?.[field]))).sort((a, b) => a[0].localeCompare(b[0])));
      if (snapshot(run.requirements) !== snapshot(requirements)) reasons.push("当前本地需求范围或内容已变化，请重新分析。");
    }
    if (run.codeContext?.changedDuringAnalysis) reasons.push("代码在分析期间发生变化，代码相关结论需要重新核对。");
    return [...new Set(reasons)];
  }

  function renderAnalysisContent(entry, currentRequirements, options = {}) {
    const run = entry.run;
    const errorMessage = value => text(typeof value === "object" ? value?.message || value?.error || value?.text : value) || "服务返回了未描述的错误，请重试读取或检查服务状态。";
    const error = entry.error ? `<p class="inline-error" role="alert">${escapeHTML(errorMessage(entry.error))}</p>` : "";
    if (!run) return `${error}<p class="loading-note">${entry.loading ? "正在读取这个版本的分析记录…" : entry.working ? "正在启动版本分析…" : "将分析本地已导入的这个版本全部需求、对应 PRD 及当前代码上下文。搜索和列表筛选不会缩小分析范围。"}</p>`;
    const requirements = items(run.requirements), documents = items(run.documents), report = run.report && typeof run.report === "object" ? run.report : null;
    const requirementMap = new Map(requirements.map(item => [item.id, item]));
    const requirementOrder = new Map(requirements.map((item, index) => [item.id, index]));
    const documentMap = new Map(documents.map(item => [item.id, item]));
    const liveIds = new Set(currentRequirements.map(item => item.id));
    const count = value => Number.isFinite(Number(value)) && Number(value) >= 0 ? Number(value) : 0;
    const refs = ids => items(ids).map(id => {
      const label = requirementMap.get(id)?.title || id;
      return liveIds.has(id) ? `<button type="button" class="quiet small analysis-reference" data-analysis-requirement="${escapeHTML(id)}">${escapeHTML(label)}</button>` : `<span class="analysis-reference">${escapeHTML(label)}（快照）</span>`;
    }).join("");
    const certainty = value => ({ confirmed: "有明确依据", inferred: "分析推断", needs_confirmation: "待确认" })[value] || "依据待确认";
    const evidence = values => {
      const records = items(values);
      if (!records.length) return '<p class="muted small-copy">未提供可定位证据，请人工核实。</p>';
      return `<details class="analysis-evidence"><summary>查看依据（${records.length}）</summary>${records.map(item => {
        let source;
        if (item.kind === "document") {
          const document = documentMap.get(item.sourceId);
          source = document ? externalLink(document.url, document.title || "PRD 文档") || escapeHTML(document.title || "PRD 文档（链接不可用）") : "文档来源未匹配";
        } else if (item.kind === "requirement") source = `需求表：${refs([item.sourceId])}`;
        else if (item.kind === "code") source = `<span class="analysis-code-location">${escapeHTML(item.sourceId || "代码文件")}${count(item.lineStart) ? `：第 ${count(item.lineStart)}${count(item.lineEnd) > count(item.lineStart) ? `–${count(item.lineEnd)}` : ""} 行` : ""}</span>`;
        else source = "未知证据类型，请核实来源";
        return `<div class="analysis-evidence-item"><div>${source}</div>${item.quote ? `<blockquote>${escapeHTML(item.quote)}</blockquote>` : '<p class="muted small-copy">没有原文摘录。</p>'}</div>`;
      }).join("")}</details>`;
    };
    const section = (title, body) => `<section class="analysis-section"><h3>${title}</h3>${body}</section>`;
    const coverage = run.coverage || {}, progress = run.progress || {}, stale = analysisStaleReasons(run, currentRequirements);
    const missing = items(coverage.missingPrdRequirementIds), failed = items(coverage.failedDocumentIds), partial = items(coverage.partialDocumentIds);
    const total = coverage.totalRequirements === undefined ? requirements.length : count(coverage.totalRequirements);
    const incomplete = run.status === "partial" || missing.length || failed.length || partial.length || count(coverage.requirementsWithReadPrd) < total;
    const sources = items(run.scope?.sources).map(source => typeof source === "string" ? source : text(source?.name || source?.id)).filter(Boolean);
    const phase = ANALYSIS_PHASE[run.phase] || (/[\u4e00-\u9fff]/.test(text(run.phase)) ? text(run.phase) : "");
    let html = `${error}<div class="analysis-status"><span class="badge ${run.status === "error" ? "red" : ANALYSIS_ACTIVE.has(run.status) ? "blue" : run.status === "completed" ? "green" : "orange"}">${escapeHTML(ANALYSIS_STATUS[run.status] || "状态待核实")}</span><span>${escapeHTML(phase)}</span><span class="muted">更新于 ${escapeHTML(formatTime(run.updatedAt || run.createdAt))}</span></div>`;
    if (run.status === "waiting_materials" && !stale.length) {
      const disabled = entry.working || entry.loading ? " disabled" : "";
      html += `<p>所有已链接的 PRD 均读取失败，分析模型尚未启动。</p><button type="button" data-material-choice="reread"${disabled}>重新读取 PRD</button> <button type="button" data-material-choice="table_code"${disabled}>仅按需求表和代码分析</button>`;
    }
    if (run.materialResolution?.choice === "table_code") html += "<p>本次按用户选择，仅使用需求表和代码分析；缺失的 PRD 仍列入材料覆盖记录。</p>";
    const htmlReport = options.htmlReports === true && report && !ANALYSIS_ACTIVE.has(run.status);
    if (htmlReport) html += `<section class="analysis-reader-entry"><h3>用 HTML 查看结论与拍板清单</h3><p>${escapeHTML(report.decisionBrief?.lead || "按需求交叉、待拍板问题和建议顺序阅读，技术依据可展开查看。")}</p><a class="button-link primary" href="${escapeHTML(analysisReportHref(run.projectId, run.version, run.runId))}" target="_blank" rel="noopener noreferrer">打开 HTML 结论 ↗</a><p class="muted small-copy">查看已有分析，支持下载为 HTML；不会重新启动分析。</p></section>`;
    if (ANALYSIS_ACTIVE.has(run.status)) html += `<p class="analysis-progress" role="status">${count(progress.total) ? `PRD 读取进度 ${Math.min(count(progress.completed), count(progress.total))} / ${count(progress.total)} 份${run.status === "analyzing" ? "，正在分析需求与代码" : ""}。` : "正在准备资料与分析，请稍候。"}关闭报告后仍会继续，可稍后回来查看。</p>`;
    if (run.status === "analyzing" && run.modelProgress && typeof run.modelProgress === "object" && !Array.isArray(run.modelProgress)) {
      const activity = run.modelProgress, now = Date.now();
      const elapsed = value => {
        const started = typeof value === "string" ? Date.parse(value) : NaN;
        if (!Number.isFinite(started)) return "时间未知";
        const seconds = Math.max(0, Math.floor((now - started) / 1000));
        return seconds < 60 ? `${seconds} 秒` : `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`;
      };
      const commandCount = value => Number.isSafeInteger(value) && value >= 0 ? value : "未提供";
      const activityPhase = new Map([["thinking", "等待下一步分析活动"], ["reading_code", "读取代码"], ["generating", "模型正在输出"]]).get(activity.phase) || "状态待核实";
      const lastActivity = typeof activity.lastActivityAt === "string" && Number.isFinite(Date.parse(activity.lastActivityAt))
        ? `${formatTime(activity.lastActivityAt)}（${elapsed(activity.lastActivityAt)}前）` : "尚无活动时间";
      html += section("分析运行情况", `<dl class="analysis-meta"><dt>已持续</dt><dd>${elapsed(activity.startedAt)}</dd><dt>最近状态</dt><dd>${activityPhase}</dd><dt>工具运行</dt><dd>已发起 ${commandCount(activity.commandCount)} 次，已结束 ${commandCount(activity.completedCommandCount)} 次</dd><dt>最近活动</dt><dd>${escapeHTML(lastActivity)}</dd></dl><p class="muted small-copy">以上仅显示工具运行活动；工具结束不代表报告已经生成。</p>`);
    }
    if (run.error) html += `<p class="inline-error" role="alert">${escapeHTML(errorMessage(run.error))}</p>`;
    if (run.codeContext?.dispatchCommit) html += `<p>新任务派发基准 <code>${escapeHTML(text(run.codeContext.dispatchCommit).slice(0, 12))}</code> · ${escapeHTML(run.codeContext.branch)}</p>`;
    if (stale.length) html += `<div class="analysis-warning"><strong>报告已过期或需要复核</strong><ul>${stale.map(reason => `<li>${escapeHTML(reason)}</li>`).join("")}</ul></div>`;
    html += section("范围与材料覆盖", `<div class="analysis-coverage"><div><strong>${total}</strong><span>本地版本需求</span></div><div><strong>${count(coverage.requirementsWithReadPrd)} / ${total}</strong><span>有已读 PRD 的需求</span></div><div><strong>${count(coverage.readDocuments)} / ${count(coverage.totalDocuments)}</strong><span>已读取的独立文档</span></div></div><p class="muted small-copy">仅涵盖当前已导入来源中的这个版本，不代表远端表格的全部需求。${sources.length ? `来源：${escapeHTML(sources.join("、"))}。` : ""}PRD 以本次读取快照为准，读取后远端是否更新未再次检查。</p>${count(run.scope?.pendingChangesCount) ? `<p class="analysis-warning">已导入来源有 ${count(run.scope.pendingChangesCount)} 项变化待确认；本次使用当前本地已确认内容。</p>` : ""}${incomplete ? '<p class="analysis-warning">材料未全部覆盖；没有列出冲突不代表不存在冲突，缺失部分仍需补充或人工核对。</p>' : ""}${missing.length ? `<p>缺少 PRD：${refs(missing)}</p>` : ""}${failed.length ? `<p>读取失败：${failed.map(id => escapeHTML(documentMap.get(id)?.title || id)).join("、")}</p>` : ""}${partial.length ? `<p>文档读取不完整：${partial.map(id => escapeHTML(documentMap.get(id)?.title || id)).join("、")}</p>` : ""}`);
    if (documents.length) html += `<details class="analysis-materials"><summary>逐份材料与读取情况（${documents.length}）</summary>${documents.map(document => `<article class="analysis-card"><strong>${externalLink(document.url, document.title || "PRD 文档") || escapeHTML(document.title || "链接不可用")}</strong><div>${refs(document.requirementIds)}</div><p class="muted small-copy">${document.readAt ? `读取于 ${escapeHTML(formatTime(document.readAt))}` : "尚无成功读取时间"}${document.coverage ? ` · ${escapeHTML(({ full: "完整读取", complete: "完整读取", partial: "部分读取", none: "未读取", failed: "读取失败" })[document.coverage] || "覆盖状态待核实")}` : ""}</p>${document.error ? `<p class="inline-error">${escapeHTML(errorMessage(document.error))}</p>` : ""}${items(document.missingSections).length ? `<p>缺失章节：${escapeHTML(document.missingSections)}</p>` : ""}${items(document.missingAttachments).length ? `<p>未读取附件：${escapeHTML(document.missingAttachments)}</p>` : ""}</article>`).join("")}</details>`;
    if (run.codeContext) html += `<details class="analysis-materials"><summary>代码参考范围</summary><dl class="analysis-meta"><dt>仓库</dt><dd>${escapeHTML(run.codeContext.repoRoot || "未提供")}</dd><dt>分支 / 提交</dt><dd>${escapeHTML(run.codeContext.branch || "未知")} / ${escapeHTML(run.codeContext.commit || "未知")}</dd><dt>本地修改</dt><dd>${run.codeContext.dirty === true ? "包含未提交修改" : run.codeContext.dirty === false ? "读取时无未提交修改" : "未核实"}</dd></dl>${run.codeContext.evidenceFileCount !== undefined ? `<p${count(run.codeContext.evidenceFileCount) ? "" : ' class="analysis-warning"'}>已核对引用：${count(run.codeContext.evidenceFileCount)} 个代码文件${count(run.codeContext.evidenceFileCount) ? "。" : "；代码实现仍需检查。"}</p>` : ""}<p class="muted small-copy">代码证据只说明引用到的实现，不代表已逐文件审计整个仓库，也不代表编译、运行或人工验收通过。</p></details>`;
    if (!report) return html + (ANALYSIS_ACTIVE.has(run.status) ? "" : '<p class="loading-note">本次尚未生成可用报告。可检查上方原因后重新分析。</p>');
    if (htmlReport) html += '<details class="analysis-original"><summary>展开完整分析记录与逐项证据</summary>';
    html += section("分析概述", `<p class="analysis-copy">${escapeHTML(report.summary || "报告未提供概述，请查看逐项结果。")}</p><p class="muted small-copy">以下内容为分析建议，不会修改原优先级、任务或验收状态，也不会自动生成任务。</p>`);
    html += section("交叉、冲突与需要确认的问题", items(report.findings).length ? items(report.findings).map(finding => `<article class="analysis-card"><div class="analysis-tags"><span class="badge">${escapeHTML(({ rule_conflict: "规则冲突", potential_overlap: "潜在交叉", code_overlap: "代码交叉", decision_needed: "需要决策" })[finding.kind] || "其他发现")}</span><span class="badge ${finding.certainty === "confirmed" ? "blue" : "orange"}">${certainty(finding.certainty)}</span></div><h4>${escapeHTML(finding.title || "待核实发现")}</h4><div>${refs(finding.requirementIds)}</div><p class="analysis-copy">${escapeHTML(finding.explanation)}</p>${finding.impact ? `<p><strong>影响：</strong>${escapeHTML(finding.impact)}</p>` : ""}${finding.recommendation ? `<p><strong>建议：</strong>${escapeHTML(finding.recommendation)}</p>` : ""}${evidence(finding.evidence)}</article>`).join("") : '<p class="muted">本次没有列出交叉或冲突发现。请结合材料覆盖和待确认问题判断。</p>');
    html += section("依赖与建议执行批次", `${items(report.dependencies).length ? items(report.dependencies).map(dependency => `<article class="analysis-card"><p>${refs([dependency.prerequisiteId])}<strong>先于</strong>${refs([dependency.dependentId])}</p><p><span class="badge">${dependency.strength === "hard" ? "硬依赖" : "建议顺序"}</span> <span class="badge orange">${certainty(dependency.certainty)}</span></p><p>${escapeHTML(dependency.reason)}</p>${evidence(dependency.evidence)}</article>`).join("") : '<p class="muted">本次没有列出依赖关系。</p>'}${items(report.executionBatches).length ? `<ol class="analysis-batches">${items(report.executionBatches).map(batch => `<li>${refs(batch)}</li>`).join("")}</ol><p class="muted small-copy">按已确认的硬依赖从上到下考虑；同批次只表示没有已确认的先后依赖。规则冲突需先确认，再决定实施，仍需考虑代码交叉与人员安排。</p>` : ""}${items(report.cycleIds).length ? `<p class="analysis-warning">存在循环依赖，需要先确认：${refs(report.cycleIds)}</p>` : ""}${items(report.blockedIds).length ? `<p class="analysis-warning">受循环依赖阻塞的后续需求：${refs(report.blockedIds)}</p>` : ""}`);
    const urgencyRank = value => ({ high: 0, medium: 1, low: 2, undetermined: 3 })[value] ?? 3;
    const priorities = items(report.priorities).slice().sort((a, b) => urgencyRank(a.urgency) - urgencyRank(b.urgency) || (requirementOrder.get(a.requirementId) ?? Number.MAX_SAFE_INTEGER) - (requirementOrder.get(b.requirementId) ?? Number.MAX_SAFE_INTEGER));
    html += section("原优先级与建议紧急度", priorities.length ? `<div class="table-scroll"><table class="analysis-table"><thead><tr><th>需求</th><th>原优先级</th><th>建议紧急度</th><th>理由</th></tr></thead><tbody>${priorities.map(priority => `<tr><td>${refs([priority.requirementId])}</td><td>${escapeHTML(priority.sourcePriority ?? requirementMap.get(priority.requirementId)?.priority ?? "未填写")}</td><td>${escapeHTML(({ high: "高", medium: "中", low: "低", undetermined: "待确认" })[priority.urgency] || "待确认")}</td><td>${escapeHTML(priority.reason)}</td></tr>`).join("")}</tbody></table></div><p class="muted small-copy">按建议紧急度从高到低展示，同级保持材料顺序。原优先级按来源原样显示；建议紧急度不覆盖原值，也不替代依赖顺序。</p>` : '<p class="muted">本次未提供紧急度建议。</p>');
    html += section("逐项需求审阅", items(report.requirementReviews).length ? items(report.requirementReviews).map(review => `<article class="analysis-card"><h4>${refs([review.requirementId])}</h4><span class="badge ${review.materialSufficiency === "sufficient" ? "green" : "orange"}">${escapeHTML(({ sufficient: "材料足够", partial: "材料部分可用", insufficient: "材料不足" })[review.materialSufficiency] || "材料待核实")}</span><p>${escapeHTML(review.summary)}</p>${review.conditions ? `<p><strong>适用条件：</strong>${escapeHTML(review.conditions)}</p>` : ""}${evidence(review.evidence)}</article>`).join("") : '<p class="analysis-warning">报告没有逐项审阅结果，不能据此认定全部需求都已分析。</p>');
    html += section("待确认与分析限制", `${items(report.questions).length ? `<ul>${items(report.questions).map(question => `<li><p>${escapeHTML(question.question)}</p>${refs(question.requirementIds)}</li>`).join("")}</ul>` : '<p class="muted">本次没有列出额外问题。</p>'}${items(report.limitations).length ? `<ul class="analysis-warning">${items(report.limitations).map(limitation => `<li>${escapeHTML(limitation)}</li>`).join("")}</ul>` : ""}`);
    return html + (htmlReport ? "</details>" : "");
  }

  function mount(win) {
    const doc = win.document;
    const $ = id => doc.getElementById(id);
    let controller;
    const request = createHTTP(win.fetch.bind(win), () => controller?.model.context.token || "");
    let progressDraft = null;
    let versionDraft = null;
    let personDraftProject = "";
    const peopleStore = createPeopleStore(() => win.localStorage);
    let people = peopleStore.load("");
    let showAllForFocus = 0;
    let bindingRequirement = "", bindingGeneration = 0, sourcePreview = null, previewGeneration = 0, previewSequence = 0, analysisMarkup = "", analysisPrefetchScope = "";
    let legacyAnalysisScope = "";
    const renderedMarkup = new Map();
    controller = createController(request, render);
    const model = controller.model;
    const director = createDirectorController(request, render, () => model.context.directorQueueUpdate === true);
    let ruleDraft = null;
    const analysis = createAnalysisController(request, render, {
      setTimeout: (callback, delay) => win.setTimeout(callback, delay),
      clearTimeout: timer => win.clearTimeout(timer),
    });
    analysis.setPageVisible(!doc.hidden);
    const taskNavigator = createTaskNavigator(win, data => {
      if (data.projectId === model.projectId) return controller.refreshState(true);
    }, {
      nativeFocusEnabled: () => model.context.nativeBrowserFocus === true,
      focusExisting: (projectId, href) => request("/api/task-manager/browser/focus", { method: "POST", body: { projectId, href } }),
    });

    function setError(id, message) { $(id).textContent = message || ""; $(id).hidden = !message; }
    function notice(message, isError = true) { model.error = isError ? message : ""; model.notice = isError ? "" : message; render(); }
    function showDialog(id) { const dialog = $(id); if (!dialog.open) dialog.showModal(); }
    function closeDialog(id) { if (id === "analysis-dialog") analysis.close(); else $(id).close(); }
    function view() { return deriveView(model.state, model.entries, model.projectId, model.selectedVersion, model.filter, model.search, people.selected); }

    function resetPersonView(closeEditors = true) {
      showAllForFocus = 0;
      model.selectedRequirement = ""; model.filter = "all"; model.search = "";
      if (closeEditors) for (const id of ["bind-dialog", "progress-dialog"]) if ($(id).open) closeDialog(id);
    }

    function openPersonDialog() {
      if (!model.projectId || model.loading || model.busy) return;
      personDraftProject = model.projectId;
      $("person-name").value = "";
      setError("person-error", "");
      showDialog("person-dialog");
      $("person-name").focus();
    }

    function savePerson(event) {
      event.preventDefault();
      if (!personDraftProject || personDraftProject !== model.projectId || model.busy) return;
      try {
        people = peopleStore.add(model.projectId, $("person-name").value);
        resetPersonView();
        closeDialog("person-dialog");
        notice(`已添加 ${people.selected}，正在显示该人员的需求。`, false);
      } catch (error) { setError("person-error", error.message); }
    }

    function updateMarkup(id, markup) {
      if (renderedMarkup.get(id) === markup) return;
      const node = $(id);
      const focused = doc.activeElement && node.contains(doc.activeElement) ? doc.activeElement : null;
      const detailsOpen = node.querySelector("details")?.open;
      node.innerHTML = markup;
      renderedMarkup.set(id, markup);
      if (detailsOpen && node.querySelector("details")) node.querySelector("details").open = true;
      if (focused?.id) $(focused.id)?.focus?.({ preventScroll: true });
      else if (focused?.dataset.directorSelect) {
        const checkbox = [...node.querySelectorAll("[data-director-select]")].find(input => input.dataset.directorSelect === focused.dataset.directorSelect);
        checkbox?.focus({ preventScroll: true });
      }
    }

    function openDirectorRule() {
      const entry = director.current();
      if (!entry?.snapshot || entry.pending) return;
      ruleDraft = entry;
      $("director-rule-version").textContent = `${versionName(entry.version)} 版本`;
      $("director-auto").checked = entry.snapshot.autoEnroll;
      $("director-owner").value = entry.snapshot.owner || "";
      $("director-owner").required = $("director-auto").checked;
      $("director-rule-save").disabled = false;
      setError("director-rule-error", "");
      showDialog("director-rule-dialog");
    }

    async function saveDirectorRule(event) {
      event.preventDefault();
      const entry = ruleDraft;
      if (!entry || director.current() !== entry || entry.pending) return;
      const owner = $("director-owner").value.trim();
      const autoEnroll = $("director-auto").checked;
      if (autoEnroll && !owner) { setError("director-rule-error", "请填写飞书需求中的负责人姓名。"); return; }
      $("director-rule-save").disabled = true;
      setError("director-rule-error", "");
      const saved = await director.settings({ autoEnroll, owner });
      if (ruleDraft !== entry || director.current() !== entry || !$("director-rule-dialog").open) return;
      $("director-rule-save").disabled = false;
      if (saved) closeDialog("director-rule-dialog");
      else setError("director-rule-error", entry.error);
    }

    function isOpenVersionDraft(draft) {
      return draft && versionDraft === draft && draft.generation === model.generation && $("current-version-dialog").open;
    }

    function updateVersionChoice() {
      const draft = versionDraft;
      if (!isOpenVersionDraft(draft)) return;
      const choice = draft.choices.find(item => item.version === $("current-version-select").value);
      $("current-version-detail").textContent = choice?.available === false
        ? `仍可设为当前版本。${choice.reason}` : choice?.worktree || draft.hint;
      $("current-version-save").disabled = !choice || choice.version === draft.current || draft.saving;
    }

    async function openVersionPicker() {
      if (!model.projectId || model.busy || model.loading) return;
      const selectedProject = model.context.projects.find(project => project.id === model.projectId);
      const draft = { generation: model.generation, choices: [], current: "", hint: "", saving: false };
      versionDraft = draft;
      const select = $("current-version-select");
      select.innerHTML = '<option value="">正在读取版本…</option>';
      select.disabled = $("current-version-save").disabled = true;
      $("current-version-cancel").disabled = false;
      $("current-version-project").textContent = selectedProject?.name || model.projectId;
      $("current-version-detail").textContent = "";
      setError("current-version-error", "");
      showDialog("current-version-dialog");
      const path = model.context.mode === "hub" ? `/api/projects/${encodeURIComponent(model.projectId)}/knowledge/versions` : "/api/knowledge/versions";
      let catalog;
      try {
        catalog = await request(path);
      } catch (error) {
        draft.hint = `仅列出任务管理器中登记的版本。工作树信息读取失败：${error.message}`;
      }
      if (!isOpenVersionDraft(draft)) return;
      if (catalog?.enabled) {
        draft.choices = catalog.versions;
        draft.current = catalog.currentVersion;
      } else {
        const groups = view().groups;
        draft.choices = [...groups.current, ...groups.planned, ...groups.archived].map(item => ({ version: item.key }));
        draft.current = groups.current[0]?.key || "";
      }
      $("current-version-project").textContent += ` · 当前版本 ${draft.current || "尚未设置"}`;
      select.innerHTML = '<option value="">请选择版本</option>' + draft.choices.map(item =>
        `<option value="${escapeHTML(item.version)}">${escapeHTML(item.version)}${item.available === false ? " · 工作树未就绪" : ""}</option>`).join("");
      select.value = draft.current;
      select.disabled = !draft.choices.length;
      if (!draft.choices.length) draft.hint ||= "暂无版本，请先接入版本需求或检出版本工作树。";
      updateVersionChoice();
    }

    async function saveCurrentVersion(event) {
      event.preventDefault();
      const draft = versionDraft;
      const version = $("current-version-select").value;
      if (!isOpenVersionDraft(draft) || draft.saving || model.busy || version === draft.current
          || !draft.choices.some(item => item.version === version)) return;
      draft.saving = true;
      $("current-version-select").disabled = $("current-version-cancel").disabled = $("current-version-save").disabled = true;
      setError("current-version-error", "");
      try {
        await controller.mutate("/api/task-manager/version", { version, status: "current" });
        if (!isOpenVersionDraft(draft)) return;
        model.selectedVersion = version;
        model.selectedRequirement = "";
        model.filter = "all";
        closeDialog("current-version-dialog");
        notice(`当前版本已设为 ${version}。`, false);
      } catch (error) {
        if (!isOpenVersionDraft(draft)) return;
        draft.saving = false;
        $("current-version-select").disabled = $("current-version-cancel").disabled = false;
        setError("current-version-error", error.message);
        updateVersionChoice();
      }
    }

    let boardKey = "", boardSequence = 0, shareDraft = null, previewRequest = 0;
    function refreshDelivery(version) {
      if (!model.context.sharedDelivery || !model.projectId || model.loading || model.busy || !model.state.requirements.length) return;
      if (!model.lastTaskRefresh && !model.taskError) return;
      const project = model.projectId;
      const key = JSON.stringify([project, model.generation, version, model.stateSequence, model.taskSequence, model.state.revision]);
      if (boardKey === key || model.refreshingState || model.refreshingTasks) return;
      boardKey = key;
      const sequence = ++boardSequence;
      const state = model.state, taskSequence = model.taskSequence;
      const apply = (data, error = "") => {
        if (sequence !== boardSequence || model.taskSequence !== taskSequence || model.state !== state ||
            project !== model.projectId || model.selectedVersion !== version) return;
        attachDelivery(model, project, version, data, error);
        render();
      };
      request("/api/delivery/board?" + new URLSearchParams({project, version, archived:"1"})).then(data => {
        if (!Array.isArray(data.tasks) || !Array.isArray(data.requirements)) throw new Error("交付数据不完整");
        apply(data);
      }).catch(error => apply(null, "版本依据待核 · " + error.message));
    }
    function shareAction() {
      const action = $("share-action").value;
      $("share-remaining").hidden = action !== "partial";
      $("share-save").disabled = !shareDraft || (action === "revoked" ?
        !shareDraft.prior || shareDraft.prior.status === "revoked" :
        !shareDraft.view || (action !== "proposed" && !shareDraft.view.ready));
      const locked = action === "revoked" || action === "accept";
      $("share-scope").disabled = locked;
      $("share-preview").querySelectorAll("input").forEach(item => { item.disabled = locked; });
    }
    async function loadShare() {
      const draft = shareDraft;
      const seq = ++previewRequest;
      const taskId = $("share-source").value;
      draft.view = null;
      $("share-preview").textContent = "正在读取本地任务和版本依据…";
      setError("share-error", "");
      shareAction();
      try {
        const source = draft.sources.find(row => row.binding.taskId === taskId);
        if (!source) throw new Error("当前版本没有可用的直接关联任务。请先核对已有任务。");
        const response = await request("/api/task-manager/shared-delivery?" +
          new URLSearchParams({projectId:model.projectId, requirementId:draft.id, taskId}));
        if (shareDraft !== draft || seq !== previewRequest) return;
        if (response.revision !== draft.revision) throw new Error("清单已更新，请重新打开核对。");
        draft.view = response;
        $("share-preview").innerHTML = shareEvidence(response, source, draft.prior);
      } catch (error) {
        if (shareDraft !== draft || seq !== previewRequest) return;
        $("share-preview").textContent = "";
        setError("share-error", error.message);
      }
      shareAction();
    }
    async function openShare(id) {
      const row = model.state.requirements.find(r=>r.id===id);
      if (!row || model.busy) return;
      const prior = row.sharedDelivery, sources = model.state.requirements.filter(r =>
        r.id !== id && r.binding?.taskId && r.binding.projectId === model.projectId && r.version === row.version);
      shareDraft = {id, sources, prior, generation:model.generation, revision:model.state.revision};
      $("share-form").reset();
      $("share-target").innerHTML = "目标需求 " + escapeHTML(row.title) + " · " + prdLink(row) +
        "<br>" + escapeHTML(row.description) + "<br>需求 ID " + escapeHTML(row.id);
      $("share-source").innerHTML = sources.map(r=>'<option value="' + escapeHTML(r.binding.taskId) + '">' +
        escapeHTML(r.title) + ' · ' + escapeHTML(r.binding.taskId.slice(0,8)) + '</option>').join("");
      if (sources.some(r=>r.binding.taskId===prior?.taskId)) $("share-source").value = prior.taskId;
      $("share-scope").value = prior?.scope || "";
      $("share-gaps").value = prior?.gaps || "";
      $("share-action").value = "proposed";
      showDialog("share-dialog");
      await loadShare();
    }
    async function saveShare(event) {
      event.preventDefault();
      const draft = shareDraft;
      if (!draft || draft.generation !== model.generation || model.busy) return;
      const selected = name => [...$("share-preview").querySelectorAll('input[name="'+name+'"]:checked')].map(input=>input.value);
      const action = $("share-action").value;
      if (["confirmed","partial","accept"].includes(action) &&
          !win.confirm(action === "accept" ? "按上一次确认的范围核验这条需求？" :
            "已核对双方材料、规则、适用平台、必测用例及排除范围，确认保存？")) return;
      $("share-save").disabled = true;
      try {
        await controller.mutate("/api/task-manager/shared-delivery", {action, revision:draft.revision, requirementId:draft.id,
          taskId:$("share-source").value, basis:draft.view?.basis, actor:$("share-actor").value, evidence:$("share-evidence").value,
          scope:$("share-scope").value, ruleIds:selected("rules"), cases:selected("cases").map(Number), platforms:selected("platforms"),
          gaps:$("share-gaps").value, dispatchGaps:$("share-dispatch").checked});
        if (shareDraft === draft) { closeDialog("share-dialog"); shareDraft = null; }
        await refreshDirector();
      } catch (error) { if (shareDraft === draft) { setError("share-error", error.message); shareAction(); } }
    }

    function render() {
      people = peopleStore.load(model.projectId);
      if (showAllForFocus && showAllForFocus === model.generation) people.selected = "";
      const current = view();
      model.selectedVersion = current.selected;
      refreshDelivery(current.selected);
      if (model.selectedRequirement && !current.rows.some(row => row.requirement.id === model.selectedRequirement)) model.selectedRequirement = "";
      const supportsDirector = model.context.versionDirector === true && !model.loading && current.selected !== UNASSIGNED;
      const newDirectorScope = director.setScope(supportsDirector ? model.projectId : "", current.selected);
      const queue = director.current();
      if (ruleDraft && ruleDraft !== queue && $("director-rule-dialog").open) closeDialog("director-rule-dialog");
      if (queue && (newDirectorScope || model.state.revision !== queue.lastRevision)) {
        queue.lastRevision = model.state.revision;
        Promise.resolve().then(() => { if (queue === director.current()) director.refresh(); });
      }
      if (model.filter === "director") {
        if (queue) current.visible = current.visible.filter(({requirement}) => queue.items.get(requirement.id)?.selected);
        else model.filter = "all";
      }
      analysis.syncScope(model.projectId, current.selected);
      const analysisEntry = analysis.entry();
      const scopeKey = analysisKey(model.projectId, current.selected);
      const legacyRead = needsLegacyAnalysis(queue?.snapshot, model.context);
      const prefetchReport = model.context.htmlAnalysisReports === true && model.projectId && !model.loading && current.versionRows.length && analysisPrefetchScope !== scopeKey;
      if (prefetchReport || (legacyRead && legacyAnalysisScope !== scopeKey)) {
        if (prefetchReport) analysisPrefetchScope = scopeKey;
        Promise.resolve().then(() => {
          if (analysisKey(model.projectId, model.selectedVersion) === scopeKey && (prefetchReport || needsLegacyAnalysis(director.current()?.snapshot, model.context))) analysis.refresh();
        });
      }
      legacyAnalysisScope = legacyRead ? scopeKey : "";
      $("workspace").classList.toggle("has-detail", Boolean(model.selectedRequirement));
      $("main-panel").setAttribute("aria-busy", String(model.loading || model.updatingSources));
      $("notice").hidden = !(model.error || model.notice);
      $("notice").textContent = model.error || model.notice;
      $("notice").classList.toggle("error", Boolean(model.error));
      const projects = model.context.projects || [];
      $("project-select").innerHTML = projects.length ? projects.map(project => `<option value="${escapeHTML(project.id)}">${escapeHTML(project.name || project.id)}</option>`).join("") : '<option value="">没有可用项目</option>';
      $("project-select").value = model.projectId;
      $("project-select").disabled = model.busy || !projects.length;
      $("person-select").innerHTML = people.names.map(name => `<option value="${escapeHTML(name)}">${escapeHTML(name)}</option>`).join("") + '<option value="">全部人员</option>';
      $("person-select").value = people.selected;
      $("person-select").disabled = model.loading || model.busy || !model.projectId;
      $("add-person").disabled = model.loading || model.busy || !model.projectId;
      $("choose-current-version").disabled = model.loading || model.busy || !model.projectId;
      $("source-settings").disabled = model.loading || model.busy || !model.projectId;
      $("refresh-sources").disabled = model.loading || model.busy || !model.state.sources.length;
      $("refresh-sources").textContent = model.updatingSources ? "正在更新飞书需求…" : "一键更新飞书需求";
      $("refresh-tasks").disabled = model.loading || model.busy || model.refreshingTasks || !model.projectId;
      $("search").value = model.search;
      $("refresh-tasks").textContent = model.refreshingTasks ? "正在刷新…" : "刷新任务状态";
      $("versions").innerHTML = Object.entries({ current: "当前版本", planned: "后续版本", archived: "历史版本", unassigned: "未归属" }).map(([key, label]) => current.groups[key].length ? `<section class="version-group"><h2>${label}</h2>${current.groups[key].map(version => `<button type="button" class="version-item ${version.key === current.selected ? "active" : ""}" data-version="${escapeHTML(version.key)}" ${version.key === current.selected ? 'aria-current="page"' : ""}><span class="version-name">${escapeHTML(version.name)}</span><span class="count" title="已验收 / 总需求">${version.accepted}/${version.total}</span></button>`).join("")}</section>` : "").join("") || '<p class="sidebar-empty muted">接入飞书后，版本会显示在这里。</p>';
      const hasRequirements = model.state.requirements.length > 0;
      const hasVersion = current.selected !== UNASSIGNED;
      const canReadHTML = model.context.htmlAnalysisReports === true && analysisEntry.run?.report && !ANALYSIS_ACTIVE.has(analysisEntry.run.status);
      const reportAction = canReadHTML
        ? `<a class="button-link primary" data-analysis-html href="${escapeHTML(analysisReportHref(model.projectId, current.selected, analysisEntry.run.runId))}" target="_blank" rel="noopener noreferrer">查看 HTML 结论 ↗</a><button type="button" data-analysis-open>分析设置</button>`
        : `<button type="button" data-analysis-open title="分析当前本地已导入版本的全部需求，人员、搜索和列表筛选不会缩小范围" ${model.loading || model.busy || !current.versionRows.length ? "disabled" : ""}>${analysisEntry.run ? ANALYSIS_ACTIVE.has(analysisEntry.run.status) ? "查看分析进度" : "查看版本分析" : `分析当前版本（${current.versionRows.length} 项）`}</button>`;
      const group = versionGroup(model.state.versionPrefs, current.selected);
      const versionOptions = [["current", group === "current" ? "当前版本" : "设为当前版本"], ["planned", "后续版本"], ["archived", "历史版本"]];
      const groupSelector = hasVersion
        ? `<label>版本分组 <select id="version-status" ${model.busy ? "disabled" : ""}>${versionOptions.map(([value, label]) => `<option value="${value}" ${group === value ? "selected" : ""}>${label}</option>`).join("")}</select></label>` : "";
      $("version-header").innerHTML = `<div class="version-heading"><div><p class="eyebrow">${escapeHTML(people.selected || "全部人员")} · 版本任务</p><h1>${hasRequirements || hasVersion ? escapeHTML(versionName(current.selected)) : "版本需求总览"}</h1><p>${hasRequirements ? "查看版本范围，找到下一步要处理的工作。" : "把飞书中的需求与本机执行任务关联起来。"}</p></div><div class="version-actions">${reportAction}${groupSelector}</div></div>`;
      const queueView = withDirectorWaits(queue, current.versionRows);
      $("director-panel").hidden = !queue;
      if (queue) {
        updateMarkup("director-overview", renderDirectorPanel(queue, model.busy));
        updateMarkup("director-activity", renderDirectorActivity(queueView, analysisEntry, model.context));
      }
      $("summary").innerHTML = [["total", "全部需求", ""], ["accepted", "已验收", "accepted"], ["attention", "需要我处理", "attention"], ["unlinked", "未关联任务", "unlinked"]].map(([key, label, className]) => {
        const tag = key === "accepted" ? "button" : "div";
        const action = key === "accepted" ? ` type="button" data-filter="accepted" aria-pressed="${model.filter === "accepted"}" title="查看当前版本已验收的需求" ${model.loading ? "disabled" : ""}` : "";
        return `<${tag} class="summary-card ${className}"${action}><span class="label">${label}</span><strong>${model.loading ? "—" : current.counts[key]}</strong></${tag}>`;
      }).join("");
      $("filters").innerHTML = [["all", "全部", current.counts.total], ["accepted", "已验收", current.counts.accepted], ["attention", "需要我处理", current.counts.attention], ["unlinked", "未关联", current.counts.unlinked]].map(([key, label, count]) => `<button type="button" class="filter ${model.filter === key ? "active" : ""}" data-filter="${key}" aria-pressed="${model.filter === key}">${label} ${count}</button>`).join("");
      if (model.context.sharedDelivery) {
        for (const [key, label] of [["blocked", "受阻"], ["stale", "依据待核"]]) {
          $("filters").innerHTML += '<button type="button" class="filter" data-filter="' + key +
            '" aria-pressed="' + (model.filter === key) + '">' + label + ' ' + current.rows.filter(r=>r.status[key]).length + '</button>';
        }
      }
      if (queue?.snapshot) {
        const selectedCount = current.rows.filter(row => queue.items.get(row.requirement.id)?.selected).length;
        $("filters").innerHTML += `<button type="button" class="filter ${model.filter === "director" ? "active" : ""}" data-filter="director" aria-pressed="${model.filter === "director"}">派活队列 ${selectedCount}</button>`;
      }
      const progressLabels = [...new Set(current.rows.map(row => row.status.progress))];
      const progressFilter = text(model.filter).startsWith("progress:") ? model.filter.slice(9) : "";
      if (progressFilter && !progressLabels.includes(progressFilter)) progressLabels.push(progressFilter);
      $("filters").innerHTML += `<label class="progress-filter"><span class="sr-only">按当前进度筛选</span><select id="progress-filter"><option value="">按当前进度筛选</option>${progressLabels.map(label => `<option value="${escapeHTML(label)}" ${label === progressFilter ? "selected" : ""}>${escapeHTML(label)}（${current.rows.filter(row => row.status.progress === label).length}）</option>`).join("")}</select></label>`;
      const changesOpen = $("source-changes").querySelector("details")?.open;
      const changeSelections = new Map([...$("source-changes").querySelectorAll("[data-change-target]")].map(select => [select.dataset.changeTarget, select.value]));
      $("source-changes").hidden = !model.state.pendingChanges.length;
      $("source-changes").innerHTML = renderChanges(model.state, model.busy);
      if (changesOpen && $("source-changes").querySelector("details")) $("source-changes").querySelector("details").open = true;
      $("source-changes").querySelectorAll("[data-change-target]").forEach(select => { if (changeSelections.has(select.dataset.changeTarget)) select.value = changeSelections.get(select.dataset.changeTarget); });
      let listMarkup;
      if (model.loading) listMarkup = '<div class="empty-state"><span class="empty-icon" aria-hidden="true">☷</span><h2>正在读取需求</h2><p>连接本机任务管理服务…</p></div>';
      else if (!model.projectId) listMarkup = '<div class="empty-state"><h2>还没有可用项目</h2><p>请先在执行网站配置并启用项目。</p><a class="button-link" href="/">打开执行网站</a></div>';
      else if (!model.state.sources.length && !hasRequirements) listMarkup = '<div class="empty-state"><span class="empty-icon" aria-hidden="true">☷</span><h2>接入你的第一份版本需求</h2><p>粘贴飞书表格链接，预览字段，再筛选你负责的需求。</p><button type="button" class="primary" data-open-source>接入飞书表格</button></div>';
      else if (people.selected && !current.rows.length) listMarkup = `<div class="empty-state"><h2>当前版本暂无 ${escapeHTML(people.selected)} 的需求</h2><p>可切换人员或版本。如果尚未导入该人员的需求，请在飞书来源中接入包含该人员的视图，或更新已有来源。</p><button type="button" data-open-source>查看飞书来源</button></div>`;
      else if (!current.visible.length) listMarkup = `<div class="empty-state"><h2>${hasRequirements ? "当前筛选下没有需求" : "还没有导入需求"}</h2><p>${hasRequirements ? "试试切换版本、清空搜索或选择“全部”。" : "检查飞书字段与负责人筛选，或处理上方待确认的来源变化。"}</p>${hasRequirements ? '<button type="button" data-clear-filter>清除搜索和进度筛选</button>' : '<button type="button" data-open-source>查看飞书来源</button>'}</div>`;
      else listMarkup = renderRows(current.visible, model.selectedRequirement, model.projectId, model.busy, queueView);
      updateMarkup("requirement-list", listMarkup);
      const selected = model.state.requirements.find(requirement => requirement.id === model.selectedRequirement);
      $("detail-panel").hidden = !selected;
      if (selected) $("detail-panel").innerHTML = renderDetail(selected, requirementStatus(selected, model.entries, model.projectId), model.entries.get(selected.binding?.taskId), model.projectId, model.state.sources.find(source => source.id === selected.sourceId), model.busy);
      const sourceTimes = model.state.sources.map(source => source.refreshedAt).filter(Boolean).sort();
      $("sync-status").innerHTML = `<span>飞书需求：${escapeHTML(formatTime(sourceTimes[sourceTimes.length - 1]))}</span><span>任务状态：${escapeHTML(formatTime(model.lastTaskRefresh))}</span><span>仅当前项目自动刷新任务状态</span>${model.stateError ? `<span class="warning">${escapeHTML(model.stateError)}</span>` : ""}${model.taskError ? `<span class="warning">${escapeHTML(model.taskError)}</span>` : ""}`;
      if ($("bind-dialog").open) renderBindingOptions();
      if (analysis.model.visible) {
        if (!$("analysis-dialog").open) showDialog("analysis-dialog");
        $("analysis-dialog-title").textContent = `${projects.find(project => project.id === model.projectId)?.name || model.projectId} · ${versionName(current.selected)} 版本分析`;
        const markup = renderAnalysisContent(analysisEntry, current.versionRows.map(row => row.requirement), { htmlReports: model.context.htmlAnalysisReports === true });
        if (markup !== analysisMarkup) {
          const detailStates = [...$("analysis-content").querySelectorAll("details")].map(detail => detail.open);
          const scroll = $("analysis-dialog").scrollTop;
          $("analysis-content").innerHTML = markup; analysisMarkup = markup;
          $("analysis-content").querySelectorAll("details").forEach((detail, index) => { if (detailStates[index]) detail.open = true; });
          $("analysis-dialog").scrollTop = scroll;
        }
        const running = ANALYSIS_ACTIVE.has(analysisEntry.run?.status);
        $("analysis-start").hidden = analysisEntry.run?.status === "waiting_materials" && !analysisStaleReasons(analysisEntry.run, current.versionRows.map(row => row.requirement)).length;
        $("analysis-start").disabled = model.loading || model.busy || analysisEntry.loading || analysisEntry.working || running || !current.versionRows.length;
        $("analysis-start").textContent = analysisEntry.working && !running ? "正在启动…" : analysisEntry.run ? "重新分析" : "开始分析";
        $("analysis-cancel").hidden = !running;
        $("analysis-cancel").disabled = analysisEntry.working;
        $("analysis-cancel").textContent = analysisEntry.working && running ? "正在提交取消…" : "取消分析";
        $("analysis-refresh").hidden = !analysisEntry.error;
        $("analysis-refresh").disabled = analysisEntry.loading || analysisEntry.working;
      } else if ($("analysis-dialog").open) $("analysis-dialog").close();
    }

    function openSources() {
      if (!model.projectId) return;
      sourcePreview = null; ++previewSequence; previewGeneration = model.generation;
      $("source-preview").hidden = true; $("source-preview").innerHTML = "";
      $("source-url").value = ""; $("preview-source").disabled = false; $("preview-source").textContent = "读取并预览字段";
      setError("preview-error", "");
      $("connected-sources").innerHTML = `<p class="muted small-copy">预览按飞书视图范围读取。映射数字版本选项字段后，“一键更新”会自动纳入更高版本，保留负责人和状态筛选，无需修改飞书视图。</p>${model.state.sources.length ? `<p class="muted">已接入 ${model.state.sources.length} 个来源</p>${model.state.sources.map(source => `<div class="connected-source"><span>${escapeHTML(source.name || "飞书表格")}<br><span class="muted">更新于 ${escapeHTML(formatTime(source.refreshedAt))}</span></span>${externalLink(source.url, "打开来源")}</div>`).join("")}` : ""}`;
      showDialog("source-dialog");
    }

    function renderPreview(preview) {
      const fields = preview.fields || [], rows = preview.rows || [], mapping = suggestMapping(fields);
      $("source-preview").hidden = false;
      $("source-preview").innerHTML = `<div class="preview-heading"><h3>${escapeHTML(preview.source?.name || "来源预览")}</h3><p class="muted small-copy">已读取 ${rows.length} 条记录。请确认字段对应关系，接入后再关联执行任务。</p></div><div class="mapping-grid">${MAPPING_FIELDS.map(([key, label]) => `<label class="field">${label}${key === "title" ? " *" : ""}<select data-mapping="${key}" ${key === "title" ? "required" : ""}><option value="">${key === "title" ? "请选择需求名称字段" : "不使用字段"}</option>${fields.map(field => `<option value="${escapeHTML(field.key)}" ${mapping[key] === field.key ? "selected" : ""}>${escapeHTML(field.name || field.key)}</option>`).join("")}</select></label>`).join("")}<label class="field">只导入负责人包含<input id="owner-filter" type="text" placeholder="留空则导入全部负责人"><small>填写你在表中的姓名；需要先映射负责人字段。</small></label><label class="field">默认版本（可选）<input id="default-version" type="text" placeholder="留空则归入未归属版本"><small>版本字段为空时使用；两者都为空的需求放在“未归属版本”。</small></label></div><div class="preview-samples"><table><thead><tr>${fields.map(field => `<th>${escapeHTML(field.name || field.key)}</th>`).join("")}</tr></thead><tbody>${rows.slice(0, 5).map(row => `<tr>${fields.map(field => `<td title="${escapeHTML(row.values?.[field.key])}">${escapeHTML(row.values?.[field.key]) || "—"}</td>`).join("")}</tr>`).join("")}</tbody></table></div><p class="muted small-copy">预览前 ${Math.min(rows.length, 5)} 条；来源字段只用于需求信息，执行状态由关联任务提供。</p>${preview.complete !== true ? '<p class="inline-error">来源尚未完整读取，暂不能接入。请检查来源权限后重新预览。</p>' : ""}<div class="dialog-footer"><button type="button" data-close-dialog="source-dialog">取消</button><button id="connect-source" type="button" class="primary" ${preview.complete !== true ? "disabled" : ""}>确认字段并接入</button></div>`;
    }

    async function previewSource(event) {
      event.preventDefault();
      const url = safeExternalURL($("source-url").value);
      if (!url) { setError("preview-error", "请填写有效的 HTTP 或 HTTPS 飞书表格链接。"); return; }
      const sequence = ++previewSequence, generation = model.generation, projectId = model.projectId;
      sourcePreview = null; $("source-preview").hidden = true;
      $("preview-source").disabled = true; $("preview-source").textContent = "正在读取…"; setError("preview-error", "");
      try {
        const result = await request("/api/task-manager/source/preview", { method: "POST", body: { projectId, url } });
        if (generation !== model.generation || sequence !== previewSequence || !$("source-dialog").open) return;
        sourcePreview = result; previewGeneration = generation; renderPreview(result);
      } catch (error) { if (generation === model.generation && sequence === previewSequence) setError("preview-error", error.message); }
      finally { if (sequence === previewSequence) { $("preview-source").disabled = false; $("preview-source").textContent = "重新读取预览"; } }
    }

    async function connectSource() {
      if (!sourcePreview || sourcePreview.complete !== true || previewGeneration !== model.generation) return;
      const mapping = {};
      doc.querySelectorAll("[data-mapping]").forEach(select => { mapping[select.dataset.mapping] = select.value; });
      const options = { ownerFilter: $("owner-filter").value.trim(), defaultVersion: $("default-version").value.trim() };
      const settingsError = sourceSettingsError(mapping, options);
      if (settingsError) { setError("preview-error", settingsError); return; }
      $("connect-source").disabled = true; setError("preview-error", "");
      try {
        await controller.mutate("/api/task-manager/source/connect", { previewId: sourcePreview.previewId, mapping, options });
        closeDialog("source-dialog"); await controller.refreshTasks(true);
      } catch (error) { setError("preview-error", error.message); }
      finally { if ($("connect-source")) $("connect-source").disabled = false; }
    }

    function updateProgressHint() {
      const definition = PROGRESS[$("progress-status").value];
      $("progress-hint").textContent = definition ? `${definition.next}。这项记录不替代人工验收结果。` : "根据关联执行任务自动展示进度。";
      $("progress-note").disabled = !definition;
      $("progress-evidence").disabled = !definition;
    }

    function openProgress(id) {
      if (model.context.requirementProgress !== true) { notice("当前服务尚未加载进度记录功能，请在后台任务结束后重启服务并刷新页面。"); return; }
      const requirement = model.state.requirements.find(item => item.id === id);
      if (!requirement || model.busy) return;
      progressDraft = { requirementId: id, generation: model.generation, revision: model.state.revision };
      $("progress-requirement").textContent = requirement.title || "未命名需求";
      $("progress-status").innerHTML = '<option value="">跟随执行任务</option>' + Object.entries(PROGRESS).map(([key, value]) => `<option value="${key}">${escapeHTML(value.label)}</option>`).join("");
      $("progress-status").value = requirement.progress?.status || "";
      $("progress-note").value = requirement.progress?.note || "";
      $("progress-evidence").value = requirement.progress?.evidence || "";
      setError("progress-error", ""); updateProgressHint(); showDialog("progress-dialog");
    }

    async function saveProgress(event) {
      event.preventDefault();
      if (!progressDraft || progressDraft.generation !== model.generation || model.busy) return;
      const status = $("progress-status").value;
      $("progress-save").disabled = true; setError("progress-error", "");
      try {
        await controller.mutate("/api/task-manager/progress", { requirementId: progressDraft.requirementId, revision: progressDraft.revision,
          status, note: status ? $("progress-note").value : "", evidence: status ? $("progress-evidence").value : "" });
        closeDialog("progress-dialog"); progressDraft = null;
        notice(status ? "需求进度已保存。执行任务与验收记录保持独立。" : "已恢复跟随执行任务。", false);
      } catch (error) {
        setError("progress-error", error.status === 409 ? "数据已变化，尚未保存，编辑内容仍在弹窗中。请先复制需要保留的内容，再关闭并重新打开核对最新进度。" : error.message);
      } finally { $("progress-save").disabled = false; }
    }

    async function openBinding(id) {
      const requirement = model.state.requirements.find(item => item.id === id);
      if (!requirement) return;
      bindingRequirement = id; bindingGeneration = model.generation;
      $("bind-requirement").textContent = `为“${requirement.title || "未命名需求"}”选择当前项目中的执行任务。`;
      $("bind-search").value = ""; setError("bind-error", "");
      $("execution-home").href = "/";
      showDialog("bind-dialog"); renderBindingOptions();
      await controller.refreshTasks(true);
      if (bindingGeneration === model.generation && $("bind-dialog").open) renderBindingOptions();
    }

    function renderBindingOptions() {
      const query = $("bind-search").value.trim().toLowerCase();
      const tasks = controller.bindingCandidates(query);
      $("bind-options").innerHTML = tasks.length ? tasks.map(task => `<button type="button" class="bind-choice" data-bind-task="${escapeHTML(task.id)}" ${model.busy || model.refreshingTasks ? "disabled" : ""}><span><strong>${escapeHTML(task.title || "未命名任务")}</strong><small>${escapeHTML(task.id)} · ${escapeHTML(STAGES[task.stage] || task.stage || "阶段未知")}</small></span><span class="choice-action">关联</span></button>`).join("") : `<p class="loading-note">${model.refreshingTasks ? "正在读取当前项目的任务…" : query ? "没有匹配的可关联任务。" : "暂无可关联任务，已归档或已绑定的任务不会出现在这里。"}</p>`;
      if (model.taskError) setError("bind-error", model.taskError);
    }

    async function resolveChange(id, action) {
      const change = model.state.pendingChanges.find(item => item.id === id);
      if (!change) return;
      const select = [...doc.querySelectorAll("[data-change-target]")].find(element => element.dataset.changeTarget === id);
      const requirementId = select?.value || change.requirementId || "";
      if (action === "update" && !requirementId) { notice("请先选择这条来源记录对应的已有需求。"); return; }
      await controller.mutate("/api/task-manager/change/resolve", { changeId: id, action, requirementId, revision: model.state.revision });
      await controller.refreshTasks(true);
    }

    win.AnimalOffice?.connect({select(id) {
      const select = $("project-select");
      if (model.busy || select.disabled) return false;
      select.value = id;
      select.dispatchEvent(new win.Event("change"));
    }});
    $("project-select").addEventListener("change", async event => {
      if (model.busy) { event.target.value = model.projectId; return; }
      ++previewSequence; sourcePreview = null;
      for (const id of ["source-dialog", "bind-dialog", "progress-dialog", "current-version-dialog", "person-dialog", "share-dialog"]) if ($(id).open) closeDialog(id);
      $("search").value = "";
      const url = new URL(win.location.href); url.searchParams.set("project", event.target.value); win.history.replaceState(null, "", url);
      await controller.selectProject(event.target.value);
    });
    $("person-select").addEventListener("change", event => {
      if (model.busy || model.loading) { event.target.value = people.selected; return; }
      try {
        people = peopleStore.select(model.projectId, event.target.value);
        resetPersonView();
        notice("", false);
      } catch (error) { notice(error.message); }
    });
    $("add-person").addEventListener("click", openPersonDialog);
    $("person-form").addEventListener("submit", savePerson);
    $("person-dialog").addEventListener("close", () => { if (!$("person-dialog").open) personDraftProject = ""; });
    $("search").addEventListener("input", event => { model.search = event.target.value; render(); });
    $("choose-current-version").addEventListener("click", openVersionPicker);
    $("current-version-select").addEventListener("change", updateVersionChoice);
    $("current-version-form").addEventListener("submit", saveCurrentVersion);
    $("current-version-dialog").addEventListener("cancel", event => { if (versionDraft?.saving) event.preventDefault(); });
    $("current-version-dialog").addEventListener("close", () => { if (!$("current-version-dialog").open) versionDraft = null; });
    $("source-settings").addEventListener("click", openSources);
    $("source-form").addEventListener("submit", previewSource);
    $("share-form")?.addEventListener("submit", saveShare);
    $("share-source")?.addEventListener("change", () => { $("share-scope").value = ""; $("share-gaps").value = ""; loadShare(); });
    $("share-action")?.addEventListener("change", shareAction);
    $("share-dialog")?.addEventListener("close", () => { if (!$("share-dialog").open) shareDraft = null; });
    $("bind-search").addEventListener("input", renderBindingOptions);
    $("progress-form").addEventListener("submit", saveProgress);
    $("progress-status").addEventListener("change", updateProgressHint);
    $("director-rule-form").addEventListener("submit", saveDirectorRule);
    $("director-auto").addEventListener("change", event => { $("director-owner").required = event.target.checked; });
    $("director-rule-dialog").addEventListener("close", () => { if (!$("director-rule-dialog").open) ruleDraft = null; });
    $("refresh-tasks").addEventListener("click", () => Promise.all([controller.refreshTasks(true), refreshDirector()]));
    $("refresh-sources").addEventListener("click", () => controller.updateSources().catch(error => notice(error.message)));
    $("source-url").addEventListener("input", () => { sourcePreview = null; ++previewSequence; $("source-preview").hidden = true; $("preview-source").disabled = false; });
    $("analysis-dialog").addEventListener("close", () => { if (analysis.model.visible) analysis.close(); });
    doc.addEventListener("change", event => {
      if (event.target.dataset?.directorSelect) {
        const id = event.target.dataset.directorSelect;
        const entry = director.current();
        const item = entry?.items.get(id);
        if (model.busy || !item || entry.pending || (item.selected && !item.canDeselect)) {
          event.target.checked = entry?.pending?.requirementId === id ? entry.pending.selected : entry?.drafts.get(id) ?? Boolean(item?.selected);
          return;
        }
        if (entry.snapshot.enabled || entry.drafts.has(id)) return director.stage(id, event.target.checked);
        return director.select(id, event.target.checked);
      }
      if (event.target.id === "progress-filter") { model.filter = event.target.value ? `progress:${event.target.value}` : "all"; render(); }
      if (event.target.id === "version-status") controller.mutate("/api/task-manager/version", { version: model.selectedVersion, status: event.target.value }).catch(error => notice(error.message));
    });
    doc.addEventListener("click", async event => {
      const newLink = event.target.closest("a[data-new-task]");
      if (newLink) {
        if (model.busy || model.loading) { event.preventDefault(); return; }
        const requirement = model.state.requirements.find(item => item.id === newLink.dataset.newTask);
        if (!requirement || requirement.binding?.taskId || (requirement.sharedDelivery && requirement.sharedDelivery.status !== "revoked")) { event.preventDefault(); notice("需求已更新，请重新选择未关联的需求。"); return; }
        if (!event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey && event.button === 0) {
          event.preventDefault();
          try {
            const result = await taskNavigator.openNew(model.projectId, requirement.id);
            if (result.focusError) notice(`新建任务已在原标签页打开，但未能切到前台：${result.focusError}`);
            else notice(result.reused && !result.focused ? "新建任务已在原标签页打开，请切换到该标签页填写并提交。" : "", false);
          } catch (error) { notice(error.message); }
        }
        return;
      }
      const taskLink = event.target.closest("a[data-open-task]");
      if (taskLink && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey && event.button === 0) {
        event.preventDefault();
        try {
          const result = await taskNavigator.open(model.projectId, taskLink.dataset.openTask);
          if (result.focusError) notice(`任务已在原标签页打开，但未能切到前台：${result.focusError}`);
          else notice(result.reused && !result.focused ? "已在原任务标签页定位到对应任务，请切换到该标签页查看。" : "", false);
        } catch (error) { notice(error.message); }
        return;
      }
      const button = event.target.closest("button");
      if (!button || button.disabled) return;
      try {
        if (button.id === "director-toggle") {
          const snapshot = director.current()?.snapshot;
          if (snapshot && !model.busy) await director.settings({ enabled: !snapshot.enabled });
        }
        else if (button.id === "director-update" && !model.busy) await director.updateQueue();
        else if (button.id === "director-retry") await director.refresh();
        else if (button.id === "director-rule") openDirectorRule();
        else if (button.id === "director-analysis-settings") await analysis.open(model.projectId, model.selectedVersion, false);
        else if (button.hasAttribute("data-analysis-open")) await analysis.open(model.projectId, model.selectedVersion);
        else if (button.dataset.materialChoice) await analysis.recoverMaterials(button.dataset.materialChoice);
        else if (button.id === "analysis-start") await analysis.start();
        else if (button.id === "analysis-cancel") await analysis.cancel();
        else if (button.id === "analysis-refresh") await analysis.refresh();
        else if (button.dataset.analysisRequirement) {
          const requirement = model.state.requirements.find(item => item.id === button.dataset.analysisRequirement);
          if (requirement) {
            if (!ownerMatches(requirement.owner, people.selected)) {
              people = peopleStore.select(model.projectId, "");
              model.notice = "该需求属于其他人员，已切换到全部人员。";
            }
            model.selectedRequirement = button.dataset.analysisRequirement; analysis.close();
          }
        }
        else if (button.dataset.closeDialog) closeDialog(button.dataset.closeDialog);
        else if (button.hasAttribute("data-close-detail")) { model.selectedRequirement = ""; render(); }
        else if (button.dataset.version) { model.selectedVersion = button.dataset.version; model.selectedRequirement = ""; model.filter = "all"; render(); }
        else if (button.dataset.filter) { model.filter = button.dataset.filter; render(); }
        else if (button.dataset.select) { model.selectedRequirement = button.dataset.select; render(); }
        else if (button.hasAttribute("data-open-source")) openSources();
        else if (button.hasAttribute("data-clear-filter")) { model.filter = "all"; model.search = ""; $("search").value = ""; render(); }
        else if (button.dataset.share) await openShare(button.dataset.share);
        else if (button.dataset.progress) openProgress(button.dataset.progress);
        else if (button.dataset.bind) await openBinding(button.dataset.bind);
        else if (button.dataset.unbind) {
          if (win.confirm("解除这条需求与执行任务的关联？需求和执行任务都会保留，之后可以重新关联。")) await controller.bind(button.dataset.unbind, "");
        }
        else if (button.dataset.bindTask) {
          if (bindingGeneration !== model.generation) { closeDialog("bind-dialog"); return; }
          try { await controller.bind(bindingRequirement, button.dataset.bindTask); closeDialog("bind-dialog"); }
          catch (error) { setError("bind-error", error.message); }
        }
        else if (button.id === "connect-source") await connectSource();
        else if (button.dataset.resolve) await resolveChange(button.dataset.resolve, button.dataset.action);
      } catch (error) { notice(error.message); }
    });
    async function refreshDirector() {
      const queue = director.current();
      const legacyRead = needsLegacyAnalysis(queue?.snapshot, model.context);
      if (await director.refresh() && queue === director.current() && !doc.hidden && !analysis.model.visible
          && legacyRead && needsLegacyAnalysis(queue.snapshot, model.context)) await analysis.refresh();
    }
    function refreshDashboard() { controller.refreshState(); refreshDirector(); }
    const poll = win.setInterval(() => { if (!doc.hidden) refreshDashboard(); }, 15000);
    doc.addEventListener("visibilitychange", () => { analysis.setPageVisible(!doc.hidden); if (!doc.hidden) refreshDashboard(); });
    win.addEventListener("focus", () => { if (!doc.hidden) { refreshDashboard(); if (analysis.model.visible) analysis.refresh(); } });
    win.addEventListener("storage", event => {
      if (event.key === null || event.key === PEOPLE_STORAGE_PREFIX + encodeURIComponent(model.projectId)) {
        resetPersonView(false); render();
      }
    });
    win.addEventListener("pagehide", event => {
      if (!event.persisted) { win.clearInterval(poll); taskNavigator.close(); analysis.stopPoll(); }
    });
    const initialQuery = new URL(win.location.href).searchParams;
    controller.initialize(initialQuery.get("project") || "", {
      version: initialQuery.get("materialsVersion") ?? initialQuery.get("version"),
      requirement: initialQuery.get("requirement"),
    }).then(() => {
      if (model.projectId === initialQuery.get("project")) {
        const target = model.state.requirements.find(r => r.id === initialQuery.get("requirement"));
        const focusVersion = initialQuery.get("version") || target?.version;
        if (focusVersion && model.state.requirements.some(r => versionKey(r) === focusVersion)) {
          model.selectedVersion = focusVersion;
          if (target && versionKey(target) === focusVersion) {
            // Following a deep link should not overwrite a person's saved filter.
            if (!ownerMatches(target.owner, people.selected)) showAllForFocus = model.generation;
            model.selectedRequirement = target.id;
          }
          render();
        }
      }
      const version = initialQuery.get("materialsVersion");
      if (version !== null && model.projectId === initialQuery.get("project") && model.state.requirements.some(row => text(row.version) === version)) {
        model.selectedVersion = version || UNASSIGNED;
        render();
        analysis.open(model.projectId, model.selectedVersion, false);
      }
    });
    return controller;
  }

  return { deliveryHref, deliveryFacts, attachDelivery, shareEvidence, UNASSIGNED, STAGES, PROGRESS, MAPPING_FIELDS, text, escapeHTML, ownerMatches, createPeopleStore, safeExternalURL, taskHref, newTaskHref, createTaskNavigator, taskAPI, formatTime, updatedVersion, normalizeState, suggestMapping, sourceSettingsError, taskSummarySignature, taskStatus, requirementStatus, deriveView, mapLimit, createHTTP, createController, renderRows, renderDetail, renderChanges, ANALYSIS_ACTIVE, createAnalysisController, analysisReportHref, analysisStaleReasons, renderAnalysisContent, mount };
});
