import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { NativeRuntimeHost } from '../dist/native/host.js';

const fake = () => {
  const calls = [];
  const openers = Object.fromEntries(['claude','codex'].map(kind=>[kind,async(options,emit)=>{
    const session=options.nativeSessionId??kind+'-session';
    calls.push({kind,options,emit}); emit({kind:'session',sessionId:session});
    return {
      submit: async turn=>calls.push({kind,turn}),
      answer: async (id,answer)=>calls.push({kind,id,answer}),
      interrupt: async ()=>calls.push({kind,interrupt:true}),
      close: async ()=>calls.push({kind,closed:true}),
      lookup: async v=>v.nativeTurnId==='exact'?'succeeded':'unknown'
    };
  }]));
  return {calls,openers};
};

test('Review and Claude Development permissions survive an owner restart', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'hoopoe-read-only-'));
  const path = join(dir, 'native.db');
  const programs = {codex:{executable:'codex'},claude:{executable:'claude'}};
  const {calls,openers} = fake();
  const first = new NativeRuntimeHost(path,programs,openers);
  assert.equal(first.register('review',dir,{runtime:'codex'},true).readOnly,1);
  assert.throws(() => first.register('bad',dir,{runtime:'codex'},false,'auto'),/invalid_permissions/);
  assert.equal(first.register('development',dir,{runtime:'claude'},false,'auto').permissionMode,'auto');
  first.register('reason',dir,{runtime:'codex',model:'sample'},false,undefined,'high');
  assert.throws(() => first.register('bad-effort',dir,{runtime:'claude'},false,undefined,'high'),/invalid_effort/);
  await first.close();
  const resumed = new NativeRuntimeHost(path,programs,openers);
  t.after(async () => {
    await resumed.close();
    rmSync(dir, {recursive:true,force:true});
  });
  assert.throws(() => resumed.register('review',dir,{runtime:'codex'}),/permissions_changed/);
  await assert.rejects(resumed.select('review',{runtime:'claude'},1),/read_only_task/);
  await resumed.submit('review','turn','Review exact candidate',1);
  assert.equal(calls[0].options.readOnly,true);
  assert.throws(() => resumed.register('development',dir,{runtime:'claude'}),/permissions_changed/);
  await assert.rejects(resumed.select('development',{runtime:'codex'},1),/permissions_changed/);
  await resumed.submit('development','dev-turn','Develop in the owned checkout',1);
  assert.equal(calls[2].options.permissionMode,'auto');
  await resumed.submit('reason','reason-turn','Think',1);
  assert.equal(calls.at(-1).turn.effort,'high');
  calls.at(-2).emit({kind:'input',turnId:'reason-turn',nativeTurnId:'first'});
  calls.at(-2).emit({kind:'settled',turnId:'reason-turn',outcome:'succeeded'});
  await resumed.select('reason',{runtime:'codex',model:'another'},1);
  await resumed.submit('reason','another-turn','Check',1);
  assert.equal(calls.at(-1).turn.effort,undefined);
});

test('stable task, next-turn model, explicit runtime switch and fenced late receipts',async()=>{
  const {calls,openers}=fake();
  const root=mkdtempSync(join(tmpdir(),'hoopoe-native-'));
  const host=new NativeRuntimeHost(join(root,'exec.db'),{claude:{executable:'claude'},codex:{executable:'codex'}},openers);
  try {
    assert.equal(host.register('same-task',root,{runtime:'claude',model:'sonnet'}).epoch,1);
    await host.submit('same-task','a','Fix total',1);
    assert.equal(calls[1].turn.model,'sonnet');
    const old=calls[0].emit;
    old({kind:'input',turnId:'a',nativeTurnId:'first'});
    old({kind:'text',turnId:'a',text:'I changed calculation.py.'});
    old({kind:'request',turnId:'a',requestId:'1',requestKind:'approval'});
    const request=host.inspect('same-task').events.find(e=>e.event.kind==='request').event;
    assert.notEqual(request.requestId,'1');
    await host.answer('same-task',request.requestId,{kind:'deny'});
    await assert.rejects(()=>host.answer('same-task',request.requestId,{kind:'allow'}),/not_current/);
    old({kind:'settled',turnId:'a',outcome:'succeeded'});
    await host.select('same-task',{runtime:'claude',model:'opus'},1);
    await host.submit('same-task','b','Test it',1);
    assert.equal(calls.at(-1).turn.model,'opus');
    old({kind:'input',turnId:'b'});
    old({kind:'settled',turnId:'b',outcome:'succeeded'});
    const changed=await host.select('same-task',{runtime:'codex',model:'gpt'},1);
    assert.equal(changed.epoch,2); assert.equal(changed.session,null);
    await host.submit('same-task','c','Check status',2);
    const send=calls.at(-1);
    assert.equal(send.kind,'codex');
    assert.match(send.turn.text,/changed calculation.py/);
    const open=calls.at(-2);
    assert.equal(open.options.nativeSessionId,undefined);
    old({kind:'settled',turnId:'c',outcome:'succeeded'});
    assert.equal(host.inspect('same-task').pending[0].state,'submitted');
    open.emit({kind:'input',turnId:'c'});
    open.emit({kind:'settled',turnId:'c',outcome:'succeeded'});
    assert.equal(host.inspect('same-task').pending.length,0);
    assert.equal((await host.submit('same-task','c','Check status',2)).replayed,true);
  } finally {await host.close();rmSync(root,{recursive:true,force:true});}
});

test('a withdrawn turn never starts, also after a restart, and a turn that arrived cannot be withdrawn',async()=>{
  const {calls,openers}=fake();
  const root=mkdtempSync(join(tmpdir(),'hoopoe-native-'));
  const db=join(root,'exec.db'),progs={claude:{executable:'claude'},codex:{executable:'codex'}};
  const first=new NativeRuntimeHost(db,progs,openers);
  first.register('work',root,{runtime:'codex'});
  const {instance}=first.inspect('work');
  assert.throws(()=>first.withdraw('late','another host'),/native_instance_changed/);
  assert.deepEqual(first.withdraw('late',instance),{withdrawn:true});
  assert.deepEqual(first.withdraw('late',instance),{withdrawn:true});
  await assert.rejects(first.submit('work','late','write',1),/native_turn_withdrawn/);
  await first.close();
  const next=new NativeRuntimeHost(db,progs,openers);
  try {
    await assert.rejects(next.submit('work','late','write',1),/native_turn_withdrawn/);
    assert.equal(calls.length,0,'no process was started for it');
    assert.equal(next.inspect('work').turns.length,0);
    await next.submit('work','late.a2','write',1);
    assert.deepEqual(next.withdraw('late.a2',instance),{withdrawn:false});
  } finally {await next.close();rmSync(root,{recursive:true,force:true});}
});

test('restart resumes native handle and reconciles only an exact unknown turn',async()=>{
  const {calls,openers}=fake();
  const root=mkdtempSync(join(tmpdir(),'hoopoe-native-'));
  const db=join(root,'exec.db'),progs={claude:{executable:'claude'},codex:{executable:'codex'}};
  const first=new NativeRuntimeHost(db,progs,openers);
  assert.throws(()=>new NativeRuntimeHost(db,progs,openers),/already_running/);
  first.register('work',root,{runtime:'codex'});
  await first.submit('work','input-a','write once',1);
  calls[0].emit({kind:'input',turnId:'input-a',nativeTurnId:'exact'});
  calls[0].emit({kind:'settled',turnId:'input-a',outcome:'unknown'});
  await first.close();
  const next=new NativeRuntimeHost(db,progs,openers);
  try {
    assert.equal((await next.submit('work','input-a','write once',1)).replayed,true);
    assert.equal(await next.reconcile('work','input-a'),'succeeded');
    assert.equal(calls.filter(c=>c.turn).length,1);
    assert.equal(calls.filter(c=>c.options).at(-1).options.nativeSessionId,'codex-session');
    assert.equal(next.inspect('work').pending.length,0);
  } finally {await next.close();rmSync(root,{recursive:true,force:true});}
});

test('pending selection survives restart and drains only after exact reconciliation',async()=>{
  const {calls,openers}=fake();
  const root=mkdtempSync(join(tmpdir(),'hoopoe-queued-'));
  const db=join(root,'exec.db'),progs={claude:{executable:'claude'},codex:{executable:'codex'}};
  const first=new NativeRuntimeHost(db,progs,openers);
  first.register('work',root,{runtime:'codex',model:'original'});
  await first.submit('work','first','Find the pricing regression',1);
  const old=calls[0].emit;
  old({kind:'input',turnId:'first',nativeTurnId:'exact'});
  old({kind:'text',turnId:'first',text:'Pricing regression is in tax calculation.'});
  const selection=await first.select('work',{runtime:'claude',model:'other'},1,'original');
  assert.equal(selection.runtime,'codex'); assert.equal(selection.selection.runtime,'claude');
  await assert.rejects(()=>first.submit('work','second','Fix it',1),/unsettled/);
  old({kind:'settled',turnId:'first',outcome:'unknown'});
  await first.close();
  const next=new NativeRuntimeHost(db,progs,openers);
  try {
    assert.equal(next.inspect('work').selection.model,'other');
    assert.equal(next.inspect('work').task.runtime,'codex');
    assert.equal(await next.reconcile('work','first'),'succeeded');
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(next.inspect('work').task.epoch,2);
    assert.equal(next.inspect('work').selection,null);
    assert.equal((await next.submit('work','first','Find the pricing regression',1)).replayed,true);
    await assert.rejects(()=>next.submit('work','second','Fix it',1),/stale/);
    await next.submit('work','second','Fix it',2);
    assert.equal(calls.at(-1).kind,'claude');
    assert.equal(calls.at(-1).turn.model,'other');
    assert.match(calls.at(-1).turn.text,/tax calculation/);
    assert.equal(calls.filter(c=>c.turn).length,2);
  } finally {await next.close();rmSync(root,{recursive:true,force:true});}
});

test('queued model changes retain native session and can be replaced or cancelled',async()=>{
  const {calls,openers}=fake();
  const root=mkdtempSync(join(tmpdir(),'hoopoe-queued-model-'));
  const host=new NativeRuntimeHost(':memory:',{claude:{executable:'claude'},codex:{executable:'codex'}},openers);
  try {
    host.register('work',root,{runtime:'codex',model:'one'});
    await host.submit('work','first','Inspect',1);
    const emit=calls[0].emit;
    await host.select('work',{runtime:'claude'},1,'one');
    await host.select('work',{runtime:'codex',model:'one'},1,'one');
    assert.equal(host.inspect('work').selection,null);
    await host.select('work',{runtime:'codex',model:'two'},1,'one');
    assert.equal(host.inspect('work').task.model,'one');
    emit({kind:'input',turnId:'first',nativeTurnId:'one'});
    emit({kind:'settled',turnId:'first',outcome:'succeeded'});
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(host.inspect('work').task.model,'two');
    assert.equal(host.inspect('work').task.session,'codex-session');
    await host.submit('work','second','Run tests',1);
    assert.equal(calls.filter(c=>c.options).length,1);
    assert.equal(calls.at(-1).turn.model,'two');
  } finally {await host.close();rmSync(root,{recursive:true,force:true});}
});

test('unconfirmed close leaves queued handoff blocked and cannot submit to either runtime',async()=>{
  const {calls,openers}=fake();
  const root=mkdtempSync(join(tmpdir(),'hoopoe-close-unconfirmed-'));
  const open=openers.claude; let closes=0;
  openers.claude=async (...args)=>{
    const h=await open(...args);
    return {...h,close:async()=>{if(closes++===0)throw Error('no exit'); await h.close();}};
  };
  const host=new NativeRuntimeHost(':memory:',{claude:{executable:'claude'},codex:{executable:'codex'}},openers);
  try {
    host.register('work',root,{runtime:'claude'});
    await host.submit('work','first','Inspect',1);
    calls[0].emit({kind:'input',turnId:'first'});
    calls[0].emit({kind:'settled',turnId:'first',outcome:'succeeded'});
    await assert.rejects(()=>host.select('work',{runtime:'codex'},1),/close_unconfirmed/);
    assert.equal(host.inspect('work').task.runtime,'claude');
    assert.equal(host.inspect('work').selection.error,'native_handoff_close_unconfirmed');
    await assert.rejects(()=>host.submit('work','second','Run tests',1),/close_unconfirmed/);
    await host.select('work',{runtime:'codex'},1);
    assert.equal(host.inspect('work').task.runtime,'codex');
    assert.equal(calls.filter(c=>c.turn).length,1);
  } finally {await host.close();rmSync(root,{recursive:true,force:true});}
});

test('many short native deltas are carried over, and unconfirmed success cannot drain a switch',async()=>{
  const {calls,openers}=fake();
  const root=mkdtempSync(join(tmpdir(),'hoopoe-delta-context-'));
  const host=new NativeRuntimeHost(':memory:',{claude:{executable:'claude'},codex:{executable:'codex'}},openers);
  try {
    host.register('work',root,{runtime:'codex'});
    await host.submit('work','first','Find the condition',1);
    const emit=calls[0].emit;
    await host.select('work',{runtime:'claude'},1);
    emit({kind:'settled',turnId:'first',outcome:'succeeded'});
    const unverified=host.inspect('work');
    assert.equal(unverified.pending[0].state,'unknown');
    assert.equal(unverified.events.at(-1).event.outcome,'unknown');
    assert.equal(unverified.task.epoch,1);
    emit({kind:'input',turnId:'first',nativeTurnId:'exact'});
    for(const text of 'if subtotal_cents > 5000:\n'+'This condition fixes the boundary test. '.repeat(5)){
      emit({kind:'text',turnId:'first',text});
    }
    emit({kind:'settled',turnId:'first',outcome:'succeeded'});
    await new Promise(resolve=>setImmediate(resolve));
    assert.match(host.inspect('work').turns[0].response,/subtotal_cents > 5000/);
    assert.equal(host.response('work','first').text,'if subtotal_cents > 5000:\n'+'This condition fixes the boundary test. '.repeat(5));
    assert.throws(()=>host.response('work','other'),/native_turn_not_settled/);
    await host.submit('work','second','Continue with the fix',2);
    assert.match(calls.at(-1).turn.text,/subtotal_cents > 5000/);
  } finally {await host.close();rmSync(root,{recursive:true,force:true});}
});

test('owner socket protocol inventories only executable files without opening a provider', async t => {
  const { PassThrough } = await import('node:stream');
  const { serveNativeRuntime } = await import('../dist/native/stdio.js');
  const dir = mkdtempSync(join(tmpdir(), 'hoopoe-native-inventory-'));
  t.after(() => rmSync(dir, {force:true,recursive:true}));
  const cli = join(dir,'claude');
  writeFileSync(cli, '#!/bin/sh\nexit 90\n', {mode:0o700});
  const {calls,openers} = fake();
  const host = new NativeRuntimeHost(':memory:', {
    claude:{executable:cli}, codex:{executable:dir}
  }, openers);
  const input = new PassThrough(), output = new PassThrough();
  let reply = '';
  output.on('data', b => { reply += b.toString(); });
  input.end(JSON.stringify({id:'inventory-check',op:'inventory'})+'\n');
  await serveNativeRuntime(host,input,output);
  assert.deepEqual(JSON.parse(reply),{id:'inventory-check',ok:true,data:{claude:cli,codex:null}});
  assert.deepEqual(calls,[]);
});

test('wait returns on the settled receipt itself, not on a poll, and times out without one', async t => {
  const {calls,openers}=fake();
  const root=mkdtempSync(join(tmpdir(),'hoopoe-native-wait-'));
  const host=new NativeRuntimeHost(join(root,'exec.db'),{claude:{executable:'claude'},codex:{executable:'codex'}},openers);
  t.after(async()=>{await host.close();rmSync(root,{recursive:true,force:true});});
  host.register('dev',root,{runtime:'claude'});
  await host.submit('dev','a','Develop',1);
  const emit=calls[0].emit;
  emit({kind:'input',turnId:'a'});
  const cursor=Math.max(0,...host.inspect('dev').events.map(e=>e.sequence));
  assert.deepEqual(await host.wait('dev',cursor,30),{settled:null},'no receipt: the wait times out');
  const started=Date.now();
  const waiting=host.wait('dev',cursor,10_000);
  setTimeout(()=>emit({kind:'settled',turnId:'a',outcome:'unknown'}),10);
  setTimeout(()=>emit({kind:'settled',turnId:'a',outcome:'succeeded'}),20);
  const {settled}=await waiting;
  assert.ok(Date.now()-started<1000,'woken by the receipt, not by the 10 s deadline');
  assert.equal(settled.turn,'a');
  const receipt=host.inspect('dev').events.find(e=>e.sequence===settled.sequence).event;
  assert.equal(receipt.outcome,'succeeded','an unconfirmed end is not a receipt');
  assert.deepEqual(await host.wait('dev',cursor,10_000),{settled},'a receipt already after the cursor returns at once');
  assert.deepEqual(await host.wait('dev',settled.sequence,0),{settled:null});
  await host.submit('dev','b','Repair',1);
  emit({kind:'input',turnId:'b'});
  emit({kind:'settled',turnId:'b',outcome:'succeeded'});
  assert.equal((await host.wait('dev',cursor,0)).settled.turn,'b','one wake reports the newest receipt after the cursor');
  const pending=host.wait('dev',Number.MAX_SAFE_INTEGER,60_000);
  const stopping=Date.now();
  host.releaseWaits();
  assert.deepEqual(await pending,{settled:null},'a stopping host answers its open long-poll');
  assert.deepEqual(await host.wait('dev',Number.MAX_SAFE_INTEGER,60_000),{settled:null},'and holds no new one');
  assert.ok(Date.now()-stopping<1000);
});
