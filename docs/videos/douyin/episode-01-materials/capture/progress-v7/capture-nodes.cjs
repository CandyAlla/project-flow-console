// Capture original task-progress nodes from the pinned UI with existing read-only demo fixtures.
const fs=require('node:fs');
const path=require('node:path');
const {execFileSync}=require('node:child_process');
const {chromium}=require('/Users/mac/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const repo=path.resolve(__dirname,'../../../../../..');
const fixture=JSON.parse(fs.readFileSync(path.join(__dirname,'../demo-data.json'),'utf8'));
const {commit,health,tasks,summaries}=fixture;
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',args:['--disable-background-networking']});
 try{
  const context=await browser.newContext({viewport:{width:1920,height:1080},deviceScaleFactor:3,locale:'zh-CN',timezoneId:'Asia/Shanghai',reducedMotion:'reduce'});
  const page=await context.newPage(),errors=[],requests=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
   const u=new URL(route.request().url()),pathname=u.pathname,method=route.request().method();requests.push({method,path:pathname});
   if(u.hostname!=='devconductor.example.test')return route.abort();
   const json=(body,status=200)=>route.fulfill({status,contentType:'application/json',body:JSON.stringify(body)});
   if(method!=='GET')return json({error:'Read-only fixture'},405);
   if(pathname==='/api/hub/projects')return json({},404);
   if(pathname==='/api/health')return json(health);
   if(pathname==='/api/tasks')return json({tasks:summaries,scheduler:health.scheduler});
   if(pathname.startsWith('/api/tasks/'))return json({task:tasks.find(t=>t.id===pathname.split('/').pop())});
   if(pathname==='/api/branches')return json({branches:[{name:'main',kind:'local',current:true,default:true}]});
   if(pathname==='/api/worktrees')return json({worktrees:[]});
   if(pathname==='/api/knowledge')return json({candidates:[]});
   if(pathname.startsWith('/api/'))return json({},404);
   const file=pathname==='/'?'index.html':pathname.slice(1);
   if(!['index.html','app.js'].includes(file)&&!file.startsWith('assets/'))return route.fulfill({status:404,body:'Not found'});
   try{return route.fulfill({body:execFileSync('git',['show',`${commit}:${file}`],{cwd:repo}),contentType:file.endsWith('.js')?'text/javascript':file.endsWith('.png')?'image/png':file.endsWith('.ico')?'image/x-icon':'text/html'});}catch{return route.fulfill({status:404,body:'Not found'});}
  });
  await page.addInitScript(()=>localStorage.setItem('project-flow-controller-v2',JSON.stringify({taskId:'demo001',viewStage:'execute'})));
  await page.goto('http://devconductor.example.test/',{waitUntil:'networkidle'});
  await page.locator('.step.active-stage').waitFor();
  await page.evaluate(()=>document.fonts.ready);
  const nodes=await page.locator('.workflow-sidebar .step[data-stage-jump]').evaluateAll(els=>els.map(el=>({id:el.dataset.stageJump,text:el.innerText,active:el.classList.contains('active-stage'),completed:el.classList.contains('completed'),disabled:el.disabled,rect:{x:el.getBoundingClientRect().x,y:el.getBoundingClientRect().y,width:el.getBoundingClientRect().width,height:el.getBoundingClientRect().height}})));
  const selected=nodes.filter(n=>['plan','worktree','execute','verify'].includes(n.id));
  if(selected.length!==4||!selected[0].completed||!selected[1].completed||!selected[2].active||!selected[3].disabled)throw new Error('Unexpected demo stage state: '+JSON.stringify(selected));
  const first=selected[0].rect,last=selected.at(-1).rect;
  const clip={x:first.x,y:first.y,width:first.width,height:last.y+last.height-first.y};
  await page.screenshot({path:path.join(__dirname,'nodes-plan-through-verify.png'),clip});
  await page.locator('.task-card').first().screenshot({path:path.join(__dirname,'selected-task.png')});
  const log={commit,task:{id:tasks[0].id,title:tasks[0].title,stage:tasks[0].stage},scope:'Unmodified pinned frontend; read-only demo responses; native crop of four adjacent workflow nodes',clip,deviceScaleFactor:3,nodes:selected,errors,requests};
  fs.writeFileSync(path.join(__dirname,'capture-log.json'),JSON.stringify(log,null,2)+'\n');
  if(errors.length||requests.some(r=>r.method!=='GET'))throw new Error('Capture checks failed');
  console.log(JSON.stringify({commit,task:log.task,clip,nodes:selected.map(({id,text,active,completed,disabled})=>({id,text,active,completed,disabled})),errors},null,2));
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
