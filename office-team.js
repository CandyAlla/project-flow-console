// Keep the team separate from project UI drafts and task state. Milestones
// are a set, never counters incremented on refresh or on a task transition.
(() => {
  "use strict";
  const key = "devconductor.office.team.v1";
  const pets = [
    {name:"糯米", job:"需求分析师", short:"分析", color:"#ffe5bc", idle:"我的便签都排好队了。", treat:"这块饼干有小鱼的味道！", pat:"呼噜呼噜，再摸一下。"},
    {name:"豆包", job:"开发工程师", short:"开发", color:"#c5e5fd", idle:"先把键盘擦得亮亮的。", treat:"咔嚓！键盘上全是饼干屑。", pat:"尾巴快摇成风扇啦！"},
    {name:"栗子", job:"代码审查员", short:"审查", color:"#bde9d7", idle:"让我也休息一下眼睛。", treat:"检查过了，酥脆度满分。", pat:"嘿，眼镜都歪了！"},
    {name:"团子", job:"测试工程师", short:"测试", color:"#ebdbff", idle:"我去给手机充会儿电。", treat:"味道不错，可以再测一块吗？", pat:"长耳朵也要摸一摸。"},
    {name:"阿策", job:"版本总监", short:"总监", color:"#ffd3b1", idle:"有新动静我会告诉大家。", treat:"下午茶时间到！", pat:"好啦，我去巡视一圈。"}
  ];
  const goods = [
    {id:"star", name:"星星发卡", cost:0},
    {id:"flower", name:"小花发卡", cost:6},
    {id:"crown", name:"小皇冠", cost:18},
    {id:"decor", name:"办公室陈设", cost:30}
  ];
  function load(store) {
    const value = JSON.parse(store?.getItem(key) || "null");
    const rewards = new Map((Array.isArray(value?.rewards) ? value.rewards : []).filter(
      r => Array.isArray(r) && typeof r[0] === "string" && Number.isInteger(r[1]) && r[1] > 0 && r[1] < 8));
    let available = 0;
    for (const mask of rewards.values()) available += (mask & 1 ? 3 : 0) + (mask & 2 ? 1 : 0) + (mask & 4 ? 1 : 0);
    const owned = [];
    for (const g of goods) {
      if (!g.cost || (Array.isArray(value?.owned) && value.owned.includes(g.id) && available >= g.cost)) {
        owned.push(g.id);
        available -= g.cost;
      }
    }
    return {
      rewards, owned,
      gear: pets.map((_,i) => owned.includes(value?.gear?.[i]) && value.gear[i] !== "decor" ? value.gear[i] : ""),
      decor: owned.includes("decor") && value?.decor === true,
      affection: pets.map((_,i) => Number.isSafeInteger(value?.affection?.[i]) ? Math.max(0,value.affection[i]) : 0),
      care: Array.isArray(value?.care) ? value.care : []
    };
  }

  function create(getStore) {
    let store, data, localOnly = false;
    try { store = getStore(); data = load(store); }
    catch { data = load(null); localOnly = true; }
    function sync() {
      if (localOnly) return;
      try {
        const current = load(store);
        for (const [id,bits] of data.rewards) current.rewards.set(id,(current.rewards.get(id) || 0) | bits);
        data = current;
      } catch { localOnly = true; }
    }
    function save() {
      if (localOnly) return;
      try { store.setItem(key, JSON.stringify({...data, rewards:[...data.rewards]})); }
      catch { localOnly = true; }
    }
    function award(rows) {
      let dirty = false;
      for (const row of rows) {
        if (!row.id || !row.projectId || !row.office) continue;
        const {finished, reviewed, verified} = row.office;
        const bits = (finished === true ? 1 : 0) | (reviewed === true ? 2 : 0) | (verified === true ? 4 : 0);
        if (!bits) continue;
        const id = JSON.stringify([row.projectId,row.id]);
        const before = data.rewards.get(id) || 0;
        if ((bits | before) !== before) {
          if (!dirty) sync();
          data.rewards.set(id,(data.rewards.get(id) || 0) | bits);
          dirty = true;
        }
      }
      if (dirty) save();
    }
    function stats() {
      let finished = 0, reviewed = 0, verified = 0;
      for (const mask of data.rewards.values()) {
        if (mask & 1) finished++;
        if (mask & 2) reviewed++;
        if (mask & 4) verified++;
      }
      const earned = finished * 3 + reviewed + verified;
      const coins = earned - goods.reduce((n,g) => n + (data.owned.includes(g.id) ? g.cost : 0),0);
      const xp = pets.map((_,i) => finished * 10 + (i === 2 ? reviewed * 5 : i === 3 ? verified * 5 : 0) + data.affection[i]);
      return {...data, localOnly, xp, coins, finished, reviewed, verified};
    }
    // Clothing is shared and can be worn by several teammates at once.
    function equip(id,role) {
      sync();
      const item = goods.find(g => g.id === id);
      if (!item || !pets[role]) return false;
      if (!data.owned.includes(id)) {
        if (stats().coins < item.cost) return false;
        data.owned.push(id);
      }
      if (id === "decor") data.decor = !data.decor;
      else data.gear[role] = data.gear[role] === id ? "" : id;
      save();
      return true;
    }
    function care(role,kind,date = new Date()) {
      if (!Number.isInteger(role) || !pets[role] || !["eat","love"].includes(kind)) return 0;
      sync();
      const today = [date.getFullYear(),date.getMonth()+1,date.getDate()].join("-");
      if (data.care[0] !== today) data.care = [today];
      const action = role + "/" + kind;
      if (data.care.includes(action)) return 0;
      const xp = kind === "eat" ? 10 : 3;
      data.care.push(action);
      data.affection[role] += xp;
      save();
      return xp;
    }
    return {award, stats, sync, equip, care};
  }
  const api = {create, key, pets, goods};
  if (typeof window !== "undefined") window.OfficeTeam = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})();
