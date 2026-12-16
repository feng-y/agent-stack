import assert from 'node:assert/strict';
import { test } from 'node:test';
import { writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { randomUUID } from 'node:crypto';
import { fixture } from './fixture.mjs';

const exec = promisify(execFile);
const agent = process.env.BOT_ACCEPTANCE_AGENT;
assert.ok(agent === 'claude' || agent === 'pi', 'set BOT_ACCEPTANCE_AGENT to claude or pi');

test('real native Bot CLI: separate work, Ask, fresh process resumes, repeated Answer stays single', { timeout: 500_000 }, async t => {
  const { state, home, record, value } = await fixture(t);
  const id = value.id;
  const env = { ...process.env };
  const cli = async (...args) => JSON.parse((await exec(process.execPath,
    [new URL('../dist/cli.js', import.meta.url).pathname, state, ...args], { timeout: 165_000, env })).stdout);
  const model = process.env.BOT_ACCEPTANCE_MODEL;
  await writeFile(record, JSON.stringify({ ...value, agent, paused: true,
    ...(model ? {launch:{model}} : {}) }));
  await writeFile(join(home,'SOUL.md'), [
    'If a task supplies a secret and says a value is missing, ask only for the value.',
    'Retain the secret in that native conversation. When answered, return both the previously supplied secret and the new value.',
    'For a complete task, reply with the supplied content alone, never borrow secrets from another conversation.',
  ].join('\n'));
  await cli('install',record,home);
  assert.equal((await cli('readiness',id)).canEnable,true);
  const enabled = await cli('enable',id);
  const secret = 'ORIGIN_' + randomUUID().slice(0,12);
  const answer = 'ANSWER_' + randomUUID().slice(0,12);
  await cli('send',id,'native-A','start','My secret is '+secret+'. The value is missing. Ask me for the value.');
  await cli('drain',id,'native-A');
  const waiting = await cli('status',id,'native-A','start');
  assert.equal(waiting.event.state,'deferred',JSON.stringify(waiting));
  assert.ok(waiting.waits[0]?.id);
  assert.ok(waiting.thread);
  await cli('send',id,'native-B','start','Complete task: respond with the marker ISOLATED_OK.');
  await cli('drain',id,'native-B');
  const other = await cli('status',id,'native-B','start');
  assert.equal(other.event.state,'done',JSON.stringify(other));
  assert.match(other.reply.text,/ISOLATED_OK/);
  assert.notEqual(other.thread,waiting.thread);
  assert.ok(!other.reply.text.includes(secret));
  const reply = await cli('answer',id,'native-A',waiting.waits[0].id,answer);
  assert.deepEqual(await cli('answer',id,'native-A',waiting.waits[0].id,answer),reply);
  assert.equal((await cli('drain',id,'native-A')).runs,1);
  const finished = await cli('status',id,'native-A',reply.eventId);
  assert.equal(finished.event.state,'done',JSON.stringify(finished));
  assert.deepEqual([finished.thread, finished.session, finished.version],
    [waiting.thread,waiting.session,enabled.version]);
  assert.ok(finished.reply.text.includes(secret));
  assert.ok(finished.reply.text.includes(answer));
  assert.ok(!finished.reply.text.includes('ISOLATED_OK'));
  assert.equal((await cli('drain',id,'native-A')).runs,0);
});
