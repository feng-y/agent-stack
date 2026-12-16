import assert from 'node:assert/strict';
import { test } from 'node:test';
import { join } from 'node:path';
import { symlink, writeFile } from 'node:fs/promises';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { BotHost, loadOrcaBundle, parseOrcaRecord, versionOf } from '../dist/index.js';
import { fixture } from './fixture.mjs';

test('Orca definition and known Home content preserve values; unsupported input is explicit', async t => {
  const { record, home, value } = await fixture(t);
  const bundle = await loadOrcaBundle(record, home);
  assert.deepEqual(bundle.bot, parseOrcaRecord(value).bot);
  assert.deepEqual(bundle.review, ['chatSessionId', 'hostId', 'members']);
  assert.equal(bundle.files['memory/extra.md'], 'Reference fact: sandstone\n');
  assert.equal(bundle.files['SOUL.md'], 'Initial role v1\n');
  assert.equal(versionOf(bundle), versionOf({ ...bundle, files: Object.fromEntries(Object.entries(bundle.files).reverse()) }));
  assert.throws(() => parseOrcaRecord({ ...value, folder: '../escape' }), /invalid_orca_record/);
  assert.throws(() => parseOrcaRecord({ ...value, launch: { model: ['bad'] } }), /invalid_orca_launch/);
  await symlink(record, join(home, 'memory', 'linked.md'));
  await assert.rejects(loadOrcaBundle(record, home), /ELOOP/);
});

test('Orca Home mirror defaults to paused without changing the original mirror', async t => {
  const { root, value } = await fixture(t);
  const home = join(root, 'home');
  const record = join(home, 'bot.json');
  const { id, name, agent, avatar, members } = value;
  await writeFile(record, JSON.stringify({ id, name, agent, avatar, members }));
  const loaded = await loadOrcaBundle(record, home);
  assert.deepEqual(loaded.bot, { id, name, agent, avatar, folder: 'home', paused: true });
  assert.deepEqual(loaded.review, ['members', 'paused:absent_in_home_record_imported_paused']);
  assert.equal(loaded.files['MEMORY.md'], 'Reference fact: amber\n');
});

test('two works, pinned definition, restart and exact answer; duplicates never dispatch', async t => {
  const { root, record, home } = await fixture(t);
  const bundle = await loadOrcaBundle(record, home);
  const db = join(root, 'bot.sqlite');
  const calls = [];
  const runtime = { check() {}, async turn(x) {
    calls.push(x);
    if (x.data.work.text === 'ask for A') return { thread: 'thread-a', kind: 'ask', text: 'A value?' };
    if (x.data.work.kind === 'answer') return { thread: x.thread, kind: 'reply', text: 'A got: ' + x.data.work.text };
    return { thread: 'thread-b', kind: 'reply', text: 'B result' };
  } };
  let store = new SqliteDocumentStore(db);
  let host = new BotHost(store, runtime);
  t.after(() => store.close());
  const name = bundle.bot.id;
  const initial = await host.install(bundle);
  assert.equal((await host.install(bundle)).duplicate, true);
  await host.submit(name, 'A', 'same-event', 'ask for A');
  assert.equal((await host.submit(name, 'A', 'same-event', 'ask for A')).duplicate, true);
  await assert.rejects(host.submit(name, 'A', 'same-event', 'different'), /event_id_conflict/);
  await host.drain(name, 'A');
  const A = await host.status(name, 'A', 'same-event');
  assert.equal(A.event.state, 'deferred');
  assert.equal(A.waits[0]?.question, 'A value?');
  assert.equal(A.thread, 'thread-a');
  assert.equal(A.reply, null);

  const changed = { ...bundle, files: { ...bundle.files, 'SOUL.md': 'Changed v2\n' } };
  await assert.rejects(host.install(changed), /bot_version_conflict/);
  const next = await host.install(changed, initial.version);
  await host.submit(name, 'B', 'same-event', 'do B');
  await host.drain(name, 'B');
  await assert.rejects(host.answer(name, 'B', A.waits[0].id, 'wrong-work'), /bot_input_wait_not_found/);
  const B = await host.status(name, 'B', 'same-event');
  assert.equal(B.version, next.version);
  assert.equal(B.reply.text, 'B result');
  assert.notEqual(A.session, B.session);

  store.close();
  store = new SqliteDocumentStore(db);
  host = new BotHost(store, runtime);
  const receipt = await host.answer(name, 'A', A.waits[0].id, 'fresh-token-A');
  assert.deepEqual(await host.answer(name, 'A', A.waits[0].id, 'fresh-token-A'), receipt);
  await assert.rejects(host.answer(name, 'A', A.waits[0].id, 'conflicting-answer'), /deferred_already_answered/);
  await host.drain(name, 'A');
  const final = await host.status(name, 'A', receipt.eventId);
  assert.deepEqual([final.version, final.session, final.thread], [A.version, A.session, A.thread]);
  assert.equal(final.reply.text, 'A got: fresh-token-A');
  assert.equal((await host.status(name, 'A', 'same-event')).waits[0].state, 'consumed');
  assert.deepEqual(calls.map(x => [x.instructions, x.thread, x.data.work.text]), [
    ['Initial role v1\n', undefined, 'ask for A'],
    ['Changed v2\n', undefined, 'do B'],
    ['Initial role v1\n', 'thread-a', 'fresh-token-A']
  ]);
});

test('paused or unsupported never launch; unknown native outcome never redispatches', async t => {
  const { root, record, home } = await fixture(t);
  const bundle = await loadOrcaBundle(record, home);
  const store = new SqliteDocumentStore(join(root, "bot.sqlite"));
  t.after(() => store.close());
  let count = 0;
  const runtime = { check(bot) { if (bot.agent !== 'codex') throw new Error('unsupported_fixture'); },
    async turn() { count++; throw new Error('simulated ACK loss'); } };
  const host = new BotHost(store, runtime);
  const id = bundle.bot.id;
  const one = await host.install({ ...bundle, bot: { ...bundle.bot, paused: true } });
  await assert.rejects(host.submit(id, 'A', 'events', 'go'), /bot_paused/);
  const two = await host.install({ ...bundle, bot: { ...bundle.bot, agent: 'other' } }, one.version);
  await assert.rejects(host.submit(id, 'A', 'events', 'go'), /unsupported_fixture/);
  assert.equal(count, 0);
  await assert.rejects(host.status(id, 'A', 'events'), /bot_work_not_found/);
  await host.install(bundle, two.version);
  await host.submit(id, 'A', 'events', 'go');
  await host.drain(id, 'A');
  assert.equal((await host.status(id, 'A', 'events')).blocked, 'native_outcome_unknown');
  await host.submit(id, 'A', 'events', 'go');
  await host.submit(id, 'A', 'later-events', 'next');
  await host.drain(id, 'A');
  assert.equal(count, 1);
});
