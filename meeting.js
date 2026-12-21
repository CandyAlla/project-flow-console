// Live meetings are server-owned. Playback and HTML export never dispatch work.
(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const stage = MeetingStage({onSources:sources, onReport:report, onInterject:interject, onCancel:cancel});
  const {escapeText:e, icon, modal, toast} = stage;
  const query = new URLSearchParams(location.search);
  const route = (project, args = {}) => "/office/meeting?" + new URLSearchParams({project, ...args});
  const time = date => new Date(date).toLocaleString("zh-CN", {hour12:false});
  const labels = {running:"进行中", failed:"未完成", cancelled:"已停止", completed:"已生成纪要"};
  const stateNames = {running:"运行中", queued:"排队", waiting:"待处理", blocked:"阻塞", done:"已完成", other:"待核实"};
  const situation = (info, context) => '<p class="muted">'+e(info)+'</p>' + (context || "");
  let projects=[], token, project="", version="", list, doc, page="setup", poll, pending=false, revision=0;

  async function request(action, args={}, write=false) {
    const params={project,...args};
    const path="/api/office/meeting/"+action;
    const headers={"X-Requirement-Flow-Token":token};
    if(write)headers["Content-Type"]="application/json";
    const response=await fetch(write?path:path+"?"+new URLSearchParams(params),{
      method:write?"POST":"GET",cache:"no-store",headers,body:write?JSON.stringify(params):undefined,
      signal:AbortSignal.timeout(30000)
    });
    const result=await response.json();
    if(!response.ok||!result.ok)throw new Error(result.error||"服务暂不可用，请刷新页面。");
    return result;
  }
  function errorText(error) {
    return error instanceof SyntaxError?"当前服务还没有例会接口，请更新并重启工作台。":error.message||"服务连接中断。";
  }
  function pane(next) {
    page=next;
    if(next!=="meeting")stage.hide();
    for(const id of ["meeting","report","setup"])$(id).hidden=next!==id;
    $("roomActions").hidden=next!=="meeting";
    $("reportActions").hidden=next!=="report";
    $("showRoom").disabled=!doc;
    $("showReport").disabled=!doc?.minutes;
    $("showRoom").setAttribute("aria-pressed",next==="meeting");
    $("showReport").setAttribute("aria-pressed",next==="report");
    $("reset").setAttribute("aria-current",next==="setup"?"page":"false");
    $("version").textContent=doc?.version||version;
    $("kicker").innerHTML='<b>标准例会</b>'+(doc?
      '<span>'+e(time(doc.startedAt))+'</span><span>'+e(labels[doc.status])+'</span>'+
      (doc.revisionOf?'<a href="'+route(project,{id:doc.revisionOf,view:"report"})+'">查看上一版</a>':""):
      '<span>五位成员</span><span>只读讨论</span>');
    $("headline").textContent=next==="setup"?"准备一次版本例会":next==="report"?
      doc.name+" "+doc.version+" · 会议纪要":doc.topic;
    if(doc)history.replaceState(null,"",route(project,{id:doc.id,view:next}));
  }
  function options(items, selected) {
    return items.map(([key,title])=>'<option value="'+e(key)+'" '+(key===selected?"selected":"")+'>'+e(title)+'</option>').join("");
  }
  function warnings(snapshot) {
    if(!snapshot.warnings.length)return "";
    const items=snapshot.warnings.map(text=>{
      const display=text.replace(/\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z/g,time);
      return '<li>'+e(display)+'</li>';
    });
    return '<ul class="note">'+items.join("")+'</ul>';
  }
  function setup() {
    clearTimeout(poll);
    doc=null;
    pane("setup");
    const projectList=options([["","选择项目"],...projects.map(p=>[p.id,p.name])],project);
    const recent=list.history.filter(m=>!version||m.version===version||m.status==="running");
    const active=list.history.find(m=>m.status==="running");
    $("setup").innerHTML=`
      <div class="setup-grid">
        <section class="frame prepare">
          <div class="row"><h2>本次议题</h2><a class="textbtn" href="/office?${new URLSearchParams({project})}">${icon("back")}返回办公室</a></div>
          <div class="form-grid">
            <label>项目<select id="chooseProject">${projectList}</select></label>
            <label>版本<select id="chooseVersion" ${!list.versions.length?"disabled":""}>
              ${options([["",project?"请选择版本":"先选择项目"],...list.versions.map(v=>[v.version,v.version+(v.current?" · 当前版本":"")+" · "+v.total+" 项"])],version)}
            </select></label>
          </div>
          <label>最想讨论的问题<textarea id="topicInput" rows="2" maxlength="180" placeholder="本版进展如何，下一步优先处理什么？"></textarea></label>
          <div class="team-row">${stage.people.slice(0,5).map(([name,,job],i)=>`
            <div><div class="avatar"><canvas data-pet="${i}"></canvas></div><b>${e(name)}</b><small>${e(job)}</small></div>`).join("")}</div>
          <p class="muted">四位成员独立分析，栗子和豆包交叉讨论，阿策回应追问并整理纪要。离开页面后可从会议列表回来。</p>
          <div class="begin">
            ${active?`<a class="btn mint" href="${route(project,{id:active.id})}">回到 ${e(active.version)} 会议现场 ${icon("arrow")}</a>`:
              '<button class="btn yellow" id="start" disabled>'+icon("chat")+'开始标准例会</button>'}
            <small>${project?list.connection?"会将版本摘要与发言发送给后台模型（"+e(list.connection)+"）。通常调用 7 次，追问会增加用量。":"后台模型连接不可用，请检查全局设置。":"请先指定要讨论的项目。"}</small>
          </div>
        </section>
        <section class="frame prep-board"><div class="boardhead"><h2>${icon("pin")} 会前资料</h2></div>
          <div id="preview" aria-live="polite"></div>
        </section>
      </div>
      <section class="frame history"><div class="row"><h2>会议记录</h2><button id="refresh" class="textbtn">${icon("redo")}刷新</button></div>
       ${recent.map(m=>`<a class="past-meeting" href="${route(project,{id:m.id,view:m.status==="completed"?"report":"meeting"})}">
         <span><b>${e(m.topic)}</b><small>${e(m.version)} · ${time(m.startedAt)} · ${m.turnCount} 条发言</small></span>
         <span>${e(m.verdict||stage.phases[m.phase])}</span><strong>${e(labels[m.status])} ${icon("arrow")}</strong>
       </a>`).join("")||'<p class="muted">当前范围还没有会议记录。</p>'}
      </section>`;
    stage.faces($("setup"));
    $("refresh").onclick=()=>location.reload();
    $("chooseProject").onchange=event=>location.assign(route(event.target.value));
    $("chooseVersion").onchange=event=>{
      version=event.target.value;
      history.replaceState(null,"",route(project,{version}));
      const topic=$("topicInput").value;
      setup();
      $("topicInput").value=topic;
    };
    if($("start"))$("start").onclick=()=>post("start",{version,topic:$("topicInput").value});
    preview(++revision);
  }
  async function preview(seq) {
    const empty=!project?"选择项目后，这里会显示当前版本的需求和任务。":
      !list.versions.length?"没有已命名版本，请先在「我的版本任务」中分配版本。":"请选择版本。未分版的任务不会计入讨论。";
    if(!version){$("preview").innerHTML=situation(empty);return}
    $("preview").textContent="正在核对版本记录…";
    try{
      const {snapshot}=await request("snapshot",{version});
      if(seq!==revision)return;
      $("preview").innerHTML='<div class="progress">'+stage.progress(snapshot.counts)+'</div>'+
        warnings(snapshot)+'<details><summary>查看 '+snapshot.facts.length+' 条会议材料</summary>'+
        snapshot.facts.map(f=>'<p class="preview-fact"><b>'+e(f.id+" · "+f.title)+'</b><br>'+e(f.detail)+'</p>').join("")+
        '</details><p class="muted">开始时重新读取并固定版本快照。不会创建任务或修改排期。</p>';
      if($("start"))$("start").disabled=!list.connection||!snapshot.counts.total;
    }catch(err){if(seq===revision)$("preview").textContent=errorText(err)}
  }
  function room(index) {
    if(!doc)return;
    pane("meeting");stage.update(doc);
    if(Number.isInteger(index))stage.go(index);
  }
  function accept(next, view) {
    for(const turn of next.turns){
      if(turn.phase===3&&turn.speech.length>18)turn.speech="汇总下一步安排";
    }
    const changed=doc?.id!==next.id;
    const justFinished=doc?.status==="running"&&next.status==="completed";
    doc=next;
    if(view==="report"&&doc.minutes)report();
    else room();
    if(changed)window.scrollTo(0,0);
    if(justFinished)toast("纪要已生成，可点右上角查看。");
    watch();
  }
  function watch() {
    clearTimeout(poll);
    if(doc?.status!=="running"||pending||document.hidden)return;
    poll=setTimeout(async()=>{
      const seq=revision;
      try{
        const result=await request("get",{id:doc.id});
        if(seq===revision)accept(result.meeting);
      }catch(err){
        if(seq!==revision)return;
        $("liveState").textContent="暂未同步，正在重试。"+errorText(err);
        $("liveState").dataset.retry="1";
        watch();
      }
    },1800);
  }
  async function post(action,args) {
    if(pending)return;
    pending=true;revision++;
    clearTimeout(poll);
    if($("start"))$("start").disabled=true;
    try{
      const {meeting}=await request(action,args,true);
      stage.closeModal();
      pending=false;
      accept(meeting);
      if(action==="cancel")toast("正在停止例会…");
      if(action==="question")toast("已加入讨论，阿策会在汇总前回应。");
    }catch(err){
      pending=false;
      if($("start")&&page==="setup")$("start").disabled=false;
      const note="操作未完成。"+errorText(err);
      if($("modal").open){
        const feedback=document.createElement("p");
        feedback.className="note";feedback.textContent=note;$("content").prepend(feedback);
      }else toast(note);
      watch();
    }
  }
  function cancel() {
    modal("停止这场例会？",'<p>保留已收到的发言，本次不再生成纪要。之前的会议不受影响。</p>'+
      '<button class="btn yellow" id="stop">确认停止</button>');
    $("stop").onclick=()=>post("cancel",{id:doc.id});
  }
  function interject() {
    const live=doc.status==="running";
    const prompts=["哪些风险已经有证据，哪些还只是推测？","如果只能先做一件事，建议怎么排？","哪些验收结果还缺失？"];
    modal("我来插话",`<p class="muted">${live?"阿策会在汇总前回应你的问题。":"将基于原始快照继续讨论，生成新版纪要，保留本版。"}追问将发送给后台模型。</p>
      ${prompts.map((p,i)=>`<button class="file-btn" data-ask="${i}">${icon("chat")}${p}</button>`).join("")}
      <label>你的问题<textarea id="note" maxlength="500" placeholder="想让大家再核实什么？"></textarea></label>
      <div class="row"><button class="btn yellow" id="post" disabled>发送追问</button></div>`);
    $("content").querySelectorAll("[data-ask]").forEach(b=>b.onclick=()=>{
      $("note").value=prompts[b.dataset.ask];$("post").disabled=false;$("note").focus();
    });
    $("note").oninput=()=>{$("post").disabled=!$("note").value.trim()};
    $("post").onclick=()=>post(live?"question":"revise",{id:doc.id,question:$("note").value});
  }
  function choose(id) {
    const item=doc.minutes.decisions.find(d=>d.id===id);
    if(!item)return;
    const selected=doc.choices[id];
    modal(item.title,`<p>${e(item.recommendation)}</p><p class="muted">选择后将请后台模型按原快照重新评估安排，另存一版纪要。不会修改或批准任务。</p>
      ${item.options.map((option,i)=>`<button class="option" aria-pressed="${option===selected}" data-option="${i}" ${option===selected?"disabled":""}>${e(option)}</button>`).join("")}
      ${selected?'<button class="textbtn" data-option="-1">撤回选择，恢复待定</button>':""}`);
    $("content").querySelectorAll("[data-option]").forEach(b=>b.onclick=()=>post("revise",{
      id:doc.id,decision:id,option:item.options[b.dataset.option]||""}));
  }
  function sources() {
    const s=doc.snapshot;
    modal("会议资料 · "+doc.version,`<p class="muted">快照时间 ${time(s.capturedAt)} · 共 ${s.facts.length} 项</p>
      ${warnings(s)}${s.facts.map(f=>`<button class="file-btn" data-file="${e(f.id)}"><span>${e(f.id+" · "+f.title)} <small>${e(stateNames[f.status])}</small></span>${icon("arrow")}</button>`).join("")}`);
  }
  function evidence(id) {
    const f=doc.snapshot.facts.find(x=>x.id===id);
    if(!f)return;
    const target=f.requirement?"/manager?"+new URLSearchParams({project,version:doc.version,requirement:f.requirement}):
      "/?"+new URLSearchParams({project,task:f.task});
    modal(f.id+" · "+f.title,`<p class="muted">${e(doc.version)} · ${e(stateNames[f.status])} · 快照 ${time(doc.snapshot.capturedAt)}</p>
      <p>${e(f.detail)}</p><div class="row"><a class="textbtn" href="${target}" target="_blank" rel="noopener">查看最新${f.requirement?"需求":"任务"} ${icon("up")}</a>
      <button data-sources class="textbtn">所有会议资料</button></div>
      ${doc.turns.map((t,i)=>t.refs.includes(id)?`<button class="jump" data-jump="${i}">#${i+1} · ${e(stage.people[t.who][0]+" · "+t.speech)}${icon("play")}</button>`:"").join("")}`);
  }


  const refs=ids=>ids.map(id=>'<button class="ref" data-file="'+e(id)+'">'+icon("link")+e(id)+'</button>').join(" ");
  const section=(title,subtitle,content)=>'<section class="chunk"><h2>'+title+'<span>'+e(subtitle)+'</span></h2>'+content+'</section>';
  const table=(head,rows,cls="")=>`<table class="${cls}"><thead><tr>${head.map(h=>'<th scope="col">'+h+'</th>').join("")}</tr></thead>
    <tbody>${rows.map(row=>'<tr>'+row.map((cell,i)=>'<td data-col="'+head[i]+'">'+cell+'</td>').join("")+'</tr>').join("")}</tbody></table>`;
  function report() {
    if(!doc?.minutes)return;
    pane("report");
    const m=doc.minutes, s=doc.snapshot;
    const pending=m.decisions.filter(d=>!doc.choices[d.id]).length;
    const decisions=m.decisions.map(d=>{
      const choice=doc.choices[d.id];
      return `<div class="decision ${choice?"selected":""}"><strong>${e(d.title)}</strong>
        <p>${e(d.recommendation)} ${refs(d.refs)}</p>
        <p class="muted">备选项　${d.options.map(e).join(" ／ ")}</p>
        <p><b>${choice?"你的选择　"+e(choice):"待你确认"}</b></p>
        <button class="textbtn" data-choice="${e(d.id)}">${choice?"调整选择":"选择方案"} ${icon("arrow")}</button></div>`;
    }).join("");
    const risks=m.risks.map(r=>[
      `<span class="priority ${r.priority==="P0"?"red":""}">${e(r.priority)}</span>${e(r.title)} ${refs(r.refs)}`,
      e(r.detail),e(r.fix)]);
    const actions=m.actions.map(a=>[e(a.when),e(a.owner),e(a.action)+" "+refs(a.refs),e(a.requires),e(a.acceptance)]);
    const log=doc.turns.map((t,i)=>`<div class="plainlog">
      ${t.question?"<p><b>你　</b>"+e(t.question)+"</p>":""}<p><b>#${i+1}　${e(stage.people[t.who][0])}　</b>${e(t.body)} ${refs(t.refs)}</p>
      <button class="textbtn" data-jump="${i}">看现场 ${icon("play")}</button></div>`).join("");
    const cross=doc.turns.findIndex(t=>t.phase===2);
    $("report").innerHTML=`<div class="frame report-sheet">
      <div class="paper-head"><strong>${e(doc.topic)}</strong><span>阿策主持 · ${doc.turns.length} 条发言 · 快照 ${time(s.capturedAt)}</span></div>
      <div class="verdict"><div><b class="label">${icon("report")}例会建议 · 未派单</b><h2>${e(m.verdict)}</h2><p>${e(m.summary)} ${refs(m.refs)}</p></div><div class="progress">${stage.progress(s.counts)}</div></div>
      ${warnings(s)}
      ${decisions?section("需要你拍板",pending?pending+" 项待确认":"已选择 · 尚未执行",'<div class="decisiongrid">'+decisions+'</div>'):'<p class="muted">本次没有需要你拍板的事项。</p>'}
      ${section("问题与风险","按影响排序",risks.length?table(["风险与依据","已知情况","如何处理"],risks,"risk-table"):"<p>本次讨论未列出具体风险。</p>")}
      ${section("下一步安排","建议顺序 · 未写入任务",table(["目标时间","建议跟进人","行动","前置条件","完成标准"],actions))}
      ${section("分歧与共识","",m.agreements.map(a=>'<p class="finding">'+e(a)+'</p>').join("")+
        (cross<0?"":'<button class="textbtn" data-jump="'+cross+'">回看交叉讨论 '+icon("play")+'</button>'))}
      ${section("上次例会跟进","",'<p>'+e(m.followUp)+'</p>'+(doc.previous?
        '<a class="textbtn" href="'+route(project,{id:doc.previous.id,view:"report"})+'">查看上次纪要</a>':""))}
      ${doc.questions.length?section("现场补充","",doc.turns.filter(t=>t.question).map(t=>
        '<div class="finding"><b>'+e(t.question)+'</b><p>'+e(t.body)+' '+refs(t.refs)+'</p></div>').join("")):""}
      <div class="chunk"><details class="sources-appendix"><summary>会议依据 · ${s.facts.length} 项</summary>
        ${s.facts.map(f=>`<section class="evidence" id="fact-${e(f.id)}"><h4>${e(f.id+" · "+f.title)}</h4><p>${e(f.detail)}</p>
          <button class="textbtn" data-file="${e(f.id)}">查看关联发言 ${icon("arrow")}</button></section>`).join("")}</details>
        <details class="log-appendix"><summary>完整发言记录 · ${doc.turns.length} 条</summary>${log}</details></div>
      <div class="report-tools"><button class="textbtn" data-interject>继续追问 ${icon("chat")}</button>
      <button class="textbtn" data-sources>会议资料 ${icon("stack")}</button>
      <button class="textbtn" data-jump="0">从头回看 ${icon("play")}</button></div></div>`;
    window.scrollTo(0,0);
  }

  function save() {
    try{
      const page=document.implementation.createHTMLDocument($("headline").textContent);
      page.documentElement.lang="zh-CN";
      const meta=document.createElement("meta");
      meta.setAttribute("charset","utf-8");
      page.head.prepend(meta);
      const css=Array.from(document.styleSheets,sheet=>Array.from(sheet.cssRules,r=>r.cssText).join("\n")).join("\n");
      page.head.append(document.querySelector('meta[name="viewport"]').cloneNode(true));
      const main=document.createElement("main");main.className="wrap";
      main.append(document.querySelector(".headline").cloneNode(true),$("report").cloneNode(true),document.querySelector("footer").cloneNode(true));
      main.querySelectorAll("[data-file].ref").forEach(b=>{
        const link=document.createElement("a");
        link.textContent=b.dataset.file;link.href="#fact-"+b.dataset.file;
        b.replaceWith(link);
      });
      main.querySelectorAll("button,#reportActions,#roomActions,.report-tools,a:not([href^='#'])").forEach(el=>el.remove());
      main.querySelector(".sources-appendix").open=true;
      page.body.append(main);
      const link=document.createElement("a");
      // Serialize our local CSS only in the download. No inline style is installed in the live CSP.
      const html=page.documentElement.outerHTML.replace("</head>",()=>"<style>"+css+"</style></head>");
      link.href=URL.createObjectURL(new Blob(["<!doctype html>\n",html],{type:"text/html;charset=utf-8"}));
      link.download=[doc.project,doc.version,"标准例会纪要",doc.id.slice(0,8)].join("-")+".html";
      document.body.append(link);link.click();link.remove();
      setTimeout(()=>URL.revokeObjectURL(link.href),30000);
    }catch{toast("未能导出 HTML，请尝试打印保存。")}
  }

  $("reset").onclick=()=>location.assign(route(project,{version:doc?.version||version}));
  $("showRoom").onclick=$("back").onclick=()=>{room();window.scrollTo(0,0)};
  $("showReport").onclick=report;
  $("print").onclick=()=>window.print();
  $("export").onclick=save;
  document.addEventListener("visibilitychange",watch);
  document.addEventListener("click",event=>{
    const btn=event.target.closest("button");
    if(!doc||!btn)return;
    const d=btn.dataset;
    if(d.file)evidence(d.file);
    else if(d.choice)choose(d.choice);
    else if(d.jump!==undefined){
      stage.closeModal(false);
      room(+d.jump);
      $("scene").scrollIntoView({block:"nearest"});
    }else if(d.sources!==undefined)sources();
    else if(d.interject!==undefined)interject();
  });

  async function open() {
    const context=await (await fetch("/api/delivery/context",{cache:"no-store"})).json();
    if(!context.ok||!context.token)throw new Error("无法连接本地工作台。");
    projects=context.projects;
    token=context.token;
    const selected=query.get("project")||(projects.length===1?projects[0].id:"");
    const p=projects.find(row=>row.id===selected);
    project=p?.id||"";
    stage.project(project,p?.name||"全部项目");
    if(query.get("id")&&project){
      const data=await request("get",{id:query.get("id")});
      accept(data.meeting,query.get("view"));
      if(page==="meeting"&&query.has("turn"))stage.go(Number(query.get("turn"))-1);
      return;
    }
    list=project?await request("list"):{versions:[],history:[]};
    version=list.versions.find(v=>v.version===query.get("version"))?.version||
      list.versions.find(v=>v.current)?.version||"";
    setup();
  }
  open().catch(err=>{
    $("headline").textContent="暂时打不开例会";
    $("setup").innerHTML='<section class="frame prepare"><p>'+e(errorText(err))+'</p><a class="textbtn" href="/office">返回办公室</a></section>';
  });
})();
