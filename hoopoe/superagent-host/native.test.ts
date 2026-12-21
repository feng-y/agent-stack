import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, test } from 'node:test';
import { SuperAgent, type DeferredAnswer, type DeferredQuestion, type RuntimeOutcome } from '@superagent/core';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { NATIVE_QUESTION, nativeWaitId, type NativeRequest } from '@superagent/core/adapters/native-interaction';
import { decideNative, hoopoeDefinition, hoopoeExecutors, type Action, type Bridge, type NativeChief } from './chief.ts';
import { ingestInbox, reconcileWorkerInbox, scopeOf, type Poll } from './host.ts';

const dir = mkdtempSync(join(tmpdir(), 'hoopoe-native-'));
after(() => rmSync(dir, { recursive: true, force: true }));

const todoA = scopeOf('profile-1', 'todo-a');
const todoB = scopeOf('profile-1', 'todo-b');
const native = (worker: string, request: string, command = 'npm test'): NativeRequest =>
  ({ worker, binding: 'B-' + worker, request, call: 'call-' + request, tool: 'Bash', command });
const permission = (target: string): Action => ({ kind: 'permission', target, text: null, argv: null, status: null, nextAction: null,
  evidence: null, delivery: null, question: null, basis: null, options: null, seconds: null });

test('the Chief asks, the person decides, SuperAgent delivers each decision once through the native port', async () => {
  const live: Record<string, NativeRequest> = { w1: native('w1', 'r1'), w2: native('w2', 'r2', 'npm run lint') };
  const keys: Array<[string, string]> = [];
  const bridge: Bridge = async request => {
    const target = request.target as string;
    if (request.op === 'brief') return { code: 0, reply: { inspect: { todo: { revision: 1 } } } };
    if (request.op === 'native_request') {
      return live[target] ? { code: 0, reply: live[target] } : { code: 2, reply: { message: 'only a ready approval bound to one native call can be decided' } };
    }
    if (request.op === 'authorize') {
      return { code: 0, reply: { decision: JSON.stringify(live[target]) === JSON.stringify(request.request) ? 'allow' : 'deny' } };
    }
    if (request.op === 'native_decide') {
      keys.push([request.request as string, request.decision as string]);
      return { code: 0, reply: { state: 'returned', request: request.request, outcome: request.decision === 'allow_once' ? 'ran' : 'rejected' } };
    }
    if (request.op === 'native_receipt') return { code: 0, reply: { receipt: null } };
    return { code: 2, reply: { message: 'unexpected ' + request.op } };
  };
  const chief: NativeChief = { async decide(_session, prompt) {
    return prompt.includes('"todo": "todo-a"')
      ? { summary: 'two Workers wait on a native approval', actions: [permission('w1'), permission('w2'), permission('w1'), permission('w9')] }
      : { summary: 'todo-b continues', actions: [] };
  } };
  const outcomes: RuntimeOutcome[] = [];
  const store = new SqliteDocumentStore(join(dir, 'host.db'));
  const agent: SuperAgent = new SuperAgent({ store, instanceId: 'hoopoe-test', scopes: [todoA, todoB], effectRetryDelayMs: 10,
    definition: { ...hoopoeDefinition(bridge, chief, () => agent, 'soul'), onOutcome: (_scope, _event, outcome) => { outcomes.push(outcome); } },
    effects: hoopoeExecutors(bridge, () => agent) });

  await agent.submit(todoA, { eventId: 'hoopoe:inbox:1', source: 'hoopoe', kind: 'worker.post', occurredAt: 1, payload: {} });
  await agent.submit(todoB, { eventId: 'hoopoe:inbox:2', source: 'hoopoe', kind: 'worker.post', occurredAt: 1, payload: {} });
  await agent.drain();
  const wait = (scope = todoA, request: NativeRequest) => agent.deferred.get(scope, nativeWaitId(scope, request));
  assert.deepEqual([(await wait(todoA, live.w1!))?.state, (await wait(todoA, live.w2!))?.state], ['open', 'open'], 'one Run opened two waits');
  assert.equal((await agent.events.get(todoB, 'hoopoe:inbox:2'))?.state, 'done', 'another Todo ran while the waits stay open');
  const summary = outcomes.find(outcome => outcome.state === 'completed' && outcome.summary?.startsWith('two'));
  assert.match(summary?.state === 'completed' ? summary.summary ?? '' : '', /w1: the person's decision on this request is already requested.*w9 dropped/);
  assert.deepEqual(keys, [], 'the Chief cannot decide: nothing reaches the Worker before the person');

  await decideNative(agent, todoA, 'hoopoe:inbox:3', { decision: 'allow_once', request: live.w1! });
  await decideNative(agent, todoA, 'hoopoe:inbox:4', { decision: 'allow_once', request: live.w1! });
  await decideNative(agent, todoA, 'hoopoe:inbox:5', { decision: 'deny', request: live.w2! });
  await agent.dispatchEffects();
  assert.deepEqual(keys, [['r1', 'allow_once'], ['r2', 'deny']], 'a repeated decision is delivered once');
  const delivered = (await agent.effects.list(todoA)).filter(effect => effect.kind === 'hoopoe.native');
  assert.deepEqual(delivered.map(effect => effect.state), ['confirmed', 'confirmed']);

  live.w3 = native('w3', 'r3');
  live.w4 = native('w4', 'r4');
  live.w5 = native('w5', 'r5');
  await decideNative(agent, todoA, 'hoopoe:inbox:6', { decision: 'allow_once', request: live.w3 });
  await decideNative(agent, todoA, 'hoopoe:inbox:7', { decision: 'allow_once', request: live.w4 });
  assert.deepEqual(await decideNative(agent, todoA, 'hoopoe:inbox:8', { decision: 'revoke', request: live.w4 }),
    { waitId: nativeWaitId(todoA, live.w4), state: 'invalidated' });
  await decideNative(agent, todoA, 'hoopoe:inbox:9', { decision: 'allow_once', request: live.w5 });
  live.w5 = native('w5', 'r5b', 'rm -rf build');
  await agent.dispatchEffects();
  assert.deepEqual(keys.slice(2), [['r3', 'allow_once']], 'a person who decides first opens the wait; a revoke or a changed prompt sends nothing');
  const state = async (request: NativeRequest) => (await agent.effects.get(todoA, 'deferred:' + nativeWaitId(todoA, request)))?.state;
  assert.deepEqual([await state(native('w4', 'r4')), await state(native('w5', 'r5'))], ['denied', 'denied']);
  await assert.rejects(decideNative(agent, todoA, 'hoopoe:inbox:10', { decision: 'revoke', request: native('w6', 'r6') }),
    { code: 'deferred_request_not_found' });
  await assert.rejects(decideNative(agent, todoB, 'hoopoe:inbox:11', { decision: 'revoke', request: live.w3 }),
    { code: 'deferred_request_not_found' }, 'another Todo cannot reach this wait');
  await assert.rejects(decideNative(agent, todoA, 'hoopoe:inbox:12', { decision: 'allow_once', request: { ...live.w3, binding: '' } }),
    { code: 'invalid_native_decision' }, 'a malformed decision is a final refusal, not a crash loop');
  store.close();
});

test('a revoke stays in the inbox until an in-flight native admission returns', async () => {
  const request = native('w1', 'r-paused');
  let entered!: () => void, finish!: () => void;
  const admitting = new Promise<void>(resolve => { entered = resolve; });
  const response = new Promise<void>(resolve => { finish = resolve; });
  let attempts = 0, now = 1000;
  const acks: unknown[] = [];
  const bridge: Bridge = async req => {
    if (req.op === 'ack') { acks.push(req.ids); return { code: 0, reply: {} }; }
    if (req.op === 'authorize') return { code: 0, reply: { decision: 'allow' } };
    if (req.op !== 'native_decide') throw Error('unexpected ' + req.op);
    attempts++;
    entered();
    await response;
    return { code: 0, reply: { state: 'deferred' } };
  };
  const store = new SqliteDocumentStore(join(dir, 'revoke-in-flight.db'));
  const agent: SuperAgent = new SuperAgent({ store, instanceId: 'fixture', scopes: [todoA], clock: () => now, effectRetryDelayMs: 10,
    definition: { instructions: () => '', runtime: () => ({ run: async () => ({ state: 'completed' }) }) },
    effects: hoopoeExecutors(bridge, () => agent) });
  await decideNative(agent, todoA, 'approve', { decision: 'allow_once', request });
  const delivery = agent.dispatchEffects();
  try {
    await admitting;
    const poll: Poll = { profile: todoA.owner, mode: 'manual', todos: [], events: [
      { id: 'revoke', todo: 'todo-a', topic: null, kind: 'native.decision', payload: { decision: 'revoke', request }, created: 1 },
    ] };
    await ingestInbox(agent, bridge, poll, () => {});
    assert.deepEqual(acks, [], 'a spent decision with a live claim is not a final refusal');
    finish();
    await delivery;
    await ingestInbox(agent, bridge, poll, () => {});
    assert.deepEqual(acks, [['revoke']]);
    assert.equal((await agent.deferred.get(todoA, nativeWaitId(todoA, request)))?.state, 'invalidated');
    now += 10;
    await agent.dispatchEffects();
    assert.equal((await agent.effects.get(todoA, 'deferred:' + nativeWaitId(todoA, request)))?.state, 'denied');
    assert.equal(attempts, 1);
  } finally { finish(); await delivery; store.close(); }
});

test('a revoke that races a pre-key deferral is applied, not acked as spent', async () => {
  const request = native('w1', 'r-race');
  let entered!: () => void, finish!: () => void;
  const admitting = new Promise<void>(resolve => { entered = resolve; });
  const response = new Promise<void>(resolve => { finish = resolve; });
  let attempts = 0, now = 1000;
  const bridge: Bridge = async req => {
    if (req.op === 'authorize') return { code: 0, reply: { decision: 'allow' } };
    if (req.op !== 'native_decide') throw Error('unexpected ' + req.op);
    attempts++;
    entered();
    await response;
    return { code: 0, reply: { state: 'deferred' } };
  };
  const store = new SqliteDocumentStore(join(dir, 'revoke-race.db'));
  const agent: SuperAgent = new SuperAgent({ store, instanceId: 'fixture', scopes: [todoA], clock: () => now, effectRetryDelayMs: 10,
    definition: { instructions: () => '', runtime: () => ({ run: async () => ({ state: 'completed' }) }) },
    effects: hoopoeExecutors(bridge, () => agent) });
  await decideNative(agent, todoA, 'approve', { decision: 'allow_once', request });
  const delivery = agent.dispatchEffects();
  const revoke = agent.deferred.revoke.bind(agent.deferred);
  let raced = false;
  agent.deferred.revoke = async (...args: Parameters<typeof revoke>) => {
    const state = await revoke(...args);
    if (!raced) { raced = true; finish(); await delivery; }
    return state;
  };
  try {
    await admitting;
    assert.deepEqual(await decideNative(agent, todoA, 'revoke', { decision: 'revoke', request }),
      { waitId: nativeWaitId(todoA, request), state: 'invalidated' });
    now += 10;
    await agent.dispatchEffects();
    assert.equal((await agent.effects.get(todoA, 'deferred:' + nativeWaitId(todoA, request)))?.state, 'denied');
    assert.equal(attempts, 1);
  } finally { finish(); await delivery; store.close(); }
});

test('the Chief opens a native question, the person answers, SuperAgent delivers the exact answer once', async () => {
  const questions: DeferredQuestion[] = [{ id: 'q0', header: 'Color', text: 'Pick a color', options: ['Red', 'Blue'], multiSelect: false, allowOther: true }];
  const asked: NativeRequest = { worker: 'w1', binding: 'B-w1', request: 'q1', call: 'call-q1', tool: NATIVE_QUESTION, command: JSON.stringify(questions) };
  const sent: unknown[] = [];
  const bridge: Bridge = async request => {
    if (request.op === 'brief') return { code: 0, reply: { inspect: { todo: { revision: 1 } } } };
    if (request.op === 'native_request') return { code: 0, reply: asked };
    if (request.op === 'authorize') return { code: 0, reply: { decision: JSON.stringify(asked) === JSON.stringify(request.request) ? 'allow' : 'deny' } };
    if (request.op === 'native_decide') {
      sent.push(request.answers ?? request.decision);
      return { code: 0, reply: { state: 'returned', request: request.request, outcome: null, answerMatch: true } };
    }
    return { code: 2, reply: { message: 'unexpected ' + request.op } };
  };
  const chief: NativeChief = { async decide() { return { summary: 'a Worker asks a question', actions: [permission('w1')] }; } };
  const store = new SqliteDocumentStore(join(dir, 'question.db'));
  const agent: SuperAgent = new SuperAgent({ store, instanceId: 'hoopoe-question', scopes: [todoA], effectRetryDelayMs: 10,
    definition: hoopoeDefinition(bridge, chief, () => agent, 'soul'), effects: hoopoeExecutors(bridge, () => agent) });

  await agent.submit(todoA, { eventId: 'hoopoe:inbox:1', source: 'hoopoe', kind: 'worker.post', occurredAt: 1, payload: {} });
  await agent.drain();
  const waitId = nativeWaitId(todoA, asked);
  const opened = await agent.deferred.get(todoA, waitId);
  assert.deepEqual([opened?.state, opened?.kind, opened?.ask?.questions], ['open', 'input', questions], 'the Chief opened one input wait');

  await assert.rejects(decideNative(agent, todoA, 'hoopoe:inbox:2', { decision: 'allow_once', request: asked }),
    { code: 'invalid_deferred_answer' }, 'a question is answered, never approved');
  await assert.rejects(decideNative(agent, todoA, 'hoopoe:inbox:3', { decision: 'answer', request: asked, answers: [{ questionId: 'q0', picks: [2] }] }),
    { code: 'invalid_deferred_answer' }, 'an answer outside the options is refused');
  const answers: DeferredAnswer[] = [{ questionId: 'q0', picks: [], other: 'teal' }];
  await decideNative(agent, todoA, 'hoopoe:inbox:4', { decision: 'answer', request: asked, answers });
  await decideNative(agent, todoA, 'hoopoe:inbox:5', { decision: 'answer', request: asked, answers });
  await agent.dispatchEffects();
  assert.deepEqual(sent, [answers], 'the exact answer reaches the Worker once');
  assert.equal((await agent.effects.get(todoA, 'deferred:' + waitId))?.state, 'confirmed');
  assert.equal((await agent.deferred.get(todoA, waitId))?.state, 'consumed');
  store.close();
});

test('Worker inbox receipt reflects durable processing, not mere submission', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'hoopoe-inbox-confirm-'));
  const store = new SqliteDocumentStore(join(dir, 'state.db'));
  const scoped = scopeOf('local-profile','todo-a');
  try {
    const agent = new SuperAgent({ store, instanceId: 'inbox-confirm-test', scopes: [scoped],
      definition: { instructions: () => 'test', runtime: () => ({ async run() { return { state:'completed' }; } }) } });
    const snapshots: string[] = [];
    const bridge: Bridge = async request => {
      if (request.op === 'ack') return {code:0,reply:{}};
      assert.equal(request.op,'worker_inbox_reconcile');
      const rows = request.receipts as Array<{id:string,todo:string,state:string}>;
      assert.equal(rows[0]?.todo,'todo-a');
      snapshots.push(rows[0]!.state);
      return {code:0,reply:{updated:1}};
    };
    const event = {id:'native-wait:1',todo:'todo-a',topic:null,kind:'worker.native_waiting',created:1,
      payload:{purpose:'ask',request:'first'}};
    const polled = {profile:'local-profile',mode:'auto',todos:['todo-a'],events:[event],receiptChecks:[{id:event.id,todo:'todo-a'}]};
    await ingestInbox(agent,bridge,polled,()=>{});
    await reconcileWorkerInbox(agent,bridge,polled);
    await ingestInbox(agent,bridge,polled,()=>{}); // a lost receipt retries the same stable ID
    await agent.drain();
    await reconcileWorkerInbox(agent,bridge,polled);
    assert.deepEqual(snapshots,['pending','done']);
    assert.equal(await agent.events.pending(scoped),0);
  } finally { store.close(); rmSync(dir,{force:true,recursive:true}); }
});

test('lost inbox ACK survives a real store reopen without running the event twice', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'hoopoe-reopen-inbox-'));
  const path = join(dir, 'state.db');
  let store = new SqliteDocumentStore(path);
  const scope = scopeOf('local-profile', 'todo-a');
  let runs = 0;
  const start = (label: string) => new SuperAgent({
    store, instanceId: label, scopes: [scope],
    definition: { instructions: () => 'test', runtime: () => ({
      async run() { runs++; return { state: 'completed' }; },
    }) },
  });
  const event = { id:'reply:stable', todo:'todo-a', topic:null, kind:'worker.reply', created:1, payload:{message_id:'stable'} };
  const poll = { profile:'local-profile', mode:'auto', events:[event], todos:['todo-a'] };
  try {
    let agent = start('before');
    const logs: object[] = [];
    await ingestInbox(agent, async () => ({code:3,reply:{message:'ack interrupted'}}),poll,entry => logs.push(entry));
    assert.deepEqual(logs,[{todo:'todo-a',ack_pending:'reply:stable',error:'ack interrupted'}]);
    assert.equal((await agent.events.get(scope, 'hoopoe:inbox:reply:stable'))?.state, 'pending');
    await agent.drain();
    store.close();
    store = new SqliteDocumentStore(path);
    agent = start('after');
    const acks: unknown[] = [];
    await ingestInbox(agent,async req => { acks.push(req.ids); return {code:0,reply:{}}; },poll,()=>{});
    await agent.drain();
    assert.deepEqual(acks,[['reply:stable']]);
    assert.equal(runs,1);
    assert.equal((await agent.events.get(scope, 'hoopoe:inbox:reply:stable'))?.state, 'done');
  } finally { store.close(); rmSync(dir,{force:true,recursive:true}); }
});
