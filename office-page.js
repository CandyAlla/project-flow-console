// Standalone office. Read the Hub snapshot without launching project workers.
(() => {
  "use strict";
  const panel = window.AnimalOffice;
  if (!panel) return;
  let busy = false, timer;
  const chosen = () => new URLSearchParams(location.search).get("project") || "";
  const select = project => {
    history.replaceState(null, "", project ? "/office?" + new URLSearchParams({project}) : "/office");
    panel.filter(project);
  };
  panel.connect({select});
  async function read(path, signal, token) {
    const headers = token ? {"X-Requirement-Flow-Token":token} : {};
    const res = await fetch(path, {cache:"no-store", headers, signal});
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error("读取失败");
    return data;
  }
  async function refresh() {
    clearTimeout(timer);
    if (busy || document.hidden) return;
    busy = true;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 20000);
    try {
      const context = await read("/api/delivery/context", controller.signal);
      const {projects,token,hub} = context;
      if (!token || !Array.isArray(projects)) throw new Error();
      const data = await read(hub ? "/api/hub/inbox" : "/api/tasks", controller.signal, token);
      const selection = chosen();
      const exists = projects.some(p => p.id === selection);
      panel.update({projects, hub, projectId:hub ? "" : projects[0]?.id, rows:data.tasks,
        filter:exists ? selection : "", partial:!!(context.errors || data.errors?.length)});
      if (selection && !exists) select("");
    } catch { panel.fail(); }
    finally {
      clearTimeout(timeout);
      busy = false;
      if (!document.hidden) timer = setTimeout(refresh, 4000);
    }
  }
  document.addEventListener("visibilitychange",refresh);
  refresh();
})();
