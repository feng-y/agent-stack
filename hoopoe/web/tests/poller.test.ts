import assert from 'node:assert/strict';
import { afterEach, beforeEach, mock, test } from 'node:test';
import { ChiefApiError } from '../src/api/error.ts';
import { startPoller } from '../src/module/poller.ts';

const flush = () => new Promise(resolve => setImmediate(resolve));

function harness(results: Array<'ok' | 'fail' | 'unauth' | 'hang'>, visibilityState = 'visible') {
  const signals: AbortSignal[] = [];
  const data: number[] = [];
  const errors: string[] = [];
  const pending: Array<() => void> = [];
  const listeners = new Set<unknown>();
  const doc = {
    visibilityState,
    addEventListener: (_: string, fn: unknown) => listeners.add(fn),
    removeEventListener: (_: string, fn: unknown) => listeners.delete(fn),
  } as unknown as Document;
  const poller = startPoller<number>({
    intervalMs: 1000,
    doc,
    load(signal) {
      signals.push(signal);
      const n = signals.length;
      const result = results[n - 1] ?? 'ok';
      if (result === 'fail') return Promise.reject(new ChiefApiError('unavailable', 'down'));
      if (result === 'unauth') return Promise.reject(new ChiefApiError('unauthenticated', 'expired'));
      if (result === 'hang') return new Promise(resolve => pending.push(() => resolve(n)));
      return Promise.resolve(n);
    },
    onData: d => data.push(d),
    onError: e => errors.push((e as ChiefApiError).code),
  });
  return { poller, signals, data, errors, pending, listeners };
}

beforeEach(() => mock.timers.enable({ apis: ['setTimeout'] }));
afterEach(() => mock.timers.reset());

test('polls every interval while visible', async () => {
  const h = harness([]);
  await flush();
  mock.timers.tick(1000);
  await flush();
  mock.timers.tick(1000);
  await flush();
  assert.deepEqual(h.data, [1, 2, 3]);
  h.poller.stop();
});

test('keeps one read in flight; refresh during it queues exactly one more', async () => {
  const h = harness(['hang']);
  h.poller.refresh();
  h.poller.refresh();
  assert.equal(h.signals.length, 1);
  h.pending[0]!();
  await flush();
  assert.equal(h.signals.length, 2);
  assert.deepEqual(h.data, [1, 2]);
  h.poller.stop();
});

test('stop aborts the in-flight read, drops its late result and removes the visibility listener', async () => {
  const h = harness(['hang']);
  assert.equal(h.listeners.size, 1);
  h.poller.stop();
  h.pending[0]!();
  await flush();
  mock.timers.tick(60_000);
  await flush();
  assert.equal(h.signals[0]!.aborted, true);
  assert.deepEqual(h.data, []);
  assert.equal(h.signals.length, 1);
  assert.equal(h.listeners.size, 0);
});

test('backs off exponentially after failures and resets after a success', async () => {
  const h = harness(['fail', 'fail', 'ok', 'ok']);
  await flush();
  mock.timers.tick(1999);
  await flush();
  assert.equal(h.signals.length, 1, 'first retry waits 2s, not 1s');
  mock.timers.tick(1);
  await flush();
  assert.equal(h.signals.length, 2);
  mock.timers.tick(3999);
  await flush();
  assert.equal(h.signals.length, 2, 'second retry waits 4s');
  mock.timers.tick(1);
  await flush();
  mock.timers.tick(1000);
  await flush();
  assert.equal(h.signals.length, 4, 'back to 1s after a success');
  assert.deepEqual(h.errors, ['unavailable', 'unavailable']);
  h.poller.stop();
});

test('polls four times slower while the document is hidden', async () => {
  const h = harness([], 'hidden');
  await flush();
  mock.timers.tick(3999);
  await flush();
  assert.equal(h.signals.length, 1);
  mock.timers.tick(1);
  await flush();
  assert.equal(h.signals.length, 2);
  h.poller.stop();
});

test('stops polling after 401', async () => {
  const h = harness(['unauth']);
  await flush();
  mock.timers.tick(120_000);
  await flush();
  assert.equal(h.signals.length, 1);
  assert.deepEqual(h.errors, ['unauthenticated']);
});
