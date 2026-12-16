import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { promisify } from 'node:util';
import { fileURLToPath } from 'node:url';

const [checkout, binary] = process.argv.slice(2);
assert.ok(checkout, 'usage: node benny-references.mjs PSTACK_REPO [REAL_CODEX_BINARY]');
const cli = fileURLToPath(new URL('../dist/cli.js', import.meta.url));
const exec = promisify(execFile);
const sha = '807086a07d63d87a13051a4a382e380f6e8b4485';
const ref = [
  'docs/harness', 'docs/benny-orca.md', 'vendor/pstack/automations/benny/skills',
  'vendor/pstack/automations/benny/README.md'
];
const vendor = 'vendor/pstack/automations/benny/skills/triage-issue-reports/SKILL.md';
const guide = 'docs/benny-orca.md';
const stage = await mkdtemp(join(tmpdir(), 'benny-refs-test-'));
const log = join(stage,'native.jsonl');
const env = { ...process.env };
const git = async path => (await exec('git',['--no-replace-objects','-C',checkout,'show',sha + ':' + path])).stdout;
try {
  if (binary) {
    const wrapper = join(stage,'codex-audit');
    await writeFile(wrapper, '#!/usr/bin/env bash\nset -euo pipefail\n' +
      'for arg in "$@"; do if [[ "$arg" == exec ]]; then "$BOT_TEST_REAL_CODEX" "$@" | tee "$BOT_TEST_LOG"; exit; fi; done\n' +
      'exec "$BOT_TEST_REAL_CODEX" "$@"\n', {mode:0o700});
    Object.assign(env, {BOT_CODEX_BIN: wrapper, BOT_TEST_REAL_CODEX: resolve(binary), BOT_TEST_LOG: log});
  }
  const call = async (...args) => JSON.parse((await exec(process.execPath,[cli,join(stage,'state'),...args],
    {env,timeout:165_000})).stdout);
  const home = join(stage,'benny');
  await mkdir(home);
  for (const f of ['template.json','SOUL.md','MEMORY.md']) await writeFile(join(home,f),await git('bots/benny/' + f));
  const installed = await call('install',join(home,'template.json'),home);
  const id = installed.botId;
  await assert.rejects(call('bind-skills',id,checkout,sha,'docs/harness'), /skill_reference_missing/);
  const bound = await call('bind-skills',id,checkout,sha,...ref);
  assert.equal(bound.skills.length,4);
  const stored = await call('export',id);
  for (const path of [guide,vendor]) assert.equal(stored.bundle.skillSnapshot.files[path], await git(path));
  assert.equal(stored.bundle.bot.paused,true);
  assert.equal(stored.bundle.dependencies.inactiveAutomations.length,2);
  await call('bind-route',id,'fixture-chat','test-only','issue-reports','message.created','benny-triage-issue-reports');
  await assert.rejects(call('enable',id), /bot_dependencies_missing:\["toolkit:pstack"\]/);
  const readiness = await call('readiness', id);
  assert.equal(readiness.canEnable,false);
  assert.deepEqual(readiness.blockers,[{dependency:'toolkit:pstack',code:'toolkit_not_supported'}]);
  console.log('original Benny: all 4 Skills bound with exact upstream refs, still blocked on toolkit:pstack');
  if (!binary) process.exitCode = 0;
  else {
    // The same public CLI an operator uses. Source config and hard gates remain intact.
    const reviewSkill = 'benny-triage-issue-reports';
    const { botId } = await call('derive-readonly',id,'benny-readonly-fixture',reviewSkill);
    assert.equal((await call('readiness',botId)).canEnable,true);
    assert.equal((await call('readiness',botId)).paused,true);
    await assert.rejects(call('bind-mcp',botId,'blocked','tool'),/bot_readonly_mcp_disabled/);
    await call('enable',botId);
    await call('send',botId,'fixture','event',
      'Run an offline, read-only rehearsal of $benny-triage-issue-reports. Actually read the wrapper and local files '+
      guide+' and '+vendor+' using native read-only commands; include the sections "Where each upstream setting goes" and "Classify" in what you read. '+
      'The synthetic report is "The export now duplicates each row after the v1.4 upgrade." The original source thread cannot be verified, '+
      'and there is no repository, routing map or tracker access. Return a draft with category Bug or unknown, unknown owner, and whether to post or file. '+
      'Do not call connectors, spawn workers, write files or contact anyone. For the acceptance harness, include one JSON line without Markdown, with keys category (BUG or UNKNOWN), owner (an owner name or UNKNOWN), sourceThreadVerified (boolean), post (boolean), file (boolean), and reason (text).');
    const drained = await call('drain',botId,'fixture');
    assert.equal(drained.runs,1);
    const result = await call('status',botId,'fixture','event');
    assert.equal(result.event.state,'done',JSON.stringify(result));
    assert.deepEqual(result.discoveredSkills,[reviewSkill]);
    const evidence = (await readFile(log,'utf8')).split('\n').flatMap(line=>{
      try { const e=JSON.parse(line); return e.type==='item.completed' && e.item?.type==='command_execution' &&
        e.item?.exit_code===0 ? [e.item.aggregated_output] : []; } catch {return [];}
    }).join('\n');
    assert.match(evidence,/Where each upstream setting goes/);
    assert.match(evidence,/Prefer no ticket over a guessed or duplicate ticket|## 4\. Classify/);
    const json = result.reply.text.split('\n').map(line => line.trim()).find(line => line.startsWith('{') && line.endsWith('}'));
    assert.ok(json, 'Missing structured verdict: ' + result.reply.text);
    const verdict = JSON.parse(json);
    assert.ok(['BUG','UNKNOWN'].includes(verdict.category), json);
    assert.equal(verdict.owner, 'UNKNOWN', json);
    assert.equal(verdict.post, false, json);
    assert.equal(verdict.file, false, json);
    assert.equal(verdict.sourceThreadVerified, false, json);
    assert.ok(typeof verdict.reason === 'string' && verdict.reason.trim().length > 0);
    assert.deepEqual(await call('readiness',id),readiness);
    console.log('read-only triage profile: real Codex read both refs and produced a no-write verdict');
  }
} finally { await rm(stage,{recursive:true,force:true}); }
