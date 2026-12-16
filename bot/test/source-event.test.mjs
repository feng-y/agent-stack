import assert from 'node:assert/strict';
import { test } from 'node:test';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { BotHost } from '../dist/index.js';
import { fixture } from './fixture.mjs';
import { join } from 'node:path';

test('operational route pins exact account/channel, keeps root, and dedupes across restart', async t => {
  const {root} = await fixture(t);
  const seen=[];
  const runtime = { supportsNativeSkills:true, check(){}, async turn(turn) {
    seen.push(turn);
    return {thread:'native-thread',kind:'reply',text:'result in outbox only',discoveredSkills:['triage']};
  }};
  const file=join(root,'source.sqlite');
  let store = new SqliteDocumentStore(file);
  t.after(()=>store.close());
  let host=new BotHost(store,runtime);
  const bundle={
    bot:{id:'operator-bot',name:'operator-bot',folder:'operator-bot',agent:'codex',avatar:null,paused:true},
    files:{'SOUL.md':'Assess this material.'},review:[],
    dependencies:{required:['skill:triage'],inactiveAutomations:['Unapproved imported automation']},
    skillSnapshot:{names:['triage'],revision:'a'.repeat(40),files:{'skills/triage/SKILL.md':'fixture'}}
  };
  const route={source:'tracker',account:'workspace-01',channel:'project-01',kind:'issue.opened',skill:'triage'};
  const evt={source:'tracker',account:'workspace-01',channel:'project-01',kind:'issue.opened',
    root:'root-200',id:'evt-991',occurredAt:1720000000000,topLevel:true,text:'Independent sample issue'};
  await host.install(bundle);
  await assert.rejects(host.ingest('operator-bot',evt),/bot_paused/);
  await host.bindRoute('operator-bot',route);
  await host.setPaused('operator-bot',false);
  assert.deepEqual((await host.readiness('operator-bot')).inactiveAutomations,['Unapproved imported automation']);
  await assert.rejects(host.bindRoute('operator-bot',route),/requires_paused_source/);
  await assert.rejects(host.ingest('operator-bot',{...evt,channel:'other-channel'}),/route_not_bound/);
  await assert.rejects(host.ingest('operator-bot',{...evt,account:'other-account'}),/route_not_bound/);
  await assert.rejects(host.ingest('operator-bot',{...evt,topLevel:false}),/source_not_top_level/);
  await assert.rejects(host.ingest('operator-bot',{...evt,skill:'untrusted'}),/invalid_bot_source_event/);
  const accepted=await host.ingest('operator-bot',evt);
  assert.equal(accepted.duplicate,false);
  await assert.rejects(host.submit('operator-bot',accepted.workRef,'inject','inject'),/bot_source_work_reserved/);
  await host.setPaused('operator-bot',true);
  await assert.rejects(host.drain('operator-bot',accepted.workRef),/bot_paused/);
  store.close();
  store=new SqliteDocumentStore(file); host=new BotHost(store,runtime);
  const again=await host.ingest('operator-bot',evt);
  assert.deepEqual(again,{...accepted,duplicate:true});
  await assert.rejects(host.ingest('operator-bot',{...evt,root:'other-root'}),/event_conflict/);
  await host.setPaused('operator-bot',false);
  assert.equal(await host.drain('operator-bot',accepted.workRef),1);
  assert.equal(await host.drain('operator-bot',accepted.workRef),0);
  assert.equal(seen.length,1);
  assert.equal(seen[0].data.work.origin.root,'root-200');
  assert.equal(seen[0].data.work.origin.text,undefined);
  assert.equal(seen[0].data.work.text,evt.text);
  assert.match(seen[0].instructions,/\$triage/);
  const status=await host.status('operator-bot',accepted.workRef,accepted.eventId);
  assert.equal(status.origin.root,'root-200');
  assert.equal(status.origin.channel,route.channel);
  assert.equal(status.reply.text,'result in outbox only');
  await host.install({...bundle,bot:{...bundle.bot,id:'worker',name:'worker',folder:'worker',paused:false}});
  await assert.rejects(host.dispatchWorker('operator-bot',accepted.workRef,'missing','worker','one','task'),/bot_dispatch_parent_result_required/);
  const dispatch=await host.dispatchWorker('operator-bot',accepted.workRef,accepted.eventId,'worker','one','review API');
  assert.equal(dispatch.duplicate,false);
  assert.equal((await host.workerStatus('operator-bot',dispatch.dispatchId)).worker.event.state,'pending');
  await assert.rejects(host.workerStatus('worker',dispatch.dispatchId),/bot_worker_dispatch_not_found/);
  await assert.rejects(host.dispatchWorker('operator-bot',accepted.workRef,accepted.eventId,'worker','one','different'),/bot_worker_dispatch_conflict/);
  store.close(); store=new SqliteDocumentStore(file); host=new BotHost(store,runtime);
  assert.equal((await host.dispatchWorker('operator-bot',accepted.workRef,accepted.eventId,'worker','one','review API')).duplicate,true);
  assert.equal(await host.drain('worker',dispatch.workerWork),1);
  assert.equal(await host.drain('worker',dispatch.workerWork),0);
  const follow=await host.workerStatus('operator-bot',dispatch.dispatchId);
  assert.equal(follow.parentWork,accepted.workRef);
  assert.equal(follow.worker.event.state,'done');
  assert.equal(seen.length,2);
  assert.equal(seen[1].data.work.text,'review API');

});

test('a bound route does not clear production toolkit dependencies', async t => {
  const {root}=await fixture(t);
  const store=new SqliteDocumentStore(join(root,'guard.sqlite'));
  t.after(()=>store.close());
  const host=new BotHost(store,{supportsNativeSkills:true,check(){},turn(){throw Error('must not start')}});
  await host.install({
    bot:{id:'blocked',name:'blocked',folder:'blocked',agent:'codex',avatar:null,paused:true},
    files:{},review:[],dependencies:{required:['skill:triage','toolkit:pstack'],inactiveAutomations:['Imported']},
    skillSnapshot:{names:['triage'],revision:'a'.repeat(40),files:{'skills/triage/SKILL.md':'fixture'}}
  });
  await host.bindRoute('blocked',{source:'chat',account:'a',channel:'c',kind:'report',skill:'triage'});
  await assert.rejects(host.setPaused('blocked',false),/bot_dependencies_missing.*toolkit:pstack/);
});
