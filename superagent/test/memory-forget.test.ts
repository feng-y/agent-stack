import assert from 'node:assert/strict';
import { test } from 'node:test';
import { MemoryStore } from '../src/memory.js';
import { MemoryDocumentStore } from '../src/testing.js';

test('a forgotten fact stays forgotten when its event is replayed', async () => {
  const memory = new MemoryStore(new MemoryDocumentStore());
  const scope = { module: 'demo', owner: 'one', workRef: 'memory' }, source = { sessionId: 's', runId: 'r' };
  const saved = await memory.remember(scope, { text: 'deploy after 10:00' }, source);
  await memory.remember(scope, { text: 'canary first' }, source);
  assert.equal(await memory.forget({ ...scope, owner: 'two' }, saved.record!.id), false);
  assert.equal(await memory.forget(scope, saved.record!.id), true);
  assert.equal(await memory.forget(scope, saved.record!.id), false);
  assert.equal((await memory.remember(scope, { text: 'deploy after 10:00' }, source)).duplicate, true);
  assert.deepEqual((await memory.context(scope)).entries.map(entry => entry.text), ['canary first']);
});

test('every change leaves a history row, and undo puts back only what no later change touched', async () => {
  let now = 1_000;
  const memory = new MemoryStore(new MemoryDocumentStore(), () => now++);
  const scope = { module: 'demo', owner: 'one', workRef: 'memory' }, source = { sessionId: 's', runId: 'r' };
  const texts = async () => (await memory.context(scope)).entries.map(entry => entry.text);
  const first = (await memory.remember(scope, { text: 'deploy after 10:00' }, source)).record!;
  await memory.remember(scope, { text: 'canary first' }, source);
  await memory.remember(scope, { text: 'canary first' }, source);
  await memory.forget(scope, first.id, { sessionId: 'page', runId: 'p1' });
  const rows = await memory.history(scope);
  assert.deepEqual(rows.map(row => [row.by, row.added.map(entry => entry.text), row.removed.map(entry => entry.text)]), [
    [{ sessionId: 'page', runId: 'p1' }, [], ['deploy after 10:00']], [source, ['canary first'], []], [source, ['deploy after 10:00'], []]]);

  assert.equal(await memory.undo(scope, rows[2]!.id), false, 'the fact it added was forgotten since');
  assert.equal(await memory.undo(scope, rows[0]!.id), true);
  assert.deepEqual(await texts(), ['deploy after 10:00', 'canary first']);
  assert.equal(await memory.undo(scope, rows[0]!.id), false, 'the undo itself is a later change');
  const undone = (await memory.history(scope))[0]!;
  assert.deepEqual([undone.by, undone.added.map(entry => entry.id)], [{ undo: rows[0]!.id }, [first.id]]);
  assert.equal(await memory.undo(scope, undone.id), true, 'an undo can be undone');
  assert.deepEqual(await texts(), ['canary first']);
  assert.equal(await memory.undo(scope, rows[1]!.id), true);
  assert.deepEqual(await texts(), []);
  assert.equal(await memory.undo(scope, 'missing'), false);
  assert.equal(await memory.undo({ ...scope, owner: 'two' }, rows[1]!.id), false);

  now += 91 * 24 * 60 * 60 * 1000;
  await memory.remember(scope, { text: 'new' }, { sessionId: 's', runId: 'r2' });
  assert.deepEqual((await memory.history(scope)).map(row => row.added.map(entry => entry.text)), [['new']], 'rows older than 90 days are dropped');
});
