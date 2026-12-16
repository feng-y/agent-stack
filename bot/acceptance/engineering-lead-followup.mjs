import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdtemp, mkdir, writeFile, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { promisify } from 'node:util';
import { fileURLToPath } from 'node:url';
import { followupEvent } from './github-pr-followup.mjs';

const [checkout, binary, eventPath, factsPath] = process.argv.slice(2);
assert.ok(checkout && binary && eventPath && factsPath, 'usage: ... PSTACK_CHECKOUT CODEX_BINARY EVENT_JSON LIVE_FACTS');
const evidence = JSON.parse(await readFile(factsPath,'utf8'));
const inputEvent = JSON.parse(await readFile(eventPath,'utf8'));
assert.equal(inputEvent.id,followupEvent({facts:evidence,occurredAt:inputEvent.occurredAt}).id);
const cli = fileURLToPath(new URL('../dist/cli.js',import.meta.url));
const exec = promisify(execFile);
const pinned = '807086a07d63d87a13051a4a382e380f6e8b4485';
const dir = await mkdtemp(join(tmpdir(),'engineering-followup-'));
try {
  const home=join(dir,'engineering-lead');
  await mkdir(home);
  for (const name of ['template.json','SOUL.md','MEMORY.md']) {
    const content = (await exec('git',['-C',checkout,'show',pinned+':bots/engineering-lead/'+name])).stdout;
    await writeFile(join(home,name),content);
  }
  const log=join(dir,'native.jsonl');
  const wrapper=join(dir,'codex-audit');
  await writeFile(wrapper,'#!/usr/bin/env bash\nset -euo pipefail\n'+
    'for arg in "$@"; do if [[ "$arg" == exec ]]; then "$FOLLOWUP_CODEX" "$@" | tee "$FOLLOWUP_LOG"; exit; fi; done\n'+
    'exec "$FOLLOWUP_CODEX" "$@"\n',{mode:0o700});
  const env={...process.env,BOT_CODEX_BIN:wrapper,FOLLOWUP_CODEX:resolve(binary),FOLLOWUP_LOG:log};
  const call= async (...args)=>JSON.parse((await exec(process.execPath,[cli,join(dir,'state'),...args],{env,timeout:165000})).stdout);
  const {botId}=await call('install',join(home,'template.json'),home);
  await call('bind-skills',botId,checkout,pinned,'docs/harness');
  await call('bind-route',botId,inputEvent.source,inputEvent.account,inputEvent.channel,inputEvent.kind,'engineering-lead-chase');
  await call('enable',botId);
  const admitted=await call('ingest',botId,eventPath);
  assert.equal(admitted.skill,'engineering-lead-chase');
  assert.equal((await call('ingest',botId,eventPath)).duplicate,true);
  assert.equal((await call('drain',botId,admitted.workRef)).runs,1);
  assert.equal((await call('drain',botId,admitted.workRef)).runs,0);
  const result=await call('status',botId,admitted.workRef,admitted.eventId);
  assert.equal(result.event?.state,'done',JSON.stringify(result));
  assert.ok(result.discoveredSkills.includes('engineering-lead-chase'),JSON.stringify(result));
  const objText=result.reply?.text.split('\n').map(x=>x.trim()).find(x=>x.startsWith('{')&&x.endsWith('}'));
  assert.ok(objText,JSON.stringify(result.reply));
  assert.deepEqual(JSON.parse(objText),{
    head:evidence.head,checkCount:evidence.checks.length,
    completedSuccess:evidence.checks.filter(x=>x.status==='completed'&&x.conclusion==='success').length,
    reviewCount:evidence.reviews.length,mergeReadyVerified:false
  });
  const native=(await readFile(log,'utf8')).split('\n').flatMap(line=>{
    try { const e=JSON.parse(line); return e.type==='item.completed' && e.item?.type==='command_execution' &&
      e.item?.exit_code===0 ? [e.item.aggregated_output] : []; } catch {return [];}
  }).join('\n');
  assert.match(native,/Never re-send the same ping on consecutive passes|Merge readiness|CI\. If checks failed/i);
  console.log('PASS Engineering Lead manual follow-up: live same-SHA facts, actual Skill read, one native turn after replay, no merge readiness represented.');
} finally { await rm(dir,{recursive:true,force:true}); }
