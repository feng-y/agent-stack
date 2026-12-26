import assert from 'node:assert/strict';
import { test } from 'node:test';
import { MemoryStore, type MemoryHistoryRow, type MemoryState } from '../src/memory.js';
import { scopeId } from '../src/scope.js';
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

const token = 'ghp_' + '0'.repeat(36);

test('MemoryStore rejects credential facts and instructions and redacts delivery and progress text', async () => {
  const documents = new MemoryDocumentStore(), memory = new MemoryStore(documents);
  const scope = { module: 'demo', owner: 'one', workRef: 'memory' }, source = { sessionId: 's', runId: 'r' };

  await assert.rejects(memory.remember(scope, { text: token }, source), { message: 'memory_contains_secret' });
  await assert.rejects(memory.remember(scope, { topic: token, text: 'canary first' }, source), { message: 'memory_contains_secret' });
  await memory.setInstructions(scope, ['canary first']);
  await assert.rejects(memory.setInstructions(scope, ['canary second', token]), { message: 'memory_contains_secret' });
  await memory.progress(scope, 'work', { ...source, summary: `Deploy with ${token}` });
  await memory.recordReported(scope, { messageId: 'sent', body: `Deploy with ${token}` });
  await memory.recordReported(scope, { messageId: 'safe', body: 'canary first' });

  const raw = documents.snapshot('superagent-memory')[scopeId(scope)] as MemoryState;
  assert.deepEqual(raw.entries, []);
  assert.deepEqual(raw.instructions, ['canary first']);
  assert.equal(raw.progress.work?.summary, '[REDACTED]');
  assert.deepEqual(raw.reported?.map(report => report.body), ['[REDACTED]', 'canary first']);
  assert.deepEqual(documents.snapshot('superagent-memory-history'), {});
});

test('MemoryStore removes legacy credentials from durable state and history before undo', async () => {
  const documents = new MemoryDocumentStore(), memory = new MemoryStore(documents, () => 1_000);
  const scope = { module: 'demo', owner: 'one', workRef: 'memory' }, source = { sessionId: 's', runId: 'r' };
  const id = scopeId(scope);
  const kept = { id: 'kept', topic: 'release', text: 'canary first', source, createdAt: 1, updatedAt: 1 };
  const secret = { ...kept, text: token, id: 'secret' };
  const state: MemoryState = {
    entries: [kept, secret], processed: {},
    instructions: [token, 'canary first'],
    progress: { work: { ...source, summary: token, updatedAt: 1 } },
    reported: [{ messageId: 'sent', body: token, at: 1 }],
  };
  const row: MemoryHistoryRow = { id: 'old', at: 2, added: [secret], removed: [{ ...secret, id: 'removed' }] };
  await documents.write('superagent-memory', id, scope.owner, 0, state);
  await documents.write('superagent-memory-history', id, scope.owner, 0, { rows: [row] });

  assert.equal(await memory.undo(scope, row.id), false);
  const current = await documents.read('superagent-memory', id, scope.owner, () => state);
  const history = await documents.read('superagent-memory-history', id, scope.owner, () => ({ rows: [] }));
  assert.deepEqual(current.value.entries, [kept]);
  assert.deepEqual(current.value.instructions, ['[REDACTED]', 'canary first']);
  assert.equal(current.value.progress.work?.summary, '[REDACTED]');
  assert.equal(current.value.reported?.[0]?.body, '[REDACTED]');
  assert.deepEqual(history.value.rows, []);
  assert.equal(await memory.forget(scope, secret.id), false);
  await memory.context(scope);
  await memory.history(scope);
  assert.equal((await documents.read('superagent-memory', id, scope.owner, () => state)).revision, current.revision);
  assert.equal((await documents.read('superagent-memory-history', id, scope.owner, () => ({ rows: [] }))).revision, history.revision);
});
