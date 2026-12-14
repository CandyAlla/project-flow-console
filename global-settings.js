(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else { root.DevConductorSettings = api; api.mount(root); }
})(typeof window === "object" ? window : globalThis, function () {
  "use strict";

  const EFFORTS = ["none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"];
  const WORKFLOW_HELP = {
    standard: "先澄清需求，再审阅完整方案后执行。适合复杂需求和跨模块修改。",
    direct: "先澄清需求，有问题时等待回答；问题解决后自动准备工作树并开始修改。提交仍需单独授权。",
    quick: "适合粘贴一项明确的小修改，核实确认后生成轻量执行单。"
  };
  const EXECUTION_HELP = {
    fast: "复用后台执行会话完成修改和自检，再进行独立审查。",
    standard: "分别使用实施和审查会话，适合复杂修改。"
  };
  const escapeHTML = value => String(value ?? "").replace(/[&<>"']/g, char => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);

  function snapshot(value) {
    if (!value || typeof value.revision !== "string" || !value.revision || !value.defaults
      || !Object.hasOwn(WORKFLOW_HELP, value.defaults.workflowMode)
      || !Object.hasOwn(EXECUTION_HELP, value.defaults.executionMode)
      || !Array.isArray(value.connections) || !value.connections.length) throw new Error("设置数据不完整，请重新读取。");
    const ids = new Set();
    for (const item of value.connections) {
      if (!item || typeof item.id !== "string" || !item.id || ids.has(item.id)
        || typeof item.model !== "string" || typeof item.reasoningEffort !== "string") throw new Error("连接设置数据不完整，请重新读取。");
      ids.add(item.id);
    }
    if (!ids.has(value.backgroundConnection)) throw new Error("默认后台连接不可用，请检查连接配置。");
    return value;
  }

  function draftOf(value) {
    return {
      defaults: { workflowMode: value.defaults.workflowMode, executionMode: value.defaults.executionMode },
      connections: value.connections.map(({ id, model, reasoningEffort }) => ({ id, model, reasoningEffort }))
    };
  }

  function createController(fetcher, onChange = () => {}) {
    const state = { current: null, draft: null, pending: "", error: "", status: "", stale: false, dirty: false };
    let token = "";
    const publish = () => { state.dirty = Boolean(state.current && JSON.stringify(state.draft) !== JSON.stringify(draftOf(state.current))); onChange(state); };

    async function jsonResponse(response) {
      let body;
      try { body = await response.json(); } catch (_) { body = { error: `本地服务返回了无法读取的内容（HTTP ${response.status}）。` }; }
      if (!response.ok || body?.ok === false) {
        const error = new Error(body?.error || `请求失败（HTTP ${response.status}）。`);
        error.status = response.status;
        throw error;
      }
      return body;
    }

    async function authenticate() {
      let response = await fetcher("/api/hub/projects", { cache: "no-store" });
      if ([403, 404, 405].includes(response.status)) response = await fetcher("/api/health", { cache: "no-store" });
      let body;
      try { body = await response.json(); } catch (_) { body = null; }
      if (!response.ok || typeof body?.token !== "string" || !body.token) throw new Error("无法取得本机控制令牌，请刷新页面或检查本地服务。");
      token = body.token;
    }

    async function request(options = {}, retry = true) {
      const response = await fetcher("/api/settings", {
        ...options, cache: "no-store", headers: { "Content-Type": "application/json", "X-Requirement-Flow-Token": token }
      });
      if (response.status === 403 && retry) { await authenticate(); return request(options, false); }
      return snapshot(await jsonResponse(response));
    }

    async function load() {
      if (state.pending) return false;
      state.pending = "load"; state.error = ""; state.status = "正在读取设置…"; publish();
      try {
        await authenticate();
        const value = await request();
        state.current = value; state.draft = draftOf(value); state.stale = false; state.status = "已读取当前设置";
        return true;
      } catch (error) { state.error = error.message || "无法读取设置，请检查本地服务。"; state.status = "读取失败"; return false; }
      finally { state.pending = ""; publish(); }
    }

    function setDefault(key, value) {
      if (state.pending || !state.draft || !Object.hasOwn(state.draft.defaults, key)) return;
      state.draft.defaults[key] = value; state.status = ""; publish();
    }

    function setConnection(id, key, value) {
      if (state.pending || !state.draft || !["model", "reasoningEffort"].includes(key)) return;
      const item = state.draft.connections.find(connection => connection.id === id);
      if (item) { item[key] = value; state.status = ""; publish(); }
    }

    async function save() {
      if (state.pending || !state.current || !state.dirty || state.stale) return false;
      state.pending = "save"; state.error = ""; state.status = "正在保存设置…"; publish();
      try {
        const value = await request({ method: "POST", body: JSON.stringify({ revision: state.current.revision, ...state.draft }) });
        state.current = value; state.draft = draftOf(value); state.status = "已保存，后续操作将使用新默认值";
        return true;
      } catch (error) {
        state.stale = error.status === 409;
        state.error = state.stale ? "设置已在其他页面或文件中更新。请先重新读取，再应用你的修改。" : error.message || "保存失败，请重试。";
        state.status = "尚未保存";
        return false;
      } finally { state.pending = ""; publish(); }
    }

    return { state, load, save, setDefault, setConnection };
  }

  function connectionHTML(item, index, background) {
    const inheritedModel = item.inheritedModel || "由连接自行决定";
    const inheritedEffort = item.inheritedReasoningEffort || "由连接自行决定";
    const effortOptions = [...new Set([...EFFORTS, ...(item.reasoningEffort ? [item.reasoningEffort] : [])])];
    return `<div class="connection" data-connection="${escapeHTML(item.id)}"><div class="connection-heading"><h3>${escapeHTML(item.label || item.id)}</h3>${background ? '<span class="badge">默认后台连接</span>' : ""}</div><div class="field-grid"><div class="field"><label for="connection-model-${index}">默认模型</label><input id="connection-model-${index}" data-connection-id="${escapeHTML(item.id)}" data-setting="model" type="text" list="model-suggestions" maxlength="128" autocomplete="off" spellcheck="false" value="${escapeHTML(item.model)}" placeholder="继承：${escapeHTML(inheritedModel)}" aria-describedby="connection-model-help-${index} connection-model-current-${index}"><p class="field-help" id="connection-model-help-${index}">留空时继承连接原有设置。</p><p class="field-current" id="connection-model-current-${index}">当前使用：${escapeHTML(item.effectiveModel || "由连接自行决定")}</p></div><div class="field"><label for="connection-effort-${index}">推理强度</label><select id="connection-effort-${index}" data-connection-id="${escapeHTML(item.id)}" data-setting="reasoningEffort" aria-describedby="connection-effort-help-${index}"><option value=""${item.reasoningEffort ? "" : " selected"}>继承连接设置（${escapeHTML(inheritedEffort)}）</option>${effortOptions.map(value => `<option value="${escapeHTML(value)}"${value === item.reasoningEffort ? " selected" : ""}>${escapeHTML(value)}</option>`).join("")}</select><p class="field-help" id="connection-effort-help-${index}">当前使用：${escapeHTML(item.effectiveReasoningEffort || "由连接自行决定")}。请选用该模型支持的档位。</p></div></div></div>`;
  }

  function connectionsHTML(value) {
    const primary = value.connections.find(item => item.id === value.backgroundConnection);
    const others = value.connections.filter(item => item !== primary);
    return connectionHTML(primary, 0, true) + (others.length ? `<details class="connection-other"><summary>其他连接（${others.length}）</summary>${others.map((item, index) => connectionHTML(item, index + 1, false)).join("")}</details>` : "");
  }

  function mount(win) {
    const doc = win.document;
    if (!doc?.getElementById("settings-form")) return null;
    const $ = id => doc.getElementById(id);
    let rendered = null;
    const controller = createController(win.fetch.bind(win), state => {
      $("settings-page").setAttribute("aria-busy", String(Boolean(state.pending)));
      $("settings-form").hidden = !state.current;
      $("settings-loading").hidden = Boolean(state.current) || !state.pending;
      $("retry-settings").hidden = Boolean(state.current) || Boolean(state.pending);
      $("settings-error").hidden = !state.error;
      $("settings-error").textContent = state.error;
      $("settings-fields").disabled = !state.current || Boolean(state.pending);
      $("reload-settings").disabled = Boolean(state.pending);
      $("reload-settings").textContent = state.dirty ? "重新读取，放弃修改" : "重新读取";
      $("save-settings").disabled = Boolean(state.pending) || !state.dirty || state.stale;
      $("save-settings").textContent = state.pending === "save" ? "正在保存…" : "保存设置";
      $("settings-status").textContent = state.status || (state.dirty ? "有尚未保存的修改" : "所有修改已保存");
      if (state.current && rendered !== state.current) {
        rendered = state.current;
        $("settings-connections").innerHTML = connectionsHTML(state.current);
        $("default-workflow").value = state.draft.defaults.workflowMode;
        $("default-execution").value = state.draft.defaults.executionMode;
      }
      if (state.draft) {
        $("workflow-help").textContent = WORKFLOW_HELP[state.draft.defaults.workflowMode] || "";
        $("execution-help").textContent = EXECUTION_HELP[state.draft.defaults.executionMode] || "";
      }
    });
    $("default-workflow").addEventListener("change", event => controller.setDefault("workflowMode", event.target.value));
    $("default-execution").addEventListener("change", event => controller.setDefault("executionMode", event.target.value));
    $("settings-connections").addEventListener("input", event => {
      if (event.target.dataset?.setting) controller.setConnection(event.target.dataset.connectionId, event.target.dataset.setting, event.target.value);
    });
    $("settings-form").addEventListener("submit", async event => { event.preventDefault(); if (event.currentTarget.reportValidity()) await controller.save(); });
    $("reload-settings").addEventListener("click", () => controller.load());
    $("retry-settings").addEventListener("click", () => controller.load());
    win.addEventListener("beforeunload", event => { if (controller.state.dirty) { event.preventDefault(); event.returnValue = ""; } });
    controller.load();
    return controller;
  }

  return { createController, draftOf, connectionsHTML, escapeHTML, mount };
});
