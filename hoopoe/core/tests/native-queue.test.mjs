import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { PassThrough } from 'node:stream';
import { DatabaseSync } from 'node:sqlite';
import { createInterface } from 'node:readline';
import { test } from 'node:test';
import { setImmediate as step } from 'node:timers/promises';
import { NativeRuntimeHost } from '../dist/native/host.js';
import { serveNativeRuntime } from '../dist/native/stdio.js';

function fixture() {
  const cwd=mkdtempSync(join(tmpdir(),'native-followup-'));
  const programs={claude:{executable:'claude'},codex:{executable:'codex'}};
  const sends=[];
  const openers=Object.fromEntries(['claude','codex'].map(runtime=>[runtime,async (opts,emit)=>{
    emit({kind:'session',sessionId:opts.nativeSessionId??runtime+'-fixture'});
    return { submit:async t=>{sends.push({runtime,...t,emit});}, answer:async()=>{}, interrupt:async()=>{},
      lookup:async t=>t.nativeTurnId==='exact'?'succeeded':'unknown', close:async()=>{} };
  }]));
  return {cwd,sends, open:(require=false)=>new NativeRuntimeHost(join(cwd,'runtime.sqlite'),programs,openers,require),
    clear:()=>rmSync(cwd,{recursive:true,force:true})};
}
function wire(host) {
  const input=new PassThrough(), output=new PassThrough();
  const lines=createInterface({input:output})[Symbol.asyncIterator]();
  const serving=serveNativeRuntime(host,input,output);
  let serial=0;
  return { async call(op,body={},task='work') {
    const id='req-'+ ++serial;
    input.write(JSON.stringify({id,op,task,...body})+'\n');
    const line=await lines.next();
    const reply=JSON.parse(line.value);
    assert.equal(reply.id,id);
    if (!reply.ok) throw Error(reply.error);
    return reply.data;
  }, async close(){input.end(); await serving; output.end();} };
}
const settle=(sent,outcome='succeeded')=>{
  sent.emit({kind:'input',turnId:sent.id,nativeTurnId:'exact'});
  sent.emit({kind:'settled',turnId:sent.id,outcome});
};

test('IPC: editable FIFO survives restart; exact recovery then runtime switch before dispatch',async()=>{
  const f=fixture();
  let api=wire(f.open());
  try {
    await api.call('register',{worktree:f.cwd,runtime:'codex'});
    await api.call('submit',{turn:'first',text:'Investigate pricing bug',epoch:1});
    const first=f.sends[0];
    first.emit({kind:'input',turnId:'first',nativeTurnId:'exact'});
    first.emit({kind:'text',turnId:'first',text:'The bug is in the VAT rounding step.'});
    await api.call('enqueue',{turn:'second',text:'Apply initial fix',epoch:1});
    await api.call('enqueue',{turn:'unused',text:'Discard this direction',epoch:1});
    await api.call('enqueue',{turn:'third',text:'Run focused regression',epoch:1});
    await api.call('queue_edit',{turn:'second',revision:1,text:'Fix VAT before rounding'});
    assert.deepEqual(await api.call('enqueue',{turn:'second',text:'Apply initial fix',epoch:1}),
      {id:'second',revision:2,state:'queued'});
    await assert.rejects(api.call('queue_edit',{turn:'second',revision:1,text:'Stale edit'}),/followup_changed/);
    await api.call('queue_cancel',{turn:'unused',revision:1});
    await api.call('select',{runtime:'claude',epoch:1});
    first.emit({kind:'settled',turnId:'first',outcome:'unknown'});
    await api.close();
    api=wire(f.open());
    await step();
    const pending=await api.call('state');
    assert.equal(f.sends.length,1);
    assert.equal(pending.queueBlock,'previous_turn_unconfirmed');
    assert.deepEqual(pending.queue.map(x=>[x.id,x.body,x.revision]),
      [['second','Fix VAT before rounding',2],['third','Run focused regression',1]]);
    await assert.rejects(api.call('queue_resume',{turn:'second',revision:2}),/not_resumable/);
    assert.equal(await api.call('reconcile',{turn:'first'}),'succeeded');
    await step();
    assert.equal(f.sends.length,2);
    assert.equal(f.sends[1].runtime,'claude');
    assert.match(f.sends[1].text,/VAT rounding step.*Fix VAT before rounding/s);
    settle(f.sends[1]);
    await step();
    assert.equal(f.sends[2].id,'third');
    settle(f.sends[2]);
    await step();
    assert.deepEqual(f.sends.map(x=>x.id),['first','second','third']);
    assert.deepEqual((await api.call('state')).queue,[]);
  } finally {await api.close();f.clear();}
});

test('failed predecessor pauses FIFO; explicit resume never resends failed or admitted turns',async()=>{
  const f=fixture();
  let api=wire(f.open());
  try {
    await api.call('register',{worktree:f.cwd,runtime:'codex'});
    await api.call('submit',{turn:'first',text:'Build the project',epoch:1});
    await api.call('enqueue',{turn:'second',text:'Run tests',epoch:1});
    await api.call('enqueue',{turn:'third',text:'Record test results',epoch:1});
    settle(f.sends[0],'failed');
    await step();
    assert.equal((await api.call('state')).queueBlock,'previous_turn_unsuccessful');
    await assert.rejects(api.call('queue_resume',{turn:'third',revision:1}),/not_resumable/);
    assert.equal(f.sends.length,1);
    await api.call('queue_resume',{turn:'second',revision:1});
    await step();
    assert.deepEqual(f.sends.map(x=>x.id),['first','second']);
    // Dispatched and reserved in SQLite, but no native admission evidence arrived.
    await api.close();
    api=wire(f.open());
    await step();
    assert.equal((await api.call('state')).queueBlock,'previous_turn_unconfirmed');
    assert.equal(await api.call('reconcile',{turn:'second'}),'interrupted');
    const result=await api.call('enqueue',{turn:'second',text:'Run tests',epoch:1});
    assert.equal(result.state,'dispatched');
    assert.deepEqual(f.sends.map(x=>x.id),['first','second']);
    const restored=await api.call('state');
    assert.equal(restored.queue[0].id,'third');
    assert.equal(restored.queueBlock,'previous_turn_unsuccessful');
  } finally {await api.close();f.clear();}
});

test('authorized queue checks owning Todo and directory immediately before automatic dispatch',async()=>{
  const f=fixture();
  const db=new DatabaseSync(join(f.cwd,'chief.db'));
  db.exec(`
    CREATE TABLE chief(slot INTEGER,id TEXT,transfer_id TEXT);
    CREATE TABLE todos(id TEXT,depends_on TEXT,mode TEXT,status TEXT);
    CREATE TABLE goal_revisions(todo_id TEXT,revision INTEGER,authority TEXT,confirmed_at REAL);
    CREATE TABLE worktrees(todo_id TEXT,path TEXT,state TEXT);
    CREATE TABLE inbox(id TEXT,todo_id TEXT,payload TEXT);
    CREATE TABLE transfers(todo_id TEXT,direction TEXT,state TEXT);
    INSERT INTO chief VALUES(1,'profile',NULL);
    INSERT INTO todos VALUES('todo','[]','manual','active');
    INSERT INTO goal_revisions VALUES('todo',1,'["launch","send"]',NULL);
  `);
  db.prepare("INSERT INTO worktrees VALUES('todo',?,'owned')").run(f.cwd);
  db.prepare("INSERT INTO inbox VALUES('direct-runtime:todo','todo',?)").run(JSON.stringify({worktree:f.cwd}));
  const api=wire(f.open(true));
  const c=(op,body)=>api.call(op,body,'profile:todo');
  try {
    await c('register',{worktree:f.cwd,runtime:'codex'});
    await c('submit',{turn:'first',text:'Build the project',epoch:1});
    await assert.rejects(c('enqueue',{turn:'second',text:'Run tests',epoch:1}),/task_scope_changed/);
    const scoped={turn:'second',text:'Run tests',epoch:1,scope:{db:join(f.cwd,'chief.db'),profile:'profile',todo:'todo'}};
    await assert.rejects(c('enqueue',scoped),/task_scope_changed/);
    db.exec("UPDATE goal_revisions SET confirmed_at=1");
    db.exec("INSERT INTO goal_revisions VALUES('todo',2,'[]',NULL)");
    await c('enqueue',scoped);
    db.exec("UPDATE todos SET mode='paused'");
    settle(f.sends[0]);
    await step();
    assert.equal((await c('state')).queueBlock,'task_scope_changed');
    assert.equal(f.sends.length,1);
    await assert.rejects(c('queue_resume',{turn:'second',revision:1}),/not_resumable/);
    db.exec("UPDATE todos SET mode='manual'");
    await c('queue_resume',{turn:'second',revision:1});
    await step();
    assert.deepEqual(f.sends.map(s=>s.id),['first','second']);
  } finally {await api.close();db.close();f.clear();}
});
