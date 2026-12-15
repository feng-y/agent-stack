import assert from 'node:assert/strict';
import { afterEach, test } from 'node:test';
import { ChiefApiError } from '../src/api/error.ts';
import { createHttpApi, goalCatalog } from '../src/api/http.ts';

const realFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = realFetch; });

const calls: Array<{ url: string; init: RequestInit }> = [];
function serve(respond: () => Response | Promise<Response>) {
  calls.length = 0;
  globalThis.fetch = (async (url: string, init: RequestInit) => {
    calls.push({ url, init });
    return respond();
  }) as typeof fetch;
}
const json = (status: number, body: unknown) => () => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const message = { recipient: '@chief' as const, body: 'ship it', messageId: '0123456789abcdef0123456789abcdef' };
const api = createHttpApi('/base');

async function rejection(promise: Promise<unknown>) {
  const error = await promise.then(() => assert.fail('expected a rejection'), (e: unknown) => e);
  assert.ok(error instanceof ChiefApiError, String(error));
  return [error.code, error.message];
}

test('a read sends the query, same-origin credentials and the abort signal', async () => {
  serve(json(200, { ok: 1 }));
  const signal = new AbortController().signal;
  assert.deepEqual(await api.getState({ todo: 'a b', limit: 5, includePatrol: false }, signal), { ok: 1 });
  assert.equal(calls[0]!.url, '/base/state?todo=a+b&limit=5&includePatrol=false');
  assert.deepEqual(calls[0]!.init, { credentials: 'same-origin', headers: { Accept: 'application/json' }, signal });
  await api.getTodo('x/y', signal);
  assert.equal(calls[1]!.url, '/base/todos/x%2Fy');
});

test('a mutation posts exactly the input as JSON', async () => {
  serve(json(200, { messageId: message.messageId, state: 'queued', target: 'Chief' }));
  assert.deepEqual(await api.postMessage(message), { messageId: message.messageId, state: 'queued', target: 'Chief' });
  assert.deepEqual(calls[0], { url: '/base/messages', init: {
    method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(message),
  } });
});

test('HTTP statuses map to error codes with the server message', async () => {
  for (const [status, code] of [[400, 'invalid'], [401, 'unauthenticated'], [403, 'forbidden'], [404, 'not_found'], [409, 'conflict'], [503, 'unavailable']] as const) {
    serve(json(status, { error: { code: 'ignored', message: `m${status}` } }));
    assert.deepEqual(await rejection(api.answerDecision({ todoId: 'a', decisionId: 'd', expectedRevision: 1, answer: 'x' })), [code, `m${status}`]);
  }
});

test('a 500 or a lost response is unknown for a mutation and unavailable for a read', async () => {
  serve(json(500, { error: { code: 'unknown', message: 'result unknown' } }));
  assert.deepEqual(await rejection(api.postMessage(message)), ['unknown', 'result unknown']);
  assert.deepEqual(await rejection(goalCatalog('/base').list()), ['unavailable', 'result unknown']);
  serve(() => Promise.reject(new TypeError('Failed to fetch')));
  assert.deepEqual(await rejection(api.answerDecision({ todoId: 'a', decisionId: 'd', expectedRevision: 1, answer: 'x' })), ['unknown', 'no response from the Chief service']);
  assert.deepEqual(await rejection(api.getMemory()), ['unavailable', 'no response from the Chief service']);
  serve(() => new Response('<html>proxy</html>', { status: 200 }));
  assert.deepEqual(await rejection(goalCatalog('/base').create({ project: 'p', title: '' })), ['unknown', 'HTTP 200 without a readable body']);
  serve(() => new Response('', { status: 502 }));
  assert.deepEqual(await rejection(api.getState({})), ['unavailable', 'HTTP 502 without a readable body']);
});

test('an aborted read rejects with the abort, not a service error', async () => {
  const controller = new AbortController();
  serve(() => { controller.abort(); return Promise.reject(new DOMException('Aborted', 'AbortError')); });
  const error = await api.getState({}, controller.signal).catch((e: unknown) => e);
  assert.equal((error as Error).name, 'AbortError');
});
