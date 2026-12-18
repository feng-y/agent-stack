// npm run build (Core and Web), then node tests/native-interaction-acceptance.ts
// Isolated native host and browser only. No manual or production sessions are touched.
import assert from 'node:assert/strict';
import {spawn,type ChildProcess} from 'node:child_process';
import {mkdtemp,readFile,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createInterface} from 'node:readline';
import {chromium} from 'playwright-core';

function firstLine(child:ChildProcess) {
  return new Promise<string>((resolve,reject)=>{
    child.once('exit',code=>reject(new Error('Fixture exited '+code)));
    createInterface({input:child.stdout!}).once('line',resolve);
  });
}
const root=await mkdtemp(join(tmpdir(),'native-web-'));
const daemon=spawn(process.execPath,[join(import.meta.dirname,'native-interaction-fixture.mjs'),root],
  {stdio:['ignore','pipe','inherit']});
let server:ChildProcess|undefined;
let browser:Awaited<ReturnType<typeof chromium.launch>>|undefined;
try {
  assert.equal(await firstLine(daemon),'ready');
  server=spawn(process.env.PYTHON || 'python3',[join(import.meta.dirname,'native-interaction-fixture.py'),root],
    {stdio:['ignore','pipe','inherit'],env:{...process.env,HOOPOE_NATIVE_RUNTIME_SOCKET:root+'/runtime.sock',
      HOOPOE_PEERS:root+'/peers.json',HOOPOE_CORE_HELPER:join(import.meta.dirname,'..','..','core','dist','peer-cli.js'),CHIEF_TIME_CATALOG:root+'/goals',CHIEF_HC:root+'/no-hc'}});
  const launch=await firstLine(server);
  const origin=new URL(launch).origin;
  browser=await chromium.launch({executablePath:process.env.CHROME || '/usr/bin/google-chrome',args:['--no-sandbox']});
  const page=await browser.newPage({viewport:{width:1440,height:900}});
  page.setDefaultTimeout(10000);
  await page.goto(launch);
  await page.waitForFunction(()=>!location.hash);
  await page.goto(origin+'/?machine=local&thread=fixture');
  const native=page.getByRole('region',{name:'直连 Runtime 对话'});
  const send=async(text:string)=>{
    await native.getByLabel('发给直连 Runtime').fill(text);
    await native.getByRole('button',{name:'发送',exact:true}).click();
  };
  await send('Approve and answer');
  await native.getByRole('button',{name:'仅批准这次'}).waitFor();
  const enqueue=async(text:string)=>{
    await native.getByLabel('发给直连 Runtime').fill(text);
    await native.getByRole('button',{name:'加入待发',exact:true}).click();
    const row=native.getByRole('listitem').filter({hasText:text});
    await row.waitFor();
    return row;
  };
  const edit=await enqueue('Queue draft plan');
  await edit.getByRole('button',{name:'编辑',exact:true}).click();
  await native.getByLabel('编辑待发消息').fill('Queue recheck VAT total');
  await native.getByRole('button',{name:'保存',exact:true}).click();
  await native.getByRole('listitem').filter({hasText:'Queue recheck VAT total'}).waitFor();
  const remove=await enqueue('Queue cancelled plan');
  await remove.getByRole('button',{name:'移除',exact:true}).click();
  await remove.waitFor({state:'hidden'});
  await native.getByRole('button',{name:'仅批准这次'}).click();
  await native.getByLabel('答复 1').fill('Pricing');
  await native.getByRole('checkbox',{name:'Latency'}).check();
  await native.getByRole('checkbox',{name:'Errors'}).check();
  await native.getByRole('button',{name:'回答此轮'}).click();
  await native.getByText('Grouped input received').waitFor();
  await native.getByText('Edited follow-up ran').waitFor();
  await send('Decline next request');
  await native.getByRole('button',{name:'拒绝',exact:true}).click();
  await native.getByText('Declined once').waitFor();
  await send('Stop me');
  await native.getByRole('button',{name:'中断当前轮次'}).click();
  await native.getByRole('button',{name:'中断当前轮次'}).waitFor({state:'hidden'});
  const observed=await page.evaluate(async ()=>{
    const request=await fetch('/api/chief/v1/machines/local/goals/fixture/native-runtime');
    return request.json();
  });
  assert.equal(observed.turns.at(-1).outcome,'interrupted');
  assert.deepEqual((await readFile(root+'/wire.jsonl','utf8')).trim().split('\n').map(line=>JSON.parse(line)),
    [{kind:'allow'},{kind:'input',answers:[['Pricing'],['Latency','Errors']]},{kind:'queued',text:'Queue recheck VAT total'},{kind:'deny'},{kind:'interrupt'}]);
  console.log('PASS browser -> authenticated Workbench HTTP -> owning Python Core -> native socket: grouped input, allow, deny, interrupt; queued edit/cancel sent exactly once after settlement');
} finally {
  await browser?.close();
  for(const child of [server,daemon])if(child){const exited=new Promise(ok=>child.once('exit',ok)); if(child.kill())await exited;}
  await rm(root,{recursive:true,force:true});
}
