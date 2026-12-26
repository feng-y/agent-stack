import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, test } from 'node:test';
import {
  SuperAgent, type AgentDefinition, type EffectExecutor, type EffectIntent, type EffectRecord, type RuntimeInput,
  type RuntimeOutcome, type Scope,
} from '../src/index.js';
import { SqliteDocumentStore } from '../src/adapters/sqlite.js';

const dir = mkdtempSync(join(tmpdir(), 'superagent-effects-'));
after(() => rmSync(dir, { recursive: true, force: true }));
let files = 0;
const dbPath = () => join(dir, `state-${++files}.db`);

const todoA: Scope = { module: 'hoopoe', owner: 'chief', workRef: 'todo-a' };
const todoB: Scope = { module: 'hoopoe', owner: 'chief', workRef: 'todo-b' };
const ledger: Scope = { module: 'ledger', owner: 'chief', workRef: 'todo-a' };
const observation = (id: string, state = 'blocked') =>
  ({ eventId: id, source: 'hc', kind: 'worker.' + state, occurredAt: 1_000, payload: { state } });
const intent = (operationId: string, extra: Partial<EffectIntent> = {}): EffectIntent =>
  ({ operationId, kind: 'worker.send', target: 't1', input: { text: 'continue' }, authorization: { grant: 'send' }, ...extra });

class Upstream {
  calls: string[] = [];
  landed = new Set<string>();
  apply(operationId: string) { this.calls.push(operationId); this.landed.add(operationId); }
}

type Knobs = { grant: boolean; hang?: 'before' | 'after'; status?: boolean; idempotent?: boolean; release?: Promise<void> };
function executor(upstream: Upstream, knobs: Knobs): EffectExecutor {
  return {
    idempotent: knobs.idempotent ?? false,
    authorize: () => knobs.grant ? 'allow' : 'deny',
    async execute(effect) {
      if (knobs.release) await knobs.release;
      if (knobs.hang === 'before') return new Promise<never>(() => {});
      upstream.apply(effect.operationId);
      if (knobs.hang === 'after') return new Promise<never>(() => {});
      return { status: 'confirmed', receipt: { at: effect.operationId } };
    },
    ...(knobs.status === false ? {} : {
      async status(effect: EffectRecord) {
        return upstream.landed.has(effect.operationId) ? { status: 'confirmed' as const, receipt: { probe: true } } : { status: 'absent' as const };
      },
    }),
  };
}

type Clock = { now: number };
function host(path: string, clock: Clock, run: (input: RuntimeInput) => Promise<RuntimeOutcome>, executors: Record<string, EffectExecutor>,
  scopes: Scope[] = [todoA, todoB]) {
  const store = new SqliteDocumentStore(path);
  const definition: AgentDefinition = { instructions: () => 'supervise', runtime: () => ({ run }), approve: () => 'allow' };
  const agent = new SuperAgent({ store, instanceId: 'host-' + clock.now, scopes, clock: () => clock.now, definition,
    effects: executors, claimLeaseMs: 1_000, runLeaseMs: 1_000, effectLeaseMs: 1_000, effectRetryDelayMs: 10 });
  return { agent, store };
}

const sendOnBlocked = async (input: RuntimeInput): Promise<RuntimeOutcome> => input.event.kind === 'worker.blocked'
  ? { state: 'completed', effects: [intent('op:' + input.scope.workRef + ':' + input.event.eventId)] }
  : { state: 'completed' };
const receipts = async (agent: SuperAgent, scope: Scope) => {
  const all: string[] = [];
  for (const record of (await agent.events.list(scope))) if (record.source === 'effect') all.push(record.kind);
  return all;
};

test('F1: a duplicate observation runs once and a re-run records the same operation once', async () => {
  const clock = { now: 1_000_000 };
  const upstream = new Upstream();
  const runs: string[] = [];
  const { agent, store } = host(dbPath(), clock, async input => { runs.push(input.event.eventId); return sendOnBlocked(input); },
    { 'worker.send': executor(upstream, { grant: true }) });
  assert.equal((await agent.submit(todoA, observation('hc:t1:111:blocked'))).duplicate, false);
  assert.equal((await agent.submit(todoA, observation('hc:t1:111:blocked'))).duplicate, true);
  await agent.drain(todoA);
  assert.deepEqual(runs, ['hc:t1:111:blocked']);
  assert.equal((await agent.effects.record(todoA, intent('op:todo-a:hc:t1:111:blocked'))).duplicate, true);
  await assert.rejects(agent.effects.record(todoA, intent('op:todo-a:hc:t1:111:blocked', { target: 't2' })), /effect_conflict/);
  await agent.dispatchEffects();
  assert.deepEqual(upstream.calls, ['op:todo-a:hc:t1:111:blocked']);
  assert.equal((await agent.effects.get(todoA, 'op:todo-a:hc:t1:111:blocked'))?.state, 'confirmed');
  assert.deepEqual(await receipts(agent, todoA), ['effect.confirmed']);
  store.close();
});

test('F2: crash after the external call, before the receipt, reconciles by status without a second call', async () => {
  const clock = { now: 1_000_000 };
  const path = dbPath();
  const upstream = new Upstream();
  const first = host(path, clock, sendOnBlocked, { 'worker.send': executor(upstream, { grant: true, hang: 'after' }) });
  await first.agent.submit(todoA, observation('obs-1'));
  await first.agent.drain(todoA);
  void first.agent.dispatchEffects();
  while (!upstream.calls.length) await new Promise(resolve => setTimeout(resolve, 5));
  clock.now += 10_000;
  const seen: string[] = [];
  const second = host(path, clock, async input => { seen.push(input.event.kind + ':' + input.sessionId); return { state: 'completed' }; },
    { 'worker.send': executor(upstream, { grant: true }) });
  await second.agent.dispatchEffects();
  const record = await second.agent.effects.get(todoA, 'op:todo-a:obs-1');
  assert.equal(record?.state, 'confirmed');
  assert.equal(record?.settledBy, 'status');
  assert.deepEqual(upstream.calls, ['op:todo-a:obs-1']);
  assert.deepEqual(await receipts(second.agent, todoA), ['effect.unknown', 'effect.confirmed']);
  await second.agent.drain(todoA);
  const sourceSession = record?.source?.sessionId;
  assert.deepEqual(seen, [`effect.unknown:${sourceSession}`, `effect.confirmed:${sourceSession}`]);
  second.store.close();
  first.store.close();
});

test('F3: crash before the external call retries once after status proves absence', async () => {
  const clock = { now: 1_000_000 };
  const path = dbPath();
  const upstream = new Upstream();
  const first = host(path, clock, sendOnBlocked, { 'worker.send': executor(upstream, { grant: true, hang: 'before' }) });
  await first.agent.submit(todoA, observation('obs-1'));
  await first.agent.drain(todoA);
  void first.agent.dispatchEffects();
  await new Promise(resolve => setTimeout(resolve, 50));
  clock.now += 10_000;
  const second = host(path, clock, sendOnBlocked, { 'worker.send': executor(upstream, { grant: true }) });
  await second.agent.dispatchEffects();
  assert.equal((await second.agent.effects.get(todoA, 'op:todo-a:obs-1'))?.state, 'pending');
  clock.now += 100;
  await second.agent.dispatchEffects();
  const record = await second.agent.effects.get(todoA, 'op:todo-a:obs-1');
  assert.equal(record?.state, 'confirmed');
  assert.equal(record?.attempts, 2);
  assert.deepEqual(upstream.calls, ['op:todo-a:obs-1']);
  second.store.close();
  first.store.close();
});

test('F4: approval executes once through an effect; a denied approval records nothing', async () => {
  const clock = { now: 1_000_000 };
  const upstream = new Upstream();
  const operation = { connector: 'hc', name: 'send', params: '{"target":"t1","text":"merge it"}' };
  const run = async (input: RuntimeInput): Promise<RuntimeOutcome> => {
    if (input.event.kind === 'deferred.answer') {
      const { waitId } = input.event.payload as { waitId: string };
      return { state: 'completed', effects: [intent('op:approved:' + waitId, { authorization: { waitId } })] };
    }
    return { state: 'deferred', question: 'Send merge instruction to t1?', operation };
  };
  const { agent, store } = host(dbPath(), clock, run, { 'worker.send': executor(upstream, { grant: true }) });
  await agent.submit(todoA, observation('ask-1'));
  await agent.submit(todoB, observation('ask-2'));
  await agent.drain();
  const [waitA] = await agent.deferred.list(todoA, 'ask-1');
  const [waitB] = await agent.deferred.list(todoB, 'ask-2');
  await agent.answer(todoA, waitA!.waitId, 'approve');
  await agent.answer(todoA, waitA!.waitId, 'approve');
  await agent.answer(todoB, waitB!.waitId, 'deny');
  await agent.drain();
  await agent.dispatchEffects();
  assert.deepEqual(upstream.calls, ['op:approved:' + waitA!.waitId]);
  assert.deepEqual((await agent.effects.list(todoB)).length, 0);
  assert.equal((await agent.events.get(todoB, 'deferred-answer:' + waitB!.waitId))?.state, 'failed');
  store.close();
});

test('F5: revocation after the intent is recorded settles denied without a call', async () => {
  const clock = { now: 1_000_000 };
  const upstream = new Upstream();
  const knobs = { grant: true };
  const { agent, store } = host(dbPath(), clock, sendOnBlocked, { 'worker.send': executor(upstream, knobs) });
  await agent.submit(todoA, observation('obs-1'));
  await agent.drain(todoA);
  knobs.grant = false;
  await agent.dispatchEffects();
  assert.equal((await agent.effects.get(todoA, 'op:todo-a:obs-1'))?.state, 'denied');
  assert.deepEqual(upstream.calls, []);
  assert.deepEqual(await receipts(agent, todoA), ['effect.denied']);
  store.close();
});

test('F6: unknown without status or idempotency is never resent; a person resolves it', async () => {
  const clock = { now: 1_000_000 };
  const path = dbPath();
  const upstream = new Upstream();
  const first = host(path, clock, sendOnBlocked, { 'worker.send': executor(upstream, { grant: true, hang: 'after', status: false }) });
  await first.agent.submit(todoA, observation('obs-1'));
  await first.agent.drain(todoA);
  void first.agent.dispatchEffects();
  while (!upstream.calls.length) await new Promise(resolve => setTimeout(resolve, 5));
  clock.now += 10_000;
  const second = host(path, clock, sendOnBlocked, { 'worker.send': executor(upstream, { grant: true, status: false }) });
  for (let pass = 0; pass < 3; pass++) { await second.agent.dispatchEffects(); clock.now += 1_000; }
  assert.equal((await second.agent.effects.get(todoA, 'op:todo-a:obs-1'))?.state, 'unknown');
  assert.equal(upstream.calls.length, 1);
  await assert.rejects(second.agent.resolveEffect(todoA, 'op:todo-a:obs-1', 'confirmed', ''), /effect_evidence_required/);
  const resolved = await second.agent.resolveEffect(todoA, 'op:todo-a:obs-1', 'confirmed', 'worker screen shows the instruction');
  assert.equal(resolved?.settledBy, 'person');
  assert.equal(resolved?.personEvidence, 'worker screen shows the instruction');
  const confirmed = (await second.agent.events.list(todoA)).find(event => event.kind === 'effect.confirmed');
  assert.equal((confirmed?.payload as Record<string, unknown>).personEvidence, 'worker screen shows the instruction');
  assert.deepEqual(await receipts(second.agent, todoA), ['effect.unknown', 'effect.confirmed']);
  second.store.close();
  first.store.close();
});

test('F6b: a person proves a native call absent and the effect stays failed with its evidence', async () => {
  const clock = { now: 1_000_000 };
  const path = dbPath();
  const upstream = new Upstream();
  const first = host(path, clock, sendOnBlocked, { 'worker.send': executor(upstream, { grant: true, hang: 'after', status: false }) });
  await first.agent.submit(todoA, observation('obs-1'));
  await first.agent.drain(todoA);
  void first.agent.dispatchEffects();
  while (!upstream.calls.length) await new Promise(resolve => setTimeout(resolve, 5));
  clock.now += 10_000;
  const second = host(path, clock, sendOnBlocked, { 'worker.send': executor(upstream, { grant: true, status: false }) });
  for (let pass = 0; pass < 3; pass++) { await second.agent.dispatchEffects(); clock.now += 1_000; }
  assert.equal((await second.agent.effects.get(todoA, 'op:todo-a:obs-1'))?.state, 'unknown');
  const resolved = await second.agent.resolveEffect(todoA, 'op:todo-a:obs-1', 'absent', 'worker transcript has no such instruction');
  assert.deepEqual([resolved?.state, resolved?.settledBy, resolved?.personEvidence, upstream.calls.length],
    ['failed', 'person', 'worker transcript has no such instruction', 1], 'person absent is final and never resends');
  await second.agent.dispatchEffects();
  assert.equal(upstream.calls.length, 1);
  const receipt = (await second.agent.events.list(todoA)).find(event => event.kind === 'effect.failed');
  const payload = receipt?.payload as Record<string, unknown>;
  assert.deepEqual([payload.operationId, payload.state, payload.settledBy, payload.personEvidence, payload.attempts],
    ['op:todo-a:obs-1', 'failed', 'person', 'worker transcript has no such instruction', resolved?.attempts]);
  second.store.close();
  first.store.close();
});

test('F6c: the reason of an absent status is kept on the effect and wakes the Run with it', async () => {
  const clock = { now: 1_000_000 };
  const once = async (input: RuntimeInput): Promise<RuntimeOutcome> => input.event.kind === 'worker.blocked'
    ? { state: 'completed', effects: [{ ...intent('op:refused'), maxAttempts: 1 }] } : { state: 'completed' };
  const { agent, store } = host(dbPath(), clock, once, { 'worker.send': { idempotent: false, authorize: () => 'allow',
    execute: async () => { throw new Error('receipt lost'); }, status: async () => ({ status: 'absent', error: 'the receiver refused it: read only' }) } });
  await agent.submit(todoA, observation('obs-1'));
  await agent.drain(todoA);
  for (let pass = 0; pass < 2; pass++) { await agent.dispatchEffects(); clock.now += 1_000; }
  const settled = await agent.effects.get(todoA, 'op:refused');
  assert.deepEqual([settled?.state, settled?.settledBy, settled?.error], ['failed', 'status', 'the receiver refused it: read only']);
  const receipt = (await agent.events.list(todoA)).find(event => event.kind === 'effect.failed');
  assert.equal((receipt?.payload as Record<string, unknown>).error, 'the receiver refused it: read only');
  store.close();
});

test('uncertain: an idempotent retry that is then denied stays unknown, never denied', async () => {
  const clock = { now: 1_000_000 };
  const path = dbPath();
  const upstream = new Upstream();
  const first = host(path, clock, sendOnBlocked, { 'worker.send': executor(upstream, { grant: true, hang: 'after', status: false, idempotent: true }) });
  await first.agent.submit(todoA, observation('obs-1'));
  await first.agent.drain(todoA);
  void first.agent.dispatchEffects();
  while (!upstream.calls.length) await new Promise(resolve => setTimeout(resolve, 5));
  clock.now += 10_000;
  const second = host(path, clock, sendOnBlocked, { 'worker.send': executor(upstream, { grant: false, status: false, idempotent: true }) });
  const states: string[] = [];
  for (let pass = 0; pass < 4; pass++) {
    await second.agent.dispatchEffects();
    states.push((await second.agent.effects.get(todoA, 'op:todo-a:obs-1'))!.state);
  }
  const record = await second.agent.effects.get(todoA, 'op:todo-a:obs-1');
  assert.deepEqual(states, ['pending', 'pending', 'unknown', 'unknown']);
  assert.equal(record?.attempts, 3);
  assert.equal(record?.uncertain, true);
  assert.deepEqual(upstream.calls, ['op:todo-a:obs-1']);
  second.store.close();
  first.store.close();
});

test('F7: a waiting, unknown or failing scope does not hold another scope', async () => {
  const clock = { now: 1_000_000 };
  const upstream = new Upstream();
  let releaseA!: () => void;
  const holdA = new Promise<void>(resolve => { releaseA = resolve; });
  const slow = executor(upstream, { grant: true, release: holdA });
  const fast = executor(upstream, { grant: true });
  const route: EffectExecutor = {
    idempotent: false, authorize: () => 'allow',
    execute: (effect, signal) => (effect.scope.workRef === 'todo-a' ? slow : fast).execute(effect, signal),
    status: effect => (effect.scope.workRef === 'todo-a' ? slow : fast).status!(effect),
  };
  let releaseRun!: () => void;
  const holdRun = new Promise<void>(resolve => { releaseRun = resolve; });
  const { agent, store } = host(dbPath(), clock, async input => {
    if (input.event.kind === 'worker.done' && input.scope.workRef === 'todo-a') await holdRun;
    return sendOnBlocked(input);
  }, { 'worker.send': route });
  await agent.submit(todoA, observation('a-1'));
  await agent.submit(todoB, observation('b-1'));
  await agent.drain();
  const effectsPass = agent.dispatchEffects();
  await agent.submit(todoA, observation('a-2', 'done'));
  await agent.submit(todoB, observation('b-2', 'done'));
  const runPass = agent.tick();
  await new Promise(resolve => setTimeout(resolve, 300));
  assert.equal((await agent.effects.get(todoB, 'op:todo-b:b-1'))?.state, 'confirmed');
  assert.equal((await agent.effects.get(todoA, 'op:todo-a:a-1'))?.state, 'claimed');
  assert.equal((await agent.events.get(todoB, 'b-2'))?.state, 'done');
  assert.equal((await agent.events.get(todoA, 'a-2'))?.state, 'claimed');
  releaseA();
  releaseRun();
  await Promise.all([effectsPass, runPass]);
  assert.deepEqual(upstream.calls.sort(), ['op:todo-a:a-1', 'op:todo-b:b-1']);
  assert.equal((await agent.events.get(todoB, 'effect:op:todo-b:b-1:1:confirmed'))?.kind, 'effect.confirmed');
  store.close();
});

test('F9: another module neither sees nor resolves Hoopoe effects', async () => {
  const clock = { now: 1_000_000 };
  const upstream = new Upstream();
  const { agent, store } = host(dbPath(), clock, sendOnBlocked,
    { 'worker.send': executor(upstream, { grant: true, hang: 'after', status: false }) }, [todoA, ledger]);
  await agent.submit(todoA, observation('obs-1'));
  await agent.drain(todoA);
  assert.equal((await agent.effects.list(ledger)).length, 0);
  assert.equal(await agent.effects.get(ledger, 'op:todo-a:obs-1'), undefined);
  await assert.rejects(agent.resolveEffect(ledger, 'op:todo-a:obs-1', 'confirmed', 'forged'), /effect_not_found/);
  assert.equal((await agent.effects.get(todoA, 'op:todo-a:obs-1'))?.state, 'pending');
  store.close();
});

test('F10: a settled effect wakes the next Run after its receipt commits', async () => {
  const clock = { now: 1_000_000 };
  const upstream = new Upstream();
  const runs: string[] = [];
  const errors: unknown[] = [];
  const store = new SqliteDocumentStore(dbPath());
  const definition: AgentDefinition = { instructions: () => 'supervise', approve: () => 'allow',
    runtime: () => ({ run: async input => { runs.push(input.event.eventId); return sendOnBlocked(input); } }) };
  const agent = new SuperAgent({ store, instanceId: 'host-wake', scopes: [todoA, todoB], clock: () => clock.now, definition,
    effects: { 'worker.send': executor(upstream, { grant: true }) }, logger: { error: (...args: unknown[]) => errors.push(args) } });
  agent.start();
  await agent.submit(todoA, observation('obs-1'));
  for (let wait = 0; wait < 50 && !(await agent.effects.list(todoA)).length; wait++) await new Promise(resolve => setTimeout(resolve, 20));
  await agent.dispatchEffects();
  for (let wait = 0; wait < 50 && runs.length < 2; wait++) await new Promise(resolve => setTimeout(resolve, 20));
  await agent.stop();
  assert.deepEqual(errors, []);
  assert.deepEqual(runs, ['obs-1', 'effect:op:todo-a:obs-1:1:confirmed']);
  store.close();
});

test('F11: a paused admission returns the attempt, even the last one, and runs once after resume', async () => {
  const clock = { now: 1_000_000 };
  const upstream = new Upstream();
  let gate: 'defer' | 'call-defer' | 'open' = 'defer';
  const paused: EffectExecutor = {
    idempotent: false,
    authorize: () => gate === 'defer' ? 'defer' : 'allow',
    async execute(effect) {
      if (gate === 'call-defer') return { status: 'deferred' };
      upstream.apply(effect.operationId);
      return { status: 'confirmed' };
    },
  };
  const { agent, store } = host(dbPath(), clock, sendOnBlocked, { 'worker.send': paused });
  await agent.effects.record(todoA, intent('op-pause', { maxAttempts: 1 }));
  for (const step of ['defer', 'defer', 'call-defer', 'call-defer'] as const) {
    gate = step;
    await agent.dispatchEffects();
    clock.now += 1_000;
  }
  const held = await agent.effects.get(todoA, 'op-pause');
  assert.deepEqual([held?.state, held?.attempts, upstream.calls.length], ['pending', 0, 0]);
  assert.deepEqual(await receipts(agent, todoA), []);
  gate = 'open';
  await agent.dispatchEffects();
  const done = await agent.effects.get(todoA, 'op-pause');
  assert.deepEqual([done?.state, done?.attempts, upstream.calls], ['confirmed', 1, ['op-pause']]);
  store.close();
});

test('F12: effect scopes drain effects while Run scopes are paused', async () => {
  const clock = { now: 1_000_000 };
  const upstream = new Upstream();
  const store = new SqliteDocumentStore(dbPath());
  const definition: AgentDefinition = { instructions: () => 'supervise', runtime: () => ({ run: sendOnBlocked }), approve: () => 'allow' };
  const agent = new SuperAgent({ store, instanceId: 'host-scopes', scopes: [], effectScopes: async () => [todoA], clock: () => clock.now,
    definition, effects: { 'worker.send': executor(upstream, { grant: true }) } });
  await agent.effects.record(todoA, intent('op-a'));
  await agent.effects.record(todoB, intent('op-b'));
  await agent.dispatchEffects();
  assert.deepEqual(upstream.calls, ['op-a']);
  assert.deepEqual(await receipts(agent, todoA), ['effect.confirmed']);
  assert.equal(await agent.drain(), 0);
  store.close();
});

test('F13: each effect gets its own lease, so one that outlives the lease does not expire the next', async () => {
  const clock = { now: 1_000_000 };
  const calls: string[] = [];
  const { agent, store } = host(dbPath(), clock, async () => ({ state: 'completed', effects: [intent('slow'), intent('next')] }), {
    'worker.send': {
      idempotent: false,
      authorize: () => 'allow',
      async execute(effect) {
        calls.push(effect.operationId);
        clock.now += effect.operationId === 'slow' ? 5_000 : 1;
        return { status: 'confirmed' };
      },
      status: async () => ({ status: 'unknown' }),
    },
  }, [todoA]);
  await agent.submit(todoA, observation('hc:t1:113:blocked'));
  await agent.drain(todoA);
  await agent.dispatchEffects();
  assert.deepEqual(calls, ['slow', 'next']);
  assert.deepEqual((await agent.effects.list(todoA)).map(effect => [effect.operationId, effect.state]), [['slow', 'unknown'], ['next', 'confirmed']]);
  store.close();
});
