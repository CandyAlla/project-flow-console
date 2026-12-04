const fs = require('node:fs');
const assert = require('node:assert/strict');
const {chromium} = require('/Users/mac/.cache/uv/archive-v0/ssK9_amOEhZyrqPI/playwright/driver/package');
const root = require('node:path').resolve(__dirname, '../..');
const output = fs.mkdtempSync(require('node:path').join(require('node:os').tmpdir(), 'version-analysis-choices-'));
const run = {runId:'preview-run',projectId:'preview',version:'2.2.0',status:'completed',updatedAt:'2026-11-30T05:00:00Z',
  requirements:[{id:'r1',title:'跨模式计时',priority:'P1'},{id:'r2',title:'生存模式统计',priority:'P2'}],documents:[],
  coverage:{totalRequirements:2,requirementsWithReadPrd:2,totalDocuments:2,readDocuments:2},codeContext:{evidenceFileCount:2},
  report:{summary:'先确认计时展示方式，再分别实施。',findings:[],dependencies:[],priorities:[],questions:[],limitations:[],
    decisionBrief:{lead:'两项需求都涉及计时展示。先确认入口是否共享，再分别实施和验收。',agenda:[
      {id:'timing',title:'主线和生存模式的计时入口要共用吗？',discussionStage:'first',requirementIds:['r1','r2'],findingIds:[],
       reason:'避免玩家切换模式后误读累计时长。',scenario:'玩家在主线玩了十分钟，再进入生存模式。这里需要明确显示哪一种时长。',
       knownFacts:[],decisions:['跨模式是否共用同一个计时展示入口？'],proposal:'共用入口时明确显示当前模式，计时仍各自累计。',deliverable:'明确两种模式的展示与切换规则。',
       decisionOptions:[{decisionIndex:0,options:[{label:'共用入口，分别显示当前模式时长',consequence:'界面入口统一；切换模式时同步更新计时标签。'},{label:'各模式保留独立入口',consequence:'沿用各自界面；两个入口分别维护。'}],recommendedIndex:0}]},
      {id:'exit',title:'退出本局后是否保留计时？',discussionStage:'before_integration',requirementIds:['r1'],findingIds:[],reason:'确定恢复逻辑。',scenario:'玩家退出后再次进入本局。',knownFacts:[],decisions:['退出本局后是否保留本局时长？'],proposal:'待确认。',deliverable:'退出和恢复规则。',decisionOptions:[]}
    ],deliverySteps:[]}}
};
(async()=>{
  const browser = await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true,args:['--no-sandbox','--disable-background-networking']});
  try {
    const context = await browser.newContext({viewport:{width:1280,height:1100},acceptDownloads:true});
    const page = await context.newPage(), errors=[], requests=[];
    page.on('pageerror', error=>errors.push(error.message));
    await context.route('**/*', async route=>{
      const u=new URL(route.request().url()); requests.push({path:u.pathname,method:route.request().method()});
      if(u.pathname==='/manager/analysis') return route.fulfill({contentType:'text/html',body:fs.readFileSync(root+'/task-manager-analysis.html','utf8')});
      if(u.pathname==='/task-manager-analysis.js') return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(root+u.pathname,'utf8')});
      if(u.pathname==='/task-manager-analysis.css') return route.fulfill({contentType:'text/css',body:fs.readFileSync(root+u.pathname,'utf8')});
      if(u.pathname==='/api/task-manager/context') return route.fulfill({json:{ok:true,token:'preview-only',projects:[{id:'preview',name:'示例项目'}]}});
      if(u.pathname==='/api/task-manager/analysis') return route.fulfill({json:{ok:true,analysis:run}});
      if(u.pathname==='/api/task-manager/director/resolutions') return route.fulfill({json:{ok:true,resolutions:[]}});
      return route.abort();
    });
    await page.goto('http://analysis-preview.test/manager/analysis?project=preview&version=2.2.0&runId=preview-run');
    await page.locator('input[value="option-0"]').waitFor();
    assert.equal(await page.locator('input:checked').count(),0);
    assert.equal(await page.locator('.decision[open]').count(),1);
    assert.equal(await page.locator('.report-support[open]').count(),0);
    await page.locator('input[value="option-1"]').check();
    await page.getByRole('button',{name:'刷新报告'}).click();
    await page.locator('#page-status').filter({hasText:'正在查看'}).waitFor();
    assert.equal(await page.locator('input[value="option-1"]').isChecked(),true);
    await page.reload(); await page.locator('input[value="option-1"]').waitFor();
    assert.equal(await page.locator('input[value="option-1"]').isChecked(),true);
    await page.locator('#decision-1 input[value="custom"]').check();
    await page.locator('#decision-1 textarea').fill('共用入口，但切换时必须标明模式。');
    await page.reload(); await page.locator('#decision-1 textarea').waitFor();
    assert.equal(await page.locator('#decision-1 textarea').inputValue(),'共用入口，但切换时必须标明模式。');
    const download=page.waitForEvent('download'); await page.getByRole('button',{name:'下载 HTML'}).click();
    await (await download).saveAs(output+'/export.html');
    const exported=fs.readFileSync(output+'/export.html','utf8');
    assert.ok(exported.includes('共用入口，但切换时必须标明模式。')); assert.ok(!exported.includes('<input')); assert.ok(!exported.includes('<script'));
    await page.locator('#decision-1 input[value="option-0"]').check();
    await page.evaluate(()=>window.scrollTo(0,0)); await page.screenshot({path:output+'/desktop.png',fullPage:true});
    await page.getByRole('link',{name:'原优先级与建议',exact:true}).click();
    assert.equal(await page.locator('.report-support').getAttribute('open'),'');
    await page.locator('.report-support>summary').click();
    await page.setViewportSize({width:320,height:850}); await page.evaluate(()=>window.scrollTo(0,0));
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth),true);
    await page.screenshot({path:output+'/mobile.png',fullPage:true});
    await page.evaluate(()=>window.dispatchEvent(new Event('beforeprint')));
    assert.equal(await page.locator('details:not([open])').count(),0);
    await page.evaluate(()=>window.dispatchEvent(new Event('afterprint')));
    assert.equal(await page.locator('.decision[open]').count(),1);
    await page.locator('#decision-1 .clear-answer').click();
    assert.equal(await page.locator('input:checked').count(),0);
    assert.deepEqual(errors,[]); assert.ok(requests.every(request=>request.method==='GET'));
    console.log(JSON.stringify({ok:true,checks:['no default answer','collapsed agenda','refresh/reload persistence','custom answer','static export','deep links','320px layout','print restoration','clear answer','no mutation requests'],output,screenshots:['desktop.png','mobile.png']}));
  } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1;});
