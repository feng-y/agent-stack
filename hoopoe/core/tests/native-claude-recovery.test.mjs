import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import { once } from 'node:events';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { NativeRuntimeHost } from '../dist/native/host.js';
import { openClaude } from '../dist/native/claude.js';

const hostModule=new URL('../dist/native/host.js',import.meta.url).href;
const claudeModule=new URL('../dist/native/claude.js',import.meta.url).href;
const opener={claude:openClaude,codex:async()=>{throw Error('unexpected Codex launch');}};
const fixture=`
import {writeSync} from 'node:fs';
import {createInterface} from 'node:readline';
const args=process.argv.slice(2);
const session=args[args.indexOf('--session-id')+1];
const send=(data)=>writeSync(1,JSON.stringify({session_id:session,...data})+'\\n');
for await(const line of createInterface({input:process.stdin})){
  const p=JSON.parse(line);
  if(p.type==='control_request') send({type:'control_response',response:{request_id:p.request_id,subtype:'success'}});
  if(p.type!=='user')continue;
  send({type:'system',subtype:'init'});
  send({type:'user',uuid:p.uuid});
  if(p.message.content[0].text==='partial'){
    send({type:'assistant',message:{stop_reason:'end_turn',content:[{type:'text',text:'partial'}]}});
    process.exit(7);
  }
  send({type:'result',subtype:'success',result:'13'});
}
`;
const guard=`
import {spawn} from 'node:child_process';
import {createInterface} from 'node:readline';
import {appendFileSync} from 'node:fs';
const [exec, script, ledger, ...args]=process.argv.slice(2);
const child=spawn(exec,[...(script==='-'?[]:[script]),...args],{stdio:['pipe','pipe','inherit']});
process.once('SIGTERM',()=>child.kill());
child.stdin.on('error',()=>{});
createInterface({input:process.stdin}).on('line',line=>{
  const p=JSON.parse(line);
  if(p.type==='user')appendFileSync(ledger,p.uuid+'\\n');
  child.stdin.write(line+'\\n');
}).on('close',()=>child.stdin.end());
createInterface({input:child.stdout}).on('line',line=>{
  if(JSON.parse(line).type==='result')process.kill(Number(process.env.RECEIPT_PARENT_PID),'SIGSTOP');
  console.log(line);
});
child.once('close',()=>process.exit());
`;
const runner=`
import {NativeRuntimeHost} from ${JSON.stringify(hostModule)};
import {openClaude} from ${JSON.stringify(claudeModule)};
const [dir,guard,exec,fixture,ledger]=process.argv.slice(2);
const host=new NativeRuntimeHost(dir+'/state.db',{claude:{executable:process.execPath,args:[guard,exec,fixture,ledger],env:{...process.env,RECEIPT_PARENT_PID:String(process.pid)}}},{claude:openClaude});
host.register('pricing',dir,{runtime:'claude'});
await host.submit('pricing','round-item-12','No tools. Round 12.5 using round-half-up. Reply only with the rounded number.',1);
await new Promise(()=>setInterval(()=>{},2000));
`;
async function until(run,ms=10000){
  for(let end=Date.now()+ms;Date.now()<end;){
    const result=await run();if(result)return result;
    await new Promise(done=>setTimeout(done,30));
  }
  throw Error('condition not observed before timeout');
}
async function lostCompletion(t,real){
  const dir=await mkdtemp(join(tmpdir(),'hoopoe-claude-recovery-'));
  const ledger=join(dir,'wire.log'),script=join(dir,'fixture.mjs'),wire=join(dir,'guard.mjs'),main=join(dir,'host.mjs');
  await Promise.all([writeFile(script,fixture),writeFile(wire,guard),writeFile(main,runner)]);
  const exec=real??process.execPath;
  const child=spawn(process.execPath,[main,dir,wire,exec,real?'-':script,ledger],{stdio:'ignore'});
  const exited=once(child,'close');
  t.after(async()=>{child.kill('SIGKILL');await exited;await rm(dir,{recursive:true,force:true});});
  const files=join(dir,'state.db.claude-receipts');
  const receiptFile=await until(async()=>(await readdir(files).catch(()=>[])).find(x=>x.endsWith('.json')),real?80000:5000);
  const original=JSON.parse(await readFile(join(files,receiptFile),'utf8'));
  assert.equal(original.outcome,'succeeded');
  child.kill('SIGKILL');await exited;
  const host=new NativeRuntimeHost(join(dir,'state.db'),{claude:{executable:'must-not-spawn'}},opener);
  try{
    await until(()=>host.inspect('pricing').turns[0]?.state==='settled');
    const s=host.inspect('pricing');
    assert.equal(s.task.session,original.session);
    assert.equal(s.turns[0].outcome,'succeeded');
    assert.match(s.turns[0].response,/\b13\b/);
    assert.equal(await host.reconcile('pricing','round-item-12'),'succeeded');
    assert.deepEqual((await readFile(ledger,'utf8')).trim().split('\n'),[original.uuid]);
    assert.equal(s.events.filter(e=>e.event.kind==='settled'&&e.event.outcome==='succeeded').length,1);
    assert.equal(host.inspect('pricing').turns[0].response,s.turns[0].response);
  }finally{await host.close();}
}
test('Claude result is recovered exactly once after SIGKILL of the Core consumer',{timeout:15000},t=>lostCompletion(t));
test('Claude transcript without a native result is interrupted once Claude is gone, and never replayed',{timeout:10000},async t=>{
  const dir=await mkdtemp(join(tmpdir(),'hoopoe-claude-partial-'));
  const script=join(dir,'fake.mjs');await writeFile(script,fixture);
  const host=new NativeRuntimeHost(join(dir,'state.db'),{claude:{executable:process.execPath,args:[script]}},opener);
  t.after(async()=>{await host.close();await rm(dir,{recursive:true,force:true});});
  host.register('pricing',dir,{runtime:'claude'});
  await host.submit('pricing','original','partial',1);
  await until(()=>host.inspect('pricing').turns[0]?.state==='settled');
  assert.deepEqual(host.inspect('pricing').turns.map(x=>[x.id,x.outcome,x.response]),[['original','interrupted','']]);
  assert.deepEqual(await host.submit('pricing','original','partial',1),{replayed:true});
  assert.equal(host.inspect('pricing').events.filter(e=>e.event.kind==='input').length,1);
  assert.deepEqual((await readdir(join(dir,'state.db.claude-receipts'))),[]);
});
const real=process.env.HOOPOE_TEST_REAL_CLAUDE;
if(real)test('real Claude Code pricing turn recovers after Core dies without getting the result',{timeout:90000},t=>lostCompletion(t,real));
