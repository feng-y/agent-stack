import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  EventLog, MemoryStore, OutboxDispatcher, OutboxStore, RunHost, SuperAgent, TimerStore,
  type AgentDefinition, type OutboxMessage, type Scope, type SendResult,
} from '../src/index.js';
import { MemoryDocumentStore } from '../src/testing.js';

const scope: Scope = { module: 'test-bot', owner: 'owner-a', workRef: 'work-1' };
const other: Scope = { module: 'test-work', owner: 'owner-a', workRef: 'work-2' };
const event = (id: string, kind = 'message', payload: unknown = { text: 'hi' }) =>
  ({ eventId: id, source: 'test', kind, occurredAt: 1_000, payload });

test('EventLog dedupes a stable id, fences ack by claim, and retries within its limit', async () => {
  let now = 1_000_000;
  const store = new MemoryDocumentStore();
  const log = new EventLog(store, () => now);
  assert.equal((await log.submit(scope, event('e1'))).duplicate, false);
  assert.equal((await log.submit(scope, event('e1'))).duplicate, true);
  await assert.rejects(log.submit(scope, { ...event('e1'), payload: { text: 'changed' } }), { code: 'event_id_conflict' });

  const [claimed] = await log.claim(scope, { instance: 'host-a', leaseMs: 10 });
  assert.equal(claimed!.eventId, 'e1');
  await assert.rejects(log.ack(scope, 'e1', 'wrong-claim', 'done'), { code: 'event_claim_lost' });
  now += 11;
  const [takenOver] = await log.claim(scope, { instance: 'host-b', leaseMs: 100 });
  assert.equal(takenOver!.eventId, 'e1');
  await assert.rejects(log.ack(scope, 'e1', claimed!.claim.id, 'done'), { code: 'event_claim_lost' });
  assert.equal((await log.ack(scope, 'e1', takenOver!.claim.id, 'done')).state, 'done');

  await log.submit(scope, event('e2'));
  const [first] = await log.claim(scope, { instance: 'host-a', leaseMs: 100 });
  assert.equal((await log.ack(scope, 'e2', first!.claim.id, 'failed', { maxAttempts: 2, retryDelayMs: 1 })).state, 'retry');
  now += 2;
  const [second] = await log.claim(scope, { instance: 'host-a', leaseMs: 100 });
  assert.equal((await log.ack(scope, 'e2', second!.claim.id, 'failed', { maxAttempts: 2, retryDelayMs: 1 })).state, 'failed');
});

test('timer delivery is atomic, coalesces missed occurrences, and honors cancel/pause', async () => {
  let now = 1_000_000;
  const store = new MemoryDocumentStore();
  const events = new EventLog(store, () => now);
  const timers = new TimerStore(store, () => now);
  await timers.put(scope, { scheduleId: 'once', dueAt: now, payload: { prompt: 'once' } });
  assert.equal((await timers.deliverDue(scope, events, now)).length, 1);
  assert.equal((await timers.list(scope)).once, undefined);
  assert.equal((await events.get(scope, 'timer:once:' + now))?.state, 'pending');

  await timers.put(scope, { scheduleId: 'periodic', dueAt: now - 12 * 60_000, intervalMinutes: 5, payload: {} });
  const [occurrence] = await timers.deliverDue(scope, events, now);
  assert.equal(occurrence!.missed, 2);
  const next = (await timers.list(scope)).periodic!;
  assert(next.dueAt > now);

  await timers.put(scope, { scheduleId: 'paused', dueAt: now, payload: {} });
  await timers.pause(scope, 'paused');
  assert.equal((await timers.deliverDue(scope, events, now)).length, 0);
  await timers.resume(scope, 'paused');
  assert.equal((await timers.deliverDue(scope, events, now)).length, 1);

  await timers.put(scope, { scheduleId: 'cancelled', dueAt: now, payload: {} });
  assert.equal(await timers.cancel(scope, 'cancelled'), true);
  assert.equal((await timers.deliverDue(scope, events, now)).length, 0);
});

test('a Run loads Memory, records its outcome, and defers an approval until a checked answer', async () => {
  const store = new MemoryDocumentStore();
  const calls: string[] = [];
  let allow = true;
  const definition: AgentDefinition = {
    instructions: (_scope, _event, memory) => 'known: ' + memory.entries.map(entry => entry.text).join(';'),
    approve: () => allow ? 'allow' : 'deny',
    runtime: () => ({
      async run(input) {
        calls.push(input.event.kind + ':' + input.instructions);
        if (input.event.kind === 'deferred.answer') {
          return { state: 'completed', memory: [{ topic: 'answer', text: 'approved write' }],
            reply: { recipient: 'owner', body: 'done' } };
        }
        if ((input.event.payload as { ask?: boolean }).ask) {
          return { state: 'deferred', question: 'Write the file?', kind: 'approval',
            operation: { connector: 'demo', name: 'write', params: '{"path":"a"}' } };
        }
        return { state: 'completed', memory: [{ topic: 'first', text: 'first run fact' }] };
      },
    }),
  };
  const agent = new SuperAgent({ store, instanceId: 'host-a', scopes: [scope], definition });
  await agent.submit(scope, event('a1', 'message', { ask: true }));
  await agent.drain(scope);
  const waits = await agent.deferred.list(scope, 'a1');
  const waitId = waits[0]!.waitId;
  await agent.answer(scope, waitId, 'approve');
  await agent.drain(scope);
  assert(calls.some(call => call.startsWith('deferred.answer:')));
  const memory = await agent.memory.context(scope);
  assert(memory.entries.some(entry => entry.text === 'approved write'));
  assert((await agent.outbox.list(scope)).some(message => message.body === 'done'));
  allow = false;
  await agent.submit(scope, event('a2', 'message', { ask: true }));
  await agent.drain(scope);
  const deniedWait = (await agent.deferred.list(scope, 'a2'))[0]!.waitId;
  await agent.answer(scope, deniedWait, 'approve');
  await agent.drain(scope);
  const record = await agent.events.get(scope, 'deferred-answer:' + deniedWait);
  assert.equal(record?.state, 'failed');
});

test('Outbox treats an unknown send as unconfirmed and reconciles without resending', async () => {
  let now = 1_000_000;
  const store = new MemoryDocumentStore();
  const outbox = new OutboxStore(store, () => now);
  let sends = 0;
  const message = { messageId: 'm1', recipient: 'owner', body: 'hello' };
  await outbox.enqueue(scope, message);
  const dispatcher = new OutboxDispatcher({
    outbox, instance: 'host-a', scopes: async () => [scope],
    transport: {
      async send(): Promise<SendResult> { sends++; throw new Error('socket reset'); },
      async status(item: OutboxMessage) { return item.messageId === 'm1' ? 'sent' : 'unknown'; },
    },
  });
  await dispatcher.dispatch(now);
  assert.equal(sends, 1);
  assert.equal((await outbox.list(scope))[0]!.state, 'unconfirmed');
  await dispatcher.reconcile();
  assert.equal((await outbox.list(scope))[0]!.state, 'sent');
  assert.equal(sends, 1);
});

test('two scopes sharing one component keep events, timers, Memory and Runs separate', async () => {
  const store = new MemoryDocumentStore();
  const seen: string[] = [];
  const definition: AgentDefinition = {
    instructions: scope => 'module ' + scope.module,
    runtime: scope => ({ async run(input) { seen.push(input.scope.module + ':' + input.event.eventId);
      return { state: 'completed', memory: [{ text: input.scope.module + ' fact' }] }; } }),
  };
  const agent = new SuperAgent({ store, instanceId: 'host-a', scopes: [scope, other], definition });
  await agent.submit(scope, event('a'));
  await agent.submit(other, event('b'));
  await agent.drain();
  assert.deepEqual(seen.sort(), ['test-bot:a', 'test-work:b']);
  assert.deepEqual((await agent.memory.context(scope)).entries.map(entry => entry.text), ['test-bot fact']);
  assert.deepEqual((await agent.memory.context(other)).entries.map(entry => entry.text), ['test-work fact']);
  assert.equal((await agent.events.list(scope)).length, 0);
  assert.equal((await agent.events.list(other)).length, 0);
});

test('RunHost recovers an expired lease for the same Session', async () => {
  let now = 1_000_000;
  const store = new MemoryDocumentStore();
  const runs = new RunHost(store, () => now, 100);
  const lease = await runs.admit(scope, event('r1'));
  now += 101;
  const recovered = await runs.recover(scope);
  assert.equal(recovered?.runId, lease.runId);
  assert.equal(recovered?.sessionId, lease.sessionId);
  assert.equal(recovered?.resumed, true);
  await runs.release(scope, recovered!, 'completed');
});

test('a long Run heartbeats its event claim and Run lease past both expiries', async () => {
  const store = new MemoryDocumentStore();
  const agent = new SuperAgent({
    store, instanceId: 'host-a', scopes: [scope], claimLeaseMs: 120, runLeaseMs: 150,
    definition: {
      instructions: () => 'slow',
      runtime: () => ({ async run() {
        await new Promise(resolve => setTimeout(resolve, 500));
        return { state: 'completed' as const };
      } }),
    },
  });
  await agent.submit(scope, event('long'));
  await agent.drain(scope);
  assert.equal((await agent.events.get(scope, 'long'))?.state, 'done');
  const runs = await agent.runs.list(scope);
  assert.equal(runs.length, 1);
  assert.equal(runs[0]!.state, 'completed');
});

test('a busy Run slot does not consume the deferred approval', async () => {
  const store = new MemoryDocumentStore();
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const definition: AgentDefinition = {
    instructions: () => 'x',
    approve: () => 'allow',
    runtime: () => ({ async run(input) {
      if (input.event.kind === 'hold') {
        await gate;
        return { state: 'completed' as const };
      }
      if ((input.event.payload as { ask?: boolean }).ask && input.event.kind !== 'deferred.answer') {
        return { state: 'deferred' as const, question: 'Write?', kind: 'approval' as const,
          operation: { connector: 'demo', name: 'write', params: '{}' } };
      }
      return { state: 'completed' as const, memory: [{ text: 'resumed' }] };
    } }),
  };
  const agent = new SuperAgent({ store, instanceId: 'host-a', scopes: [scope], definition,
    claimLeaseMs: 60, runLeaseMs: 90 });
  await agent.submit(scope, event('ask', 'message', { ask: true }));
  await agent.drain(scope);
  const waitId = (await agent.deferred.list(scope, 'ask'))[0]!.waitId;
  await agent.submit(scope, event('hold', 'hold'));
  const holding = agent.drain(scope, 1);
  await new Promise(resolve => setTimeout(resolve, 20));
  let commits = 0;
  const original = store.transaction.bind(store);
  store.transaction = ((action: Parameters<typeof store.transaction>[0], connection?: Parameters<typeof store.transaction>[1]) => {
    if (!connection) commits++;
    return original(action, connection);
  }) as typeof store.transaction;
  await agent.answer(scope, waitId, 'approve');
  assert.equal(commits, 1, 'the answer and its wake event commit together');
  await agent.drain(scope, 1);
  assert.equal((await agent.deferred.get(scope, waitId))!.state, 'approved');
  release();
  await holding;
  await new Promise(resolve => setTimeout(resolve, 80));
  await agent.drain(scope);
  assert.equal((await agent.deferred.get(scope, waitId))!.state, 'consumed');
  assert.equal((await agent.events.get(scope, 'deferred-answer:' + waitId))?.state, 'done');
  assert((await agent.memory.context(scope)).entries.some(entry => entry.text === 'resumed'));
});

test('stop then start resumes polling and ingress wake', async () => {
  const store = new MemoryDocumentStore();
  const seen: string[] = [];
  const agent = new SuperAgent({
    store, instanceId: 'host-a', scopes: [scope], runIntervalMs: 20, timerIntervalMs: 20,
    definition: { instructions: () => 'x', runtime: () => ({ async run(input) {
      seen.push(input.event.eventId);
      return { state: 'completed' as const };
    } }) },
  });
  agent.start();
  await agent.stop();
  agent.start();
  await agent.submit(scope, event('wake'));
  await new Promise(resolve => setTimeout(resolve, 100));
  await agent.stop();
  assert.deepEqual(seen, ['wake']);
});

test('a batch of messages becomes one Run with one reply and fresh sessions per work', async () => {
  const store = new MemoryDocumentStore();
  const seen: Array<{ ids: string[]; sessionId: string; resumed: boolean }> = [];
  const agent = new SuperAgent({
    store, instanceId: 'host-a', scopes: [scope],
    definition: {
      instructions: () => 'x',
      batch: (_scope, events) => {
        const groups: typeof events[] = [];
        for (const item of events) {
          const last = groups[groups.length - 1];
          if (item.kind === 'message' && last?.every(other => other.kind === 'message')) last.push(item);
          else groups.push([item]);
        }
        return groups;
      },
      runtime: () => ({ async run(input) {
        seen.push({ ids: input.events.map(item => item.eventId), sessionId: input.sessionId, resumed: input.resumed });
        return { state: 'completed' as const, reply: { recipient: 'owner', body: 'one reply' } };
      } }),
    },
  });
  await agent.submit(scope, event('b1'));
  await agent.submit(scope, event('b2'));
  await agent.submit(scope, event('b3'));
  await agent.drain(scope);
  assert.equal(seen.length, 1);
  assert.deepEqual(seen[0]!.ids, ['b1', 'b2', 'b3']);
  assert.equal((await agent.outbox.list(scope)).length, 1);
  assert.equal((await agent.events.list(scope)).length, 0);

  await agent.submit(scope, event('n1'));
  await agent.drain(scope);
  assert.equal(seen.length, 2);
  assert.notEqual(seen[1]!.sessionId, seen[0]!.sessionId, 'unrelated work starts a new session');

  await agent.submit(scope, { ...event('n2'), sessionId: seen[1]!.sessionId });
  await agent.drain(scope);
  assert.equal(seen[2]!.sessionId, seen[1]!.sessionId, 'a follow-up continues its session');
});

test('stop waits for an in-flight Outbox send', async () => {
  const store = new MemoryDocumentStore();
  let release!: () => void;
  let entered!: () => void;
  const started = new Promise<void>(resolve => { entered = resolve; });
  const gate = new Promise<void>(resolve => { release = resolve; });
  let delivered = false;
  const agent = new SuperAgent({
    store, instanceId: 'host-a', scopes: [scope],
    definition: { instructions: () => 'x', runtime: () => ({ async run() { return { state: 'completed' as const }; } }) },
    outbox: {
      async send(): Promise<SendResult> { entered(); await gate; delivered = true; return { status: 'sent', receipt: {} }; },
      async status(): Promise<'unknown'> { return 'unknown'; },
    },
  });
  await agent.outbox.enqueue(scope, { messageId: 'm-stop', recipient: 'owner', body: 'x' });
  const sending = agent.dispatchOutbox();
  await started;
  let stopped = false;
  const stopping = agent.stop().then(() => { stopped = true; });
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.equal(stopped, false, 'stop is still waiting for the send');
  release();
  await stopping;
  await sending;
  assert.equal(delivered, true);
  assert.equal((await agent.outbox.list(scope))[0]?.state, 'sent');
});

test('a Run sets a durable follow-up that wakes the same session after the Run ends', async () => {
  const store = new MemoryDocumentStore();
  const sessions: Array<{ kind: string; sessionId: string }> = [];
  const agent = new SuperAgent({
    store, instanceId: 'host-a', scopes: [scope],
    definition: {
      instructions: () => 'x',
      runtime: () => ({ async run(input) {
        sessions.push({ kind: input.event.kind, sessionId: input.sessionId });
        if (input.event.kind === 'message') {
          await input.followUp({ dueAt: Date.now() + 5, payload: { instruction: 'check reply' }, scheduleId: 'check' });
        }
        return { state: 'completed' as const };
      } }),
    },
  });
  await agent.submit(scope, event('f1'));
  await agent.drain(scope);
  await new Promise(resolve => setTimeout(resolve, 15));
  await agent.tick();
  assert.equal(sessions.length, 2);
  assert.equal(sessions[1]!.kind, 'timer.due');
  assert.equal(sessions[1]!.sessionId, sessions[0]!.sessionId);
  assert.equal((await agent.events.list(scope)).length, 0);
});
