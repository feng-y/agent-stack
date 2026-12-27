import assert from 'node:assert/strict';
import { execFile, spawn } from 'node:child_process';
import { readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';
import { promisify } from 'node:util';
import { fixture } from './fixture.mjs';

const exec = promisify(execFile);
const cli = fileURLToPath(new URL('../dist/cli.js',import.meta.url));
const pythonPath = fileURLToPath(new URL('../../hoopoe/src/',import.meta.url));
test('Hoopoe bridge uses one Bot registry, exact Wait and deduped native turns',async t=>{
  const {root,home,record,value} = await fixture(t);
  const log=join(root,'calls');
  const codex=join(root,'real-cli-fixture');
  await writeFile(codex,'#!'+process.execPath+'\n'+
  "const fs=require('node:fs'); if(process.argv[2]==='mcp'){ console.log('[]'); process.exit(0); }\n"+
  "const input=fs.readFileSync(0,'utf8'); const resumed=process.argv.includes('resume');\n"+
  "if(input.includes('提炼可复用的事实')) {\n"+
  "  const quote='Always attach raw evidence.'; if(!input.includes(JSON.stringify({sources:[{commentId:1,text:quote}]}))) process.exit(1);\n"+
  "  const note=(text,quote)=>({action:'add',text,evidence:[{commentId:1,quote}]});\n"+
  "  const text=JSON.stringify({operations:[note('Use raw evidence.',quote),note('Use raw evidence.',quote),note('Invented','No such source.'),note('api_key=synthetic-value',quote)]});\n"+
  "  fs.appendFileSync(process.env.BOT_TEST_CALLS,'distill\\n');\n"+
  "  for(const row of [{type:'thread.started',thread_id:'aaaabbbb-1234-1234-1234-123456789abc'},{type:'item.completed',item:{type:'agent_message',text:JSON.stringify({kind:'reply',text})}},{type:'turn.completed'}]) console.log(JSON.stringify(row));\n"+
  "  process.exit(0); }\n"+
  "fs.appendFileSync(process.env.BOT_TEST_CALLS,(resumed?'reply':'ask')+'\\n');\n"+
  "for(const row of [{type:'thread.started',thread_id:'aaaabbbb-1234-1234-1234-123456789abc'},{type:'item.completed',item:{type:'agent_message',text:JSON.stringify({kind:resumed?'reply':'ask',text:resumed?'done':'missing detail'})}},{type:'turn.completed'}]) console.log(JSON.stringify(row));\n"+
  "if(!input.includes('detail')) process.exitCode=1;\n",{mode:0o700});
  const wrapper=join(root,'agent-stack-bot');
  await writeFile(wrapper,'#!/bin/sh\nexec "'+process.execPath+'" "'+cli+'" "$@"\n',{mode:0o700});
  const env={...process.env,PYTHONPATH:pythonPath,XDG_STATE_HOME:root,HOOPOE_BOT_CLI:wrapper,
    BOT_CODEX_BIN:codex,BOT_TEST_CALLS:log};
  const launched=(args,input='')=>new Promise((ok,fail)=>{
    const child=spawn('python3',['-m','chief_time.cli','bot',...args],{env,stdio:['pipe','pipe','pipe']});
    let stdout='',stderr='';
    child.on('error',fail);
    child.stdout.on('data',x=>stdout+=x);
    child.stderr.on('data',x=>stderr+=x);
    child.on('close',code=>code===0?ok(JSON.parse(stdout)):fail(new Error(stderr)));
    child.stdin.end(input);
  });
  assert.equal((await launched(['doctor'])).protocol,1);
  assert.match((await launched(['guide'])).guide,/hoopoe-cli bot/);
  assert.deepEqual((await launched(['list'])).bots,[]);
  const state=join(root,'chief','bots');
  await exec(process.execPath,[cli,state,'install',record,home],{env});
  assert.equal((await launched(['list'])).bots[0].id,value.id);
  await launched(['enable',value.id]);
  const askArgs=['ask',value.id,'one-work','one-request','-'];
  env.CODEX_SANDBOX_NETWORK_DISABLED='1';
  env.CODEX_HOME=join(root,'nonexistent-restricted-home');
  assert.equal((await launched(['doctor'])).codexCallerNeedsHost,true);
  const share='https://share.orca.dev/bots/share/fixture';
  await assert.rejects(launched(['inspect-share',share]),/bot_share_requires_host_execution/);
  await assert.rejects(launched(['install-share',share,'a'.repeat(64)]),/bot_share_requires_host_execution/);
  assert.equal((await launched(['readiness',value.id])).runtimeIssue,
    'bot_codex_requires_host_execution:codex_home_not_writable');
  await assert.rejects(launched(askArgs,'Missing detail, ask.'),/bot_codex_requires_host_execution/);
  await assert.rejects(launched(['status',value.id,'one-work','one-request']),/bot_work_not_found/);
  await assert.rejects(readFile(log,'utf8'),{code:'ENOENT'});
  // A native command approved on the host can retain the old environment marker.
  env.CODEX_HOME=root;
  assert.equal((await launched(['doctor'])).codexCallerNeedsHost,false);
  const first=await launched(askArgs,'Missing detail, ask.');
  assert.equal(first.event.state,'deferred');
  assert.equal(first.waits[0].question,'missing detail');
  assert.deepEqual(await launched(askArgs,'Missing detail, ask.'),first);
  await assert.rejects(launched(askArgs,'Change detail under same id.'),/conflict/i);
  const replyArgs=['reply',value.id,first.workRef,first.waits[0].id,'-'];
  env.CODEX_HOME=join(root,'nonexistent-restricted-home');
  await assert.rejects(launched(replyArgs,'Here is the detail.'),/bot_codex_requires_host_execution/);
  assert.equal((await launched(['status',value.id,first.workRef,first.eventId])).waits[0].state,'open');
  assert.equal(await readFile(log,'utf8'),'ask\n');
  env.CODEX_HOME=root;
  const done=await launched(replyArgs,'Here is the detail.');
  assert.equal(done.event.state,'done');
  assert.equal(done.reply.text,'done');
  assert.equal(done.thread,first.thread);
  assert.deepEqual(await launched(replyArgs,'Here is the detail.'),done);
  assert.equal(await readFile(log,'utf8'),'ask\nreply\n');
  const material = join(root, 'material.md');
  await writeFile(material, 'api_key=synthetic-input');
  await assert.rejects(launched(['distill-preview', value.id, material]), /memory_contains_secret/);
  assert.equal(await readFile(log,'utf8'),'ask\nreply\n');
  await writeFile(material, 'Always attach raw evidence.');
  const distilled = await launched(['distill-preview', value.id, material]);
  assert.deepEqual(distilled, { candidates: [{ text: 'Use raw evidence.', evidence: [
    { commentId: 1, quote: 'Always attach raw evidence.' },
  ] }], rejected: ['evidence_unquoted', 'memory_contains_secret'] });
  assert.deepEqual((await launched(['memory', value.id])).notes, []);
  assert.deepEqual((await launched(['preview-package', value.id])).memory, []);
  const remembered = await launched(['remember', value.id, 'source', 'chosen', '-'], distilled.candidates[0].text);
  const selection = ['--memory', remembered.note.id];
  const preview = await launched(['preview-package', value.id, ...selection]);
  const archive = join(root, 'bot.tar.gz');
  await assert.rejects(launched(['export-package', value.id, archive, '0'.repeat(64), ...selection]), /review_changed/);
  await assert.rejects(readFile(archive), { code: 'ENOENT' });
  const exported = await launched(['export-package', value.id, archive, preview.versionId, ...selection]);
  const inspected = await launched(['inspect-package', archive]);
  assert.deepEqual(inspected.memory, [['memory/note-1.md', 'Use raw evidence.']]);
  assert.equal(inspected.archiveSha256, exported.archiveSha256);
  const accepted = await launched(['install-package', archive, inspected.archiveSha256]);
  assert.equal((await launched(['list'])).bots.find(bot => bot.id === accepted.botId).paused, true);
  const imported = (await launched(['memory', accepted.botId])).files[0];
  assert.deepEqual((await launched(['preview-package', accepted.botId, '--memory', imported.id])).memory,
    [{ ...imported, topic: 'note-1' }]);
  const stored = await readFile(join(state, 'bot.sqlite'));
  assert.equal(stored.includes('synthetic-input') || stored.includes('synthetic-value'), false);
  await assert.rejects(launched(['dispatch','x']),/unsupported_bot_command/);
});
