// Render only the new landscape cover. Existing covers, captions and video stay untouched.
const path=require('node:path');
const {pathToFileURL}=require('node:url');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE || '/Users/mac/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.CHROME_PATH || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',args:['--allow-file-access-from-files']});
 try {
  const page=await browser.newPage({viewport:{width:1080,height:810},deviceScaleFactor:1});
  await page.goto(pathToFileURL(path.join(__dirname,'cover-4x3.html')).href);
  await page.evaluate(async()=>{await document.fonts.ready;await Promise.all([...document.images].map(im=>im.decode()));});
  const bounds=await page.evaluate(()=>[...document.querySelectorAll('header,h1,.subhead,.tasks,.brand')].map(e=>{const r=e.getBoundingClientRect();return {selector:e.className||e.tagName,left:r.left,top:r.top,right:r.right,bottom:r.bottom};}));
  if(bounds.some(r=>r.left<0||r.top<0||r.right>1080||r.bottom>810))throw new Error('Cover content overflow: '+JSON.stringify(bounds));
  const output=path.resolve(__dirname,'../covers/cover-4x3.png');
  await page.screenshot({path:output,clip:{x:0,y:0,width:1080,height:810}});
  console.log(JSON.stringify({output,width:1080,height:810,bounds}));
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
