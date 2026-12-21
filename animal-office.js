// UI lives in a shadow tree. It only consumes task snapshots and navigation
// callbacks. Neither the office nor its pets have an execution / approval API.
(() => {
  "use strict";
  if (!window.OfficeState || !window.OfficeTeam || !window.createOfficeArt) return;
  const page = document.getElementById("office-page");
  const header = document.getElementById("office-header");
  const launcher = document.getElementById("office-launcher");
  const host = page || header || document.createElement("div");
  if (!host.isConnected) document.body.append(host);
  const root = host.attachShadow({mode:"open"});
  const $ = id => root.getElementById(id);
  const all = selector => Array.from(root.querySelectorAll(selector));
  const art = window.createOfficeArt();
  const {pets,goods} = OfficeTeam;
  const team = OfficeTeam.create(() => localStorage);
  const reduce = matchMedia("(prefers-reduced-motion: reduce)");
  const settingsKey = "devconductor.office.look.v1";
  const settings = () => {
    try { return JSON.parse(localStorage.getItem(settingsKey) || "{}") || {}; }
    catch { return {}; }
  };
  const prefs = settings();
  let night = !!prefs.night, silent = prefs.silent !== false, paused = !!prefs.paused;
  const collapsed = header ? "strip" : "mini";
  let mode = page ? "page" : !header && prefs.hide && launcher ? "hidden" : collapsed;
  let stripVisible = !!header, stripWidth = 0, returnFocus = launcher;
  let opened = false, nav = {}, scope = "", filter = "", projects = [], hub = false;
  let rows = [], tasks = [], actors = [], lastRows = null, status = "loading", lastRead = 0;
  let focus = 0, pinned = false, tab = "tasks", lastActivity = "", lastOptions = "";
  let now = 0, lastFrame = 0, animation = 0, transfer = null, reaction = null;
  let meeting = null, partyAt = -99, bubble = null, audio = null;
  let stats = team.stats(), room = 2, variant = 0, snooze = 0, readVersion = 0;
  const title = i => pets[i].name + " · " + pets[i].job;
  const count = n => n.toLocaleString("zh-CN");
  const issue = () => !["ok","partial"].includes(status);
  const reduced = () => paused || reduce.matches;
  const hidden = () => mode === "hidden" || document.hidden || (mode==="strip" && !stripVisible);
  function save(options) {
    try { localStorage.setItem(settingsKey, JSON.stringify({...settings(),...options})); } catch {}
  }
  function element(tag, name, text) {
    const el = document.createElement(tag);
    if (name) el.className = name;
    if (text != null) el.textContent = text;
    return el;
  }
  const paths = {
    volume:"M11 4 5 9H2v6h3l6 5z M15 8q4 4 0 8M18 5q7 7 0 14",
    mute:"M11 4 5 9H2v6h3l6 5zM16 9l6 6m0-6-6 6",
    moon:"M20.5 14A9 9 0 0 1 10 3.5 8.5 8.5 0 1 0 20.5 14ZM17 2v6m-3-3h6",
    sun:"M12 8a4 4 0 1 0 0 8a4 4 0 1 0 0-8M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5",
    minimize:"M5 17h14", expand:"M13 4h7v7m0-7L9 15M9 5H4v15h15v-5",
    meet:"M5 5h14a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-8l-5 4v-4H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2ZM8 11h.1m3.9 0h.1m3.9 0h.1",
    play:"M6 4v16l13-8Z",pause:"M9 5v14M15 5v14",
    close:"M6 6l12 12M18 6 6 18",back:"M11 5 4 12l7 7M4 12h16",
    grow:"M4 9V4h5m6 0h5v5m0 6v5h-5M9 20H4v-5",
    shrink:"M9 4v5H4m16 0h-5V4m0 16v-5h5M4 15h5v5"
  };
  function glyph(name) {
    return '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="'+paths[name]+'"/></svg>';
  }
  function button(id,name,label,pressed) {
    const b=$(id);
    b.innerHTML=glyph(name);b.title=label;b.setAttribute("aria-label",label);
    if (pressed!=null) b.setAttribute("aria-pressed",pressed);
  }

  root.innerHTML = `
    <link rel="stylesheet" href="/office.css">
    <div id="shell" hidden>
      <div id="strip" role="group" aria-label="动物办公室，点击伙伴查看任务" hidden>
        <canvas id="panorama" aria-hidden="true"></canvas>
      </div>
      <div id="dock">
        <button id="mini" aria-label="展开动物办公室" title="展开动物办公室，可拖动换位置">
          <canvas id="cat" aria-hidden="true"></canvas>
          <span id="dot"></span><span id="caption">动物办公室</span>
        </button>
        <button id="hide" aria-label="隐藏桌宠" title="隐藏，可从顶部动物办公室恢复">×</button>
      </div>
      <section id="window" aria-label="动物办公室" tabindex="-1">
        <header id="bar">
          <div class="brand"><canvas id="logo" aria-hidden="true"></canvas>
            <div><small>DEVCONDUCTOR</small><strong>动物办公室</strong></div>
          </div>
          <label class="project"><canvas id="projectIcon" aria-hidden="true"></canvas>
            <select id="project" aria-label="选择办公室"></select>
          </label>
          <div class="tools">
            <button id="light"></button><button id="sound"></button><button id="motion"></button>
            <button id="size"></button>
            <a id="expand" href="/office" target="_blank" rel="noopener" title="在新标签页打开完整办公室" aria-label="在新标签页打开完整办公室"></a>
            <a id="back" href="/" title="返回工作台" aria-label="返回工作台"></a>
            <button id="fold"></button>
          </div>
        </header>
        <div class="scene" id="scene">
          <canvas id="room" aria-hidden="true"></canvas>
          <div id="clock"><canvas id="sky" aria-hidden="true"></canvas><time id="time"></time></div>
          <button id="meet" aria-controls="meeting-menu" aria-expanded="false"></button>
          <div id="meeting-menu" hidden>
            <a id="standard-meeting" href="/office/meeting" target="_blank" rel="noopener">标准例会 ↗<small>讨论版本进度，生成纪要</small></a>
            <button id="standup">快速播报<small>只看工位状态，不调用 AI</small></button>
          </div>
          <div id="stations" role="group" aria-label="选择伙伴"></div>
          <div id="bubble" hidden></div>
        </div>
        <div class="panel">
          <section class="profile">
            <div id="avatar"><canvas id="portrait" aria-hidden="true"></canvas></div>
            <div class="identity">
              <div class="who"><strong id="who"></strong><b id="level"></b></div>
              <div id="job"></div>
              <div class="xp"><div class="meter"><div id="barXp"></div></div><span id="xp"></span></div>
            </div>
            <div class="care">
              <button id="pat"><canvas id="heart" aria-hidden="true"></canvas>摸摸</button>
              <button id="feed"><canvas id="food" aria-hidden="true"></canvas>投喂</button>
            </div>
          </section>
          <div class="team-info">
            <div id="sync"><i></i><span id="syncText"></span></div>
            <div id="totals"></div>
          </div>
        </div>
        <div class="switches" role="group" aria-label="办公室视图">
          <button id="tasks" data-tab="tasks">项目任务</button><button id="mine" data-tab="mine">伙伴任务</button>
          <button id="growth" data-tab="growth">团队成长</button>
          <button id="shop" data-tab="shop">装扮</button>
          <span id="balance"></span>
        </div>
        <div class="list" id="list" tabindex="0"></div>
        <button id="resize" title="拖动调整宽度，或用方向键调整" aria-label="调整办公室宽度"></button>
      </section>
      <div id="announce" role="status" class="sr"></div>
    </div>`;
  const shell=$("shell"), panel=$("window");
  $("hide").hidden=!launcher;
  $("expand").innerHTML=glyph("expand");
  $("back").innerHTML=glyph("back");
  button("fold","minimize",header?"收回顶部办公室":"收起为桌宠");
  const strip=$("strip");
  strip.hidden=!header;
  const desks=header?pets.map((pet,i)=>{
    const b=element("button","desk");
    b.type="button";
    const tag=element("span","tag");
    const name=element("strong","",pet.name);
    name.append(element("small","",pet.short));
    const state=element("span","desk-state");
    tag.append(name,state);
    b.append(tag);
    b.onclick=()=>{
      returnFocus=b;
      if(mode!=="float")setMode("float");
      choose(i);
    };
    strip.append(b);
    return {b,tag,state};
  }):[];
  const stations=pets.map((pet,i)=>{
    const b=element("button","station");
    const label=element("span","name");
    label.append(element("strong","",pet.name),element("small","",pet.short),element("b",""));
    b.append(label);b.onclick=()=>choose(i);
    $("stations").append(b);
    return b;
  });
  for (const [id,name] of [["logo","logo"],["heart","heart"],["food","snack"]]) art.icon($(id),name,{});
  function controls() {
    shell.classList.toggle("night",night);
    button("sound",silent?"mute":"volume",silent?"开启音效":"关闭音效",!silent);
    button("light",night?"sun":"moon",night?"切换到白天":"切换到夜晚",night);
    button("motion",reduced()?"play":"pause",reduce.matches?"系统已减少动态效果":paused?"恢复动画":"暂停动画，任务照常运行",!reduced());
    $("motion").disabled=reduce.matches;
    $("size").hidden=!!page;
    $("fold").hidden=!!page;
    $("back").hidden=!page;
    $("expand").hidden=!!page;
    $("resize").hidden=!!page;
    button("size",opened?"shrink":"grow",opened?"恢复浮窗":"放大办公室");
    $("meet").innerHTML=glyph("meet")+(meeting?"回工位":"开个会");
    $("meet").setAttribute("aria-pressed",!!meeting);
    art.icon($("sky"),"weather",{night});
  }
  function tone(notes) {
    if(silent) return;
    try {
      audio ??= new AudioContext();
      if(audio.state==="suspended")audio.resume();
      notes.forEach((freq,i)=>{
        const osc=audio.createOscillator(),level=audio.createGain(),at=audio.currentTime+i*.1;
        osc.type="triangle";osc.frequency.value=freq;
        level.gain.setValueAtTime(.001,at);level.gain.exponentialRampToValueAtTime(.055,at+.015);
        level.gain.exponentialRampToValueAtTime(.001,at+.19);
        osc.connect(level);level.connect(audio.destination);osc.start(at);osc.stop(at+.2);
      });
    } catch {silent=true;controls();}
  }
  function iconProject() {
    const options=hub ? [{id:"",name:"全部项目"},...projects] : projects;
    const signature=JSON.stringify(options);
    if (lastOptions!==signature) {
      lastOptions=signature;
      $("project").replaceChildren(...options.map(p=>new Option(p.name,p.id)));
    }
    const id=filter||scope;
    $("project").value=id;
    $("project").disabled=options.length<2;
    const label=projects.find(p=>p.id===id)?.name||"";
    const theme=/pawdoku/i.test(id+label)?0:/jam[ _-]*bus/i.test(id+label)?1:2;
    // New projects get stable variations of the scenery without profile edits.
    variant=theme===2 && id ? Array.from(id).reduce((h,ch)=>(Math.imul(h,31)+ch.codePointAt(0))>>>0,7):0;
    room=variant?variant%3:theme;
    art.icon($("projectIcon"),theme===2&&id?"folder":["paw","bus","fox"][theme],{});
    $("expand").href=id?"/office?"+new URLSearchParams({project:id}):"/office";
    $("standard-meeting").href="/office/meeting"+(id?"?"+new URLSearchParams({project:id}):"");
  }
  function placeSpeech(){
    if(!bubble || !panel.clientWidth)return;
    const b=$("bubble"),w=$("scene").clientWidth;
    const anchor=(meeting?art.seats[bubble.role]:art.X[bubble.role]-6)*w/art.W;
    const half=b.offsetWidth/2;
    let left=Math.min(w-half-5,Math.max(half+5,anchor));
    const right=$("meet"),clock=$("clock");
    if(b.offsetTop<right.offsetTop+right.offsetHeight+2)left=Math.min(left,right.offsetLeft-half-3);
    if(b.offsetTop<clock.offsetTop+clock.offsetHeight+2)left=Math.max(left,clock.offsetLeft+clock.offsetWidth+half+3);
    left=Math.max(half+2,Math.min(w-half-2,left));
    b.style.left=left+"px";
    b.style.setProperty("--tip",Math.max(10,Math.min(2*half-10,half+anchor-left))+"px");
  }
  function say(role,msg,seconds=3.2) {
    if (mode===collapsed || mode==="hidden") return;
    bubble={role,until:now+seconds};
    $("bubble").textContent=msg;$("bubble").hidden=false;
    $("announce").textContent=pets[role].name+"，"+msg;
    placeSpeech();
  }
  function hush(){bubble=null;$("bubble").hidden=true;}
  function speech(i) {
    if (issue())return status==="loading"?"让我看看任务清单…":"任务状态还没同步。";
    const lead=actors[i]?.items[0];
    if (!lead)return status==="partial"?"还有记录没读全。":pets[i].idle;
    const more=actors[i].items.length-1;
    return lead.view.label+(more?"，另有 "+more+" 项":"。");
  }
  function choose(i){
    focus=i;pinned=true;reaction=null;
    if(tab!=="shop")tab="mine";
    if(meeting)meeting.speakerAt=now;
    refresh(true);say(i,speech(i),meeting?Infinity:3.2);tone([420+i*90]);
  }
  function clearScene() {
    meetingMenu(false);
    if(tab==="mine")tab="tasks";
    meeting=transfer=reaction=null;partyAt=-99;lastRows=null;lastActivity="";
    pinned=false;focus=0;hush();controls();
  }
  function setMeeting(active){
    meeting=active?{start:now,speakerAt:now,previous:focus,wasPinned:pinned}:null;
    if(active){focus=0;pinned=true;transfer=null;}
    hush();controls();refresh(true);
    if(active)say(focus,speech(focus),Infinity);
  }
  function endMeeting(){
    focus=meeting.previous;pinned=meeting.wasPinned;
    setMeeting(false);
  }
  function play(kind){
    const before=stats.xp[focus],gain=team.care(focus,kind);
    stats=team.stats();reaction={id:focus,pose:kind,start:now};
    if (meeting) meeting.speakerAt=now;
    const up=Math.floor(stats.xp[focus]/100)>Math.floor(before/100);
    const line=kind==="eat"?pets[focus].treat:pets[focus].pat;
    refresh();say(focus,up?"升级啦！ Lv."+(1+Math.floor(stats.xp[focus]/100)):line+(gain?" +"+gain:""),2.6);
    tone(up?[523,659,784,1047]:kind==="eat"?[494,659]:[659,784]);
  }


  const rank=["blocked","waiting","working","queued","retry","external","idle","done"];
  const key=row=>JSON.stringify([row.projectId,row.id]);
  const roomRows=()=>filter?rows.filter(r=>r.projectId===filter):rows;
  function rebuild() {
    tasks=roomRows().map(row=>({row,view:OfficeState.describe(row)}))
      .filter(item=>item.view.kind!=="archived")
      .sort((a,b)=>rank.indexOf(a.view.kind)-rank.indexOf(b.view.kind) ||
        String(b.row.updatedAt||"").localeCompare(String(a.row.updatedAt||"")));
    actors=pets.map((_,i)=>{
      const items=tasks.filter(x=>x.view.role===i && x.view.kind!=="done");
      const running=items.filter(x=>x.view.kind==="working").length;
      const kind=issue()?"idle":running?"working":items[0]?.view.kind||"idle";
      return {kind, items, count:running||items.length};
    });
    if(!pinned)focus=tasks.find(x=>x.view.kind!=="done")?.view.role??0;
  }
  function workload(){
    let tokens=0,ms=0,hasTokens=false,hasTime=false,missing=false,timeGap=false;
    for(const {office:o} of roomRows()){
      if(Number.isSafeInteger(o?.reportedTokens)){tokens+=o.reportedTokens;hasTokens=true;}
      if(!o || o.coverage!=="complete")missing=true;
      if(Number.isSafeInteger(o?.activeMs)){ms+=o.activeMs;hasTime=true;}
      if(!o || o.missingTiming)timeGap=true;
    }
    const usage=hasTokens?count(tokens)+" Token"+(missing?"（部分上报）":""):"暂无 Token 回执";
    const time=hasTime?(ms<60000?Math.round(ms/1000)+" 秒":count(Math.round(ms/60000))+" 分钟")+(timeGap?"（计时不全）":""):"暂无计时";
    return usage+" · "+time;
  }
  function showGrowth(box){
    box.append(element("h3","","共同成长 · 所有项目"));
    const {finished,reviewed,verified}=stats;
    const line=element("div","medals");
    for(const [name,num,target] of [["首次完成",finished,1],["审查能手",reviewed,10],["验收达人",verified,10],["百项交付",finished,100]]){
      const medal=element("span",num>=target?"earned":"",name+" "+Math.min(num,target)+"/"+target);
      line.append(medal);
    }
    box.append(line,element("p","", "完成 "+finished+" 项 · 审查通过 "+reviewed+" 项 · 已验收 "+verified+" 项"));
    const cards=element("div","roster");
    pets.forEach((p,i)=>{
      const b=element("button","",p.name+" Lv."+(1+Math.floor(stats.xp[i]/100)));
      b.onclick=()=>choose(i);cards.append(b);
    });
    box.append(cards,element("h3","","当前办公室用量 · 含归档"),element("p","",issue()?"等待同步":workload()),
      element("p","muted","只统计已报告的模型用量。Token 和活跃时间不决定经验或金币。"),
      element("p","muted","每项任务首次完成，全员 +10 经验，团队 +3 金币。审查通过和验收通过各给对应伙伴 +5 经验、团队 +1 金币。每只伙伴每日首次摸摸 +3、投喂 +10 经验。"),
      element("p","muted",stats.localOnly?"浏览器存储不可用，本页成长仅临时保留。":"按本浏览器读到的任务记录累计，含有完成依据的归档任务。每 100 经验升一级。"));
  }
  function wardrobe(box){
    box.append(element("h3","",pets[focus].name+"的装扮 · 购买后全队可用"));
    const items=element("div","wardrobe");
    for(const g of goods){
      const owned=stats.owned.includes(g.id);
      const worn=g.id==="decor"?stats.decor:stats.gear[focus]===g.id;
      const portrait=element("canvas","");
      const b=element("button",worn?"equipped":"");
      if(g.id==="decor")art.icon(portrait,"star",{});
      else art.portrait(portrait,focus,{roles:pets.map(()=>({kind:"idle",accessory:g.id})),time:0,reduced:true});
      b.append(portrait,element("strong","",g.name),element("small","",worn?"已使用 · 取下":owned?"使用":"购买 · "+g.cost+" 金币"));
      b.disabled=!owned&&stats.coins<g.cost;
      b.onclick=()=>{
        if(team.equip(g.id,focus)) {
          stats=team.stats();refresh(true);tone([784,988]);
          say(focus,worn?"收好啦！":"换好啦！");
        }
      };
      items.append(b);
    }
    box.append(items,element("p","muted","点击工位切换伙伴。装扮只使用本地金币，与真实预算无关。"));
  }
  function listTasks(box){
    if(issue()){
      box.append(element("p","empty",status==="loading"?"正在读取任务…":"暂时无法同步任务，恢复连接后会自动更新。"));
      return;
    }
    const list=tab==="mine"?tasks.filter(x=>x.view.role===focus):tasks;
    if(!list.length){
      box.append(element("p","empty",status==="partial"?"部分记录未读到，暂时没有可显示的任务。":
        tab==="mine"?pets[focus].name+"手上暂时没有任务。":roomRows().length?"当前没有未归档任务，伙伴们正在休息。":"还没有任务，伙伴们正在休息。"));
      return;
    }
    for(const {row,view:v} of list){
      const item=element("a","item");
      const projectName=projects.find(p=>p.id===row.projectId)?.name||row.projectId;
      item.href="/?"+new URLSearchParams({project:row.projectId,task:row.id});
      if(!nav.open){item.target="_blank";item.rel="noopener";}
      else item.onclick=e=>{
        if(e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return;
        e.preventDefault();
        if(issue())return;
        const ok=nav.open(row.projectId,row.id);
        if(ok!==false)setMode(collapsed);
        else say(focus,"请等当前操作结束再打开。");
      };
      const prefix=[!scope&&!filter?projectName:"",row.version].filter(Boolean).join(" · ");
      const text=element("div","copy");
      text.append(element("strong","",(prefix?prefix+" · ":"")+(row.title||"未命名任务")));
      const detail=[row.office?.directed?"总监派发":"",v.owner,v.next].filter(Boolean).join(" · ");
      if(detail)text.append(element("small","",detail));
      const label=element("span","label",pets[v.role].name+" · "+v.label);
      label.dataset.kind=v.kind;
      item.append(label,text,element("span","chev","›"));
      box.append(item);
    }
  }
  function renderList(reset){
    const box=$("list"),scroll=box.scrollTop;
    const hash=JSON.stringify([status,tab,tab==="mine"?focus:null,
      tab==="growth"||tab==="shop"?[focus,stats.xp,stats.gear,stats.coins,stats.decor,workload()]:
      tasks.map(({row,view})=>[row.projectId,row.id,row.title,row.version,row.office?.directed,view])]);
    if(!reset&&hash===lastActivity)return;
    const active=root.activeElement;
    const slot=box.contains(active)?[...box.querySelectorAll("button,a")].indexOf(active):-1;
    lastActivity=hash;
    const fragment=document.createDocumentFragment();
    if(tab==="growth")showGrowth(fragment);
    else if(tab==="shop")wardrobe(fragment);
    else listTasks(fragment);
    box.replaceChildren(fragment);
    box.scrollTop=reset?0:scroll;
    if(slot>=0&&!reset)box.querySelectorAll("button,a")[slot]?.focus({preventScroll:true});
  }
  function refreshStrip(){
    const compact={working:"进行中",queued:"排队中",waiting:"待处理",blocked:"受阻",external:"等外部",retry:"待续接",idle:"待命"};
    desks.forEach(({b,tag,state},i)=>{
      const items=issue()?[]:actors[i]?.items||[];
      const lead=items[0]?.view;
      const kind=issue()||(!lead&&status==="partial")?"unknown":lead?.kind||"idle";
      const note=issue()?(status==="loading"?"同步中":"未同步"):lead?.label||(status==="partial"?"待核对":"休息中");
      const count=items.length;
      const short=note.replace(/^正在/,"");
      const brief=short.length<=4?short:compact[kind];
      state.textContent=count>1?compact[kind]+" "+(count>99?"99+":count):brief;
      b.dataset.kind=kind;
      tag.dataset.short=brief;
      b.title=title(i)+" · "+note+(count>1?"，共 "+count+" 项":"")+"，点击查看任务";
      b.setAttribute("aria-label",b.title);
      b.setAttribute("aria-expanded",mode==="float"&&i===focus);
    });
  }
  function refresh(reset=false) {
    const num=kind=>tasks.filter(x=>x.view.kind===kind).length;
    const todo=num("blocked")+num("waiting");
    const label=issue()?status==="loading"?"同步中":"未同步":status==="partial"?"部分未同步":
      todo?todo+" 待处理":num("working")?num("working")+" 运行中":
      num("queued")?num("queued")+" 排队":num("external")?"等待外部":num("retry")?"等待续接":"动物办公室";
    $("caption").textContent=label;
    $("dot").hidden=!todo||issue();
    $("dot").textContent=todo>99?"99+":todo;
    $("mini").setAttribute("aria-label","展开动物办公室，"+label);
    if(header)refreshStrip();
    if(mode===collapsed||mode==="hidden"){draw();return;}
    shell.classList.toggle("meeting",!!meeting);
    stations.forEach((b,i)=>{
      b.style.left=(meeting?art.seats:art.X)[i]/art.W*100+"%";
      b.setAttribute("aria-pressed",i===focus);
      const n=issue()?0:actors[i]?.items.length||0;
      b.querySelector("b").hidden=!n;
      b.querySelector("b").textContent=n>99?"99+":n;
      b.setAttribute("aria-label",title(i)+"，"+(issue()?label:n+" 项任务"));
      b.dataset.kind=actors[i]?.kind||"idle";
    });
    $("avatar").style.backgroundColor=pets[focus].color;
    $("who").textContent=pets[focus].name;
    const xp=stats.xp[focus];
    $("level").textContent="Lv."+(Math.floor(xp/100)+1);
    $("xp").textContent=xp%100+"/100";
    $("barXp").style.width=xp%100+"%";
    const first=actors[focus]?.items[0]?.view;
    $("job").textContent=pets[focus].job+" · "+(issue()?label:first?.label||(status==="partial"?"待核对":"休息中"));
    $("balance").textContent=count(stats.coins)+" 金币";
    $("mine").textContent=pets[focus].name+"的任务";
    $("tasks").textContent=(scope||filter?"项目任务":"全部任务")+" "+(issue()?"":tasks.length);
    for(const b of all("[data-tab]"))b.setAttribute("aria-pressed",b.dataset.tab===tab);
    $("sync").dataset.status=status;
    const stamp=lastRead?new Date(lastRead).toLocaleTimeString("zh-CN",{hour12:false}):"";
    $("syncText").textContent=({ok:"已同步",partial:"部分记录未同步",stale:"连接中断",loading:"同步中"})[status]+(stamp?" · "+stamp:"");
    $("totals").textContent=issue()?"等待最新任务状态":num("working")+" 运行 · "+num("queued")+" 排队 · "+todo+" 待处理 · "+num("external")+" 等外部";
    renderList(reset);draw();
    if(mode==="float"&&panel.getBoundingClientRect().bottom>innerHeight-8)fit();
  }
  function draw(){
    if(hidden())return;
    const date=new Date();
    const opts={time:now,night,project:room,variant,roles:pets.map((_,i)=>({
      kind:issue()?"idle":actors[i]?.kind||"idle",count:issue()?0:actors[i]?.count||0,accessory:stats.gear[i]})),
      focus,meeting,transfer,reaction,partyAt,reduced:reduce.matches,paused,decor:stats.decor,
      hour:date.getHours(),minute:date.getMinutes()};
    if(header&&stripVisible&&stripWidth)art.strip($("panorama"),{...opts,width:stripWidth});
    if(mode==="strip")return;
    if(mode==="mini"){
      opts.roles[0].kind=issue()?"idle":tasks[0]?.view.kind||"idle";
      art.mini($("cat"),0,opts);
    }else{
      $("time").textContent=date.toLocaleTimeString("zh-CN",{hour:"2-digit",minute:"2-digit",hour12:false});
      art.room($("room"),opts);art.portrait($("portrait"),focus,opts);
    }
  }
  function tick(){
    animation=0;
    if(hidden())return;
    const stamp=performance.now();
    now+=Math.max(0,Math.min(.5,(stamp-lastFrame)/1000));lastFrame=stamp;
    if(transfer&&now-transfer.start>=1.65)transfer=null;
    if(reaction&&now-reaction.start>=1.9)reaction=null;
    if(bubble&&now>=bubble.until){
      hush();if(meeting)say(focus,speech(focus),Infinity);
    }
    if(meeting&&!reduced()&&!reaction&&now-meeting.speakerAt>4){
      if(focus===4)endMeeting();
      else {focus++;meeting.speakerAt=now;refresh();say(focus,speech(focus),Infinity);}
    }
    draw();
    schedule();
  }
  function schedule(){
    clearTimeout(animation);
    if(hidden())return;
    if(reduced()&&!reaction&&!Number.isFinite(bubble?.until))return;
    animation=setTimeout(tick,reduced()?150:mode==="mini"?180:mode==="strip"&&!transfer?110:66);
  }
  function syncView(reset=false) {
    stats=team.stats();rebuild();refresh(reset);
    if(meeting&&!reaction&&(!bubble||$("bubble").textContent!==speech(focus)))say(focus,speech(focus),Infinity);
    schedule();
  }
  function syncError(next="stale"){
    if(status===next)return;
    lastRows=null;status=next;transfer=null;partyAt=-99;hush();rows=[];syncView();
  }
  function update(data){
    if(!Array.isArray(data.rows))return syncError();
    const id=data.projectId||"";
    const ids=new Set();
    let missing=!!data.partial;
    const result=[];
    for (const row of data.rows) {
      if(!row?.id || !id&&!row.projectId || id&&row.projectId&&id!==row.projectId){missing=true;continue;}
      const item={...row,projectId:id||row.projectId};
      const k=key(item);
      if(ids.has(k)){missing=true;continue;}
      ids.add(k);result.push(item);
    }
    hub=!!data.hub;
    projects=(data.projects||[]).map(p=>({id:p.id,name:p.name||p.id}));
    const nextFilter=data.filter??"";
    const changed=scope!==id||filter!==nextFilter;
    if(changed)clearScene();
    scope=id;filter=nextFilter;rows=result;
    lastRead=Date.now();status=missing?"partial":"ok";
    clearTimeout(snooze);
    snooze=setTimeout(()=>syncError(),data.ttl||30000);
    const snapshot=new Map(rows.map(row=>[key(row),row]));
    if(lastRows&&!missing&&!meeting&&!hidden()){
      for(const row of rows){
        if(filter&&row.projectId!==filter)continue;
        const old=lastRows.get(key(row));
        if(!old||old.archivedAt||row.archivedAt)continue;
        if(row.office?.finished===true&&old.office?.finished===false&&OfficeState.describe(row).kind==="done"){
          partyAt=now;tone([523,659,784,1047]);say(4,"任务完成，大家辛苦啦！");
          break;
        }
        const edge=OfficeState.transition(old,row);
        if(edge&&!reduced()&&mode!=="mini")transfer={...edge,start:now};
      }
    }
    lastRows=missing?null:snapshot;
    team.award(rows);
    iconProject();syncView(changed);
  }


  function position(x,y,width) {
    const w=Math.min(innerWidth-16,Math.max(Math.min(innerWidth-16,530),Math.min(1220,width)));
    panel.style.width=w+"px";
    panel.style.left=Math.max(8,Math.min(x,innerWidth-w-8))+"px";
    panel.style.top=Math.max(8,Math.min(y,innerHeight-panel.offsetHeight-8))+"px";
    placeSpeech();
  }
  function placeDock(point){
    if(!point)return;
    const dock=$("dock");
    dock.style.left=Math.max(10,Math.min(innerWidth-dock.offsetWidth-12,point.x))+"px";
    dock.style.top=Math.max(8,Math.min(innerHeight-dock.offsetHeight-10,point.y))+"px";
    dock.style.right="auto";dock.style.bottom="auto";
  }
  function fit(){
    if(mode==="mini")return placeDock(settings().dock);
    if(mode!=="float")return;
    const saved=settings().rect;
    const w=opened?Math.min(innerWidth-24,1170):Number(saved?.width)||810;
    position(opened?(innerWidth-w)/2:saved?.x??innerWidth-w-22,
      opened?20:saved?.y??innerHeight-20,w);
  }
  function draggable(el,resize){
    let start;
    el.addEventListener("pointerdown",e=>{
      if(opened||mode!=="float"||e.button!==0||(!resize&&e.target.closest("button,a,label,select")))return;
      start={x:e.clientX,y:e.clientY,box:panel.getBoundingClientRect()};
      el.setPointerCapture(e.pointerId);e.preventDefault();
    });
    el.addEventListener("pointermove",e=>{
      if(!start||!el.hasPointerCapture(e.pointerId))return;
      const {x,y,width}=start.box,dx=e.clientX-start.x;
      if(resize)position(x+dx,y,width-dx);
      else position(x+dx,y+e.clientY-start.y,width);
    });
    el.addEventListener("lostpointercapture",()=>{
      if(!start)return;
      start=null;
      const {x,y,width}=panel.getBoundingClientRect();
      save({rect:{x,y,width}});
    });
  }
  draggable($("bar"),false);draggable($("resize"),true);
  $("resize").onkeydown=e=>{
    if(opened||!["ArrowLeft","ArrowRight"].includes(e.key))return;
    e.preventDefault();const dx=e.key==="ArrowLeft"?-40:40;
    const box=panel.getBoundingClientRect();
    position(box.x+dx,box.y,box.width-dx);
    const {x,y,width}=panel.getBoundingClientRect();save({rect:{x,y,width}});
  };
  function setMode(next,first=false){
    meetingMenu(false);
    if(meeting)endMeeting();
    hush();transfer=reaction=null;
    mode=next;
    if(!first&&!header)save({hide:next==="hidden"});
    shell.dataset.mode=mode;
    shell.hidden=mode==="hidden";
    panel.hidden=mode===collapsed||mode==="hidden";
    $("dock").hidden=mode!=="mini";
    launcher?.setAttribute("aria-expanded",mode==="float");
    controls();refresh(true);fit();schedule();
    if(!first)(mode==="mini"?$("mini"):mode==="strip"?returnFocus:mode==="hidden"?launcher:panel)?.focus({preventScroll:true});
  }
  let drag=null, moved=false;
  $("mini").onpointerdown=e=>{
    if(e.button!==0)return;
    moved=false;
    drag={x:e.clientX,y:e.clientY,box:$("dock").getBoundingClientRect()};
    $("mini").setPointerCapture(e.pointerId);
  };
  $("mini").onpointermove=e=>{
    if(!drag||!$("mini").hasPointerCapture(e.pointerId))return;
    const dx=e.clientX-drag.x,dy=e.clientY-drag.y;
    if(!moved&&Math.hypot(dx,dy)<5)return;
    moved=true;
    placeDock({x:drag.box.x+dx,y:drag.box.y+dy});
  };
  $("mini").onlostpointercapture=()=>{
    drag=null;
    if(moved){
      const {x,y}=$("dock").getBoundingClientRect();
      save({dock:{x,y}});
    }
  };
  $("mini").onclick=e=>{if(!moved||!e.detail)setMode("float");};
  $("hide").onclick=()=>setMode("hidden");
  $("fold").onclick=()=>setMode(collapsed);
  $("size").onclick=()=>{opened=!opened;panel.classList.toggle("large",opened);controls();fit();};
  function meetingMenu(show){
    $("meeting-menu").hidden=!show;
    $("meet").setAttribute("aria-expanded",String(show));
  }
  $("meet").onclick=()=>{meeting?endMeeting():meetingMenu($("meeting-menu").hidden);};
  $("standup").onclick=()=>{setMeeting(true);tone([523,659]);};
  $("project").onchange=e=>{if(nav.select?.(e.target.value)===false)iconProject();};
  $("feed").onclick=()=>{play("eat");schedule();};
  $("pat").onclick=()=>{play("love");schedule();};
  $("light").onclick=()=>{night=!night;save({night});controls();draw();tone(night?[659,440]:[440,659]);};
  $("sound").onclick=()=>{silent=!silent;save({silent});controls();tone([523,659,784]);};
  $("motion").onclick=()=>{paused=!paused;save({paused});transfer=null;controls();draw();schedule();};
  for(const b of all("[data-tab]"))b.onclick=()=>{
    tab=b.dataset.tab;
    if(tab==="tasks"&&!meeting)pinned=false;
    if(tab==="mine"||tab==="shop")pinned=true;
    rebuild();refresh(true);
  };
  root.addEventListener("click",e=>{
    if(!e.target.closest("#meet"))meetingMenu(false);
    schedule();
  });
  root.addEventListener("keydown",e=>{
    if(e.key==="Escape"&&!$("meeting-menu").hidden){
      e.stopPropagation();meetingMenu(false);$("meet").focus();return;
    }
    if(e.key==="Escape"&&mode==="float"){e.stopPropagation();setMode(collapsed);}
  });
  function safe(fn){
    return (...args)=>{
      try { return fn(...args); }
      catch(error){ console.warn("办公室暂时不可用",error.name); }
    };
  }
  window.AnimalOffice=Object.freeze({
    connect(callbacks){nav=callbacks;},
    beginRead(active){
      if(!active)return null;
      const id=++readVersion;
      return ()=>id===readVersion;
    },
    update:safe(update),
    loading:safe(data=>{
      readVersion++;clearTimeout(snooze);clearScene();lastRead=0;
      if(data){
        scope=data.projectId||"";filter="";hub=!!data.hub;
        projects=data.projects.map(p=>({id:p.id,name:p.name||p.id}));
        iconProject();
      }
      rows=[];status="loading";syncView(true);
      snooze=setTimeout(()=>syncError(),30000);
    }),
    fail:safe(()=>{readVersion++;syncError();}),
    filter:safe(id=>{filter=id;clearScene();iconProject();syncView(true);})
  });
  window.addEventListener("resize",()=>{fit();placeSpeech();});
  document.addEventListener("visibilitychange",()=>{lastFrame=performance.now();schedule();});
  window.addEventListener("storage",e=>{
    if(e.key===OfficeTeam.key){
      team.sync();stats=team.stats();refresh();
    }
  });
  reduce.addEventListener("change",()=>{transfer=null;controls();draw();schedule();});
  if(launcher){
    launcher.hidden=false;
    launcher.onclick=()=>{returnFocus=launcher;setMode(mode==="float"?collapsed:"float");};
  }
  function init(){
    rebuild();setMode(mode,true);
    if(page)document.body.style.margin="0";
    if(header){
      new ResizeObserver(([entry])=>{
        stripWidth=Math.floor(entry.contentRect.width);
        draw();
      }).observe(strip);
      new IntersectionObserver(([entry])=>{
        stripVisible=entry.isIntersecting;
        lastFrame=performance.now();draw();schedule();
      }).observe(strip);
    }
  }
  const stylesheet=root.querySelector("link");
  if(stylesheet.sheet)init();
  else stylesheet.addEventListener("load",init,{once:true});
})();
