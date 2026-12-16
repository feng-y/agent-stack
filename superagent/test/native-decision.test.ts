import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, test } from 'node:test';
import {
  EffectDispatcher, SuperAgent, type AgentDefinition, type DeferredAnswer, type DeferredQuestion, type DeferredRequest, type EffectExecutor, type RuntimeInput, type RuntimeOutcome, type Scope,
} from '../src/index.js';
import { SqliteDocumentStore } from '../src/adapters/sqlite.js';
import {
  nativeDecisionExecutor, nativeOperation, nativeWait, nativeWaitId, type NativeDecision, type NativeInteractionPort, type NativeOutcome, type NativeReceipt,
  type NativeRequest, type NativeLookupReceipt,
} from '../src/adapters/native-interaction.js';

const dir = mkdtempSync(join(tmpdir(), 'superagent-native-'));
after(() => rmSync(dir, { recursive: true, force: true }));
let files = 0;
const repoA: Scope = { module: 'ci-bot', owner: 'team', workRef: 'repo-a' };
const repoB: Scope = { module: 'ci-bot', owner: 'team', workRef: 'repo-b' };
const request = (id: string, command = 'npm test'): NativeRequest =>
  ({ worker: 'agent-1', binding: 'session-1', request: id, call: 'call-' + id, tool: 'Bash', command });

class Port implements NativeInteractionPort {
  calls: Array<[string, NativeDecision]> = [];
  reply: (request: NativeRequest, decision: NativeDecision) => NativeReceipt =
    (request, decision) => ({ state: 'returned', request: request.request, outcome: decision === 'allow_once' ? 'ran' : 'rejected' });
  answered: Array<[string, DeferredAnswer[]]> = [];
  answerMatch = true;
  recorded?: NativeOutcome;
  async decide(request: NativeRequest, decision: NativeDecision) { this.calls.push([request.request, decision]); return this.reply(request, decision); }
  async answer(request: NativeRequest, answers: DeferredAnswer[]): Promise<NativeReceipt> {
    this.answered.push([request.request, answers]);
    return { state: 'returned', request: request.request, outcome: 'ran', answerMatch: this.answerMatch };
  }
  async outcome() { return this.recorded ?? null; }
}

function host(port: Port, run: (input: RuntimeInput) => Promise<RuntimeOutcome>, extra: Record<string, EffectExecutor> = {}, clock = Date.now,
  path = join(dir, `state-${++files}.db`)) {
  const store = new SqliteDocumentStore(path);
  const definition: AgentDefinition = { instructions: () => 'supervise', runtime: () => ({ run }) };
  const agent = new SuperAgent({ store, instanceId: 'ci', scopes: [repoA, repoB], definition, clock, effectRetryDelayMs: 10,
    effects: { 'native.permission': nativeDecisionExecutor(port), ...extra } });
  return { agent, store };
}

const waitsFor = (requests: Record<string, NativeRequest>) => Object.entries(requests).map(([waitId, native]) => ({
  waitId, question: 'Allow ' + native.command + '?', kind: 'approval' as const, operation: nativeOperation(native),
  delivery: { kind: 'native.permission', target: native.worker } }));

test('N1: one Run opens two native waits beside other work; each answer is delivered once and confirmed by the runtime outcome', async () => {
  const port = new Port();
  const [w1, w2] = [randomUUID(), randomUUID()];
  const notes: string[] = [];
  const run = async (input: RuntimeInput): Promise<RuntimeOutcome> => {
    if (input.scope.workRef === 'repo-b') return { state: 'completed', effects: [{ operationId: 'note:b', kind: 'note', target: 'b', authorization: {} }] };
    if (input.event.kind !== 'agent.blocked') return { state: 'completed' };
    return { state: 'completed', waits: waitsFor({ [w1]: request('r1'), [w2]: request('r2', 'npm run lint') }),
      effects: [{ operationId: 'note:a', kind: 'note', target: 'a', authorization: {} }] };
  };
  const note: EffectExecutor = { idempotent: true, authorize: () => 'allow', async execute(effect) { notes.push(effect.target); return { status: 'confirmed' }; } };
  const { agent, store } = host(port, run, { note });
  await agent.submit(repoA, { eventId: 'blocked-1', source: 'agent', kind: 'agent.blocked', occurredAt: 1, payload: {} });
  await agent.submit(repoB, { eventId: 'other-1', source: 'agent', kind: 'agent.progress', occurredAt: 1, payload: {} });
  await agent.drain();
  await agent.dispatchEffects();
  assert.equal((await agent.events.get(repoA, 'blocked-1'))?.state, 'done', 'the Run completed while its waits stay open');
  assert.equal((await agent.events.get(repoB, 'other-1'))?.state, 'done', 'another scope ran');
  assert.deepEqual(notes.sort(), ['a', 'b']);
  assert.deepEqual((await agent.deferred.list(repoA, 'blocked-1')).map(wait => wait.state), ['open', 'open']);
  assert.deepEqual(port.calls, [], 'nothing reaches the runtime before a person answers');

  assert.deepEqual(await agent.answer(repoA, w1, 'approve'), { operationId: 'deferred:' + w1 });
  await agent.answer(repoA, w1, 'approve');
  await agent.answer(repoA, w2, 'deny');
  await agent.dispatchEffects();
  await agent.dispatchEffects();
  assert.deepEqual(port.calls, [['r1', 'allow_once'], ['r2', 'deny']]);
  assert.deepEqual((await agent.effects.list(repoA)).filter(e => e.wait).map(e => [e.wait!.decision, e.state]),
    [['approve', 'confirmed'], ['deny', 'confirmed']]);
  assert.deepEqual((await agent.deferred.list(repoA, 'blocked-1')).map(wait => wait.state), ['consumed', 'denied']);
  assert.equal((await agent.events.get(repoA, 'effect:deferred:' + w1 + ':1:confirmed'))?.kind, 'effect.confirmed',
    'the settled delivery wakes the agent with its receipt');
  store.close();
});

test('N2: a revoke before delivery stops the key; after delivery it is too late; a foreign scope can do neither', async () => {
  const port = new Port();
  const [open, answered, delivered] = [randomUUID(), randomUUID(), randomUUID()];
  const run = async (input: RuntimeInput): Promise<RuntimeOutcome> => input.event.kind === 'agent.blocked'
    ? { state: 'completed', waits: waitsFor({ [open]: request('r1'), [answered]: request('r2'), [delivered]: request('r3') }) }
    : { state: 'completed' };
  const { agent, store } = host(port, run);
  await agent.submit(repoA, { eventId: 'blocked-1', source: 'agent', kind: 'agent.blocked', occurredAt: 1, payload: {} });
  await agent.drain();
  await assert.rejects(agent.deferred.revoke(repoB, open), { code: 'deferred_request_not_found' });
  await assert.rejects(agent.answer(repoB, open, 'approve'));
  assert.equal(await agent.deferred.revoke(repoA, open), 'invalidated');
  await assert.rejects(agent.answer(repoA, open, 'approve'), { code: 'deferred_request_closed' });
  await agent.answer(repoA, answered, 'approve');
  assert.equal(await agent.deferred.revoke(repoA, answered), 'invalidated');
  await agent.answer(repoA, delivered, 'approve');
  await agent.dispatchEffects();
  assert.equal(await agent.deferred.revoke(repoA, delivered), 'consumed');
  assert.deepEqual(port.calls, [['r3', 'allow_once']]);
  assert.equal((await agent.effects.get(repoA, 'deferred:' + answered))?.state, 'denied');
  store.close();
});

test('N3: only a port-proven refusal is absent; any unproven outcome stays unknown and is never sent again', async () => {
  const port = new Port();
  const ids = Array.from({ length: 5 }, () => randomUUID());
  const replies: Array<(r: NativeRequest) => NativeReceipt> = [
    () => ({ state: 'refused', reason: 'changed' }),
    r => ({ state: 'returned', request: r.request, outcome: 'aborted' }),
    r => ({ state: 'returned', request: r.request, outcome: null }),
    () => ({ state: 'returned', request: 'another', outcome: 'ran' }),
    () => { throw new Error('transport lost'); },
  ];
  const run = async (input: RuntimeInput): Promise<RuntimeOutcome> => input.event.kind === 'agent.blocked'
    ? { state: 'completed', waits: waitsFor(Object.fromEntries(ids.map((id, i) => [id, request('r' + i)]))) } : { state: 'completed' };
  const { agent, store } = host(port, run);
  await agent.submit(repoA, { eventId: 'blocked-1', source: 'agent', kind: 'agent.blocked', occurredAt: 1, payload: {} });
  await agent.drain();
  port.reply = r => replies[Number(r.request.slice(1))]!(r);
  for (const id of ids) await agent.answer(repoA, id, 'approve');
  for (let i = 0; i < 3; i++) await agent.dispatchEffects();
  assert.equal(port.calls.length, 5, 'one attempt each');
  const states = async () => Promise.all(ids.map(async id => (await agent.effects.get(repoA, 'deferred:' + id))?.state));
  assert.deepEqual(await states(), ['failed', 'unknown', 'unknown', 'unknown', 'unknown']);
  port.recorded = 'ran';
  await agent.dispatchEffects();
  assert.deepEqual(await states(), ['failed', 'confirmed', 'confirmed', 'confirmed', 'confirmed'], 'the runtime outcome settles them');
  assert.equal(port.calls.length, 5, 'settling read the outcome and sent nothing');
  store.close();
});

test('N4: a delivery bound to another operation than the wait was answered for is denied', async () => {
  const port = new Port();
  const id = randomUUID();
  const run = async (input: RuntimeInput): Promise<RuntimeOutcome> => input.event.kind === 'agent.blocked'
    ? { state: 'completed', waits: waitsFor({ [id]: request('r1') }) } : { state: 'completed' };
  const { agent, store } = host(port, run);
  await agent.submit(repoA, { eventId: 'blocked-1', source: 'agent', kind: 'agent.blocked', occurredAt: 1, payload: {} });
  await agent.drain();
  await agent.deferred.answer(repoA, id, 'approve');
  await agent.effects.record(repoA, { operationId: 'forged', kind: 'native.permission', target: 'agent-1', authorization: {},
    wait: { waitId: id, decision: 'approve', operation: nativeOperation(request('r1', 'rm -rf build')) } });
  await agent.dispatchEffects();
  assert.equal((await agent.effects.get(repoA, 'forged'))?.state, 'denied');
  assert.deepEqual(port.calls, []);
  store.close();
});

test('N5: the agent and the person name one wait per native prompt and scope', async () => {
  const port = new Port();
  const id = nativeWaitId(repoA, request('r1'));
  assert.equal(nativeWaitId(repoA, request('r1')), id);
  assert.notEqual(nativeWaitId(repoB, request('r1')), id);
  assert.notEqual(nativeWaitId(repoA, request('r2')), id);
  const run = async (input: RuntimeInput): Promise<RuntimeOutcome> => input.event.kind === 'agent.blocked'
    ? { state: 'completed', waits: waitsFor({ [id]: request('r1') }) } : { state: 'completed' };
  const { agent, store } = host(port, run);
  await agent.submit(repoA, { eventId: 'blocked-1', source: 'agent', kind: 'agent.blocked', occurredAt: 1, payload: {} });
  await agent.drain();
  assert.equal((await agent.deferred.get(repoA, id))?.state, 'open', 'the derived id is a valid wait id');
  store.close();
});

const questions: DeferredQuestion[] = [
  { id: 'q0', header: 'Store', text: 'Which store?', options: ['sqlite', 'mysql'], multiSelect: false, allowOther: true },
  { id: 'q1', header: 'Checks', text: 'Which checks?', options: ['lint', 'test', 'types'], multiSelect: true, allowOther: false },
];
const ask = (id: string): NativeRequest => ({ ...request(id), tool: 'question', command: JSON.stringify(questions) });

test('N6: a native question is a structured input wait; exactly the person\'s valid answers are delivered once', async () => {
  const port = new Port();
  const [first, revoked, unproven] = [ask('q-1'), ask('q-2'), ask('q-3')];
  const run = async (input: RuntimeInput): Promise<RuntimeOutcome> => input.event.kind === 'agent.blocked'
    ? { state: 'completed', waits: [first, revoked, unproven, request('r1')].map(native => nativeWait(repoA, native, 'native.permission')) }
    : { state: 'completed' };
  const { agent, store } = host(port, run);
  await agent.submit(repoA, { eventId: 'blocked-1', source: 'agent', kind: 'agent.blocked', occurredAt: 1, payload: {} });
  await agent.drain();
  const id = nativeWaitId(repoA, first);
  assert.deepEqual((await agent.deferred.list(repoA, 'blocked-1')).map(wait => [wait.kind, wait.ask?.questions?.length ?? 0]),
    [['input', 2], ['input', 2], ['input', 2], ['approval', 0]]);

  const valid: DeferredAnswer[] = [{ questionId: 'q0', picks: [], other: 'postgres' }, { questionId: 'q1', picks: [0, 2] }];
  for (const answers of [
    [valid[0]!],
    [valid[0]!, { questionId: 'q1', picks: [3] }],
    [{ questionId: 'q0', picks: [0, 1] }, valid[1]!],
    [valid[0]!, { questionId: 'q1', picks: [0], other: 'docs' }],
    [valid[0]!, { questionId: 'q1', picks: [] }],
  ] as DeferredAnswer[][]) {
    await assert.rejects(agent.answer(repoA, id, 'answer', { answers }), { code: 'invalid_deferred_answer' });
  }
  await assert.rejects(agent.answer(repoA, id, 'approve'), { code: 'invalid_deferred_answer' }, 'a question takes structured answers');
  assert.equal((await agent.effects.get(repoA, 'deferred:' + id)), undefined, 'a rejected answer records nothing');

  assert.deepEqual(await agent.answer(repoA, id, 'answer', { answers: valid }), { operationId: 'deferred:' + id });
  assert.deepEqual(await agent.answer(repoA, id, 'answer', { answers: valid }), { operationId: 'deferred:' + id }, 'a repeat is the same answer');
  await assert.rejects(agent.answer(repoA, id, 'answer', { answers: [{ questionId: 'q0', picks: [0] }, valid[1]!] }),
    { code: 'deferred_already_answered' });
  await agent.answer(repoA, nativeWaitId(repoA, revoked), 'answer', { answers: valid });
  assert.equal(await agent.deferred.revoke(repoA, nativeWaitId(repoA, revoked)), 'invalidated');
  await agent.dispatchEffects();
  assert.deepEqual(port.answered, [['q-1', valid]], 'one delivery of exactly the person\'s answers; the revoked one sent nothing');
  assert.equal((await agent.effects.get(repoA, 'deferred:' + id))?.state, 'confirmed');
  assert.equal((await agent.deferred.get(repoA, id))?.state, 'consumed');
  assert.equal((await agent.effects.get(repoA, 'deferred:' + nativeWaitId(repoA, revoked)))?.state, 'denied');

  port.answerMatch = false;
  await agent.answer(repoA, nativeWaitId(repoA, unproven), 'answer', { answers: valid });
  for (let i = 0; i < 3; i++) await agent.dispatchEffects();
  assert.equal((await agent.effects.get(repoA, 'deferred:' + nativeWaitId(repoA, unproven)))?.state, 'unknown',
    'answers the runtime did not record exactly stay unknown');
  assert.equal(port.answered.length, 2, 'and are never sent again');
  store.close();
});

test('N7: only a structured question can carry a delivery on an input wait, and only its answer is delivered', async () => {
  const port = new Port();
  const { agent, store } = host(port, async () => ({ state: 'completed' }));
  const wait = nativeWait(repoA, ask('q-1'), 'native.permission');
  await agent.deferred.open(repoA, { ...wait, runId: 'run-1', eventId: 'e-1' });
  await agent.effects.record(repoA, { operationId: 'forged', kind: 'native.permission', target: 'agent-1', authorization: {},
    wait: { waitId: wait.waitId, decision: 'answer', operation: wait.operation!, answers: [{ questionId: 'q0', picks: [0] }, { questionId: 'q1', picks: [1] }] } });
  await agent.dispatchEffects();
  assert.equal((await agent.effects.get(repoA, 'forged'))?.state, 'denied', 'an unanswered question delivers nothing');
  assert.deepEqual(port.answered, []);
  const plain = { runId: 'run-1', eventId: 'e-1', question: 'Why?', kind: 'input' as const };
  await assert.rejects(agent.deferred.open(repoA, { ...plain, operation: nativeOperation(ask('q-1')), delivery: { kind: 'native.permission', target: 'agent-1' } }),
    { code: 'invalid_deferred_request' });
  await assert.rejects(agent.deferred.open(repoA, { ...plain, questions, operation: nativeOperation(ask('q-1')) }),
    { code: 'invalid_deferred_request' }, 'an operation on an input wait needs a delivery');
  await assert.rejects(agent.deferred.open(repoA, { ...plain, questions: [{ ...questions[0]!, options: [] }] }), { code: 'invalid_deferred_request' });
  store.close();
});

for (const [decision, decided] of [['approve', 'approved'], ['answer', 'answered'], ['deny', 'denied']] as const) {
  test(`N8: a pre-key deferral preserves the ${decided} decision through revoke or resume`, async () => {
    let now = 1000;
    const port = new Port();
    const { agent, store } = host(port, async () => ({ state: 'completed' }), {}, () => now);
    const answers = [{ questionId: 'q0', picks: [0] }, { questionId: 'q1', picks: [1] }];
    const choice = decision === 'answer' ? { answers } : {};
    const decideWait = async (name: string) => {
      const wait = nativeWait(repoA, decision === 'answer' ? ask(name) : request(name), 'native.permission');
      const id = await agent.deferred.open(repoA, { ...wait, runId: 'run', eventId: 'event' });
      await agent.answer(repoA, id, decision, choice);
      return id;
    };
    const first = await decideWait('revoked');
    const second = await decideWait('resumed');
    const before = await agent.deferred.get(repoA, first);
    const decide = port.decide.bind(port), answer = port.answer.bind(port);
    port.decide = port.answer = async () => ({ state: 'deferred' });
    await agent.dispatchEffects();
    assert.deepEqual(await agent.deferred.get(repoA, first), before, 'the stored decision and its receipt survive deferral');
    const held = await agent.effects.get(repoA, 'deferred:' + first);
    assert.deepEqual([held?.state, held?.attempts], ['pending', 0]);
    assert.equal((await agent.deferred.get(repoA, second))?.state, decided);
    const changedChoice = decision === 'answer' ? { answers: [{ ...answers[0]!, picks: [1] }, answers[1]!] } : {};
    await assert.rejects(agent.answer(repoA, second, decision === 'answer' ? 'answer' : decision === 'deny' ? 'approve' : 'deny', changedChoice),
      { code: 'deferred_already_answered' });
    assert.equal(await agent.deferred.revoke(repoA, first), decision === 'deny' ? 'denied' : 'invalidated');
    port.decide = decide;
    port.answer = answer;
    now += 10;
    await agent.dispatchEffects();
    await agent.dispatchEffects();
    assert.deepEqual(port.calls, decision === 'deny' ? [['revoked', 'deny'], ['resumed', 'deny']] : decision === 'approve' ? [['resumed', 'allow_once']] : []);
    assert.deepEqual(port.answered, decision === 'answer' ? [['resumed', answers]] : []);
    assert.equal((await agent.effects.get(repoA, 'deferred:' + first))?.state, decision === 'deny' ? 'confirmed' : 'denied');
    assert.equal((await agent.effects.get(repoA, 'deferred:' + second))?.state, 'confirmed');
    store.close();
  });
}

for (const mode of ['expired', 'unknown', 'overlapping admission'] as const) {
  test(`N9: an ${mode} attempt keeps its spent approval`, async () => {
    let now = 1000;
    const port = new Port();
    const wait = nativeWait(repoA, request('r1'), 'native.permission');
    const { agent, store } = host(port, async () => ({ state: 'completed' }), {}, () => now);
    const id = await agent.deferred.open(repoA, { ...wait, runId: 'run', eventId: 'event' });
    const op = 'deferred:' + id;
    await agent.answer(repoA, id, 'approve');
    let inFlight, overlappingPermit;
    port.decide = async () => {
      inFlight = await agent.deferred.revoke(repoA, id);
      if (mode === 'overlapping admission') overlappingPermit = await agent.deferred.claimDecision(repoA, id, wait.operation!);
      if (mode === 'unknown') throw new Error('receipt lost');
      if (mode === 'expired') now += 120_000;
      return { state: 'deferred' };
    };
    await agent.dispatchEffects();
    assert.equal(inFlight, 'consumed');
    if (mode === 'overlapping admission') assert.equal(overlappingPermit, 'approve');
    assert.equal(await agent.deferred.revoke(repoA, id), 'consumed');
    const effect = await agent.effects.get(repoA, op);
    assert.deepEqual([effect?.state, effect?.uncertain, effect?.attempts], ['unknown', true, 1]);
    store.close();
  });
}

for (const fixture of ['consumed approval', 'consumed answer', 'earlier uncertainty'] as const) {
  test(`N10: recovery of a pending delivery with ${fixture} requires evidence before settlement`, async () => {
    const path = join(dir, `state-${++files}.db`);
    const port = new Port();
    const openHost = () => host(port, async () => ({ state: 'completed' }), {}, () => 1000, path);
    const old = openHost();
    const question = fixture === 'consumed answer';
    const wait = nativeWait(repoA, question ? ask('legacy') : request('legacy'), 'native.permission');
    const id = await old.agent.deferred.open(repoA, { ...wait, runId: 'run', eventId: 'event' });
    const op = 'deferred:' + id;
    const choice = question ? { answers: [{ questionId: 'q0', picks: [1] }, { questionId: 'q1', picks: [0] }] } : {};
    await old.agent.answer(repoA, id, question ? 'answer' : 'approve', choice);
    const uncertain = fixture === 'earlier uncertainty';
    if (uncertain) {
      const [effect] = await old.agent.effects.claim(repoA, { instance: 'previous' });
      await old.agent.effects.unknown(repoA, op, effect!.claim.id);
      await old.agent.effects.resolve(repoA, op, { status: 'requeue' }, 'status');
    } else {
      // c5af112 returned a pre-key attempt to pending but persisted the consumed Wait.
      await old.store.transaction(async db => {
        const row = await old.store.readForUpdate<DeferredRequest | null>('deferred-request', id, repoA.owner, () => null, db);
        await old.store.write('deferred-request', id, repoA.owner, row.revision, { ...row.value!, state: 'consumed' }, db);
      });
    }
    old.store.close();

    const { agent, store } = openHost();
    const pending = await agent.effects.get(repoA, op);
    const before = await agent.deferred.get(repoA, id);
    assert.deepEqual([pending?.state, pending?.attempts, pending?.uncertain, before?.state],
      ['pending', uncertain ? 1 : 0, uncertain, uncertain ? 'approved' : 'consumed']);
    if (!uncertain) assert.equal(await agent.deferred.revoke(repoA, id), 'consumed');
    await agent.dispatchEffects();
    await agent.dispatchEffects();
    assert.deepEqual([port.calls, port.answered], [[], []]);
    assert.deepEqual(await agent.deferred.get(repoA, id), before);
    const held = await agent.effects.get(repoA, op);
    assert.deepEqual([held?.state, held?.uncertain, held?.attempts], ['unknown', true, uncertain ? 2 : 1]);
    if (question) await agent.resolveEffect(repoA, op, 'confirmed', 'runtime recorded the chosen answers');
    else port.recorded = 'ran';
    await agent.dispatchEffects();
    const settled = await agent.effects.get(repoA, op);
    assert.deepEqual([settled?.state, settled?.settledBy, port.calls, port.answered], ['confirmed', question ? 'person' : 'status', [], []]);
    store.close();
  });
}

test('N11: a custom Wait provider can admit a non-idempotent delivery through claimDecision alone', async () => {
  const port = new Port();
  const { agent, store } = host(port, async () => ({ state: 'completed' }));
  const wait = nativeWait(repoA, request('custom'), 'native.permission');
  const id = await agent.deferred.open(repoA, { ...wait, runId: 'run', eventId: 'event' });
  await agent.answer(repoA, id, 'approve');
  const dispatcher = new EffectDispatcher({ effects: agent.effects, executors: { 'native.permission': nativeDecisionExecutor(port) },
    instance: 'custom', waits: { claimDecision: async () => 'approve' } });
  await dispatcher.dispatch(repoA);
  await dispatcher.dispatch(repoA);
  assert.deepEqual(port.calls, [['custom', 'allow_once']]);
  assert.equal((await agent.effects.get(repoA, 'deferred:' + id))?.state, 'confirmed');
  store.close();
});

for (const revoked of [false, true]) {
  test(`N12: a retryable failure proves no call, so the retry ${revoked ? 'honours a revoke' : 'spends the same decision again'}`, async () => {
    let now = 1000;
    const calls: string[] = [];
    const flaky: EffectExecutor = { idempotent: false, authorize: () => 'allow', async execute(effect) {
      calls.push(effect.operationId);
      return calls.length === 1 ? { status: 'failed', retryable: true, error: 'not sent' } : { status: 'confirmed' };
    } };
    const { agent, store } = host(new Port(), async () => ({ state: 'completed' }), { 'native.permission': flaky }, () => now);
    const wait = nativeWait(repoA, request('r1'), 'native.permission');
    const id = await agent.deferred.open(repoA, { ...wait, runId: 'run', eventId: 'event' });
    await agent.answer(repoA, id, 'approve');
    await agent.dispatchEffects();
    if (revoked) assert.equal(await agent.deferred.revoke(repoA, id), 'invalidated');
    now += 1000;
    await agent.dispatchEffects();
    const effect = await agent.effects.get(repoA, 'deferred:' + id);
    assert.deepEqual([effect?.state, effect?.uncertain, calls.length], revoked ? ['denied', false, 1] : ['confirmed', false, 2]);
    store.close();
  });
}

test('N13: an attempt that freshly admits the Wait returns it on deferral even after an earlier expired claim', async () => {
  let now = 1000, calls = 0;
  const idempotent: EffectExecutor = { idempotent: true, authorize: () => 'allow', async execute() { calls++; return { status: 'deferred' }; } };
  const { agent, store } = host(new Port(), async () => ({ state: 'completed' }), { 'native.permission': idempotent }, () => now);
  const id = await agent.deferred.open(repoA, { ...nativeWait(repoA, request('r1'), 'native.permission'), runId: 'run', eventId: 'event' });
  await agent.answer(repoA, id, 'approve');
  await agent.effects.claim(repoA, { instance: 'crashed', leaseMs: 1000 });
  now += 5000;
  await agent.dispatchEffects();
  const requeued = await agent.effects.get(repoA, 'deferred:' + id);
  assert.deepEqual([requeued?.state, requeued?.uncertain, (await agent.deferred.get(repoA, id))?.state], ['pending', true, 'approved']);
  now += 5000;
  await agent.dispatchEffects();
  assert.equal(calls, 1);
  assert.equal(await agent.deferred.revoke(repoA, id), 'invalidated', 'a deferral that made no call leaves the decision revocable');
  store.close();
});

test('N: an exact persisted native Answer receipt settles after restart without resending keys', async () => {
  class RecoveringPort extends Port {
    evidence: NativeLookupReceipt | null = null;
    reads: Array<[string, Scope]> = [];
    async receipt(native: NativeRequest, scope: Scope) {
      this.reads.push([native.request, scope]);
      return this.evidence;
    }
  }
  const port = new RecoveringPort();
  const native = ask('q-lost-ack');
  const id = nativeWaitId(repoA, native);
  const path = join(dir, 'native-answer-restart.db');
  const run = async (input: RuntimeInput): Promise<RuntimeOutcome> => input.event.kind === 'agent.blocked'
    ? {state: 'completed', waits: [nativeWait(repoA, native, 'native.permission')]} : {state: 'completed'};
  const first = host(port, run, {}, Date.now, path);
  await first.agent.submit(repoA, {eventId:'blocked-1',source:'agent',kind:'agent.blocked',occurredAt:1,payload:{}});
  await first.agent.drain();
  port.answerMatch = false;
  await first.agent.answer(repoA, id, 'answer', {answers:[{questionId:'q0',picks:[0]}, {questionId:'q1',picks:[1]}]});
  await first.agent.dispatchEffects();
  const effectId = 'deferred:' + id;
  assert.equal((await first.agent.effects.get(repoA,effectId))?.state,'unknown');
  assert.equal(port.answered.length,1);
  first.store.close();

  const freshPort = new RecoveringPort();
  const next = host(freshPort, run, {}, Date.now, path);
  try {
    for (const evidence of [
      {request:'different',outcome:'ran',answerMatch:true},
      {request:native.request,outcome:'ran',answerMatch:false},
      {request:native.request,outcome:'aborted',answerMatch:true},
    ] as NativeLookupReceipt[]) {
      freshPort.evidence = evidence;
      await next.agent.dispatchEffects();
      assert.equal((await next.agent.effects.get(repoA,effectId))?.state,'unknown');
    }
    freshPort.evidence = {request:native.request,outcome:'ran',answerMatch:true};
    await next.agent.dispatchEffects();
    const recovered=await next.agent.effects.get(repoA,effectId);
    assert.equal(recovered?.state,'confirmed');
    assert.equal((await next.agent.deferred.get(repoA,id))?.state,'consumed');
    assert.equal((await next.agent.events.get(repoA,'effect:'+effectId+':1:confirmed'))?.kind,'effect.confirmed');
    assert.deepEqual(freshPort.reads.map(([request,scope])=>[request,scope.workRef]),
      Array.from({length:4},()=>[native.request,repoA.workRef]));
    assert.deepEqual(freshPort.answered,[]);
    assert.deepEqual(freshPort.calls,[]);
  } finally { next.store.close(); }
});
