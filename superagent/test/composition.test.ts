import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  SuperAgent, type AgentDefinition, type OutboxMessage, type RuntimeInput, type RuntimeOutcome,
  type Scope, type SendResult,
} from '../src/index.js';
import { MemoryDocumentStore } from '../src/testing.js';

/**
 * Cross-component composition on the real public facade. These are deterministic integration
 * tests with a scripted runtime: they do not claim real-model coverage. The real-model cases stay
 * in scripts/anthropic-suite.ts.
 */

const scope: Scope = { module: 'compose', owner: 'owner', workRef: 'main' };
const other: Scope = { module: 'compose', owner: 'owner', workRef: 'other' };
const event = (id: string, payload: unknown = {}) =>
  ({ eventId: id, source: 'test', kind: 'message', occurredAt: 1_000, payload });
const definition = (run: (input: RuntimeInput) => Promise<RuntimeOutcome>, batch?: AgentDefinition['batch']): AgentDefinition =>
  ({ instructions: () => 'test', ...(batch ? { batch } : {}), runtime: () => ({ run }) });

class RecordingTransport {
  sends: OutboxMessage[] = [];
  failBodies = new Set<string>();
  unknownBodies = new Set<string>();
  delivered = new Set<string>();
  async send(message: OutboxMessage): Promise<SendResult> {
    this.sends.push(message);
    if (this.failBodies.delete(message.body)) return { status: 'failed', retryable: true, error: 'injected' };
    if (this.unknownBodies.delete(message.body)) {
      this.delivered.add(message.messageId);
      throw new Error('lost receipt');
    }
    this.delivered.add(message.messageId);
    return { status: 'sent', receipt: { messageId: message.messageId } };
  }
  async status(message: OutboxMessage): Promise<'sent' | 'failed' | 'unknown'> {
    return this.delivered.has(message.messageId) ? 'sent' : 'unknown';
  }
}

test('X01: outcome applies event, memory and outbox together; restart does not repeat a completed Run', async () => {
  let now = 1_000_000;
  const store = new MemoryDocumentStore();
  const transport = new RecordingTransport();
  const calls: string[] = [];
  const agent = new SuperAgent({ store, instanceId: 'x01', scopes: [scope], clock: () => now, outbox: transport,
    claimLeaseMs: 100, runLeaseMs: 100,
    definition: definition(async input => {
      calls.push(input.events.map(item => item.eventId).join(','));
      return { state: 'completed', reply: { recipient: 'owner', body: 'done-' + input.event.eventId },
        memory: [{ topic: 'result', text: 'fact-' + input.event.eventId }], summary: 'ok' };
    }) });
  await agent.submit(scope, event('e1'));
  await agent.drain(scope);
  await agent.dispatchOutbox(now);
  assert.equal((await agent.events.get(scope, 'e1'))?.state, 'done');
  assert.equal((await agent.memory.context(scope)).entries.length, 1);
  assert.deepEqual((await agent.outbox.list(scope)).map(message => message.state), ['sent']);
  assert.equal(transport.sends.length, 1);

  const restarted = new SuperAgent({ store, instanceId: 'x01b', scopes: [scope], clock: () => now, outbox: transport,
    claimLeaseMs: 100, runLeaseMs: 100, definition: definition(async input => {
      calls.push(input.events.map(item => item.eventId).join(','));
      return { state: 'completed', reply: { recipient: 'owner', body: 'done-' + input.event.eventId },
        memory: [{ topic: 'result', text: 'fact-' + input.event.eventId }] };
    }) });
  await restarted.drain(scope);
  assert.equal(calls.length, 1, 'the completed event was not rerun');
  assert.equal(transport.sends.length, 1);

  // A crash before apply leaves a claim; after the lease expires the event runs once.
  await restarted.submit(scope, event('e2'));
  const [abandoned] = await restarted.events.claim(scope, { instance: 'dead', leaseMs: 10 });
  assert.equal(abandoned!.state, 'claimed');
  now += 11;
  await restarted.drain(scope);
  assert.equal((await restarted.events.get(scope, 'e2'))?.state, 'done');
  assert.equal(calls.length, 2);
  assert.equal((await restarted.memory.context(scope)).entries.length, 2);
  await restarted.dispatchOutbox(now);
  assert.equal(transport.sends.length, 2, 'one external delivery per completed event');
});

test('X02: an answer resumes the original operation; a crash after the effect replays the receipt once', async () => {
  let now = 1_000_000;
  const store = new MemoryDocumentStore();
  const transport = new RecordingTransport();
  const applied = new Set<string>();
  const executions: string[] = [];
  let crash = false;
  let agent: SuperAgent;
  const run = async (input: RuntimeInput): Promise<RuntimeOutcome> => {
    if (input.event.kind === 'deferred.answer') {
      const waitId = String((input.event.payload as { waitId: string }).waitId);
      const wait = await agent.deferred.get(scope, waitId);
      const operationId = JSON.parse(wait!.operation!.params).operationId as string;
      executions.push(operationId);
      applied.add(operationId);
      if (crash) { crash = false; throw new Error('crash after effect'); }
      return { state: 'completed', reply: { recipient: 'owner', body: 'APPLIED' } };
    }
    if (input.event.eventId === 'ask') {
      return { state: 'deferred', question: 'Approve?', kind: 'approval', operation: {
        connector: 'demo', name: 'write', params: JSON.stringify({ path: 'x', operationId: 'op-1' }) } };
    }
    return { state: 'completed', reply: { recipient: 'owner', body: 'independent' } };
  };
  agent = new SuperAgent({ store, instanceId: 'x02', scopes: [scope], clock: () => now, outbox: transport,
    claimLeaseMs: 100, runLeaseMs: 100, definition: definition(run) });
  await agent.submit(scope, event('ask'));
  await agent.drain(scope);
  const wait = (await agent.deferred.list(scope, 'ask'))[0]!;
  assert.equal(wait.state, 'open');
  await agent.submit(scope, event('other'));
  await agent.drain(scope);
  assert.equal((await agent.events.get(scope, 'other'))?.state, 'done', 'unrelated work continued while waiting');

  const answered = await agent.answer(scope, wait.waitId, 'approve');
  assert.ok('eventId' in answered, 'a wait without a delivery resumes through its answer event');
  crash = true;
  await agent.drain(scope);
  assert.equal(applied.size, 1, 'the effect was applied once');
  assert.equal((await agent.events.get(scope, answered.eventId))?.state, 'retry', 'the crashed Run is retryable');
  now += 10_000;
  await agent.drain(scope);
  assert.equal(executions.length, 2, 'the continuation was attempted again');
  assert.equal(applied.size, 1, 'the same operation id did not repeat the effect');
  assert.equal((await agent.events.get(scope, answered.eventId))?.state, 'done');
  assert.equal((await agent.deferred.get(scope, wait.waitId))?.state, 'consumed');
});

test('X03: retry and unknown reconciliation use one messageId and report only real delivery', async () => {
  let now = 1_000_000;
  const store = new MemoryDocumentStore();
  const transport = new RecordingTransport();
  const agent = new SuperAgent({ store, instanceId: 'x03', scopes: [scope], clock: () => now, outbox: transport,
    outboxRetryDelayMs: 1_000,
    definition: definition(async input => ({ state: 'completed', reply: { recipient: 'owner', body: String(input.event.payload) } })) });
  transport.failBodies.add('NEW');
  await agent.submit(scope, event('r1', 'NEW'));
  await agent.drain(scope);
  await agent.dispatchOutbox(now);
  let message = (await agent.outbox.list(scope))[0]!;
  assert.notEqual(message.state, 'sent');
  assert.equal((await agent.memory.context(scope)).reported.length, 0);
  const failedId = message.messageId;
  now += 1_000;
  await agent.dispatchOutbox(now);
  message = (await agent.outbox.list(scope)).find(item => item.messageId === failedId)!;
  assert.equal(message.state, 'sent');
  assert.equal(transport.sends.filter(item => item.messageId === failedId).length, 2);
  assert.equal((await agent.memory.context(scope)).reported.filter(item => item.messageId === failedId).length, 1);

  transport.unknownBodies.add('LOST');
  await agent.submit(scope, event('r2', 'LOST'));
  await agent.drain(scope);
  await agent.tick(now);
  const unknown = (await agent.outbox.list(scope)).find(item => item.body === 'LOST')!;
  assert.equal(unknown.state, 'unconfirmed');
  assert.equal(transport.delivered.has(unknown.messageId), true, 'the external effect really happened');
  assert.equal((await agent.memory.context(scope)).reported.some(item => item.messageId === unknown.messageId), false);
  await agent.dispatchOutbox(now);
  assert.equal((await agent.outbox.list(scope)).find(item => item.messageId === unknown.messageId)?.state, 'sent');
  assert.equal(transport.sends.filter(item => item.messageId === unknown.messageId).length, 1, 'reconciliation did not resend');
  assert.equal((await agent.memory.context(scope)).reported.some(item => item.messageId === unknown.messageId), true);
});

test('X04: a busy scope rejects a second worker without side effects; another scope still advances', async () => {
  let now = 1_000_000;
  const store = new MemoryDocumentStore();
  const transport = new RecordingTransport();
  let entered!: () => void;
  const running = new Promise<void>(resolve => { entered = resolve; });
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  let longRuns = 0;
  const make = (id: string) => new SuperAgent({ store, instanceId: id, scopes: [scope, other], clock: () => now,
    outbox: transport, claimLeaseMs: 100, runLeaseMs: 100,
    definition: definition(async input => {
      if (input.event.eventId === 'long') { longRuns++; entered(); await gate; }
      return { state: 'completed', reply: { recipient: 'owner', body: 'done-' + input.event.eventId },
        memory: [{ topic: 'run', text: input.event.eventId }] };
    }) });
  const a = make('a');
  const b = make('b');
  await a.submit(scope, event('long'));
  const aRun = a.drain(scope);
  await running;
  const claimedByB = await b.drain(scope);
  assert.equal(claimedByB, 0, 'the busy scope produced no Run');
  assert.equal(longRuns, 1);
  assert.equal((await b.memory.context(scope)).entries.length, 0, 'the rejected worker wrote no memory');
  assert.equal((await b.outbox.list(scope)).length, 0, 'the rejected worker wrote no outbox');

  await b.submit(other, event('independent'));
  await b.drain(other);
  assert.equal((await b.events.get(other, 'independent'))?.state, 'done');
  release();
  await aRun;
  await a.drain(scope);
  assert.equal((await a.events.get(scope, 'long'))?.state, 'done');
  assert.deepEqual((await a.memory.context(scope)).entries.map(entry => entry.text), ['long']);
  assert.deepEqual((await a.memory.context(other)).entries.map(entry => entry.text), ['independent']);
});

test('X05: a mid-run event and a due timer survive the long Run and a restart without duplicate work', async () => {
  let now = 1_000_000;
  const store = new MemoryDocumentStore();
  const processed: string[] = [];
  let entered!: () => void;
  const running = new Promise<void>(resolve => { entered = resolve; });
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const run = async (input: RuntimeInput): Promise<RuntimeOutcome> => {
    for (const item of input.events) processed.push(item.eventId);
    if (input.events.some(item => item.eventId === 'long')) { entered(); await gate; }
    return { state: 'completed' };
  };
  const batch: AgentDefinition['batch'] = (_scope, events) => {
    const messages = events.filter(item => item.kind === 'message');
    const rest = events.filter(item => item.kind !== 'message').map(item => [item]);
    return [...(messages.length ? [messages] : []), ...rest];
  };
  const a = new SuperAgent({ store, instanceId: 'x05a', scopes: [scope], clock: () => now,
    claimLeaseMs: 100, runLeaseMs: 100, definition: definition(run, batch) });
  await a.schedule(scope, { scheduleId: 'tick', dueAt: now, payload: { note: 'timer' } });
  await a.submit(scope, event('long'));
  const ticking = a.tick(now);
  await running;
  await a.submit(scope, event('mid'));
  release();
  await ticking;
  await a.tick(now);
  for (const id of ['long', 'mid', 'timer:tick:' + now]) {
    const receipt = await a.events.get(scope, id);
    assert.equal(receipt?.state, 'done', id + ' completed once');
    const runs = await a.runs.list(scope);
    assert.ok(runs.some(run => run.runId === receipt?.ack?.runId && run.state === 'completed'));
  }
  assert.equal(processed.filter(id => id === 'long').length, 1);
  assert.equal(processed.filter(id => id === 'mid').length, 1);
  assert.equal(processed.filter(id => id === 'timer:tick:' + now).length, 1);

  const b = new SuperAgent({ store, instanceId: 'x05b', scopes: [scope], clock: () => now,
    claimLeaseMs: 100, runLeaseMs: 100, definition: definition(run, batch) });
  await b.tick(now);
  assert.equal(processed.length, 3, 'a restarted worker found no pending work');
});

test('X06: follow-up inherits the session, a new session reads scope memory, and another scope stays empty', async () => {
  let now = 1_000_000;
  const store = new MemoryDocumentStore();
  const sessions: Record<string, string> = {};
  let agent: SuperAgent;
  const run = async (input: RuntimeInput): Promise<RuntimeOutcome> => {
    sessions[input.event.eventId] = input.sessionId;
    if (input.event.eventId === 'first') {
      await agent.memory.remember(scope, { topic: 'issue', text: 'pointer: ISSUE-1' },
        { sessionId: input.sessionId, runId: input.runId, messageId: input.event.eventId });
      await agent.memory.progress(scope, 'job', { sessionId: input.sessionId, runId: input.runId, summary: 'phase1' });
      await input.followUp({ scheduleId: 'check', dueAt: now + 10, payload: { instruction: 'check' } });
      return { state: 'completed' };
    }
    const note = await agent.memory.note(scope, (await agent.memory.brief(scope)).notes[0]!.id);
    const progress = await agent.memory.progressOf(scope, 'job');
    return { state: 'completed', reply: { recipient: 'owner', body: (note?.text ?? '') + '|' + (progress?.summary ?? '') } };
  };
  agent = new SuperAgent({ store, instanceId: 'x06', scopes: [scope], clock: () => now,
    definition: definition(run) });
  await agent.submit(scope, event('first'));
  await agent.drain(scope);
  now += 10;
  await agent.tick(now);
  assert.equal(sessions['timer:check:' + 1_000_010], sessions.first, 'the follow-up continued the original session');

  await agent.submit(scope, { ...event('second'), sessionId: 'new-session' });
  await agent.drain(scope);
  assert.equal(sessions.second, 'new-session');
  const reply = (await agent.outbox.list(scope)).at(-1)!.body;
  assert.match(reply, /pointer: ISSUE-1\|phase1/);
  assert.equal((await agent.memory.context(other)).entries.length, 0);
  assert.notEqual(sessions.second, sessions.first);
});

test('X07: onOutcome gets the live Run lease, so a business write it fences stops once the lease is lost', async () => {
  let now = 1_000_000;
  const checks: boolean[] = [];
  let agent: SuperAgent;
  agent = new SuperAgent({ store: new MemoryDocumentStore(), instanceId: 'x07', scopes: [scope], clock: () => now,
    claimLeaseMs: 100, runLeaseMs: 100, definition: {
      ...definition(async () => ({ state: 'completed' })),
      async onOutcome(target, _event, _outcome, lease) {
        checks.push(await agent.runs.assertLease(target, lease));
        now += 101;
        checks.push(await agent.runs.assertLease(target, lease));
      },
    } });
  await agent.submit(scope, event('e1'));
  await agent.drain(scope);
  assert.deepEqual(checks, [true, false]);
});

test('X08: a retry rule keeps a retryable failure until it succeeds and ends any other failure at once', async () => {
  const fail = (retryable?: boolean): RuntimeOutcome => ({ state: 'failed', error: 'down', ...(retryable === undefined ? {} : { retryable }) });
  /** The states of one event after each of ten drains, `step` ms apart. */
  const states = async (outcome: (run: number) => RuntimeOutcome, retry?: AgentDefinition['retry'], step = 60_000) => {
    let now = 1_000_000, run = 0;
    const agent = new SuperAgent({ store: new MemoryDocumentStore(), instanceId: 'x08', scopes: [scope], clock: () => now, logger: { error() {} },
      definition: { ...definition(async () => outcome(++run)), ...(retry ? { retry } : {}) } });
    await agent.submit(scope, event('e1'));
    const seen: string[] = [];
    for (let drain = 0; drain < 10; drain++, now += step) {
      await agent.drain(scope);
      seen.push((await agent.events.get(scope, 'e1'))!.state);
    }
    return { seen, run };
  };
  const minute = { delayMs: () => 60_000 };
  const after = (count: number, state: string, last: string) => Array.from({ length: 10 }, (_, i) => i < count ? state : last);

  assert.deepEqual(await states(run => run < 9 ? fail(true) : { state: 'completed' }, minute), { seen: after(8, 'retry', 'done'), run: 9 });
  assert.deepEqual(await states(() => { throw new Error('crash'); }, minute), { seen: after(10, 'retry', ''), run: 10 });
  const unconfigured: RuntimeOutcome = { state: 'completed', effects: [{ operationId: 'o', kind: 'k', target: 't', authorization: {} }] };
  assert.deepEqual(await states(() => unconfigured, minute), { seen: after(10, 'retry', ''), run: 10 }, 'an outcome that could not be stored');
  for (const retryable of [false, undefined]) {
    assert.deepEqual(await states(() => fail(retryable), minute), { seen: after(10, 'failed', ''), run: 1 });
  }
  assert.equal((await states(() => fail(true), { delayMs: attempts => attempts * 60_000 }, 60_000)).run, 4, 'at minutes 0, 1, 3 and 6');
  for (const retryable of [true, false, undefined]) {
    assert.deepEqual(await states(() => fail(retryable)), { seen: after(4, 'retry', 'failed'), run: 5 }, 'without a rule: five attempts');
  }
});

test('a secret in one learned fact does not lose the reply or the other facts', async () => {
  const store = new MemoryDocumentStore(), transport = new RecordingTransport();
  const agent = new SuperAgent({ store, instanceId: 'mixed-memory', scopes: [scope], outbox: transport,
    definition: definition(async () => ({
      state: 'completed', reply: { recipient: 'owner', body: 'done' },
      memory: [{ text: 'password=synthetic-value' }, { text: 'canary first' }], summary: '密码：synthetic-value',
    })) });
  await agent.submit(scope, event('mixed'));
  await agent.drain(scope);
  await agent.dispatchOutbox();
  assert.equal((await agent.events.get(scope, 'mixed'))?.state, 'done');
  assert.deepEqual(transport.sends.map(message => message.body), ['done']);
  assert.deepEqual((await agent.memory.context(scope)).entries.map(entry => entry.text), ['canary first']);
  for (const name of ['superagent-memory', 'superagent-memory-history']) {
    assert.doesNotMatch(JSON.stringify(store.snapshot(name)), /synthetic-value/);
  }
});
