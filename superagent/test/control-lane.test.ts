import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  DeferredCoordinator, DeferredRequests, EventLog, MemoryStore, RunHost, RunPipeline, TimerStore,
  type AgentDefinition, type Scope,
} from '../src/index.js';
import { MemoryDocumentStore } from '../src/testing.js';

const scope: Scope = { module: 'control-bot', owner: 'owner-a', workRef: 'work' };
const now = 1_000_000;
const timerEvent = (id: string, control: string) => ({
  eventId: id, source: 'timer', kind: 'timer.due', occurredAt: now,
  payload: { timer: true, control },
});

function harness(definition: AgentDefinition) {
  const store = new MemoryDocumentStore();
  const events = new EventLog(store, () => now);
  const timers = new TimerStore(store, () => now);
  const runs = new RunHost(store, () => now);
  const pipeline = new RunPipeline({
    store, events, timers, runs, memory: new MemoryStore(store, () => now),
    deferred: new DeferredCoordinator(new DeferredRequests(store), () => now),
    definition, instance: 'test', clock: () => now,
  });
  return { store, events, timers, runs, pipeline };
}

test('control events are handled before runs.admit: no Run, no session, no model call', async () => {
  let decisions = 0;
  let controls = 0;
  const definition: AgentDefinition = {
    instructions: () => 'test',
    runtime: () => ({ async run() { decisions++; return { state: 'completed' }; } }),
    control: async () => { controls++; return { state: 'handled', detail: 'reconciled' }; },
    batch: (_scope, events) => [events],
  };
  const { events, runs, pipeline } = harness(definition);
  await events.submit(scope, timerEvent('timer:reconcile:1', 'delivery.reconcile'));
  assert.equal(await pipeline.drain(scope), 1);
  assert.equal(controls, 1);
  assert.equal(decisions, 0, 'the model is never called for a control event');
  assert.deepEqual(await runs.list(scope), [], 'no Run is admitted on the control lane');
  assert.equal((await events.get(scope, 'timer:reconcile:1'))?.state, 'done');
  assert.equal((await events.get(scope, 'timer:reconcile:1'))?.ack?.detail, 'reconciled');
});

test('control timers stay out of application batches', async () => {
  const controls: string[] = [];
  const batched: string[] = [];
  const definition: AgentDefinition = {
    instructions: () => 'test',
    runtime: () => ({ async run() { return { state: 'completed' }; } }),
    control: async (_scope, event) => { controls.push(event.eventId); return { state: 'handled' }; },
    batch: (_scope, events) => { batched.push(...events.map(event => event.eventId)); return [events]; },
  };
  const { events, pipeline } = harness(definition);
  await events.submit(scope, timerEvent('timer:reconcile:1', 'delivery.reconcile'));
  await events.submit(scope, timerEvent('timer:reconcile:2', 'delivery.reconcile'));
  await events.submit(scope, { ...timerEvent('application', 'delivery.reconcile'), source: 'application' });
  assert.equal(await pipeline.drain(scope), 3);
  assert.deepEqual(controls, ['timer:reconcile:1', 'timer:reconcile:2']);
  assert.deepEqual(batched, ['application']);
  for (const id of [...controls, ...batched]) assert.equal((await events.get(scope, id))?.state, 'done');
});

test('a host control event that is not a timer takes the control lane; an application event never does', async () => {
  const controls: string[] = [];
  const batched: string[] = [];
  const definition: AgentDefinition = {
    instructions: () => 'test',
    runtime: () => ({ async run() { return { state: 'completed' }; } }),
    control: async (_scope, event) => { controls.push(event.eventId); return { state: 'handled' }; },
    batch: (_scope, events) => { batched.push(...events.map(event => event.eventId)); return [events]; },
  };
  const { events, runs, pipeline } = harness(definition);
  const settled = { eventId: 'native-turn:work:t1:settled', source: 'control', kind: 'native.settled', occurredAt: now,
    workRef: 'work', payload: { control: 'delivery.reconcile', turn: 't1' } };
  await events.submit(scope, settled);
  await events.submit(scope, { ...settled, eventId: 'forged', source: 'application' });
  await events.submit(scope, { ...settled, eventId: 'no-control', payload: { turn: 't1' } });
  await pipeline.drain(scope);
  assert.deepEqual(controls, ['native-turn:work:t1:settled']);
  assert.deepEqual(batched.sort(), ['forged', 'no-control']);
  assert.equal((await runs.list(scope)).length, 1, 'the two non-control events share one batched Run');
});

test('a failed control acks failed and no Run is admitted', async () => {
  let decisions = 0;
  const definition: AgentDefinition = {
    instructions: () => 'test',
    runtime: () => ({ async run() { decisions++; return { state: 'completed' }; } }),
    control: async () => { throw new Error('bridge down'); },
  };
  const { events, runs, pipeline } = harness(definition);
  await events.submit(scope, timerEvent('timer:reconcile:1', 'delivery.reconcile'));
  await pipeline.drain(scope);
  assert.equal(decisions, 0);
  assert.deepEqual(await runs.list(scope), []);
  const record = await events.get(scope, 'timer:reconcile:1');
  assert.equal(record?.ack?.outcome, 'failed');
  assert.equal(record?.ack?.detail, 'bridge down');
});

test('overdue periodic control coalesces into one timer.due event with missed > 0', async () => {
  let controls = 0;
  let delivered: unknown;
  const store = new MemoryDocumentStore();
  const events = new EventLog(store, () => now);
  const timers = new TimerStore(store, () => now);
  const definition: AgentDefinition = {
    instructions: () => 'test',
    runtime: () => ({ async run() { return { state: 'completed' }; } }),
    control: async (_scope, event) => { controls++; delivered = event.payload; return { state: 'handled' }; },
  };
  const pipeline = new RunPipeline({
    store, events, timers, runs: new RunHost(store, () => now),
    memory: new MemoryStore(store, () => now), deferred: new DeferredCoordinator(new DeferredRequests(store), () => now),
    definition, instance: 'test', clock: () => now,
  });
  await timers.put(scope, {
    scheduleId: 'hoopoe.delivery:work', dueAt: now - 180_000, intervalMs: 60_000,
    workRef: 'work', control: 'delivery.reconcile', payload: { todo: 'work' },
  });
  const occurrences = await timers.deliverDue(scope, events, now);
  assert.equal(occurrences.length, 1);
  assert.ok(occurrences[0]!.missed > 0);
  await pipeline.drain(scope);
  assert.equal(controls, 1);
  assert.equal((delivered as { control?: string }).control, 'delivery.reconcile');
  assert.equal((await events.get(scope, 'timer:hoopoe.delivery:work:' + (now - 180_000)))?.state, 'done');
});
