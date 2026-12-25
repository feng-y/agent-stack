import assert from 'node:assert/strict';
import { test } from 'node:test';
import { applyChanges, grounded, memoryCodes, mutationDigest, parseChanges, rank, screenConsolidation, screenLearning,
  type ApplyRequest, type MemoryChanges, type MemoryDocument, type MemoryEntry } from '../src/memory-core.js';

type Entry = MemoryEntry<string>;
const codes = memoryCodes('memory');
const empty = (): MemoryDocument<Entry> => ({ entries: [], mutations: {} });
const quote = [{ commentId: 1, quote: 'canary first' }];
let serial = 0;
function apply(doc: MemoryDocument<Entry>, revision: number, changes: MemoryChanges, by: 'human' | 'agent', extra: Partial<ApplyRequest<Entry, never>> = {}) {
  const mutationId = extra.mutationId ?? `m${++serial}`;
  return applyChanges<Entry, never>(doc, revision, { mutationId, expectedRevision: revision, digest: mutationDigest(by, changes), changes, codes,
    agentOrigin: 'agent', source: by, place: () => ({}), ...(by === 'human' ? { human: { userId: 'u1' } } : {}), ...extra });
}
const code = (name: string) => ({ code: `memory_${name}` });

test('a model change needs evidence, and a human change takes none', () => {
  assert.throws(() => parseChanges({ add: [{ text: 'canary first' }] }, false, codes), code('invalid'));
  assert.deepEqual(parseChanges({ add: [{ text: ' canary first ', evidence: quote }] }, false, codes), { add: [{ text: 'canary first', evidence: quote }] });
  assert.throws(() => parseChanges({ add: [{ text: 'x', evidence: quote }] }, true, codes), code('invalid'));
  assert.throws(() => parseChanges({}, true, codes), code('invalid'));
  const id = '00000000-0000-4000-8000-000000000000';
  assert.throws(() => parseChanges({ update: [{ id, text: 'a' }], retract: [{ id }] }, true, codes), code('invalid'), 'one entry is touched once');
});

test('evidence must be a verbatim span of a source the model was given', () => {
  const changes = parseChanges({ add: [{ text: 'ship canary first', evidence: quote }] }, false, codes);
  assert.equal(grounded(changes, { 1: 'We always do  Canary first, then the rest.' }), true);
  assert.equal(grounded(changes, { 1: 'canary last' }), false);
  assert.equal(grounded(changes, { 2: 'canary first' }), false);
});

test('a model can neither change nor retract what a person wrote', () => {
  const one = apply(empty(), 0, { add: [{ text: 'deploy after 10:00' }] }, 'human');
  const id = one.receipt.changedIds[0]!;
  assert.equal(one.next!.entries[0]!.origin, 'human');
  assert.throws(() => apply(one.next!, 1, { update: [{ id, text: 'deploy any time', evidence: quote }] }, 'agent'), code('protected'));
  assert.throws(() => apply(one.next!, 1, { retract: [{ id, evidence: quote }] }, 'agent'), code('protected'));
});

test('a person who edits a model entry takes it over: protected from then on, evidence cleared', () => {
  const one = apply(empty(), 0, { add: [{ text: 'canary first', evidence: quote }] }, 'agent');
  const id = one.receipt.changedIds[0]!;
  assert.deepEqual([one.next!.entries[0]!.origin, one.next!.entries[0]!.evidence], ['agent', quote]);
  const two = apply(one.next!, 1, { update: [{ id, text: 'canary first, 5% for 10m' }] }, 'human');
  const entry = two.next!.entries[0]!;
  assert.deepEqual([entry.origin, entry.evidence, entry.lineage, entry.source, entry.updatedBy], ['human', undefined, ['agent'], 'human', 'u1']);
  assert.throws(() => apply(two.next!, 2, { update: [{ id, text: 'no canary', evidence: quote }] }, 'agent'), code('protected'));
});

test('a retracted text cannot be written again by a model, only by a person', () => {
  const one = apply(empty(), 0, { add: [{ text: 'Skip the canary', evidence: quote }] }, 'agent');
  const two = apply(one.next!, 1, { retract: [{ id: one.receipt.changedIds[0]! }] }, 'human');
  assert.deepEqual([two.next!.entries[0]!.status, two.next!.entries[0]!.text], ['retracted', '']);
  assert.throws(() => apply(two.next!, 2, { add: [{ text: 'skip  the CANARY', evidence: quote }] }, 'agent'), code('retracted'));
  assert.throws(() => apply(two.next!, 2, { update: [{ id: one.receipt.changedIds[0]!, text: 'x', evidence: quote }] }, 'agent'), code('retracted'));
  const back = apply(two.next!, 2, { add: [{ text: 'skip the canary' }] }, 'human');
  assert.equal(back.next!.entries.filter(entry => entry.status === 'active').length, 1);
});

test('a retry returns its first receipt; other content under the same id, or a stale revision, is a conflict', () => {
  const changes: MemoryChanges = { add: [{ text: 'canary first', evidence: quote }] };
  const one = apply(empty(), 0, changes, 'agent', { mutationId: 'same' });
  const again = apply(one.next!, 1, changes, 'agent', { mutationId: 'same', expectedRevision: 0 });
  assert.deepEqual([again.receipt, again.next], [{ revision: 1, changedIds: one.receipt.changedIds, duplicate: true }, undefined]);
  assert.throws(() => apply(one.next!, 1, { add: [{ text: 'other', evidence: quote }] }, 'agent', { mutationId: 'same' }), code('conflict'));
  assert.throws(() => apply(one.next!, 1, changes, 'agent', { expectedRevision: 0 }), code('conflict'));
});

test('the same text is added once; a model touches only entries it may see', () => {
  const one = apply(empty(), 0, { add: [{ text: 'canary first', evidence: quote }] }, 'agent');
  const id = one.receipt.changedIds[0]!;
  const two = apply(one.next!, 1, { add: [{ text: ' Canary  first', evidence: quote }] }, 'agent');
  assert.deepEqual([two.receipt.changedIds, two.receipt.duplicateIds, two.next!.entries.length], [[], [id], 1]);
  assert.throws(() => apply(one.next!, 1, { update: [{ id, text: 'x', evidence: quote }] }, 'agent', { visible: () => false }), code('entry_not_found'));
});

test('learning output is screened: unquoted evidence and entries the model does not own are rejected, never written', () => {
  const sources = [{ commentId: 1, text: 'Please always do canary first.' }];
  const entries = [{ id: 'mine', topic: '', text: 'old', origin: 'agent' as const }, { id: 'theirs', topic: '', text: 'kept', origin: 'human' as const }];
  const output = '```json\n' + JSON.stringify({ operations: [
    { action: 'add', topic: 'release', text: 'canary first', evidence: quote },
    { action: 'add', text: 'invented', evidence: [{ commentId: 1, quote: 'skip review' }] },
    { action: 'update', id: 'mine', text: 'new', evidence: quote },
    { action: 'retract', id: 'theirs', evidence: quote },
    { action: 'add', text: 'no evidence' },
  ] }) + '\n```';
  const screened = screenLearning(output, sources, entries, codes);
  assert.deepEqual(screened.changes, { add: [{ topic: 'release', text: 'canary first', evidence: quote }], update: [{ id: 'mine', text: 'new', evidence: quote }] });
  assert.deepEqual(screened.rejected.map(item => item.reason), ['evidence_unquoted', 'entry_not_owned', 'operation_invalid']);
  assert.deepEqual(screenLearning('not json', sources, entries, codes), { changes: {}, rejected: [{ action: 'parse', reason: 'learning_output_invalid' }] });
});

test('consolidation only merges or drops model entries it was shown, and adds nothing', () => {
  const entries = [{ id: 'a', topic: '', text: 'canary first', origin: 'agent' as const }, { id: 'b', topic: '', text: 'first canary', origin: 'bot' as const },
    { id: 'h', topic: '', text: 'kept', origin: 'human' as const }];
  const screened = screenConsolidation(JSON.stringify({ operations: [
    { action: 'update', id: 'a', text: 'canary first', mergedIds: ['b', 'h', 'a'] }, { action: 'retract', id: 'b' },
    { action: 'retract', id: 'h' }, { action: 'add', text: 'new' },
  ] }), entries, codes);
  assert.deepEqual([screened.changes, screened.merged], [{ update: [{ id: 'a', text: 'canary first' }], retract: [{ id: 'b' }] }, { a: ['b'] }]);
  assert.deepEqual(screened.rejected.map(item => item.reason), ['entry_not_owned', 'entry_not_owned']);
});

test('recall ranks by overlap with the query and leaves out what shares nothing', () => {
  const entry = (topic: string, text: string, updatedAt: string) => ({ topic, text, updatedAt });
  const entries = [entry('', '发布先走金丝雀', '2026-01-01'), entry('发布', '周五不发布', '2026-01-02'), entry('', 'use pnpm here', '2026-01-03')];
  assert.deepEqual(rank(entries, '发布').map(item => item.entry.text), ['周五不发布', '发布先走金丝雀']);
  assert.deepEqual(rank(entries, 'pnpm').map(item => item.entry.text), ['use pnpm here']);
  assert.deepEqual(rank(entries, undefined).map(item => item.entry.text), ['use pnpm here', '周五不发布', '发布先走金丝雀']);
  assert.deepEqual(rank(entries, 'kubernetes'), []);
});
