import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { promisify } from 'node:util';
import { fileURLToPath } from 'node:url';

const [checkout, binary] = process.argv.slice(2);
if (!checkout || !binary) throw new Error('usage: node engineering-lead.mjs PSTACK_CHECKOUT CODEX_BINARY');
const cli = fileURLToPath(new URL('../dist/cli.js', import.meta.url));
const exec = promisify(execFile);
const sha = '807086a07d63d87a13051a4a382e380f6e8b4485';
const scratch = await mkdtemp(join(tmpdir(), 'engineering-lead-acceptance-'));
try {
  const home = join(scratch, 'engineering-lead');
  await mkdir(home);
  for (const file of ['template.json', 'SOUL.md', 'MEMORY.md']) {
    const bytes = (await exec('git', ['-C', checkout, 'show', sha + ':bots/engineering-lead/' + file],
      { encoding: 'buffer' })).stdout;
    await writeFile(join(home, file), bytes);
  }
  // Forward all calls to the actual Codex binary. Record just the test turn's
  // structured stdout as independent proof of executed reads, not only reply text.
  const wrapper = join(scratch, 'codex-audit');
  const log = join(scratch, 'codex-turn.jsonl');
  await writeFile(wrapper, '#!/usr/bin/env bash\nset -euo pipefail\n' +
    'for arg in "$@"; do if [[ "$arg" == exec ]]; then "$BOT_TEST_REAL_CODEX" "$@" | tee "$BOT_TEST_CODEX_LOG"; exit; fi; done\n' +
    'exec "$BOT_TEST_REAL_CODEX" "$@"\n', { mode: 0o700 });
  const env = { ...process.env, BOT_CODEX_BIN: wrapper, BOT_TEST_REAL_CODEX: resolve(binary), BOT_TEST_CODEX_LOG: log };
  const call = async (...args) => JSON.parse((await exec(process.execPath, [cli, join(scratch, 'state'), ...args],
    { env, timeout: 165_000 })).stdout);
  const id = (await call('install', join(home, 'template.json'), home)).botId;
  await assert.rejects(call('enable', id), /bot_dependencies_missing/);
  await assert.rejects(call('bind-skills', id, checkout, sha), /skill_reference_missing/);
  const bound = await call('bind-skills', id, checkout, sha, 'docs/harness');
  assert.equal(bound.skills.length, 5);
  const skill = 'engineering-lead-decompose';
  const source = {source:'fixture-tracker', account:'test-only', channel:'sandbox', kind:'issue.opened',
    root:'sandbox-task-1', id:'fixture-event-1', occurredAt:1720000000000, topLevel:true};
  await call('bind-route', id, source.source, source.account, source.channel, source.kind, skill);
  await call('enable', id);
  const text =
    'Use $engineering-lead-decompose to draft a two-unit plan for a fictional review queue API and separate UI in Sandbox (base main). ' +
    'For acceptance, actually read your local SKILL.md and both referenced adapter files runtime.md and codex.md with local read-only tools; do not rely on memory. ' +
    'Give the done rule from the Skill and Codex fallback when spawning is unavailable. Only draft text; do not write, contact services, spawn workers, or change settings. If any reference cannot be read, say so.';
  const event = join(scratch,'event.json');
  await writeFile(event, JSON.stringify({...source,text}));
  const admitted = await call('ingest',id,event);
  assert.equal(admitted.skill,skill);
  assert.equal((await call('ingest',id,event)).duplicate,true);
  assert.equal((await call('drain',id,admitted.workRef)).runs,1);
  assert.equal((await call('drain',id,admitted.workRef)).runs,0);
  const result = await call('status',id,admitted.workRef,admitted.eventId);
  assert.deepEqual(result.origin,source);
  assert.equal(result.event.state, 'done', JSON.stringify(result));
  assert.deepEqual(result.discoveredSkills, bound.skills);
  const events = (await readFile(log, 'utf8')).trim().split('\n').flatMap(line => {
    try { return [JSON.parse(line)]; } catch { return []; }
  });
  const readOutputs = events.filter(e => e.type === 'item.completed' && e.item?.type === 'command_execution' &&
    e.item?.status === 'completed' && e.item?.exit_code === 0).map(e => e.item.aggregated_output ?? '').join('\n');
  assert.match(readOutputs, /Never mark a unit done because its agent finished/);
  assert.match(readOutputs, /If the session runs in Orca/);
  assert.match(readOutputs, /otherwise sequential work/);
  assert.match(result.reply.text, /API/i);
  assert.match(result.reply.text, /UI/i);
  assert.match(result.reply.text, /merg/i);
  assert.match(result.reply.text, /sequential|in sequence|one at a time/i);
  // A reviewed plan unit, explicitly handed to a separate installed worker.
  const workerHome = join(scratch,'worker');
  await mkdir(workerHome);
  await writeFile(join(workerHome,'bot.json'), JSON.stringify({ id:'fixture-worker', name:'Fixture Worker',
    folder:'fixture-worker',agent:'codex',avatar:null,paused:true }));
  await writeFile(join(workerHome,'SOUL.md'),'You are a read-only worker. Do not run tools or write files.');
  await call('install',join(workerHome,'bot.json'),workerHome);
  await call('enable','fixture-worker');
  const task = 'Review the API unit of the synthetic review queue plan. Explicit product contract: ' +
    'POST /reviews accepts an idempotency key; the same key and payload must return the original review id without inserting a second row. ' +
    'State one acceptance test and its evidence. No code changes or external operations. The reviewed plan follows as reference data:\n' + result.reply.text;
  const dispatched = await call('dispatch',id,admitted.workRef,admitted.eventId,'fixture-worker','api-review',task);
  assert.equal(dispatched.duplicate,false);
  const follow = await call('worker-status',id,dispatched.dispatchId);
  assert.equal(follow.worker.event.state,'pending');
  assert.ok(!(follow.worker.reply));
  assert.equal((await call('dispatch',id,admitted.workRef,admitted.eventId,'fixture-worker','api-review',task)).duplicate,true);
  assert.equal((await call('drain','fixture-worker',dispatched.workerWork)).runs,1);
  assert.equal((await call('drain','fixture-worker',dispatched.workerWork)).runs,0);
  const final = await call('worker-status',id,dispatched.dispatchId);
  assert.equal(final.parentEvent,admitted.eventId);
  assert.equal(final.worker.event.state,'done',JSON.stringify(final));
  assert.ok(final.worker.thread && final.worker.thread !== result.thread);
  assert.match(final.worker.reply.text,/duplicat|idempoten|same request/i);
  console.log('PASS Engineering Lead: one scoped tracker fixture event routed to the original Bot and deduped; actual Codex read the Skill and references and produced a plan in the source-scoped outbox. An explicit reviewed task ran once on a separate real Worker session and its result was queryable from the parent.');
} finally {
  await rm(scratch, { recursive: true, force: true });
}
