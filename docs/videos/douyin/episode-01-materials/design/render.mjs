// Local export helper. No downloads; requires local Playwright, Chrome and ffmpeg.
// All cue, scene and visual-event timings come from the selected timing.js version.
import {createRequire} from 'node:module';
import {fileURLToPath, pathToFileURL} from 'node:url';
import path from 'node:path';
import fs from 'node:fs/promises';
import {spawnSync} from 'node:child_process';
import './timing.js';
const timing=globalThis.EP01_TIMING;
const require=createRequire(import.meta.url);
const playwrightPath=process.env.PLAYWRIGHT_MODULE || '/Users/mac/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright';
const {chromium}=require(playwrightPath);
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
const output=path.join(root,'video',timing.version);
await fs.mkdir(output,{recursive:true});
function stamp(seconds){const ms=Math.round(seconds*1000);return `${String(Math.floor(ms/3600000)).padStart(2,'0')}:${String(Math.floor(ms/60000)%60).padStart(2,'0')}:${String(Math.floor(ms/1000)%60).padStart(2,'0')},${String(ms%1000).padStart(3,'0')}`;}
const srt=timing.cues.map(([a,b,text],i)=>`${i+1}\n${stamp(a)} --> ${stamp(b)}\n${text}`).join('\n\n')+'\n';
await fs.writeFile(path.join(root,'subtitles-draft.srt'),srt);
await fs.writeFile(path.join(root,`subtitles-${timing.version}.srt`),srt);
const {workloadAt=4.9,questionAt=19.5,productDetailAt=25.9,continueAt=33.9}=timing;
// Optional cue[3] metadata overrides shot metadata and the five-scene defaults.
// Supported metadata: {action, emphasis, timeStatus}. Cue count is unrestricted.
function cuePresentation(start,shot,details={}){
 const defaults={
  'shot-01-ai-work': start<workloadAt
   ? ['展示 AI 开发聊天与任务入口','']
   : ['保持聊天画面，展示每周需求量字卡','一周 ≈ 10 个需求'],
  'shot-02-workflow': ['保持单个聊天背景，按 flowMarks 依次点亮四步','读需求 → 问清楚 → 出方案 → 执行'],
  'shot-03-switching': start<questionAt
   ? ['按 switchMarks 在任务聊天之间切换','']
   : ['停止切换，保持疑问字卡','刚才那个做到哪儿了？'],
  'shot-04-devconductor': [
   start<productDetailAt?'展示产品全貌':start<continueAt?'放大任务列表，保持阶段信息清晰':'保持任务阶段，强调从当前阶段接着做',
   start<continueAt?'DevConductor · AI 开发工作台':'从当前阶段接着往下做'
  ],
  'shot-05-follow': ['保持工具名与关注字卡，完整呈现收尾','关注我 · 看我把这个工具一点点完善起来']
 };
 const [action,emphasis]=defaults[shot.name]||[`保持${shot.label||shot.name}画面`,''];
 return {
  action:details.action??shot.action??action,
  emphasis:details.emphasis??shot.emphasis??emphasis,
  timeStatus:details.timeStatus??timing.timeStatus??'按当前 timing.js 排布；需结合配音试听'
 };
}
const csvCell=v=>'"'+String(v).replaceAll('"','""')+'"';
const csv=[['字幕序号','开始秒','结束秒','显示时长秒','镜头编号','画面动作','字幕','强调字','素材文件','时间状态'],...timing.cues.map(([a,b,text,details],i)=>{
 const shot=timing.shots.find(s=>a>=s.start&&a<s.end);
 if(!shot)throw new Error(`Cue ${i+1} at ${a}s is outside the shot timeline`);
 const presentation=cuePresentation(a,shot,details);
 return [i+1,a.toFixed(3),b.toFixed(3),(b-a).toFixed(3),timing.shots.indexOf(shot)+1,presentation.action,text,presentation.emphasis,`video/${timing.version}/${shot.name}.mp4`,presentation.timeStatus];
})].map(row=>row.map(csvCell).join(',')).join('\n')+'\n';
await fs.writeFile(path.join(root,'edit-timeline.csv'),csv);
const browser=await chromium.launch({headless:true,executablePath:process.env.CHROME_PATH || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',args:['--allow-file-access-from-files']});
const page=await browser.newPage({viewport:{width:1080,height:1920},deviceScaleFactor:1});
const base=pathToFileURL(path.join(root,'design/stage.html')).href;
const errors=[];page.on('pageerror',e=>errors.push(e.message));
async function render(params,out,w=1080,h=1920,transparent=false){
 await page.setViewportSize({width:w,height:h});
 await page.goto(base+'?'+new URLSearchParams(params));
 await page.evaluate(()=>window.sceneReady);
 const failed=await page.evaluate(()=>[...document.images].filter(im=>!im.naturalWidth).map(im=>im.src));
 if(failed.length)throw new Error('Missing image: '+failed.join(', '));
 await page.screenshot({path:out,omitBackground:transparent,clip:{x:0,y:0,width:w,height:h}});
}
try {
 await render({mode:'cover'},path.join(root,'covers/cover-9x16.png'));
 await render({mode:'cover',ratio:'3x4'},path.join(root,'covers/cover-3x4.png'),1080,1440);
 const cards=[['workload','overlay-weekly'],['flow-all','overlay-flow'],...Array.from({length:4},(_,i)=>['flow-'+(i+1),'overlay-flow-0'+(i+1)]),['question','overlay-forgot'],['brand','overlay-brand'],['continue','overlay-continue'],['follow','overlay-follow']];
 for(const [name,file] of cards)await render({mode:'overlay',name},path.join(root,'overlays',file+'.png'),960,400,true);
 const cuts=[...new Set([0,timing.duration,...timing.cues.flatMap(c=>[c[0],c[1]]),...timing.shots.flatMap(s=>[s.start,s.end]),...timing.flowMarks,...timing.switchMarks,workloadAt,questionAt,productDetailAt,continueAt])].sort((a,b)=>a-b);
 const tmp=await fs.mkdtemp(`/private/tmp/devconductor-ep01-${timing.version}-`);
 async function video(name,start,end,subtitles){
  const marks=cuts.filter(v=>v>=start&&v<end);marks.push(end);
  const manifest=[];let last;
  for(let i=0;i<marks.length-1;i++){
   const file=path.join(tmp,`${name}-${i}.png`);last=file;
   await render({t:String(marks[i]+.001),subtitles:subtitles?'1':'0'},file);
   manifest.push(`file '${file}'\nduration ${(marks[i+1]-marks[i]).toFixed(3)}`);
  }
  manifest.push(`file '${last}'`);
  const list=path.join(tmp,name+'.ffconcat');await fs.writeFile(list,manifest.join('\n')+'\n');
  const result=spawnSync('ffmpeg',['-hide_banner','-loglevel','error','-y','-f','concat','-safe','0','-i',list,'-vf','fps=30','-t',(end-start).toFixed(3),'-c:v','libx264','-preset','fast','-crf','20','-pix_fmt','yuv420p','-movflags','+faststart','-an',path.join(output,name+'.mp4')],{encoding:'utf8',maxBuffer:4*1024*1024});
  if(result.status!==0)throw new Error(result.stderr);
 }
 await video('episode-01-silent-preview',0,timing.duration,true);
 for(const shot of timing.shots){
  await render({t:String(shot.still),subtitles:'0'},path.join(root,'stills',shot.name+'.png'));
  await video(shot.name,shot.start,shot.end,false);
 }
 if(errors.length)throw new Error(errors.join('\n'));
 console.log(JSON.stringify({version:timing.version,duration:timing.duration,cues:timing.cues.length,exported:{covers:2,overlays:cards.length,stills:timing.shots.length,videos:timing.shots.length+1},temporaryFrames:tmp,errors},null,2));
}finally{await browser.close()}
