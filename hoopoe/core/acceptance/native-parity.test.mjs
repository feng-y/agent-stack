// Opt-in runtime acceptance: real stdio child processes, deterministic provider wire fixtures.
// No provider accounts, permissions changes, or production workspace required.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdtemp, readFile, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { NativeRuntimeHost } from '../dist/native/host.js';
import { openClaude } from '../dist/native/claude.js';
import { openCodex } from '../dist/native/codex.js';

const codexWire = String.raw`
import readline from 'node:readline';
import {appendFileSync} from 'node:fs';
const [, , mode, ledger] = process.argv;
let session;
for await(const line of readline.createInterface({input:process.stdin})){
  const {id,method,params}=JSON.parse(line);
  const result=value=>console.log(JSON.stringify({id,result:value}));
  if(method==='initialize')result({});
  else if(method==='initialized')continue;
  else if(method==='thread/start'||method==='thread/resume'){
    session=params.threadId??'native-task';
    appendFileSync(ledger,method+':'+session+'\n');
    result({thread:{id:session},model:'default'});
  } else if(method==='turn/start'){
    appendFileSync(ledger,'send:'+params.input[0].text+'\n');
    if(mode==='before-ack')process.exit(17);
    result({turn:{id:'exact-native',status:'inProgress'}});
    process.exit(18);
  } else if(method==='thread/read'){
    appendFileSync(ledger,'read:'+params.threadId+'\n');
    result({thread:{id:session,turns:[{id:'exact-native',status:'completed',items:[{type:'agentMessage',text:'Verified exact pricing result'}]},{id:'unrelated-later',status:'failed'}]}});
  } else process.exit(19);
}
`;

const claudeWire = String.raw`
import readline from 'node:readline';
import {appendFileSync} from 'node:fs';
const args=process.argv.slice(2), arg=k=>args[args.indexOf(k)+1];
const [mode, ledger] = args;
const session = arg(args.includes('--resume')?'--resume':'--session-id');
let model=args.includes('--model')?arg('--model'):'native-default', initialized=false;
const emit=packet=>console.log(JSON.stringify({session_id:session,...packet}));
for await(const line of readline.createInterface({input:process.stdin})){
  const msg=JSON.parse(line);
  if(msg.type==='control_request'){
    if(msg.request.subtype==='set_model')model=msg.request.model==='default'?'provider-default-alias':msg.request.model;
    emit({type:'control_response',response:{subtype:'success',request_id:msg.request_id}});
  } else if(msg.type==='user'){
    if(!initialized){initialized=true;appendFileSync(ledger,'claude-session:'+session+'\n');emit({type:'system',subtype:'init',model});}
    appendFileSync(ledger,'send:'+msg.message.content[0].text+'\n');
    emit({type:'user',uuid:msg.uuid});
    if(mode==='after-ack')process.exit(20);
    if(mode==='approval') {
      emit({type:'control_request',request_id:'decision-a',request:{subtype:'can_use_tool',tool_name:'Write',input:{file_path:'fixture.txt'}}});
    } else emit({type:'result',subtype:'success',result:model});
  } else if(msg.type==='control_response') {
    if(msg.response.request_id!=='decision-a')process.exit(21);
    appendFileSync(ledger,'decision:'+msg.response.response.behavior+'\n');
    emit({type:'result',subtype:'success',result:'Operator decision recorded'});
  }
}
`;

async function setup(t, mode, kind){
  const dir=await mkdtemp(join(tmpdir(),'hoopoe-parity-'));
  const db=join(dir,'state.db'), ledger=join(dir,'wire.log');
  const codex=join(dir,'codex.mjs'), claude=join(dir,'claude.mjs');
  await Promise.all([writeFile(codex,codexWire),writeFile(claude,claudeWire),writeFile(ledger,'')]);
  const progs={
    codex:{executable:process.execPath,args:[codex,kind==='codex'?mode:'normal',ledger]},
    claude:{executable:process.execPath,args:[claude,kind==='claude'?mode:'normal',ledger]}
  };
  const opens={claude:openClaude,codex:openCodex};
  let host=new NativeRuntimeHost(db,progs,opens);
  host.register('delivery',dir,{runtime:kind});
  const inspect=()=>host.inspect('delivery');
  t.after(async()=>{try{await host.close();}finally{await rm(dir,{recursive:true,force:true});}});
  return {inspect,log:()=>readFile(ledger,'utf8'),host:()=>host,
    restart:async()=>{await host.close();host=new NativeRuntimeHost(db,progs,opens);}};
}
async function until(fn, why){
  const end=Date.now()+2000;
  do {
    const value=fn(); if(value)return value;
    await new Promise(resolve=>setTimeout(resolve,10));
  } while(Date.now()<end);
  assert.fail(why);
}
function assertOnlyOneSend(log){
  assert.equal(log.split('\n').filter(l=>l.startsWith('send:')).length,1);
}

test('P0 safety: no replay and no switch when Codex loses the original turn ID', {timeout:7000}, async t=>{
  const f=await setup(t,'before-ack','codex');
  await assert.rejects(f.host().submit('delivery','original','Fix pricing boundary',1));
  await until(()=>f.inspect().pending[0]?.state==='unknown','unconfirmed outcome not persisted');
  await f.host().select('delivery',{runtime:'claude'},1);
  await f.restart();
  await assert.rejects(f.host().reconcile('delivery','original'),/identity_unknown/);
  assert.deepEqual(await f.host().submit('delivery','original','Fix pricing boundary',1),{replayed:true});
  assert.equal(f.inspect().task.epoch,1);
  assert.equal(f.inspect().selection.runtime,'claude');
  assertOnlyOneSend(await f.log());
});

test('P0 baseline: after Core restart Codex uses the exact original turn, then drains the switch', {timeout:7000}, async t=>{
  const f=await setup(t,'after-ack','codex');
  await f.host().submit('delivery','original','Fix pricing boundary',1);
  await until(()=>f.inspect().pending[0]?.state==='unknown','child exit not observed');
  await f.host().select('delivery',{runtime:'claude'},1);
  await f.restart();
  assert.equal(await f.host().reconcile('delivery','original'),'succeeded');
  await until(()=>f.inspect().task.runtime==='claude','selection did not drain');
  assert.equal(f.inspect().task.epoch,2);
  const log=await f.log();
  assert.match(log,/thread\/resume:native-task\nread:native-task/);
  assertOnlyOneSend(log);
});

test('P0 gate: Codex process exit alone must reconnect and read the exact original turn', {timeout:7000}, async t=>{
  const f=await setup(t,'after-ack','codex');
  await f.host().submit('delivery','original','Fix pricing boundary',1);
  await until(()=>f.inspect().pending[0]?.state==='unknown','child exit not observed');
  await f.host().select('delivery',{runtime:'claude'},1);
  const outcome=await f.host().reconcile('delivery','original');
  assertOnlyOneSend(await f.log());
  assert.equal(outcome,'succeeded','reconcile reused a disconnected process without an exact native read');
  await until(()=>f.inspect().task.runtime==='claude','selection did not drain');
  assert.match(await f.log(),/thread\/resume:native-task\nread:native-task/);
});

test('P0 gate: Codex auto-recovers the exact result and resumes handoff without replay', {timeout:7000}, async t=>{
  const f=await setup(t,'after-ack','codex');
  await f.host().submit('delivery','original','Fix pricing boundary',1);
  await until(()=>f.inspect().pending[0]?.state==='unknown','child exit not observed');
  await f.host().select('delivery',{runtime:'claude'},1);
  await until(()=>f.inspect().task.runtime==='claude','exact recovery did not drain queued handoff');
  assert.equal(f.inspect().turns[0].response,'Verified exact pricing result');
  const log=await f.log();
  assertOnlyOneSend(log);
  assert.equal(log.split('read:native-task').length-1,1);
});

test('P0 safety: Claude exit after input does not imply a failure, success or permission to replay', {timeout:7000}, async t=>{
  const f=await setup(t,'after-ack','claude');
  await f.host().submit('delivery','original','Fix pricing boundary',1);
  await until(()=>f.inspect().pending[0]?.state==='unknown','Claude exit not observed');
  assert.equal(f.inspect().events.filter(e=>e.event.kind==='input').length,1);
  await f.host().select('delivery',{runtime:'codex'},1);
  assert.deepEqual(await f.host().submit('delivery','original','Fix pricing boundary',1),{replayed:true});
  await assert.rejects(f.host().submit('delivery','replacement','Run it again',1),/unsettled/);
  assert.equal(f.inspect().task.epoch,1);
  assertOnlyOneSend(await f.log());
});

test('P1 baseline: Claude changes explicit models without starting another native session', {timeout:7000}, async t=>{
  const f=await setup(t,'normal','claude');
  await f.host().select('delivery',{runtime:'claude',model:'first-model'},1);
  await f.host().submit('delivery','one','Find pricing boundary',1);
  const s=await until(()=>f.inspect().turns.find(x=>x.id==='one'&&x.state==='settled'),'first missing');
  const session=f.inspect().task.session;
  assert.equal(s.response,'first-model');
  await f.host().select('delivery',{runtime:'claude',model:'second-model'},1);
  await f.host().submit('delivery','two','Verify rounding',1);
  const v=await until(()=>f.inspect().turns.find(x=>x.id==='two'&&x.state==='settled'),'second missing');
  assert.equal(v.response,'second-model');
  assert.equal(f.inspect().task.session,session);
});

test('P1 gate: returning Claude to the native default must not silently keep the old override', {timeout:7000}, async t=>{
  const f=await setup(t,'normal','claude');
  await f.host().select('delivery',{runtime:'claude',model:'old-override'},1);
  await f.host().submit('delivery','one','Find pricing boundary',1);
  await until(()=>f.inspect().turns.find(x=>x.id==='one'&&x.state==='settled'),'first missing');
  await f.host().select('delivery',{runtime:'claude'},1,'old-override');
  await f.host().submit('delivery','two','Verify rounding',1);
  const v=await until(()=>f.inspect().turns.find(x=>x.id==='two'&&x.state==='settled'),'second missing');
  assert.equal(f.inspect().task.model,null);
  assert.equal(v.response,'native-default','Clearing a model must restore the workspace model, not the previous override or provider alias');
  const sessions=(await f.log()).split('\n').filter(l=>l.startsWith('claude-session:'));
  assert.equal(sessions.length,2);
  assert.equal(sessions[0],sessions[1], 'the relaunch must retain the exact native session');
});


test('P0 approval boundary: a queued switch waits for its own decision and rejects stale or repeated answers', {timeout:7000}, async t=>{
  const f=await setup(t,'approval','claude');
  await f.host().submit('delivery','original','Only request permission to edit fixture.txt',1);
  const receipt=await until(()=>f.inspect().events.find(x=>x.event.kind==='request'),'no native approval request');
  assert.equal(receipt.event.turnId,'original');
  const request=receipt.event.requestId;
  await f.host().select('delivery',{runtime:'codex'},1);
  await assert.rejects(f.host().answer('delivery','other-request',{kind:'allow'}),/not_current/);
  assert.equal(f.inspect().task.epoch,1);
  assert.equal(f.inspect().selection.runtime,'codex');
  await f.host().answer('delivery',request,{kind:'deny'});
  await until(()=>f.inspect().task.epoch===2,'selection did not drain after decision and settlement');
  await assert.rejects(f.host().answer('delivery',request,{kind:'allow'}),/not_current/);
  const log=await f.log();
  assert.deepEqual(log.split('\n').filter(l=>l.startsWith('decision:')),['decision:deny']);
  assertOnlyOneSend(log);
});
