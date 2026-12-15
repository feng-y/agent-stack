import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ChiefApiError } from '../src/api/error.ts';
import type { ChiefApi, PostMessageInput } from '../src/api/types.ts';
import { deliver, newMessageId, readPending } from '../src/module/send.ts';

function memoryStore() {
  const map = new Map<string, string>();
  return { map, get: (k: string) => map.get(k) ?? null, set: (k: string, v: string) => void map.set(k, v), remove: (k: string) => void map.delete(k) };
}

const pending: PostMessageInput = { recipient: '@chief', body: 'ship it', messageId: '0123456789abcdef0123456789abcdef' };

test('newMessageId is 32 lowercase hex and differs per call', () => {
  const a = newMessageId();
  assert.match(a, /^[0-9a-f]{32}$/);
  assert.notEqual(a, newMessageId());
});

test('persists the payload before the request and clears it after the server answers', async () => {
  const store = memoryStore();
  let storedDuringRequest: string | undefined;
  const api = { postMessage: async () => { storedDuringRequest = store.map.get('k'); return { messageId: pending.messageId, state: 'queued', target: '@chief' }; } } as unknown as ChiefApi;
  const outcome = await deliver(api, store, 'k', pending);
  assert.equal(storedDuringRequest, JSON.stringify(pending));
  assert.deepEqual(outcome, { kind: 'sent', messageId: pending.messageId, state: 'queued' });
  assert.equal(store.map.has('k'), false);
});

test('a lost response keeps the pending payload; the retry reuses the id and the server dedupes it', async () => {
  const store = memoryStore();
  const lossy = { postMessage: async () => { throw new ChiefApiError('unknown', 'connection lost'); } } as unknown as ChiefApi;
  const first = await deliver(lossy, store, 'k', pending);
  assert.equal(first.kind, 'unknown');
  const restored = readPending(store, 'k');
  assert.deepEqual(restored, pending);
  const sent: PostMessageInput[] = [];
  const api = { postMessage: async (input: PostMessageInput) => { sent.push(input); return { messageId: input.messageId, state: 'processed', target: '@chief' }; } } as unknown as ChiefApi;
  assert.deepEqual(await deliver(api, store, 'k', restored!), { kind: 'sent', messageId: pending.messageId, state: 'processed' });
  assert.deepEqual(sent, [pending]);
});

test('a definite rejection drops the pending entry; corrupt entries are discarded', async () => {
  const store = memoryStore();
  const api = { postMessage: async () => { throw new ChiefApiError('invalid', 'empty body'); } } as unknown as ChiefApi;
  assert.deepEqual(await deliver(api, store, 'k', pending), { kind: 'rejected', code: 'invalid', message: 'empty body' });
  store.set('bad', '{"recipient":"@chief","body":"x","messageId":"nothex"}');
  assert.equal(readPending(store, 'bad'), null);
  assert.equal(store.map.has('bad'), false);
});
