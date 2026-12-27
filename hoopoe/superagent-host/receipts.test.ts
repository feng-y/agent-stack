import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { createServer, type Server } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, test, type TestContext } from 'node:test';
import { setTimeout as sleep } from 'node:timers/promises';
import { SuperAgent } from '@superagent/core';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import type { Bridge } from './chief.ts';
import { scopeOf } from './host.ts';
import { followLanes, type Lane } from './receipts.ts';

const dir = mkdtempSync(join(tmpdir(), 'hoopoe-receipts-'));
after(() => rmSync(dir, { recursive: true, force: true }));

const scope = scopeOf('profile-1', 'work');
const task = 'profile-1:work';
const settledId = (turn: string) => `native-turn:${task}:${turn}:settled`;

async function until<T>(found: () => T | Promise<T>): Promise<NonNullable<T>> {
  for (const end = Date.now() + 10_000; Date.now() < end; await sleep(10)) {
    const value = await found();
    if (value) return value as NonNullable<T>;
  }
  throw new Error('never happened: ' + found);
}

/** One lane of a native host: `turns` and what else its `state` shows; `settle` ends the waits like the real one. */
function nativeHost(name: string) {
  const lane = { task: { id: task }, turns: [] as Array<Record<string, unknown>>, requests: [] as Array<Record<string, unknown>>, writer: null as unknown, closing: false };
  const socket = join(dir, name + '.sock');
  const events: Array<{ sequence: number; event: Record<string, unknown> }> = [];
  const waits = new Set<() => void>();
  let server: Server;
  const ops: string[] = [];
  const answer = (request: Record<string, any>, reply: (data: unknown) => void): void => {
    ops.push(request.op);
    if (request.op === 'state') {
      reply({ ...lane, pending: lane.turns.filter(turn => turn.state !== 'settled'), events: events.filter(event => event.sequence > request.after) });
      return;
    }
    const newest = () => events.filter(event => event.sequence > request.after).at(-1);
    if (newest() || lane.closing || !request.timeoutMs) { reply({ settled: newest() ?? null }); return; }
    const done = () => { waits.delete(done); clearTimeout(timer); reply({ settled: newest() ?? null }); };
    const timer = setTimeout(done, request.timeoutMs);
    waits.add(done);
  };
  const open = () => new Promise<void>(listening => {
    server = createServer(peer => {
      peer.on('error', () => {});
      peer.on('data', line => {
        const request = JSON.parse(line.toString());
        answer(request, data => peer.write(JSON.stringify({ id: request.id, ok: true, data }) + '\n'));
      });
    }).listen(socket, listening);
  });
  return {
    socket, ops, lane, open,
    close: () => { for (const done of waits) done(); server.close(); },
    wake: () => { for (const done of waits) done(); },
    settle(id: string, fields: Record<string, unknown> = {}, detail?: string) {
      const turn = lane.turns.find(turn => turn.id === id) ?? lane.turns[lane.turns.push({ id }) - 1]!;
      Object.assign(turn, { state: 'settled', outcome: 'succeeded', response: 'done ' + id, ...fields });
      events.push({ sequence: events.length + 1, event: { kind: 'settled', turnId: id, ...(detail ? { detail } : {}) } });
      this.wake();
    },
  };
}

/** A Host over `db`; opening it again is the restarted one. */
function host(t: TestContext, db: string, unconfirmedMs?: number) {
  const store = new SqliteDocumentStore(join(dir, db + '.db'));
  const retries: string[] = [];
  const withdrawn: unknown[] = [];
  const submitted: string[] = [];
  const bridge: Bridge = async request => { withdrawn.push([request.op, request.decision]); return { code: 0, reply: {} }; };
  const agent = new SuperAgent({ store, instanceId: db, scopes: [scope],
    definition: { instructions: () => '', runtime: () => ({ run: async () => ({ state: 'completed' }) }) },
    effects: { 'hoopoe.dispatch': { execute: async () => ({ status: 'confirmed', receipt: {} }), authorize: () => 'allow', idempotent: false } } });
  const receipts = followLanes(agent, bridge, entry => { const { native, error } = entry as { native: string; error: string }; if (native === 'retry') retries.push(error); else submitted.push(native); }, unconfirmedMs);
  let stopped = false;
  const stop = async () => { if (!stopped) { stopped = true; await receipts.stop(); store.close?.(); } };
  t.after(stop);
  return { agent, submitted, withdrawn, retries, stop, follow: (lanes: Lane[] | null) => receipts.follow('profile-1', lanes) };
}
const laneOf = (socket: string, asks: Lane['asks'] = []): Lane[] => [{ todo: 'work', task, socket, asks }];

test('every turn that settled while the Host was away is delivered, and none again after a restart', async t => {
  const native = nativeHost('away');
  await native.open();
  t.after(() => native.close());
  native.settle('turn-1', { outcome: 'failed', response: '' }, 'native_model_unavailable');
  native.settle('turn-2');
  const first = host(t, 'away');
  first.follow(laneOf(native.socket));
  await until(() => first.submitted.length === 2);
  assert.deepEqual(first.submitted, [settledId('turn-1'), settledId('turn-2')]);
  const events = await Promise.all(['turn-1', 'turn-2'].map(turn => first.agent.events.get(scope, settledId(turn))));
  assert.deepEqual(events.map(record => [record!.kind, record!.payload]), [
    ['native.settled', { turn: 'turn-1', outcome: 'failed', response: '' }],
    ['native.settled', { turn: 'turn-2', outcome: 'succeeded', response: 'done turn-2' }]]);
  native.settle('turn-3', { outcome: 'failed' }, 'native_model_unavailable');
  await until(() => first.submitted.length === 3);
  assert.equal(((await first.agent.events.get(scope, settledId('turn-3')))!.payload as { detail: string }).detail, 'native_model_unavailable');
  await first.stop();

  const second = host(t, 'away');
  native.ops.length = 0;
  second.follow(laneOf(native.socket));
  await until(() => native.ops.includes('state'));
  native.settle('turn-4');
  await until(() => second.submitted.includes(settledId('turn-4')));
  await second.stop();
  assert.deepEqual(second.submitted, [settledId('turn-4')]);
});

test('a result waits for its own dispatch to settle, then returns to the session that decided it', async t => {
  const native = nativeHost('order');
  await native.open();
  t.after(() => native.close());
  const { agent, submitted, follow } = host(t, 'order');
  await agent.effects.record(scope, { operationId: 'dispatch-1', kind: 'hoopoe.dispatch', target: 'work', input: { turn: 'turn-1' }, authorization: {} },
    { runId: 'run-1', eventId: 'event-1', sessionId: 'session-1' });
  native.settle('turn-1');
  native.settle('of-the-user');
  follow(laneOf(native.socket));
  await until(() => submitted.length === 1);
  await sleep(300);
  assert.deepEqual(submitted, [settledId('of-the-user')], 'only the turn without an open dispatch');
  await agent.dispatchEffects();
  assert.equal((await agent.effects.get(scope, 'dispatch-1'))!.state, 'confirmed');
  await until(() => submitted.length === 2);
  const sessionOf = async (turn: string) => (await agent.events.get(scope, settledId(turn)))!.sessionId;
  assert.deepEqual([await sessionOf('turn-1'), await sessionOf('of-the-user')], ['session-1', undefined]);
});

test('an open request is delivered once, and the question about it is withdrawn when it is over', async t => {
  const native = nativeHost('request');
  await native.open();
  t.after(() => native.close());
  native.lane.turns.push({ id: 'turn-1', state: 'submitted', outcome: null, response: '' });
  native.lane.requests.push({ id: 'r1', kind: 'approval', state: 'open', turn: 'turn-1', detail: 'npm test' });
  const first = host(t, 'request');
  const asked = laneOf(native.socket, [{ id: 'decision-1', about: 'native-request:r1' }]);
  first.follow(asked);
  await until(() => first.submitted.length === 1);
  const record = await first.agent.events.get(scope, 'native-request:r1');
  assert.deepEqual([record!.kind, record!.payload], ['native.request', { turn: 'turn-1', request: 'r1', requestKind: 'approval', detail: 'npm test' }]);
  await first.stop();
  assert.deepEqual(first.withdrawn, []);

  const second = host(t, 'request');
  native.lane.requests[0]!.state = 'answered';
  second.follow(asked);
  await until(() => second.withdrawn.length === 1);
  assert.deepEqual([second.withdrawn, second.submitted], [[['withdraw_question', 'decision-1']], []]);
});

test('a question about one request outlives the end of another, and ends with its own', async t => {
  const native = nativeHost('two-requests');
  await native.open();
  t.after(() => native.close());
  native.lane.turns.push({ id: 'turn-1', state: 'submitted', outcome: null, response: '' });
  for (const id of ['A', 'B']) native.lane.requests.push({ id, kind: 'approval', state: 'open', turn: 'turn-1' });
  const { submitted, withdrawn, follow } = host(t, 'two-requests');
  follow(laneOf(native.socket, [{ id: 'about-A', about: 'native-request:A' }]));
  await until(() => submitted.length === 2);
  const read = async () => { const before = native.ops.length; native.wake(); await until(() => native.ops.slice(before).filter(op => op === 'state').length === 2 || (native.wake(), false)); };
  native.lane.requests[1]!.state = 'answered';
  await read();
  assert.deepEqual(withdrawn, []);
  native.lane.requests[0]!.state = 'answered';
  await until(() => { native.wake(); return withdrawn.length; });
  assert.deepEqual(withdrawn[0], ['withdraw_question', 'about-A']);
});

test('a turn that stays unknown is reported once, with the process that still holds it', async t => {
  const native = nativeHost('unknown');
  await native.open();
  t.after(() => native.close());
  native.lane.turns.push({ id: 'turn-1', state: 'unknown', outcome: null, response: '' });
  native.lane.writer = { processes: [{ pid: 7 }], alive: true };
  const { agent, submitted, follow } = host(t, 'unknown', 200);
  follow(laneOf(native.socket));
  await until(() => native.ops.includes('state'));
  assert.deepEqual(submitted, [], 'not before its time');
  await sleep(250);
  await until(() => { native.wake(); return submitted.length; });
  native.wake();
  const id = `native-turn:${task}:turn-1:unconfirmed`;
  assert.deepEqual((await agent.events.get(scope, id))!.payload, { turn: 'turn-1', writer: { processes: [{ pid: 7 }], alive: true } });
  native.settle('turn-1', { outcome: 'interrupted' });
  await until(() => submitted.length === 2);
  assert.deepEqual(submitted, [id, settledId('turn-1')]);
});

test('a reader outlives an absent host, does not spin on a closing one, and ends with its lane', async t => {
  const native = nativeHost('closing');
  await native.open();
  t.after(() => native.close());
  const { submitted, follow } = host(t, 'closing');
  native.lane.closing = true;
  follow(laneOf(native.socket));
  await until(() => native.ops.length);
  await sleep(1_000);
  assert.ok(native.ops.length < 6, 'an early empty wait is retried after a pause, not at once: ' + native.ops.length);
  native.close();
  follow(null);
  native.lane.closing = false;
  native.settle('turn-1');
  await native.open();
  await until(() => submitted.length === 1);

  follow([]);
  native.settle('turn-2');
  await sleep(300);
  assert.deepEqual(submitted, [settledId('turn-1')]);
});

test('a state reply for another Task cannot settle this lane or withdraw its question', async t => {
  const native = nativeHost('other-task');
  await native.open();
  t.after(() => native.close());
  native.lane.task.id = 'other:work';
  native.settle('foreign');
  const reader = host(t, 'other-task');
  reader.follow(laneOf(native.socket, [{ id: 'ask', about: 'native-request:open' }]));
  await until(() => reader.retries.some(error => error.includes('another Task')));
  assert.deepEqual(reader.submitted, []);
  assert.deepEqual(reader.withdrawn, []);
  native.lane.task.id = task;
  native.lane.turns.length = 0;
  native.settle('own');
  await until(() => reader.submitted.length);
  assert.deepEqual(reader.submitted, [settledId('own')]);
});
