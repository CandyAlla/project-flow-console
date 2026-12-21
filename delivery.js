(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const esc = raw => String(raw ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[c]));
  const qs = values => new URLSearchParams(values).toString();
  const params = new URLSearchParams(location.search);
  let project = params.get("project"), version = params.get("version") || "", token;
  const task = params.get("task") || "", requirement = params.get("requirement") || "";
  const intake = params.get("intake") === "1", archived = params.get("archived") === "1";
  const href = data => "/delivery?" + qs({project,version,...data});
  const original = key => "/?" + qs({project,task:key});
  const manager = id => "/manager?" + qs({project,version,requirement:id || ""});
  const short = sha => sha ? `<code title="${esc(sha)}">${esc(sha.slice(0,10))}</code>` : "待核对";
  const pretty = value => value && Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString("zh-CN", {hour12:false}) : "未知";
  const platform = p => ({android:"Android",ios:"iOS"})[p] || p;
  const history = c => c.included === true ? "目标历史包含" : c.included === false ? "目标历史不含" : "包含关系待核";
  const options = (rows,current) => rows.map(([key, label]) => `<option value="${esc(key)}" ${key === current ? "selected" : ""}>${esc(label)}</option>`).join("");
  const list = items => items.length ? `<ul>${items.map(v => `<li>${esc(v)}</li>`).join("")}</ul>` : "";
  const facts = rows => `<div class="facts">${rows.map(([key,value]) => `<div><small>${esc(key)}</small><code>${esc(value || "未知")}</code></div>`).join("")}</div>`;
  const error = err => {
    $("message").className = "error";
    $("message").textContent = err.message || "读取失败，请重新核对。";
    $("message").scrollIntoView({block:"nearest"});
  };
  async function api(endpoint, query = {}, body) {
    const response = await fetch("/api/delivery/" + endpoint + "?" + qs(query), {
      method:body ? "POST" : "GET", cache:"no-store",
      headers:{"Content-Type":"application/json", "X-Requirement-Flow-Token":token || ""},
      body:body ? JSON.stringify({...body,project}) : undefined
    });
    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error(data.error || "交付服务不可用，请刷新。");
    return data;
  }
  function stats(rows) {
    return `<div class="stats">${rows.map(([label,n]) => `<div><small>${label}</small><strong>${n}</strong></div>`).join("")}</div>`;
  }
  function approvals(t) {
    if (t.acceptanceMode !== "device_after_commit") return t.approved ? "原任务人工已批准" : "提交前人工待验";
    return t.release.platforms.map(p => platform(p.platform) + " " +
      (p.device.failures?.length ? "有失败" : p.packageTested ? "实装已测" : p.device.passed ? "包待核" : "待测")).join(" · ");
  }
  function next(t) {
    const c = t.candidate;
    if (t.archivedAt) return "归档记录，只读";
    if (t.deliveryStatus?.next) return t.deliveryStatus.next;
    if (t.workflowMode === "analysis") return "只分析，查看原结论";
    if (t.queueState === "running" || t.queueState === "queued") return "等待当前任务";
    if (t.release.platforms.some(p => p.device.failures?.length)) return "开发核对失败与返修";
    if (t.queueState === "attention" && !c.commit) return "开发核对任务与未完成检查";
    if (c.commit && !c.registered) return "开发核对成果归属与补审";
    if (!t.approved && t.acceptanceMode !== "device_after_commit") return "验收人确认必测项";
    return c.issues[0] || t.release.platforms.flatMap(p => p.issues)[0] || "查阅交付记录";
  }
  function statusDetail(t, compact = false) {
    const status = t.deliveryStatus;
    if (!status || t.archivedAt) return `<span class="warn">${esc(next(t))}</span>`;
    const gate = status.preflight;
    const blockers = gate?.blockers || [];
    const risks = (status.risks || []).filter(r => !blockers.includes(r) && (compact || !t.candidate.issues.includes(r)));
    const ready = gate?.ready;
    const label = ready === false ? "验收前有阻塞" : blockers.length ? "验收条件待核实"
      : ready === true ? "预检未发现阻塞，启动时仍会复核" : "";
    const warning = (title, items) => {
      if (!title) return "";
      if (!items.length) return `<small>${esc(title)}</small>`;
      return compact ? `<details><summary class="warn">${esc(title)} · ${items.length} 项</summary>${list(items)}</details>`
        : `<div class="warn"><strong>${esc(title)}</strong>${list(items)}</div>`;
    };
    return `<div class="delivery-facts">
      <strong>${esc(status.progress)}</strong>
      <div>${status.owner ? `${esc(status.owner)} · ` : ""}${esc(next(t))}</div>
      ${warning(label, blockers)}${risks.length ? warning("需留意", risks) : ""}
    </div>`;
  }
  function packList(tasks) {
    const packs = new Map();
    tasks.filter(t => !t.archivedAt && t.workflowMode !== "analysis").forEach(t => {
      const c = t.candidate;
      for (const p of t.release.platforms) {
        if (t.acceptanceMode !== "device_after_commit" && !p.build) continue;
        const key = JSON.stringify([t.version,p.platform,c.branch,c.head || t.id,p.build?.buildId,p.build?.artifactSha256]);
        if (!packs.has(key)) packs.set(key, {p,c,items:[]});
        packs.get(key).items.push(t);
      }
    });
    if (!packs.size) return "";
    return `<section class="panel"><h2>出包与验收安排</h2><p class="sub">按版本、平台、分支、候选提交与产物分组。预约与原审批仍在任务的“审批与出包”。</p>
      <div class="packs">${[...packs.values()].map(({p,c,items}) => `<div class="pack">
        <h3>${platform(p.platform)} · ${esc(c.version || "版本待核")} · ${short(c.head)}</h3>
        <small>${esc(c.branch || "出包分支未知")} · ${esc(p.build?.buildId || "尚无构建回执")}</small>
        ${items.map(t => `<a href="${href({task:t.id})}">${esc(t.title)}</a><small>${t.deliveryStatus?.preflight?.ready === false ? "验收前有阻塞 · " : ""}${esc(t.deliveryStatus || t.candidate.included === true ? next(t) : "先核对缺少的任务提交")}${t.buildWindowAt ? " · " + pretty(t.buildWindowAt) : ""}</small>`).join("")}
      </div>`).join("")}</div></section>`;
  }
  function referrals(rows) {
    if (!rows.length) return "";
    return `<section class="panel"><h2>接入时的成果快照 · 待核对</h2><p class="sub">这里只记录归属线索。进入原任务核对当前差异、补审与登记后，可撤销待办并注明处理结果。</p>
      ${rows.map(r => `<article class="referral"><h3>${esc(r.goal)}</h3><p>${esc(r.expected)}</p>
        <small>${esc(r.actor)} · ${pretty(r.at)} · ${esc(r.note)}</small>
        ${facts([["起点",r.base],["成果",r.commit],["目标分支",r.branch],["当时的目标",r.head]])}
        <details><summary>逐笔影响路径</summary>${chain(r)}</details>
        <div class="tools">${r.task ? `<a href="${original(r.task)}">在原任务核对与补审</a>` :
          `<a href="/?${qs({project,deliveryDraft:r.id})}">核对当前成果并打开任务草稿</a>`}
          <button data-revoke="${esc(r.id)}">撤销待办</button></div></article>`).join("")}</section>`;
  }
  function bindRevoke(rows) {
    document.querySelectorAll("[data-revoke]").forEach(button => button.onclick = async () => {
      const row = rows.find(r => r.id === button.dataset.revoke);
      const actor = prompt("填写核对人");
      if (!actor) return;
      const note = prompt("填写撤销原因或处理结果。原任务与历史记录将保留。");
      if (!note) return;
      button.disabled = true;
      try {
        await api("intake", {}, {revoke:row.id, basis:row.basis, actor, note});
        location.reload();
      } catch (err) { error(err); button.disabled = false; }
    });
  }
  function renderBoard(data) {
    const {tasks,requirements} = data;
    const unbound = requirements.filter(r => !r.taskId && r.sharedDelivery?.status !== "confirmed");
    const overview = stats([["清单任务", tasks.length],["发现成果待登记",tasks.filter(t => t.deliveryStatus ? t.deliveryStatus.action === "reconcile" : !t.committed && t.candidate.commit).length],
      ["原任务未批准验收",tasks.filter(t => !t.approved && t.workflowMode !== "analysis").length],
      ["后续路径重叠",tasks.filter(t => t.candidate.overlap.length).length]]);
    const body = tasks.map(t => {
      const c = t.candidate, req = requirements.find(r => r.taskId === t.id);
      return `<article class="row"><div><strong>${esc(t.title || t.id)}</strong>
        <small>${esc([t.version || "独立任务",req?.owner,pretty(t.updatedAt)].filter(Boolean).join(" · "))}</small></div>
        <div>${short(c.commit)}<small>${t.deliveryStatus?.action === "upstream" ? "前置提交" : c.registered ? "已登记" : "未登记"} · ${history(c)}</small></div>
        <div>${esc(approvals(t))}<small>${c.overlap.length ? "重叠 " + c.overlap.length + " 个路径" : esc(c.branch || "目标待核对")}</small></div>
        <div>${statusDetail(t,true)}</div><a href="${href({task:t.id})}">查看依据 →</a></article>`;
    }).join("");
    $("content").innerHTML = overview + referrals(data.intakes) +
      `<section class="panel"><div class="bar"><h2>任务与交付缺口</h2><a href="${href({archived:archived ? "0":"1"})}">${version ? (archived ? "收起独立归档" : "含独立归档任务") : (archived ? "只看活跃任务" : "含归档任务")}</a></div>
      ${body || "<p>当前范围没有关联的执行任务。</p>"}</section>` +
      (data.enabled ? `<section class="panel"><div class="bar"><h2>需求覆盖 · ${requirements.length} 条</h2><a href="${manager("")}">核对负责人、手填进度与共同交付 →</a></div>
       <p class="sub">来源刷新时间 ${pretty(data.refreshedAt)} · ${unbound.length} 条尚未完全关联</p>
       ${requirements.map(r => `<div class="bar"><a href="${manager(r.id)}">${esc(r.title)}</a><small>${esc(r.owner || "负责人待定")} · ${r.taskId ? "直接关联" : r.sharedDelivery?.status === "confirmed" ? "共同实现" : `<a href="${href({intake:"1",requirement:r.id})}">核对已有成果</a>`}</small></div>`).join("")}</section>` : "") + packList(tasks);
    bindRevoke(data.intakes);
  }
  function chain(record) {
    return record.chain.map(item => `<code>${esc(item.commit)}</code>${list(item.paths)}`).join("");
  }
  function renderDetail(item) {
    const c = item.candidate, branch = c.branch, view = item.release;
    const readonly = item.archivedAt || item.workflowMode === "analysis" || ["queued","running"].includes(item.queueState);
    $("title").textContent = item.title || item.id;
    $("content").innerHTML = `<div class="bar"><a href="${href({})}">← 版本清单</a><a href="${original(task)}">查看原任务 →</a></div>
      <section class="panel"><div class="bar"><div><h2>${item.deliveryStatus ? "当前交付进度" : esc(next(item))}</h2><p class="sub">${esc(approvals(item))} · ${item.approved ? "原任务已批准" : "原任务未批准"} · ${item.acceptanceMode === "device_after_commit" ? "提交后设备验收" : "提交前人工验收"}</p></div>
      <span class="pill">${esc(item.version || "独立任务")}</span></div>
      ${item.deliveryStatus ? statusDetail(item) : ""}
      ${!readonly && ["reconcile","preflight"].includes(item.deliveryStatus?.action) ? `<a class="review-link" href="${original(task)}">到原任务核对提交范围与补审条件 →</a>` : ""}
      <form class="tools" id="branchForm"><label>本地出包分支 <input name="branch" value="${esc(branch)}" required maxlength="255"></label><button>只读比对</button></form>
      ${facts([["任务基线",c.base],["任务分支最新提交",c.taskHead], [item.deliveryStatus?.action === "upstream" ? "前置提交" : c.registered ? "原任务登记" : "发现的候选，未登记",c.recordedCommit || c.commit],["出包候选 · " + history(c),c.head]])}
      <p class="sub">证据按本次比对的分支与提交记录。清单默认使用原出包设置，切换分支后可在历史中核对旧记录。</p>
      <p>独立审查记录 · ${esc(({pass:"曾通过，按原任务核对受审范围",skipped:"跳过",needs_fix:"需返修"})[c.review] || "待核对")}</p>
      <div class="warn">${list(c.issues)}</div>
      <details><summary>任务变动 ${c.changedPaths.length} 个路径 · 后续重叠 ${c.overlap.length} 个</summary>${c.returnedToBase.length ? "<h3>已回到起点内容</h3>" + list(c.returnedToBase) : ""}<h3>与目标最终差异重叠</h3>${list(c.overlap)}<h3>变动路径</h3>${list(c.changedPaths)}</details>
      <details><summary>历史检查 · ${item.checks.length}</summary>${list(item.checks.map(ch => ch.id + " · " + ch.status))}</details></section>
      <section class="panel"><h2>构建、验证与运营反馈</h2>${readonly ? "<p>当前只读。任务执行中、已归档或仅供分析。</p>" : ""}<div id="evidence" aria-readonly="${Boolean(readonly)}"></div></section>`;
    $("branchForm").onsubmit = e => {
      e.preventDefault();
      location.assign(href({task,branch:new FormData(e.target).get("branch")}));
    };
    window.ReleaseEvidence.render($("evidence"),view,async payload => {
      if (readonly) throw new Error("请重新读取原任务。");
      const result = await api("evidence", {}, {task,branch:params.get("branch") || "",payload});
      return result.release;
    });
  }
  async function renderIntake(board) {
    $("title").textContent = "接入已有成果";
    const trees = (await api("worktrees",{project})).worktrees;
    const tasks = board.tasks.filter(t => !t.archivedAt && t.workflowMode !== "analysis");
    const reqs = board.requirements.filter(r => !r.taskId && r.sharedDelivery?.status !== "confirmed");
    const chosen = task || board.requirements.find(r => r.id === requirement)?.taskId || "";
    if ((chosen && !tasks.some(t => t.id === chosen)) || (requirement && !chosen && !reqs.some(r => r.id === requirement)))
      throw new Error("关联目标已变化，请返回版本清单重新选择。");
    $("content").innerHTML = `<a href="${href({})}">← 版本清单</a><section class="panel">
      <h2>先核对归属与实际差异</h2><p class="sub">优先选择原任务。仅凭标题不会自动关联。未提交修改可从原控制台的“已有 Worktree”继续核对。</p>
      <form id="compare"><div class="fields">
        <label>已有任务<select name="task">${options([["","无原任务"],...tasks.map(t => [t.id,t.title])],chosen)}</select></label>
        <label>未直接绑定的需求<select name="requirement">${options([["","手填目标或沿用任务"],...reqs.map(r => [r.id,r.title])],requirement)}</select></label>
        <label>目标<textarea name="goal" maxlength="2000"></textarea></label><label>期望与范围<textarea name="expected" maxlength="2000"></textarea></label>
        <label>目标本地分支<input name="branch" placeholder="例如 release/2.4.0" required></label>
        <label>起点的完整提交号<input name="base" required></label>
        <label>本地分支或工作树<select name="sourceBranch">${options([["","直接指定成果提交"],...trees.map(w => [w.branch,w.branch + (w.path ? " · " + w.path : " · 未检出")])],"")}</select></label>
        <label>成果的完整提交号<input name="commit" required></label>
      </div><button class="primary">只读比对</button></form></section><div id="result"></div>`;
    const form = $("compare"), f = form.elements;
    function setup() {
      const t = tasks.find(row => row.id === f.task.value);
      f.requirement.disabled = Boolean(t);
      f.goal.disabled = f.expected.disabled = Boolean(t || f.requirement.value);
      f.goal.required = f.expected.required = !f.goal.disabled;
      f.branch.value = t?.candidate.branch || "";
      f.base.value = t?.candidate.base || "";
      f.commit.value = t?.candidate.commit || "";
    }
    setup();
    f.task.onchange = () => { f.requirement.value = ""; setup(); };
    f.requirement.onchange = setup;
    f.sourceBranch.onchange = () => { f.commit.disabled = Boolean(f.sourceBranch.value); };
    let generation = 0;
    form.oninput = () => { generation++; $("result").replaceChildren(); };
    form.onsubmit = async event => {
      event.preventDefault();
      const attempt = ++generation;
      const input = {...Object.fromEntries(new FormData(form)), version};
      $("result").textContent = "正在核对本地提交与文件归属…";
      try {
        const {preview:r} = await api("preview",{},input);
        if (attempt !== generation) return;
        $("message").className = "";
        $("message").textContent = "比对完成，尚未登记任何成果。";
        $("result").innerHTML = `<section class="panel"><h2>${esc(r.goal)} · ${history(r)}</h2>
          ${facts([["候选成果",r.commit],["目标分支当前提交",r.head],["未提交路径",r.dirty.length + " 个"],["原审查记录",r.review]])}
          <p>${r.chain.length} 笔提交 · ${r.paths.length} 个路径 · ${r.later.length} 个与目标差异重叠</p>
          ${list(r.writers.map(s => "后台占用 · " + s))}${list(Object.entries(r.overlapping).map(([path,owners]) => path + " · " + owners.join("、")))}
          <details open><summary>逐笔变动与归属</summary>${chain(r)}${list(r.dirty.map(p => "未提交 · " + p))}${list(r.unattributed.map(p => "待确认归属 · " + p))}${list(r.mixed.map(p => "混合修改 · " + p))}${list(r.later.map(p => "目标差异 · " + p))}</details>
          ${r.blocked.length ? `<div class="warning">${list(r.blocked)}</div>` : `<form id="refer"><div class="fields">
          <label>核对人<input name="actor" maxlength="80" required></label><label>归属依据与待补审范围<input name="note" required maxlength="500"></label></div>
          <p class="sub">确认后只保存待核对记录。未开工且未绑定的需求会暂停新派发，已有任务仍受原授权约束。提交登记仍须原任务完成审查和授权。</p>
          <button class="primary">确认归属并接入待办</button></form>`}
          ${r.task ? `<a href="${original(r.task)}">去原任务核对检查、审查与登记条件 →</a>` : ""}</section>`;
        $("result").scrollIntoView({block:"start"});
        if ($("refer")) $("refer").onsubmit = async e => {
          e.preventDefault();
          const button = e.target.querySelector("button");
          button.disabled = true;
          try {
            await api("intake", {}, {...input, basis:r.basis,...Object.fromEntries(new FormData(e.target))});
            location.assign(href({version:r.version}));
          } catch (err) { error(err); button.disabled = false; }
        };
      } catch (err) { if (generation === attempt) { $("result").replaceChildren(); error(err); } }
    };
  }

  async function start() {
    $("reload").onclick = () => location.reload();
    const context = await api("context");
    token = context.token;
    project = project || context.projects[0]?.id;
    if (!context.projects.some(p => p.id === project)) throw new Error("项目不可用，请返回工作台核对本机配置。");
    $("office").href = "/office?" + qs({project});
    $("project").innerHTML = options(context.projects.map(p => [p.id,p.name]),project);
    $("project").disabled = false;
    $("project").onchange = e => location.assign(href({project:e.target.value, version:""}));
    if (task && !intake) {
      const {item} = await api("detail",{project,task,branch:params.get("branch") || ""});
      version = item.version;
      $("version").innerHTML = options([[version, version || "独立任务"]],version);
      $("message").textContent = "原记录更新于 " + pretty(item.updatedAt) + " · 分支包含关系仅反映本地历史";
      renderDetail(item);
      $("intake").hidden = Boolean(item.archivedAt || item.workflowMode === "analysis" || item.committed);
      $("intake").href = href({intake:"1",task});
      return;
    }
    const data = await api("board", {project, version,archived:archived ? "1":"0"});
    $("version").innerHTML = options([["","全部版本"],...[...new Set([...data.versions,version])].filter(Boolean)
      .map(v => [v,v === "__unassigned__" ? "未分配版本" : v])],version);
    $("version").disabled = false;
    $("version").onchange = e => location.assign(href({version:e.target.value}));
    $("manager").hidden = !data.enabled;
    $("manager").href = manager(requirement);
    $("intake").hidden = intake;
    $("intake").href = href({intake:"1",requirement});
    $("message").textContent = "读取于 " + pretty(data.readAt) + " · 本地记录，不会启动后台项目或刷新外部来源";
    if (data.errors.length || context.errors) error(new Error("部分记录未知，请核对项目设置。" + data.errors.map(r => r.profilePath + " " + r.error).join("、")));
    if (intake) await renderIntake(data);
    else renderBoard(data);
  }
  start().catch(error);
})();
