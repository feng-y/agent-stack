import assert from 'node:assert/strict';
import { test } from 'node:test';
import { writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { randomUUID } from 'node:crypto';
import { fixture } from './fixture.mjs';

const exec = promisify(execFile);
test('real Codex CLI: A waits, B uses new Bot role, A resumes exact session after host exit', { timeout: 500_000 }, async t => {
  const { state, home, record, value } = await fixture(t);
  const id = value.id;
  const cli = async (...args) => JSON.parse((await exec(process.execPath,
    [new URL('../dist/cli.js', import.meta.url).pathname, state, ...args], { timeout: 160_000 })).stdout);
  const role = marker => 'Put ' + marker + ' at the start of every reply text. After it, include both that work’s secret label and final value separated by spaces. If a value is missing, output kind ask, retain the secret label in conversation state and do not ask for it again. Use memory only to get the reference fact when asked.';
  await writeFile(join(home, 'SOUL.md'), role('BOTV1'));
  const installed = await cli('install', record, home);
  const label = 'alpha-' + randomUUID().slice(0, 10);
  const answer = 'answer-' + randomUUID().slice(0, 10);
  await cli('send', id, 'work-A', 'e1', 'My secret label is ' + label + '. My final value is missing; ask me for it. When I answer, apply your role.');
  await cli('drain', id, 'work-A');
  const a = await cli('status', id, 'work-A', 'e1');
  assert.equal(a.event.state, 'deferred', JSON.stringify(a));
  assert.ok(a.waits[0]?.id);
  assert.ok(a.thread);

  await writeFile(join(home, 'SOUL.md'), role('BOTV2'));
  const v2 = await cli('install', record, home, installed.version);
  await cli('send', id, 'work-B', 'e1', 'Label is beta-only. For the final value, use the reference fact in MEMORY.md. Reply now.');
  await cli('drain', id, 'work-B');
  const b = await cli('status', id, 'work-B', 'e1');
  assert.equal(b.event.state, 'done', JSON.stringify(b));
  assert.match(b.reply.text, /^BOTV2\b/);
  assert.match(b.reply.text, /beta-only/);
  assert.match(b.reply.text, /amber/);
  assert.ok(!b.reply.text.includes(label));
  assert.notEqual(a.thread, b.thread);
  assert.equal(b.version, v2.version);

  const resumed = await cli('answer', id, 'work-A', a.waits[0].id, answer);
  assert.deepEqual(await cli('answer', id, 'work-A', a.waits[0].id, answer), resumed);
  assert.equal((await cli('drain', id, 'work-A')).runs, 1);
  const done = await cli('status', id, 'work-A', resumed.eventId);
  assert.equal(done.event.state, 'done', JSON.stringify(done));
  assert.deepEqual([done.thread, done.session, done.version], [a.thread, a.session, installed.version]);
  assert.match(done.reply.text, /^BOTV1\b/);
  assert.ok(done.reply.text.includes(label));
  assert.ok(done.reply.text.includes(answer));
  assert.ok(!done.reply.text.includes('beta-only'));
  assert.equal((await cli('status', id, 'work-A', 'e1')).waits[0].state, 'consumed');
  assert.equal((await cli('drain', id, 'work-A')).runs, 0);
});
