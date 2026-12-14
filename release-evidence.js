// Local evidence register. No action here launches a job or talks to an external service.
(() => {
  "use strict";
  const kinds = {
    build: "构建回执", install: "实装身份", regression: "交叉回归", upgrade: "旧版本升级",
    backend: "事件与后台收件", release: "发布和开关", observation: "实验汇总",
    followup: "跟进建议与经验", applicability: "注明不适用", revoke: "撤销记录"
  };
  const fields = {
    build: "commit buildId appId version buildNumber artifactSha256",
    install: "runId artifactSha256",
    regression: "scenario method expected actual result",
    upgrade: "oldVersion oldBuild sample scenario method expected actual result",
    backend: "event side result",
    release: "channel published enabled rollout",
    observation: "channel experiment metric arm group value samples minimum unit currency denominator eligibility exposure sampling start end timezone",
    followup: "parentId action note requirementId knowledgeId",
    applicability: "area reason"
  };
  const labels = {
    commit: "构建来源的完整提交号", buildId: "构建 ID", appId: "应用标识", version: "安装包版本",
    buildNumber: "构建号", artifactSha256: "实际产物 SHA-256", runId: "当前真机轮次",
    scenario: "场景或用例编号", method: "验证方式", expected: "操作与预期", actual: "实际观察", result: "结果",
    oldVersion: "原安装包版本", oldBuild: "原构建号", sample: "脱敏旧档样本编号", event: "事件名", side: "证据来自",
    channel: "渠道", published: "已上架", enabled: "功能已启用", rollout: "发布比例（%）", experiment: "实验 ID",
    metric: "指标名称", arm: "组别", group: "分组名称", value: "指标值", samples: "样本量", minimum: "最低样本量",
    unit: "单位", currency: "币种（无则填 N/A）", denominator: "分母口径", eligibility: "入组条件", exposure: "曝光口径",
    sampling: "采样方式与比例", start: "观察开始（含时区）", end: "观察结束（含时区）", timezone: "报表时区",
    parentId: "关联记录", action: "处理建议", note: "问题与建议", requirementId: "已确认的新需求 ID",
    knowledgeId: "关联原任务经验", area: "不适用范围", reason: "原因", at: "实际发生或刷新时间（含时区）",
    source: "出处（脱敏编号或无参数链接）"
  };
  const choices = {
    method: {device: "真机", manual: "人工核对", simulation: "模拟环境"},
    side: {client: "客户端触发", server: "后台收件"},
    published: {unknown: "未知", yes: "是", no: "否"},
    arm: {test: "实验组", control: "对照组"},
    action: {observe: "继续观察", investigate: "调查异常", propose: "建议新需求"},
    result: {unknown: "待核实", passed: "观察符合预期", failed: "失败"},
    area: Object.fromEntries(["regression", "upgrade", "backend", "release", "observation"].map(k => [k, kinds[k]]))
  };
  choices.enabled = choices.published;
  const receipts = {unknown: "待核实", observed: "有对应记录", missing: "核查后缺失"};
  const optional = new Set("requirementId knowledgeId minimum unit currency denominator eligibility exposure sampling start end timezone".split(" "));
  const numbers = new Set(["samples", "value", "minimum", "rollout"]);
  const guidance = {
    build: "核对实际来源提交和产物摘要。更新构建后，旧包关联的验证、发布与实验记录留在历史中。",
    install: "先在原任务完成真机运行。填写该轮开始前实际安装的摘要与安装时间。系统会核对设备读数和独立来源。",
    regression: "按批准的交叉用例逐条记录，例如回流与首插资格同时命中。外部记录不能替代任务必测项。",
    upgrade: "每个旧包、样本和场景独立记录。核对覆盖安装、冷启动、进度与下一关，不用新安装或模拟结果代替。",
    backend: "同一事件分别登记客户端触发与后台收件。仅有客户端日志时，后台仍待核对。",
    release: "分别登记每个渠道。修改同一渠道的发布依据后，先前实验数据只保留历史。",
    observation: "每次导入一个组别，仅使用获授权的脱敏汇总。同一渠道、实验和指标下的两组口径须一致。资料不足时只显示原始观察值。",
    followup: "记录产品决定。可复制草稿交给原新建需求入口，再填写已确认的本项目需求 ID。经验保留与发布仍在原任务办理。",
    applicability: "写明不适用的依据。不会取消原必测要求或覆盖已有失败。"
  };
  function node(tag, text, cls) {
    const result = document.createElement(tag);
    if (text !== undefined) result.textContent = String(text);
    if (cls) result.className = cls;
    return result;
  }
  function button(label, fn) {
    const b = node("button", label);
    b.type = "button";
    b.addEventListener("click", fn);
    return b;
  }
  function section(title, open = false) {
    const block = node("details");
    block.open = open;
    block.append(node("summary", title));
    return block;
  }
  function link(title, path) {
    const a = node("a", title);
    a.href = path;
    return a;
  }
  function addOptions(control, options, empty) {
    if (empty) control.append(new Option(empty, ""));
    Object.entries(options).forEach(([key, text]) => control.append(new Option(text, key)));
  }
  function describe(row) {
    const d = row.data;
    return [kinds[row.kind], d.channel, d.scenario, d.oldVersion, d.sample, d.event, d.side && choices.side[d.side],
      d.metric, d.group, d.source].filter(Boolean).join(" · ");
  }
  function draft(view, p, row) {
    const d = row.data;
    return [d.note, "来源项目 " + view.projectId + " · " + (view.version || "版本待核对") + " · " + p.platform,
      "原任务 " + view.taskId, "候选提交 " + view.head, "交付记录 " + d.parentId + " · " + d.source].join("\n");
  }
  function render(container, view, submit, selected, notice) {
    const readonly = container.getAttribute?.("aria-readonly") === "true";
    const root = node("div", undefined, "release-evidence");
    container.replaceChildren(root);
    const original = "/?project=" + encodeURIComponent(view.projectId) + "&task=" + encodeURIComponent(view.taskId);
    root.append(node("h3", "实装、发布与业务反馈"),
      node("p", "手工记录仅作关联。这里不会启动设备、改变任务审批、发版或写回飞书。"),
      link("回原任务查看验收与经验", original));
    if (!view.receiptConfigured) root.append(node("p", "本机未配置独立构建与安装回执目录，实装来源保持待核实。", "re-hint"));
    const status = node("p", notice || "", "re-status");
    status.setAttribute("role", "status");
    root.append(status);
    const panels = node("div", undefined, "re-panels");
    root.append(panels);
    const action = node("div", undefined, "re-entry");
    if (!readonly) root.append(action);
    const platform = node("select");
    platform.setAttribute("aria-label", "记录平台");
    const kind = node("select");
    kind.setAttribute("aria-label", "记录类别");
    addOptions(kind, Object.fromEntries(Object.keys(fields).map(k => [k, kinds[k]])));
    const controls = node("div", undefined, "re-controls");
    controls.append(platform, kind);
    const formHost = node("div");
    action.append(node("h4", "登记或更新本地记录"), controls, formHost);
    let saving = false;
    async function save(payload, tracker) {
      if (readonly || saving || !root.isConnected) return;
      saving = true;
      const buttons = Array.from(root.querySelectorAll("button,select,input,textarea"));
      const enabled = buttons.filter(b => !b.disabled);
      enabled.forEach(b => { b.disabled = true; });
      tracker.textContent = "正在核对依据…";
      try {
        const updated = await submit({...payload, basis:view.basis});
        if (!root.isConnected) return;
        if (!updated || updated.taskId !== view.taskId || updated.projectId !== view.projectId)
          throw new Error("页面任务已变化，请刷新核对。");
        render(container, updated, submit, {platform:payload.platform, kind:payload.kind}, "记录已保存，可在下方历史中核对。");
      } catch (error) {
        tracker.textContent = error.message || "保存失败，请刷新核对。";
      } finally {
        saving = false;
        enabled.forEach(b => { b.disabled = false; });
      }
    }
    for (const p of view.platforms) {
      const name = p.platform === "ios" ? "iOS" : "Android";
      platform.append(new Option(name, p.platform));
      const block = node("section");
      const build = p.build ? p.build.version + " (" + p.build.buildNumber + ") · " + p.build.buildId : "待导入";
      block.append(node("h4", name), node("p", "构建 " + build + (p.buildVerified ? " · 受信来源一致" : " · 来源未核实")),
        node("p", p.packageTested ? "已核对该包的完整真机记录，发布状态另计" :
          p.installVerified ? "实装身份已核对，整包验收仍待核实" : "实装来源未核实"));
      const d = p.device;
      const checks = section("设备与用例 · " + (d.passed ? "完整真机记录" : d.subset ? "局部重测" : "待核实"));
      checks.append(node("p", "真机 " + (d.installedVersion || "无读数") + " · " + (d.runId || "暂无当前轮次")));
      if (d.emulatorStatus) checks.append(node("p", "模拟器有独立记录，不计真机。"));
      d.failures.forEach(f => checks.append(node("p", "未解决失败 · " + f, "re-alert")));
      const results = {passed:"通过", failed:"失败", not_run:"未测", needs_review:"待复核", blocked:"阻塞", pending:"待执行"};
      d.cases.forEach(c => checks.append(node("p", c.title + " · " + (results[c.status] || "待核实") +
        (c.evidence ? " · 有截图" : " · 无可核对截图"))));
      block.append(checks);
      const missing = section("核对事项 · " + p.issues.length);
      p.issues.forEach(item => missing.append(node("p", item)));
      block.append(missing);
      for (const row of p.active) {
        const card = section(describe(row), ["release", "upgrade", "regression", "backend", "followup"].includes(row.kind));
        const list = node("dl");
        for (const [field, value] of Object.entries(row.data)) {
          const options = row.kind === "backend" && field === "result" ? receipts : choices[field];
          list.append(node("dt", labels[field] || field), node("dd", options?.[value] || value));
        }
        card.append(list);
        if (row.kind === "followup") {
          const output = node("textarea");
          output.readOnly = true;
          output.rows = 4;
          output.value = draft(view, p, row);
          output.setAttribute("aria-label", "需求建议草稿");
          card.append(output, button("复制需求建议", async () => {
            output.select();
            try { await navigator.clipboard.writeText(output.value); status.textContent = "已复制。"; }
            catch { status.textContent = "已选中，请手动复制。"; }
          }));
          if (row.data.requirementId)
            card.append(link("打开已确认需求", "/?project=" + encodeURIComponent(view.projectId) +
              "&newRequirement=" + encodeURIComponent(row.data.requirementId)));
        }
        const actions = node("div", undefined, "re-controls");
        actions.append(button("载入更新", () => {
          platform.value = p.platform;
          kind.value = row.kind;
          editor(row.data);
          action.scrollIntoView({block:"nearest"});
        }), button("撤销", () => {
          const reason = window.prompt("撤销本条记录及依赖它的当前关联。请写明原因，原始历史会保留。");
          if (reason?.trim()) save({kind:"revoke", platform:p.platform, data:{eventId:row.id, reason:reason.trim()}}, status);
        }));
        if (!readonly) card.append(actions);
        block.append(card);
      }
      for (const comparison of p.comparisons) {
        const cmp = node("div", undefined, "re-summary");
        cmp.append(node("strong", [comparison.channel, comparison.experiment, comparison.metric].join(" · ")));
        for (const [k, g] of Object.entries(comparison.groups))
          cmp.append(node("p", choices.arm[k] + " " + g.value + " " + (g.unit || "") + " · 样本 " + g.samples));
        cmp.append(node("p", comparison.issues.length ? comparison.issues.join("，") :
          "实验组减对照组 " + Number(comparison.delta.toPrecision(8)) + "。只展示差值，未判定显著性或因果。"));
        block.append(cmp);
      }
      panels.append(block);
    }
    function editor(defaults) {
      const p = view.platforms.find(x => x.platform === platform.value);
      if (!p) return;
      const type = kind.value;
      const form = node("form");
      const grid = node("div", undefined, "re-grid");
      const inputs = {};
      const names = fields[type].split(" ");
      if (!["applicability", "followup"].includes(type)) names.push("at");
      names.push("source");
      const options = {...choices, parentId: Object.fromEntries(p.active.filter(r =>
        ["regression","upgrade","observation","backend","release"].includes(r.kind)).map(r => [r.id, describe(r)])),
        knowledgeId: Object.fromEntries(view.knowledge.map(r => [r.id, r.title + (r.status === "approved" ? " · 已审核" : " · 待核对")]))};
      if (type === "backend") options.result = receipts;
      for (const name of names) {
        const label = node("label", labels[name] + (optional.has(name) ? "（可选）" : ""));
        const input = node(options[name] ? "select" : "input");
        input.name = name;
        input.required = !optional.has(name);
        if (options[name]) addOptions(input, options[name], optional.has(name) ? "不关联" : "请选择");
        else {
          input.maxLength = 500;
          if (numbers.has(name)) {
            input.type = "number";
            input.step = ["samples", "minimum"].includes(name) ? "1" : "any";
            if (name !== "value") input.min = name === "minimum" ? "1" : "0";
            if (name === "rollout") input.max = "100";
          }
          if (["at","start","end"].includes(name)) input.placeholder = "2026-01-02T09:00:00+08:00";
          if (name === "timezone") input.placeholder = "Asia/Shanghai";
          if (name === "commit") input.placeholder = "请按实际构建回执填写";
          if (name === "runId") {
            input.value = p.device.runId;
            input.readOnly = true;
          }
        }
        if (defaults && Object.hasOwn(defaults,name)) input.value = defaults[name];
        inputs[name] = input;
        label.append(input);
        grid.append(label);
      }
      const report = node("p", "", "re-status");
      report.setAttribute("role","status");
      const importer = section("从脱敏 JSON 导入当前表单");
      const area = node("textarea");
      area.rows = 4;
      area.setAttribute("aria-label", "本地汇总 JSON");
      const sample = Object.fromEntries(names.map(name => [name, numbers.has(name) ? 0 :
        options[name] ? Object.keys(options[name]).join("|") : ""]));
      area.placeholder = JSON.stringify(sample);
      importer.append(node("p", "粘贴当前类别的字段对象，在当前平台、构建下预览后保存。请勿粘贴用户数据、密钥或原始日志。"),
        node("code", JSON.stringify(sample)), area, button("填入并核对", () => {
          try {
            const parsed = JSON.parse(area.value);
            if (!parsed || typeof parsed !== "object" || Array.isArray(parsed) ||
                Object.keys(parsed).some(k => !names.includes(k)) ||
                names.some(k => (!optional.has(k) || Object.hasOwn(parsed, k)) &&
                  (numbers.has(k) ? !Number.isFinite(parsed[k]) : typeof parsed[k] !== "string")) ||
                (type === "install" && parsed.runId !== p.device.runId))
              throw new Error("字段或类型与当前表单不匹配。");
            for (const name of names) inputs[name].value = parsed[name] ?? "";
            report.textContent = "已填入，请核对后保存。";
          } catch (error) { report.textContent = error.message; }
        }));
      const saveButton = node("button", "保存本地记录");
      saveButton.type = "submit";
      form.append(node("p", guidance[type], "re-hint"), importer, grid, report, saveButton);
      form.addEventListener("submit", event => {
        event.preventDefault();
        const data = {};
        for (const [key, input] of Object.entries(inputs)) {
          if (!input.value.trim() && optional.has(key)) continue;
          data[key] = numbers.has(key) ? input.valueAsNumber : input.value.trim();
        }
        save({platform:p.platform, kind:type, data}, report);
      });
      formHost.replaceChildren(form);
    }
    if (selected && view.platforms.some(p => p.platform === selected.platform)) platform.value = selected.platform;
    if (selected && Object.hasOwn(fields,selected.kind)) kind.value = selected.kind;
    platform.addEventListener("change", () => editor());
    kind.addEventListener("change", () => editor());
    if (!readonly) editor();
    const audit = section("全部记录与失效依据 · " + view.history.length);
    [...view.history].reverse().forEach(row => {
      const line = section([row.recordedAt.slice(0,19).replace("T"," ") + " UTC", row.platform, row.state, describe(row)].join(" · "));
      line.append(node("pre", JSON.stringify(row,null,2)));
      audit.append(line);
    });
    root.append(audit);
  }
  window.ReleaseEvidence = {render};
})();
