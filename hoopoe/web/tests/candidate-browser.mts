// Build candidate assets first, then run from hoopoe/web: node tests/candidate-browser.mts.
// Real Chromium and a scratch Core catalog exercise the UI; only candidate/Artifact read DTOs are fixtures.
import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { chromium } from 'playwright-core';
import { mkdtempSync, rmSync } from 'node:fs';
const catalog = mkdtempSync('/tmp/hoopoe-evidence-fixture-');
execFileSync('python3', ['../tests/ui_fixture.py', 'build', catalog]);
const child = spawn('python3',['-m','chief_time','serve','--port','0'],{env:{...process.env,PYTHONPATH:'../src',CHIEF_TIME_CATALOG:catalog},stdio:['ignore','pipe','inherit']});
const launch = await new Promise<string>((resolve, reject) => {
  child.once('exit', reject);
  createInterface({input:child.stdout}).once('line',resolve);
});
const browser = await chromium.launch({ executablePath:'/usr/bin/google-chrome', args:['--no-sandbox']});
try {
const page = await browser.newPage({viewport:{width:1512,height:982}});
page.setDefaultTimeout(9000);
page.on("pageerror", e=>console.error(e));
await page.goto(launch);
const origin = new URL(launch).origin;
const a = 'a'.repeat(40), b = 'b'.repeat(40);
let scene = 'a';
const opened: string[] = [];
await page.route('**/*', async route => {
  const url = new URL(route.request().url());
  if (route.request().method() !== 'GET') return route.abort();
  if (url.pathname.endsWith('/state')) {
    const response = await route.fetch();
    const value = await response.json();
    if (!value.thread) return route.fulfill({response, json:value});
    const dev = ['verified','reviewed'].includes(scene) ? b : a;
    const stage = (id:string,sha:string,version:string,status:string) => ({id,title:id === 'review' ? 'Review' : 'Development',todoId:'t',ordinal:id === 'review' ? 1 : 0,status, acceptance:'Proof required',evidence:version ? ['artifact:'+version] : [],receipt:version ? {source:'core-review',ref:'receipt:'+version,candidate:sha}:undefined});
    value.thread.pipeline = {id:'test',name:'Fixture Pipeline',currentId:'review',
      candidateIdentity:{todoId:'t',attemptId:scene,candidate:scene==='a'?a:b,sealed:scene!=='pending'}, stages:[
        stage('development',dev,dev===a?'va':'vb','completed'), 
        scene === 'reviewed' ? stage('review',b,'review-b','completed') : stage('review',a,'','active'),
      ]};
    value.thread.artifacts = ['va','vb','review-b'].map(versionId=>({id:'artifact', title:'Proof '+versionId, versionId, taskId:'t',requests:[],version:'',current:null,url:'https://example.test/reused'}));
    return route.fulfill({response,json:value});
  }
  if (url.pathname.includes('/artifacts/')) {
    const version = url.pathname.split('/').at(-2)!;
    opened.push(version);
    return route.fulfill({json:{title:'Pinned '+version,url:'https://example.test/reused'}});
  }
  return route.continue();
});
const task = origin + '/?machine=local&thread=main';
const rail = page.getByRole('region',{name:'当前候选证据'});
const chat = page.locator('.peer-material-milestone');
const stage = page.getByRole('dialog',{name:'阶段与证据'});
const output = page.getByRole('dialog',{name:'产出详情'});
const openStage = () => page.getByRole('button',{name:'查看 Pipeline ↗'}).click();
const checkPin = async (where: typeof rail, v:string) => {
  await where.getByRole('button',{name:new RegExp('Proof '+v)}).click();
  await output.getByRole('heading',{name:'Pinned '+v}).waitFor();
  await output.getByRole('button',{name:'关闭产出详情'}).click();
};
for (const [step,v] of [['a','va'],['pending',''],['verified','vb'],['reviewed','review-b']] as const) {
  scene=step;
  await page.goto(task);
  await page.locator(".peer-chat-heading > h1").waitFor();
  if (!await rail.isVisible()) await page.locator('[aria-controls="peer-task-context"]').click();
  await rail.waitFor();
  if (!v) {
    await rail.getByText('当前候选尚无已核验的阶段证据。').waitFor();
    assert.equal(await chat.count(),0);
    await openStage();await stage.getByText('当前阶段未记录已核验证据').waitFor();
    assert.equal(await stage.locator('.peer-proof').count(),0);
    await stage.getByRole('button',{name:'关闭阶段与证据'}).click();
    await rail.getByRole('button',{name:'历史与其他记录 ↗'}).click();
    const history=page.getByRole('dialog',{name:'任务进展详情'});
    await checkPin(history,'va');
  } else {
    await checkPin(rail,v); await checkPin(chat,v); await openStage();await checkPin(stage,v);
    assert.equal(await rail.getByText('Review尚未核验。').count(),step === 'reviewed' ? 0 : 1);
  }
}
assert.deepEqual(opened,['va','va','va','va','vb','vb','vb','review-b','review-b','review-b']);
console.log('PASS Chromium right/chat/popup exact va to pending/history va to vb (' + opened.join(',') + ')');
} finally {await browser.close(); child.kill(); rmSync(catalog,{recursive:true,force:true});}
