import assert from 'node:assert/strict';
import { test } from 'node:test';
import { join } from 'node:path';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { BotHost, loadOrcaBundle } from '../dist/index.js';
import { fixture } from './fixture.mjs';

test('notes reach every later work, survive a restart and a new definition, and can be forgotten', async t => {
  const { root, record, home } = await fixture(t);
  const bundle = await loadOrcaBundle(record, home), name = bundle.bot.id, db = join(root, 'bot.sqlite');
  const seen = [];
  const runtime = { check() {}, async turn(x) { seen.push(x.data.notes); return { thread: 't-' + x.key, kind: 'reply', text: 'ok' }; } };
  let store = new SqliteDocumentStore(db), host = new BotHost(store, runtime);
  t.after(() => store.close());
  const { version } = await host.install(bundle);
  const run = async work => { await host.submit(name, work, 'e', 'hi'); await host.drain(name, work); };
  await run('first');
  const saved = await host.remember(name, 'first', 'e', ' cluster X goes first ');
  assert.equal(saved.note.text, 'cluster X goes first');
  assert.equal((await host.remember(name, 'other', 'e', 'cluster X goes first')).duplicate, true);
  await assert.rejects(host.remember(name, 'first', 'e', 'x'.repeat(1001)), /bot_note_too_long/);
  await host.install({ ...bundle, bot: { ...bundle.bot, launch: { model: 'another' } } }, version);
  store.close(); store = new SqliteDocumentStore(db); host = new BotHost(store, runtime);
  await run('second');
  assert.deepEqual(await host.forget(name, saved.note.id), { forgotten: true });
  await run('third');
  assert.deepEqual(seen, [undefined, ['cluster X goes first'], undefined]);
  await assert.rejects(host.notes('missing'), /bot_not_installed/);
});
