import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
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

test('stable task, next-turn model, explicit runtime switch and fenced late receipts',async()=>{
  const {calls,openers}=fake();
  const root=mkdtempSync(join(tmpdir(),'hoopoe-native-'));
  const host=new NativeRuntimeHost(join(root,'exec.db'),{claude:{executable:'claude'},codex:{executable:'codex'}},openers);
  try {
    assert.equal(host.register('same-task',root,{runtime:'claude',model:'sonnet'}).epoch,1);
    await host.submit('same-task','a','Fix total',1);
    assert.equal(calls[1].turn.model,'sonnet');
    await assert.rejects(()=>host.select('same-task',{runtime:'codex'},1),/unsettled/);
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
