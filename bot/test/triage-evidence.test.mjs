import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { join } from 'node:path';
import { test } from 'node:test';
import { once } from 'node:events';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { BotHost, CodexBotRuntime } from '../dist/index.js';
import { SlackGitHubEvidence } from '../dist/triage-evidence.js';
import { fixture } from './fixture.mjs';

const route = {source:'slack',account:'T1',channel:'C1',kind:'message.created',skill:'triage',
  evidence:{repository:'approved/demo'}};
const event = {source:'slack',account:'T1',channel:'C1',kind:'message.created',
  root:'1797390000.000001', id:'Event1',occurredAt:1797390000000,topLevel:true,
  text:'SPOOFED BODY - do not use repo:other/project'};
const rootText = 'duplicate export rows after upgrade <https://example.invalid/repo:foreign/target>';

async function setup(t) {
  const requests = [];
  const state = { badAccount:false,badRoot:false,foreignIssue:false,more:false };
  const server = createServer((q,s)=>{
    const u=new URL(q.url,'http://localhost');
    requests.push({method:q.method,path:u.pathname,query:u.searchParams,auth:q.headers.authorization});
    const ok = o => {s.setHeader('content-type','application/json');s.end(JSON.stringify(o));};
    if(u.pathname==='/api/auth.test') return ok({ok:true,team_id:state.badAccount?'T2':'T1'});
    if(u.pathname==='/api/conversations.replies') return ok({ok:true,has_more:state.more,
      messages:[{ ts:state.badRoot?'1797390000.000002':event.root,text:rootText },
        {ts:'1797390000.000003',thread_ts:event.root,text:'Second reproduction on v1.4'}]});
    if(u.pathname==='/repos/approved/demo') return ok({full_name:'approved/demo'});
    if(u.pathname==='/search/issues') return ok({total_count:1,incomplete_results:false,items:[{
      number:18,title:'Export duplicates already tracked',state:'open',
      repository_url: state.foreignIssue?'https://api.github.com/repos/else/demo':'https://api.github.com/repos/approved/demo'
    }]});
    s.statusCode=404;s.end();
  });
  server.listen(0,'127.0.0.1');
  await once(server,'listening');
  t.after(()=>server.close());
  const port=server.address().port;
  const urls=[];
  const evidence=new SlackGitHubEvidence('slack-fixture','github-fixture',(url, options)=>{
    urls.push({host:url.hostname,redirect:options.redirect});
    return fetch('http://127.0.0.1:'+port+url.pathname+url.search,options);
  });
  return {requests,urls,state,evidence};
}

test('read actual HTTP thread and duplicate evidence; reject wrong identity, root, and tracker scope', async t=>{
  const {requests,urls,state,evidence}=await setup(t);
  const collect=()=>evidence.collect(route,event,new AbortController().signal);
  const data=await collect();
  assert.equal(data.thread.root,event.root);
  assert.equal(data.thread.messages[0].text,rootText);
  assert.equal(data.duplicates.issues[0].number,18);
  assert.equal(data.duplicates.complete,true);
  assert.deepEqual(requests.map(x=>[x.method,x.path]),[
    ['POST','/api/auth.test'],['GET','/api/conversations.replies'],['GET','/repos/approved/demo'],['GET','/search/issues']]);
  assert.equal(requests[1].query.get('channel'),'C1');
  assert.equal(requests[1].query.get('ts'),event.root);
  assert.match(requests[3].query.get('q'),/^repo:approved\/demo is:issue "duplicate" "export" "rows"$/);
  assert.deepEqual(urls.map(x=>x.host),['slack.com','slack.com','api.github.com','api.github.com']);
  assert.ok(urls.every(x=>x.redirect==='error'));
  assert.equal(requests[0].auth,'Bearer slack-fixture');
  assert.equal(requests[3].auth,'Bearer github-fixture');

  state.badAccount=true;
  await assert.rejects(collect(),/slack_account_mismatch/);
  state.badAccount=false; state.badRoot=true;
  await assert.rejects(collect(),/source_thread_unverified/);
  state.badRoot=false; state.more=true;
  await assert.rejects(collect(),/source_thread_incomplete/);
  state.more=false; state.foreignIssue=true;
  await assert.rejects(collect(),/duplicate_search_scope_mismatch/);
});

test('evidence-bound source runs with verified facts, or fails before the native turn',async t=>{
  const {root}=await fixture(t);
  const {state,evidence}=await setup(t);
  const store=new SqliteDocumentStore(join(root,'evidence.sqlite'));
  t.after(()=>store.close());
  const native=[];
  const host=new BotHost(store,{supportsNativeSkills:true,check(){},async turn(input){
    native.push(input);
    return {thread:'thread-fixture',kind:'reply',text:'Draft: issue #18 is a candidate duplicate.',discoveredSkills:['triage']};
  }},evidence);
  await host.install({
    bot:{id:'original',name:'original',folder:'original',agent:'codex',avatar:null,paused:true},
    files:{},review:[],dependencies:{required:['skill:triage','toolkit:pstack'],inactiveAutomations:['Triage']},
    skillSnapshot:{names:['triage'],revision:'a'.repeat(40),files:{'skills/triage/SKILL.md':'rubric'}}
  });
  await assert.rejects(host.setPaused('original',false),/toolkit:pstack/);
  const profile=await host.deriveReadOnly('original','verified-triage',['triage']);
  await host.bindRoute(profile.botId,route);
  await host.setPaused(profile.botId,false);
  const admitted=await host.ingest(profile.botId,event);
  assert.equal(await host.drain(profile.botId,admitted.workRef),1);
  assert.equal(native.length,1);
  assert.equal(native[0].data.work.text,rootText);
  assert.equal(native[0].data.evidence.duplicates.issues[0].number,18);
  assert.ok(!JSON.stringify(native[0].data).includes('SPOOFED'));
  const result=await host.status(profile.botId,admitted.workRef,admitted.eventId);
  assert.equal(result.event.state,'done');
  assert.equal((await host.readiness('original')).canEnable,false);

  state.badRoot=true;
  const wrong=await host.ingest(profile.botId,{...event,id:'Event2'});
  await host.drain(profile.botId,wrong.workRef);
  const failed=await host.status(profile.botId,wrong.workRef,wrong.eventId);
  assert.equal(failed.event.ack.detail,'bot_evidence_source_thread_unverified');
  assert.equal(failed.reply,null);
  assert.equal(native.length,1);
});

if (process.env.BOT_EVIDENCE_REAL_CODEX) test('real Codex drafts from verified Slack and GitHub protocol evidence', async t => {
  const {root}=await fixture(t);
  const {evidence,requests}=await setup(t);
  const store=new SqliteDocumentStore(join(root,'native-evidence.sqlite'));
  t.after(()=>store.close());
  const host=new BotHost(store,new CodexBotRuntime(join(root,'native'),process.env.BOT_EVIDENCE_REAL_CODEX),evidence);
  await host.install({
    bot:{id:'verify-real',name:'verify-real',folder:'verify-real',agent:'codex',avatar:null,paused:true},
    files:{'SOUL.md':'Draft a triage verdict. Explicitly mention the existing matching issue number from host evidence. No tool calls or writes.'},
    review:[],dependencies:{required:['skill:triage'],inactiveAutomations:[]},
    skillSnapshot:{names:['triage'],revision:'a'.repeat(40),files:{'skills/triage/SKILL.md':
      '---\nname: triage\ndescription: Draft read-only triage over evidence.\n---\nAssess verified facts only; mention matching issue numbers.\n'}}
  });
  await host.bindRoute('verify-real',route);
  await host.setPaused('verify-real',false);
  const incoming=await host.ingest('verify-real',event);
  assert.equal(await host.drain('verify-real',incoming.workRef),1);
  const result=await host.status('verify-real',incoming.workRef,incoming.eventId);
  assert.equal(result.event.state,'done',JSON.stringify(result));
  assert.deepEqual(result.discoveredSkills,['triage']);
  assert.match(result.reply?.text,/(?:#|issue[ /]+)18\b/i);
  assert.doesNotMatch(result.reply.text,/SPOOFED/);
  assert.deepEqual(requests.map(x=>x.path),['/api/auth.test','/api/conversations.replies','/repos/approved/demo','/search/issues']);
});
