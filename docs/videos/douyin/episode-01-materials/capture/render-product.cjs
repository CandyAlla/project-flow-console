// Capture immutable released UI with synthetic read-only responses. No product server or AI job is started.
const fs = require('node:fs');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {chromium} = require('/Users/mac/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const commit = 'f66af1ec45594475f8a0215b9c8e1e763b76a9ae';
const repo = path.resolve(__dirname, '../../../../..');
const date = '2026-10-31T10:00:00+08:00';
function base(id,title,stage,maxStageIndex) {return {id,title,stage,maxStageIndex,createdAt:date,updatedAt:date,activeJob:null,jobState:'idle',source:{type:'text',text:'用于视频演示的虚构任务'},sourceRead:{status:'ready',snapshot:{body:'用于视频演示的虚构需求',coverage:'complete',missingSections:[],missingAttachments:[]}},discussion:{status:'ready',messages:[],result:{summary:'演示任务：交互范围已整理，等待确认。',ready_for_plan:false,questions:[]}},plan:{status:'ready',finalPath:'Docs/Tasks/demo-plan.md'},paths:{planRelative:'Docs/Tasks/demo-plan.md'},worktree:{status:'ready',name:'demo-worktree',branch:'demo/video-example',path:'/demo/worktrees/video-example'},execution:{status:'idle'},git:{committed:false},events:[],sessions:{},agentMemory:{logicalAgentId:id,version:1,sessions:{},facts:[]}}}
const tasks = [base('demo001','调整设置页间距','execute',4),base('demo002','梳理登录页交互','discuss',1),base('demo003','修复空列表提示','plan',2)];
tasks[0].activeJob='execution'; tasks[0].jobState='running';
tasks[0].execution={status:'running',flowMode:'standard',phase:'implementation',logs:[{time:date,message:'演示记录：正在读取事实与界面布局'},{time:date,message:'演示记录：应用文件改动，调整设置页间距'},{time:date,message:'演示记录：执行检查，核对不同窗口宽度'}]};
tasks[1].worktree={status:'idle'};
tasks[2].worktree={status:'idle'};
tasks[2].plan={status:'ready',result:{summary:'演示任务：空列表提示方案待确认。',goals:['显示清楚的空列表提示'],non_goals:[],decisions:[],acceptance_criteria:[],implementation_steps:[],risks:[]}};
const summaries=tasks.map(t=>({id:t.id,title:t.title,stage:t.stage,maxStageIndex:t.maxStageIndex,createdAt:date,updatedAt:date,activeJob:t.activeJob,jobState:t.jobState,state:t.activeJob?'running':'attention',agent:{id:t.id,sessionCount:0},sourceReadStatus:'ready',worktree:t.worktree}));
const scheduler={maxConcurrentJobs:8,runningJobs:1,queuedJobs:0};
const health={ok:true,token:'demo-only-not-a-secret',codex:{version:'演示 API · 无 AI 运行'},project:{id:'video-demo',name:'演示项目（示例数据）',defaultBaseBranch:'main'},scheduler,features:{taskManagement:true,knowledge:true,quickMode:true,codexAppLink:false},paths:{repo:'/demo/project'},skills:{execution:[],review:[]},warnings:[]};
fs.writeFileSync(path.join(__dirname,'demo-data.json'),JSON.stringify({commit,health,tasks,summaries},null,2)+'\n');
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',args:['--disable-background-networking']});
 const context=await browser.newContext({viewport:{width:1920,height:1080},deviceScaleFactor:3,locale:'zh-CN',timezoneId:'Asia/Shanghai',reducedMotion:'reduce'});
 const page=await context.newPage(); const errors=[]; const requests=[];
 page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/*',async route=>{
  const u=new URL(route.request().url()); const pathname=u.pathname; requests.push({method:route.request().method(),path:pathname});
  if(u.hostname!=='devconductor.example.test') return route.abort();
  if(route.request().method()!=='GET') return route.fulfill({status:405,contentType:'application/json',body:JSON.stringify({ok:false,error:'只读演示，禁止写入'})});
  const json=(body,status=200)=>route.fulfill({status,contentType:'application/json',body:JSON.stringify(body)});
  if(pathname==='/api/hub/projects') return json({},404);
  if(pathname==='/api/health') return json(health);
  if(pathname==='/api/tasks') return json({tasks:summaries,scheduler});
  if(pathname.startsWith('/api/tasks/')) return json({task:tasks.find(t=>t.id===pathname.split('/').pop())});
  if(pathname==='/api/branches') return json({branches:[{name:'main',kind:'local',current:true,default:true}]});
  if(pathname==='/api/worktrees') return json({worktrees:[]});
  if(pathname==='/api/knowledge') return json({candidates:[]});
  if(pathname.startsWith('/api/')) return json({},404);
  const file=pathname==='/'?'index.html':pathname.slice(1);
  if(!['index.html','app.js'].includes(file)&&!file.startsWith('assets/')) return route.fulfill({status:404,body:'not found'});
  try {const body=execFileSync('git',['show',`${commit}:${file}`],{cwd:repo});return route.fulfill({body,contentType:file.endsWith('.js')?'text/javascript':file.endsWith('.png')?'image/png':file.endsWith('.ico')?'image/x-icon':'text/html'});} catch(e){return route.fulfill({status:404,body:'not found'});}
 });
 await page.addInitScript(()=>localStorage.setItem('project-flow-controller-v2',JSON.stringify({taskId:'demo001',viewStage:'execute'})));
 await page.goto('http://devconductor.example.test/',{waitUntil:'networkidle'});
 await page.locator('.task-card').first().waitFor();
 await page.evaluate(()=>{const label=document.createElement('div');label.id='capture-label';label.textContent='原版界面 · 演示数据';label.style.cssText='position:fixed;right:24px;bottom:20px;background:#17202a;color:#fff;padding:9px 16px;border-radius:6px;z-index:99999;font:600 20px -apple-system,sans-serif';document.body.appendChild(label);});
 await page.screenshot({path:path.join(__dirname,'product-full-1920x1080.png'),scale:'css'});
 const bounds=await page.locator('.task-sidebar').boundingBox();
 const flowBounds=await page.locator('.workflow-sidebar').boundingBox();
 const detail={errors,requests,viewport:{width:1920,height:1080},queueBounds:bounds,flowBounds,commit};
 // Capture with native browser device scale for crisp text; no UI layout edits.
 // Device scale is fixed in the isolated context.
 await page.screenshot({path:path.join(__dirname,'product-queue-3x.png'),clip:{x:bounds.x,y:bounds.y,width:bounds.width,height:Math.min(bounds.height,700)}});
 await page.screenshot({path:path.join(__dirname,'product-queue-and-stage-3x.png'),clip:{x:bounds.x,y:bounds.y,width:flowBounds.x+flowBounds.width-bounds.x,height:Math.min(Math.max(bounds.height,flowBounds.height),780)}});
 await page.screenshot({path:path.join(__dirname,'product-stage-3x.png'),clip:flowBounds});

 fs.copyFileSync(path.join(__dirname,'product-full-1920x1080.png'),path.join(__dirname,'product-full.png'));
 await page.locator('#taskList').screenshot({path:path.join(__dirname,'product-tasks.png')});
 await page.locator('.task-card').first().screenshot({path:path.join(__dirname,'task-focus-01.png')});
 await page.locator('.step.active-stage').screenshot({path:path.join(__dirname,'stage-focus-execute.png')});
 await page.setViewportSize({width:960,height:1080});
 await page.locator('#taskList').screenshot({path:path.join(__dirname,'product-tasks-wide.png')});
 await page.setViewportSize({width:1920,height:1080});
 detail.errors=errors;
 fs.writeFileSync(path.join(__dirname,'capture-log.json'),JSON.stringify(detail,null,2)+'\n');
 await browser.close();
 if(errors.length) throw new Error(errors.join('\n'));
 console.log(JSON.stringify({ok:true,commit,queueBounds:bounds,flowBounds,files:fs.readdirSync(__dirname)}));
})();
