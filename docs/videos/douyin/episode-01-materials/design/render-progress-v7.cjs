// Export only the fourth internal shot; no full episode, captions, audio or other shot is rendered.
const fs=require('node:fs/promises');
const path=require('node:path');
const {pathToFileURL}=require('node:url');
const {spawnSync}=require('node:child_process');
const {chromium}=require('/Users/mac/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
(async()=>{
 const root=path.resolve(__dirname,'..');
 const out=path.join(root,'video/progress-v7'),stills=path.join(root,'stills/progress-v7');
 await fs.mkdir(out,{recursive:true});await fs.mkdir(stills,{recursive:true});
 const tmp=await fs.mkdtemp('/private/tmp/devconductor-progress-v7-');
 const startFrame=544,endFrame=886,progressFrame=734,total=endFrame-startFrame;
 const marks=[544,590,651,706,734,777,825,886];
 const browser=await chromium.launch({headless:true,executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',args:['--allow-file-access-from-files']});
 try{
  const page=await browser.newPage({viewport:{width:1080,height:1920},deviceScaleFactor:1}),errors=[],states=[];
  page.on('pageerror',e=>errors.push(e.message));
  const base=pathToFileURL(path.join(__dirname,'stage.html')).href;
  for(let i=0;i<marks.length-1;i++){
   const globalFrame=marks[i],file=path.join(tmp,`state-${globalFrame}.png`);
   await page.goto(base+'?'+new URLSearchParams({t:String((globalFrame+.001)/30),subtitles:'0',progress:'v7',taskProgressAt:String(progressFrame/30)}));
   await page.evaluate(()=>window.sceneReady);
   await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
   const state=await page.evaluate(()=>{
    const rect=el=>{const r=el.getBoundingClientRect();return {left:r.left,top:r.top,right:r.right,bottom:r.bottom,width:r.width,height:r.height}};
    const product=document.querySelector('.product'),label=document.querySelector('.product-label'),headline=document.querySelector('.headline'),nodes=document.querySelector('.node-flow img');
    return {nodesVisible:!!nodes,task:document.querySelector('.node-task')?.innerText||null,headline:headline.innerText,label:label.innerText,subtitles:document.querySelectorAll('.subtitle').length,missingImages:[...document.images].filter(im=>!im.naturalWidth).map(im=>im.src),product:rect(product),labelBox:rect(label),headlineBox:rect(headline),nodeSource:nodes?.getAttribute('src')||null};
   });
   if(state.subtitles||state.missingImages.length||state.label!=='原版界面 · 演示数据'||state.product.bottom>state.labelBox.top||state.headlineBox.bottom>state.product.top)throw new Error(JSON.stringify(state));
   if(state.nodesVisible!==(globalFrame>=progressFrame))throw new Error('Wrong node switch frame');
   await page.screenshot({path:file,clip:{x:0,y:0,width:1080,height:1920},animations:'disabled'});
   states.push({globalFrame,globalSeconds:globalFrame/30,localFrame:globalFrame-startFrame,...state});
   // A numbered frame sequence makes the exact 190th local-frame switch independent of concat time-base rounding.
   for(let n=globalFrame;n<marks[i+1];n++)await fs.link(file,path.join(tmp,`frame-${String(n-startFrame).padStart(4,'0')}.png`));
  }
  const output=path.join(out,'shot-04-progress.mp4');
  const result=spawnSync('/opt/homebrew/bin/ffmpeg',['-hide_banner','-loglevel','error','-y','-framerate','30','-i',path.join(tmp,'frame-%04d.png'),'-frames:v',String(total),'-c:v','libx264','-preset','fast','-crf','20','-pix_fmt','yuv420p','-movflags','+faststart','-an',output],{encoding:'utf8',maxBuffer:4*1024*1024});
  if(result.status!==0)throw new Error(result.stderr);
  await fs.copyFile(path.join(tmp,'state-734.png'),path.join(stills,'shot-04-progress.png'));
  await fs.copyFile(path.join(tmp,'state-777.png'),path.join(stills,'shot-04-progress-continue.png'));
  await fs.copyFile(path.join(tmp,'state-706.png'),path.join(stills,'shot-04-before-nodes.png'));
  if(errors.length)throw new Error(errors.join('\n'));
  const report={scope:'Fourth internal video only; no full episode/audio/caption generation',output,frames:total,duration:total/30,startFrame,endFrame,progressFrame,progressLocalFrame:progressFrame-startFrame,states,errors};
  await fs.writeFile(path.join(stills,'render-check.json'),JSON.stringify(report,null,2)+'\n');
  console.log(JSON.stringify({output,frames:total,duration:total/30,progressAtGlobal:progressFrame/30,progressAtLocal:(progressFrame-startFrame)/30,states:states.map(s=>({globalFrame:s.globalFrame,nodesVisible:s.nodesVisible,task:s.task,label:s.label})),errors},null,2));
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
