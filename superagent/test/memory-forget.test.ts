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
