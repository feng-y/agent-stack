// Build Workflow and Web first. Only confirmations and reports run in this isolated Core.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';
import { templates } from '../../../workflow/web/templates.ts';

const home = await mkdtemp(join(tmpdir(), 'wf-thread-'));
const core = spawn('python3', ['-u', '-c', `
from pathlib import Path
from chief_time import web_api
web_api.Handler.log_message = lambda *args: None
server = web_api.make_server(Path.home() / 'goals', port=0)
print("http://127.0.0.1:%d/#cap=%s" % (server.server_address[1], server.capability), flush=True)
server.serve_forever()
`], {env: {PATH: process.env.PATH, HOME: home, PYTHONPATH: fileURLToPath(new URL('../../src', import.meta.url))}, stdio: ['ignore','pipe','inherit']});
let browser;
try {
  const launch = await new Promise((resolve, reject) => {
    createInterface({input:core.stdout}).once('line',resolve);
    core.once('error',reject);
    core.once('exit',()=>reject(Error('Fixture exited')));
  });
  browser = await chromium.launch({executablePath:process.env.CHROME || '/usr/bin/google-chrome',args:['--no-sandbox']});
  const page = await browser.newPage({viewport:{width:1280,height:800}});
  page.setDefaultTimeout(12000);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.goto(launch);
  await page.waitForFunction(() => !location.hash);
  const api = (path, body) => page.evaluate(async ([path,body]) => {
    const response = await fetch('/api/chief/v1/apps/workflow/'+path,body ? {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)} : {});
    if (!response.ok) throw Error(await response.text());
    return response.json();
  }, [path,body]);
  for (const [id,title,call] of [['check','核对结果','control.confirm@1'],['outer','组合验收','check@v1']]) {
    const definition={id,title,description:title,entry:'step',inputs:id === 'outer' ? {environment:{type:'string'}} : {},outputs:{},
      nodes:[{id:'step',title,call,config:{}},{id:'done',title:'结果',call:'tool.report@1',config:{}}],
      edges:[{from:'step',to:'done',when:'next'}]};
    const saved=await api('definitions',{definition,expect:0});
    await api('definitions/'+id+'/publish',{expect:saved.revision});
  }

  await page.goto(new URL('/?view=workflow&machine=local',launch).href);
  const versionHash = (await api('definitions/outer')).versions[0].hash;
  await page.route('**/apps/workflow/chat', route => route.fulfill({json:{
    message:'核对组合验收的已发布版本。', workflow:null, errors:[], remembered:[], start:{version:'outer@v1',versionHash,inputs:{environment:'staging'}},
  }}));
  await page.getByLabel('描述工作流程').fill('运行组合验收');
  await page.getByRole('button',{name:'生成流程'}).click();
  await page.getByRole('button',{name:'核对并运行'}).waitFor();
  assert.deepEqual(await api('runs'),[]);
  await page.getByRole('button',{name:'核对并运行'}).click();

  // Disconnect after the server accepted the request. Refreshing and retrying must use the same key.
  const started = [];
  const routeStart = async route => {
    if (route.request().method() !== 'POST') return route.continue();
    started.push(route.request().postDataJSON());
    if (started.length > 1) return route.continue();
    const response = await route.fetch();
    assert.ok(response.ok());
    await route.abort();
  };
  await page.route('**/apps/workflow/runs', routeStart);
  await page.getByRole('button',{name:'开始真实运行'}).click();
  await page.getByRole('dialog',{name:'真实运行'}).getByRole('status').filter({hasText:/./}).waitFor();
  await page.reload();
  await page.getByRole('button',{name:'核对并运行'}).click();
  await page.getByRole('button',{name:'开始真实运行'}).click();
  await page.getByRole('region',{name:'运行对话'}).getByText('需要你审批 · 核对结果').waitFor();
  assert.equal(started.length,2);
  assert.deepEqual(started[0],started[1]);
  assert.deepEqual(started[1].inputs,{environment:'staging'});
  assert.equal(started[1].versionHash,versionHash);
  await page.unroute('**/apps/workflow/runs',routeStart);
  await page.unroute('**/apps/workflow/chat');
  await page.reload();
  await page.getByText('运行组合验收',{exact:true}).waitFor();
  await page.getByRole('region',{name:'运行对话'}).getByRole('button',{name:'批准',exact:true}).waitFor();
  const roots = (await api('runs')).filter(r => r.workflow === 'outer@v1');
  assert.equal(roots.length,1);
  const root = await api('runs/'+roots[0].id);
  await page.goto(new URL('/?view=workflow&machine=local&page=runs&run='+root.id,launch).href);
  const thread=page.getByRole('region',{name:'运行对话'});
  const click=async (label,id) => {
    const response=page.waitForResponse(r=>r.url().endsWith('/runs/'+id+'/decide'));
    await thread.getByRole('button',{name:label,exact:true}).click();
    const r=await response;
    assert.ok(r.ok());assert.equal(r.request().postDataJSON().attempt,1);
  };
  await thread.getByText('需要你审批 · 核对结果').waitFor();
  assert.equal(await page.getByRole('table').isVisible(), false);
  let question;
  await page.route('**/apps/workflow/chat', route => {
    question = route.request().postDataJSON();
    return route.fulfill({json:{message:'等待人工确认', workflow:null, errors:[], remembered:[]}});
  });
  await thread.getByLabel('询问 Workflow Bot').fill('批准');
  await thread.getByRole('button',{name:'提问'}).click();
  await thread.getByText('等待人工确认').waitFor();
  assert.deepEqual(question.runs,[root.id,root.nodes.step.childRun]);
  assert.equal((await api('runs/'+root.nodes.step.childRun)).nodes.step.waits,'approval');
  if (process.env.SHOTS) await thread.screenshot({path:join(process.env.SHOTS,'workflow-thread.png')});
  await click('批准',root.nodes.step.childRun);
  await thread.getByText('全部节点完成',{exact:false}).first().waitFor();
  await page.getByLabel('在这条对话中继续').selectOption('check');
  const next=page.waitForResponse(r=>r.url().endsWith('/workflow/runs') && r.request().method()==='POST');
  await page.getByRole('button',{name:'开始真实运行'}).click();
  const linked=await (await next).json();
  assert.equal(linked.correlation.workflowRoot,root.id);
  await page.waitForURL('**/*run='+linked.id);
  await page.reload();
  await page.setViewportSize({width:390,height:844});
  await thread.getByRole('button',{name:'拒绝',exact:true}).waitFor();
  assert.ok(await thread.evaluate(el=>el.scrollWidth<=el.clientWidth+1), 'mobile conversation overflow');
  await click('拒绝',linked.id);
  await thread.getByText(/拒绝了审批/).first().waitFor();
  assert.equal(await thread.locator('article').count(),3);
  assert.equal((await api('runs/'+root.id)).status,'succeeded');
  assert.equal((await api('runs/'+linked.id)).status,'failed');
  const release=await api('runs',{definition:templates.release,mode:'simulate',key:'thread-release-sim-1'});
  await page.goto(new URL('/?view=workflow&machine=local&page=runs&run='+release.id,launch).href);
  const progress=thread.getByRole('region',{name:'发布进展'});
  await click('批准',release.id);
  await progress.getByText('是否更新 Y 集群',{exact:true}).waitFor();
  assert.match(await progress.innerText(), /X 集群 · 全量[\s\S]+读取 X 全量指标[\s\S]+检查 X 全量结果[\s\S]+通过/);
  assert.equal(await progress.getByText('更新 Z 集群',{exact:true}).count(),0);
  await click('跳过这一步',release.id);
  await progress.getByText('是否更新 Z 集群',{exact:true}).waitFor();
  await click('批准',release.id);
  await progress.getByText('更新 Z 集群',{exact:true}).waitFor();
  assert.equal(await progress.getByText('更新 Y 集群',{exact:true}).count(),0);
  assert.ok(await thread.evaluate(el=>el.scrollWidth<=el.clientWidth+1), 'mobile release progress overflow');
  const blocked=await api('runs',{definition:templates.release,mode:'simulate',scenarios:{gateX:'unknown'},key:'thread-release-sim-2'});
  await page.goto(new URL('/?view=workflow&machine=local&page=runs&run='+blocked.id,launch).href);
  await click('批准',blocked.id);
  await progress.getByText(/证据不足，不算通过/).waitFor();
  assert.equal(await progress.getByText(/是否更新/).count(),0);
  console.log('PASS separate release approvals and inconclusive X check');
  assert.deepEqual(errors,[]);
  console.log('PASS chat handoff, lost-response retry, same-thread approval, linked run, reload, mobile rejection');
} finally {
  await browser?.close();
  core.kill();
  await rm(home,{recursive:true,force:true});
}
