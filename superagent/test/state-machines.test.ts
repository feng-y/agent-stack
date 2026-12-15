import assert from 'node:assert/strict';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import {
  DeferredCoordinator, DeferredRequests, EventLog, MemoryStore, OutboxDispatcher, OutboxStore, RunHost, SuperAgent,
  TimerStore, operationDigest, type AgentDefinition, type OutboxMessage, type Scope, type SendResult,
} from '../src/index.js';
import { SqliteDocumentStore } from '../src/adapters/sqlite.js';
import { MemoryDocumentStore } from '../src/testing.js';

/**
 * Explicit state-transition contracts. These complement store-contract and p0 tests; they do not
 * repeat the shared Store Access contract. Each assertion is an externally observable record.
 */

const scope: Scope = { module: 'state-bot', owner: 'owner-a', workRef: 'work-1' };
const other: Scope = { module: 'state-bot', owner: 'owner-a', workRef: 'work-2' };
const event = (id: string, payload: unknown = { text: 'hi' }) =>
  ({ eventId: id, source: 'test', kind: 'message', occurredAt: 1_000, payload });

test('EventLog: release returns to pending, terminal states leave the index, retry waits for its due time', async () => {
  let now = 1_000_000;
  const log = new EventLog(new MemoryDocumentStore(), () => now);
  await log.submit(scope, event('e1'));
  const [first] = await log.claim(scope, { instance: 'h', leaseMs: 10 });
  assert.equal(first!.state, 'claimed');
  assert.equal(await log.release(scope, 'e1', 'wrong'), false);
  assert.equal(await log.release(scope, 'e1', first!.claim.id), true);
  assert.equal((await log.get(scope, 'e1'))?.state, 'pending');
  const [second] = await log.claim(scope, { instance: 'h', leaseMs: 10 });
  assert.equal(second!.attempts, 2);
  const retry = await log.ack(scope, 'e1', second!.claim.id, 'failed', { maxAttempts: 3, retryDelayMs: 100 });
  assert.equal(retry.state, 'retry');
  assert.equal(await log.pending(scope), 1);
  assert.equal((await log.claim(scope, { instance: 'h' })).length, 0, 'retry is not claimable before nextAttemptAt');
  now += 200;
  const [third] = await log.claim(scope, { instance: 'h', leaseMs: 10 });
  assert.equal(third!.attempts, 3);
  assert.equal((await log.ack(scope, 'e1', third!.claim.id, 'failed', { maxAttempts: 3 })).state, 'failed');
  assert.equal((await log.get(scope, 'e1'))?.state, 'failed');
  assert.equal(await log.pending(scope), 0);
  assert.equal((await log.list(scope)).length, 0, 'the terminal event left the runnable index');
});

test('EventLog: a deferred ack is terminal for the inbox and does not count as a failure', async () => {
  const log = new EventLog(new MemoryDocumentStore(), () => 1_000_000);
  await log.submit(scope, event('e2'));
  const [claim] = await log.claim(scope, { instance: 'h' });
  const record = await log.ack(scope, 'e2', claim!.claim.id, 'deferred', { detail: 'wait-1' });
  assert.equal(record.state, 'deferred');
  assert.equal(record.ack?.detail, 'wait-1');
  assert.equal(record.attempts, 1);
  assert.equal(await log.pending(scope), 0);
});

test('TimerStore: repeated scans deliver one occurrence, pause survives a restart, cancel is final', async () => {
  let now = 1_000_000;
  const store = new MemoryDocumentStore();
  const timers = new TimerStore(store, () => now);
  await timers.put(scope, { scheduleId: 'once', dueAt: now, payload: { n: 1 } });
  const events = new EventLog(store, () => now);
  assert.equal((await timers.deliverDue(scope, events, now)).length, 1);
  assert.equal((await timers.deliverDue(scope, events, now)).length, 0, 'the same occurrence is not delivered twice');
  assert.equal((await events.get(scope, 'timer:once:' + now))?.state, 'pending');

  await timers.put(scope, { scheduleId: 'paused', dueAt: now, payload: {} });
  await timers.pause(scope, 'paused');
  assert.equal((await timers.deliverDue(scope, events, now)).length, 0);
  const restarted = new TimerStore(store, () => now);
  assert.equal((await restarted.list(scope)).paused?.paused, true, 'pause is durable');
  await restarted.resume(scope, 'paused');
  assert.equal((await restarted.deliverDue(scope, events, now)).length, 1);

  await restarted.put(scope, { scheduleId: 'gone', dueAt: now + 10, payload: {} });
  assert.equal(await restarted.cancel(scope, 'gone'), true);
  now += 20;
  assert.equal((await restarted.deliverDue(scope, events, now)).length, 0);
  assert.equal(await restarted.cancel(scope, 'gone'), false);
});

test('RunHost: extend, expiry, recovery keeps the session, and an old lease cannot release or extend', async () => {
  let now = 1_000_000;
  const store = new MemoryDocumentStore();
  const host = new RunHost(store, () => now, 100);
  const first = await host.admit(scope, event('r1'));
  await assert.rejects(host.admit(scope, event('r2')), { code: 'run_busy' });
  assert.equal(await host.extend(scope, first), true);
  now += 101;
  assert.equal(await host.extend(scope, first), false, 'an expired lease cannot be extended');
  const recovered = await host.recover(scope);
  assert(recovered && recovered.runId === first.runId && recovered.sessionId === first.sessionId);
  await assert.rejects(host.release(scope, first, 'completed'), { code: 'run_claim_lost' });
  await host.release(scope, recovered!, 'deferred', 'answer:pending');
  const next = await host.admit(scope, event('r2'));
  assert.notEqual(next.runId, first.runId);
  const independent = await host.admit(other, event('r3'));
  assert(independent.runId);
  assert.notEqual(independent.runId, next.runId, 'a different scope admits independently');
});

test('DeferredRequests: input and approval transitions, duplicate answers and invalidation', async () => {
  const waits = new DeferredRequests(new MemoryDocumentStore());
  const waitId = '33333333-3333-4333-8333-333333333333';
  const ref = { owner: 'owner', workRefPrefix: 'scope' };
  await waits.open(ref, { waitId, workRef: 'scope', sourceRunId: 'run', kind: 'input', recipientRole: 'owner',
    question: 'Pick', targetRevision: 1, ask: { options: [{ id: 'a', label: 'A' }] } });
  const answer = { waitId, role: 'owner', text: 'A', optionId: 'a', answerMessageId: 'deferred-answer:' + waitId };
  assert.equal((await waits.answer(ref, answer)).state, 'answered');
  assert.equal((await waits.answer(ref, answer)).duplicate, true);
  await assert.rejects(waits.answer(ref, { waitId, role: 'owner', text: 'B' }), { code: 'deferred_already_answered' });
  assert.equal(await waits.consumeInput(ref, waitId, 'deferred-answer:' + waitId), true);
  assert.equal((await waits.read(ref, waitId))?.state, 'consumed');
  assert.equal(await waits.consumeInput(ref, waitId, 'deferred-answer:' + waitId), true, 'retry is idempotent');

  const approvalId = '44444444-4444-4444-8444-444444444444';
  const operation = { connector: 'demo', name: 'send', params: '{}' };
  await waits.open(ref, { waitId: approvalId, workRef: 'scope', sourceRunId: 'run', kind: 'approval', recipientRole: 'owner',
    question: 'Send?', targetRevision: 1, operation, operationDigest: operationDigest(operation) });
  assert.equal((await waits.answer(ref, { waitId: approvalId, role: 'owner', text: 'deny' })).state, 'denied');
  assert.equal(await waits.consume(ref, approvalId, operation), false, 'a denied approval cannot be consumed');
  await assert.rejects(waits.answer(ref, { waitId: approvalId, role: 'owner', text: 'approve' }), { code: 'deferred_already_answered' });

  const inputId = '55555555-5555-4555-8555-555555555555';
  await waits.open(ref, { waitId: inputId, workRef: 'scope', sourceRunId: 'run', kind: 'input', recipientRole: 'owner',
    question: 'Next?', targetRevision: 1 });
  await waits.invalidate(ref, 'scope', 'replaced', undefined, true);
  assert.equal((await waits.read(ref, inputId))?.state, 'invalidated');
  await assert.rejects(waits.answer(ref, { waitId: inputId, role: 'owner', text: 'x' }), { code: 'deferred_request_closed' });
});

test('DeferredCoordinator: approval recheck denies and invalidates before consume', async () => {
  const waits = new DeferredRequests(new MemoryDocumentStore());
  const coordinator = new DeferredCoordinator(waits, () => 1_000);
  const operation = { connector: 'demo', name: 'write', params: '{"path":"x"}' };
  const waitId = await coordinator.open(scope, { runId: 'run', eventId: 'e', question: 'Write?', kind: 'approval', operation });
  await coordinator.answer(scope, waitId, 'approve');
  await assert.rejects(coordinator.recheck(scope, waitId, async () => 'deny'), { code: 'deferred_permission_denied' });
  assert.equal((await coordinator.get(scope, waitId))?.state, 'invalidated');
  assert.equal(await coordinator.consume(scope, waitId, operation), false);
});

test('MemoryStore: instructions, source dedupe, scope isolation, detail-on-demand and reported replacement', async () => {
  const memory = new MemoryStore(new MemoryDocumentStore(), () => 1_000);
  await memory.setInstructions(scope, ['Always be terse']);
  const source = { sessionId: 's', runId: 'r', messageId: 'm1' };
  const first = await memory.remember(scope, { topic: 'role', text: 'on-call' }, source);
  assert.equal(first.duplicate, false);
  assert.equal((await memory.remember(scope, { topic: 'role', text: 'on-call' }, source)).duplicate, true);
  assert.equal((await memory.remember(scope, { topic: 'role', text: 'on-call' }, { ...source, messageId: 'm2' })).duplicate,
    false, 'a different source is a different observation');
  const brief = await memory.brief(scope);
  assert.equal(brief.instructions.length, 1);
  assert.equal(brief.notes.length, 2);
  assert.equal(JSON.stringify(brief.notes).includes('on-call'), false, 'the index carries no note text');
  assert.equal((await memory.note(scope, brief.notes[0]!.id))?.text, 'on-call');
  assert.equal((await memory.context(other)).entries.length, 0, 'memory is scope-isolated');

  await memory.recordReported(scope, { messageId: 'x', body: 'one' });
  await memory.recordReported(scope, { messageId: 'x', body: 'two' });
  const reported = (await memory.context(scope)).reported;
  assert.equal(reported.length, 1);
  assert.equal(reported[0]!.body, 'two');
  await memory.progress(scope, 'job', { runId: 'r', sessionId: 's', summary: 'half' });
  assert.equal((await memory.progressOf(scope, 'job'))?.summary, 'half');
});

test('OutboxStore: claim fencing, retry backoff, terminal no-op and unknown reconciliation', async () => {
  let now = 1_000_000;
  const outbox = new OutboxStore(new MemoryDocumentStore(), () => now);
  const message = { messageId: 'm1', recipient: 'owner', body: 'hello' };
  assert.equal((await outbox.enqueue(scope, message)).duplicate, false);
  assert.equal((await outbox.enqueue(scope, message)).duplicate, true);
  const [first] = await outbox.claim(scope, { instance: 'h', leaseMs: 10 });
  assert.equal(first!.state, 'claimed');
  now += 11;
  assert.deepEqual(await outbox.claim(scope, { instance: 'h', leaseMs: 10 }), [], 'an expired claim is not re-claimed');
  assert.equal((await outbox.list(scope)).find(item => item.messageId === 'm1')?.state, 'unconfirmed');
  assert.equal((await outbox.list(scope)).find(item => item.messageId === 'm1')?.attempts, 1);
  await assert.rejects(outbox.sent(scope, 'm1', first!.claim.id), { code: 'outbox_claim_lost' });
  assert.equal(await outbox.resolve(scope, 'm1', 'sent', { file: 'x' }), true);
  assert.equal((await outbox.claim(scope, { instance: 'h' })).length, 0, 'sent is terminal');

  await outbox.enqueue(scope, { messageId: 'm2', recipient: 'owner', body: 'retry' });
  const [retry] = await outbox.claim(scope, { instance: 'h', leaseMs: 10 });
  assert.equal(await outbox.failed(scope, 'm2', retry!.claim.id, true, 'again', 2, 5), 'pending');
  assert.equal((await outbox.claim(scope, { instance: 'h' })).length, 0, 'backoff is respected');
  now += 5;
  const [again] = await outbox.claim(scope, { instance: 'h', leaseMs: 10 });
  assert.equal(await outbox.failed(scope, 'm2', again!.claim.id, true, 'again', 2, 5), 'failed');
  assert.equal((await outbox.claim(scope, { instance: 'h' })).length, 0, 'maxAttempts makes it terminal');

  await outbox.enqueue(scope, { messageId: 'm3', recipient: 'owner', body: 'unknown' });
  const [unknown] = await outbox.claim(scope, { instance: 'h', leaseMs: 10 });
  await outbox.unconfirmed(scope, 'm3', unknown!.claim.id, 'lost receipt');
  assert.equal((await outbox.list(scope)).find(item => item.messageId === 'm3')?.state, 'unconfirmed');
  assert.equal(await outbox.resolve(scope, 'm3', 'sent', { file: 'x' }), true);
  assert.equal(await outbox.resolve(scope, 'm3', 'sent'), false, 'a resolved message is a no-op');
});

test('OutboxDispatcher: an expired claim becomes unconfirmed and is settled by status, never resent', async () => {
  const store = new SqliteDocumentStore(join(mkdtempSync(join(tmpdir(), 'superagent-state-')), 'state.db'));
  try {
    let now = 1_000_000;
    const outbox = new OutboxStore(store, () => now);
    await outbox.enqueue(scope, { messageId: 'expired', recipient: 'owner', body: 'once' });
    const [claimed] = await outbox.claim(scope, { instance: 'worker-1', leaseMs: 10 });
    assert.equal(claimed!.attempts, 1);
    // The first worker sent externally and died before committing the receipt.
    now += 11;
    let sends = 0;
    let statuses = 0;
    const dispatcher = new OutboxDispatcher({
      outbox, instance: 'worker-2', scopes: async () => [scope], clock: () => now,
      transport: {
        async send() { sends++; return { status: 'sent' }; },
        async status() { statuses++; return 'sent'; },
      },
    });
    await dispatcher.dispatch();
    assert.equal(sends, 0, 'an expired claim must not be sent again blindly');
    assert.equal((await outbox.list(scope))[0]!.state, 'unconfirmed');
    assert.equal((await outbox.list(scope))[0]!.attempts, 1);
    await dispatcher.reconcile();
    assert.equal(statuses, 1);
    assert.equal((await outbox.list(scope))[0]!.state, 'sent');
  } finally { store.close(); }
});

test('OutboxDispatcher: a send that outlives its lease records unknown and is settled once', async () => {
  const store = new SqliteDocumentStore(join(mkdtempSync(join(tmpdir(), 'superagent-state-')), 'state.db'));
  try {
    let now = 1_000_000;
    const outbox = new OutboxStore(store, () => now);
    await outbox.enqueue(scope, { messageId: 'late', recipient: 'owner', body: 'late' });
    let sends = 0;
    let statuses = 0;
    const dispatcher = new OutboxDispatcher({
      outbox, instance: 'worker', scopes: async () => [scope], clock: () => now,
      transport: {
        async send() { sends++; now += 60_001; return { status: 'sent' }; },
        async status() { statuses++; return 'sent'; },
      },
    });
    await dispatcher.dispatch();
    assert.equal(sends, 1);
    assert.equal((await outbox.list(scope))[0]!.state, 'unconfirmed', 'the late receipt is not committed under an expired claim');
    await dispatcher.reconcile();
    assert.equal(statuses, 1);
    assert.equal((await outbox.list(scope))[0]!.state, 'sent');
    assert.equal(sends, 1, 'reconciliation never sends again');
  } finally { store.close(); }
});

test('RunHost: an expired lease cannot release or settle work', async () => {
  const store = new SqliteDocumentStore(join(mkdtempSync(join(tmpdir(), 'superagent-state-')), 'state.db'));
  try {
    let now = 1_000_000;
    const host = new RunHost(store, () => now, 10);
    const lease = await host.admit(scope, event('expired'));
    now += 11;
    assert.equal(await host.assertLease(scope, lease), false);
    await assert.rejects(host.release(scope, lease, 'completed'), { code: 'run_claim_lost' });
    const recovered = await host.recover(scope);
    assert(recovered && recovered.runId === lease.runId);
    await assert.rejects(host.release(scope, lease, 'completed'), { code: 'run_claim_lost' });
    await host.release(scope, recovered!, 'completed');
    assert.equal((await host.list(scope))[0]!.state, 'completed');
  } finally { store.close(); }
});

test('OutboxDispatcher: receipt and report commit together and a failed report is recoverable', async () => {
  const store = new SqliteDocumentStore(join(mkdtempSync(join(tmpdir(), 'superagent-state-')), 'state.db'));
  try {
    let now = 1_000_000;
    let reportDown = true;
    let callbackAttempts = 0;
    const outbox = new OutboxStore(store, () => now);
    const memory = new MemoryStore(store, () => now);
    await outbox.enqueue(scope, { messageId: 'reported', recipient: 'owner', body: 'delivered' });
    const dispatcher = new OutboxDispatcher({
      outbox, instance: 'worker', scopes: async () => [scope], clock: () => now,
      transport: { async send() { return { status: 'sent' }; }, async status() { return 'sent'; } },
      onSent: async (target, message, db) => {
        callbackAttempts++;
        if (reportDown) throw new Error('report unavailable');
        await memory.recordReported(target, { messageId: message.messageId, body: message.body }, db);
      },
    });
    await dispatcher.dispatch();
    assert.equal(callbackAttempts, 1);
    assert.equal((await outbox.list(scope))[0]!.state, 'unconfirmed', 'the receipt rolled back with the report');
    assert.deepEqual((await memory.context(scope)).reported, []);
    reportDown = false;
    await dispatcher.reconcile();
    assert.equal(callbackAttempts, 2);
    assert.equal((await outbox.list(scope))[0]!.state, 'sent');
    assert.deepEqual((await memory.context(scope)).reported.map(item => item.messageId), ['reported']);
  } finally { store.close(); }
});

test('SuperAgent: stop waits for the in-flight Run; an idle tick makes no model call; restart keeps durable work', async () => {
  const store = new MemoryDocumentStore();
  let calls = 0;
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  let started!: () => void;
  const entered = new Promise<void>(resolve => { started = resolve; });
  const definition: AgentDefinition = {
    instructions: () => 'test',
    runtime: () => ({ async run() {
      calls++;
      started();
      await gate;
      return { state: 'completed', reply: { recipient: 'owner', body: 'ok' } };
    } }),
  };
  const transport = { async send(_message: OutboxMessage): Promise<SendResult> { return { status: 'sent' }; },
    async status(): Promise<'sent'> { return 'sent'; } };
  const agent = new SuperAgent({ store, instanceId: 'a', scopes: [scope], definition, outbox: transport,
    timerIntervalMs: 60_000, runIntervalMs: 60_000, outboxIntervalMs: 60_000 });
  agent.start();
  await agent.submit(scope, event('s1'));
  await entered;
  const stopping = agent.stop();
  release();
  await stopping;
  assert.equal(calls, 1);
  assert.equal((await agent.events.get(scope, 's1'))?.state, 'done');

  await agent.tick();
  assert.equal(calls, 1, 'an idle tick without work calls no model');
  await agent.submit(scope, event('s2'));
  const restarted = new SuperAgent({ store, instanceId: 'b', scopes: [scope], definition, outbox: transport });
  await restarted.drain(scope);
  assert.equal(calls, 2);
  assert.equal((await restarted.events.get(scope, 's2'))?.state, 'done');
});
