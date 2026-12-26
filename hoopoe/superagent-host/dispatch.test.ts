import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, test, type TestContext } from 'node:test';
import { listCommittedEffects, SuperAgent, type Scope } from '@superagent/core';
import { openSqliteDocumentReader, SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { DISPATCH, hoopoeDefinition, hoopoeExecutors, OPEN_MR, type Action, type Bridge, type NativeChief } from './chief.ts';
import { dispatchExecutor, supervise } from './supervision.ts';

const dir = mkdtempSync(join(tmpdir(), 'hoopoe-dispatch-'));
after(() => rmSync(dir, { recursive: true, force: true }));

const profile = 'profile-1';
const scope: Scope = { module: 'hoopoe-followup', owner: profile, workRef: 'work' };
const turn = 'pipeline-plan-implementation';
const receipt = { instance: 'host-1', task: 'profile-1:work', turn, epoch: 1 };
const intent = {
  operationId: 'hoopoe.dispatch:' + turn, kind: 'hoopoe.dispatch', target: receipt.task,
  authorization: { todo: 'work', plan: 'plan', contract: 'contract', profile },
  input: { todo: 'work', stage: 'implementation', role: 'development', task: receipt.task, turn, cwd: '/owned', instance: 'host-1',
    epoch: 1, runtime: 'codex', text: 'Implement', feedback: [] },
};
type Seen = { state: string; receipt?: unknown; authorization?: unknown; input: Record<string, unknown> };

/** A decider that asks for the dispatch on every check, however often it is asked: SuperAgent alone must keep it to one. */
function host(name: string, execute: () => { code: number; reply: Record<string, unknown> }, status = 'unknown') {
  const calls: Array<Record<string, unknown>> = [];
  const bridge: Bridge = async request => {
    calls.push(request);
    if (request.op === 'pipeline_followup') return { code: 0, reply: { state: 'waiting', reason: null, intent } };
    if (request.op === 'authorize') return { code: 0, reply: { decision: 'allow' } };
    if (request.op === 'dispatch') return execute();
    if (request.op === 'dispatch_status') return { code: 0, reply: { status } };
    return { code: 2, reply: { message: 'unexpected ' + request.op } };
  };
  const root = join(dir, name);
  const pass = (now: number, receipts: Array<{ todo: string; eventId: string }> = []) =>
    supervise({ root, profile, tasks: [{ todo: 'work', intervalMs: 60_000 }], receipts }, now, bridge);
  const ops = (op: string) => calls.filter(call => call.op === op);
  const committed = async () => {
    const reader = openSqliteDocumentReader(join(root, 'superagent', 'superagent.db'));
    try { return await listCommittedEffects(reader, scope); } finally { reader.close(); }
  };
  return { pass, ops, calls, committed };
}

test('the follow-up records the dispatch intent, executes it once, and its settlement returns on the control lane', async () => {
  const { pass, ops, calls, committed } = host('confirmed', () => ({ code: 0, reply: { status: 'confirmed', receipt } }));
  const settled = { todo: 'work', eventId: 'native-turn:profile-1:work:earlier:settled' };
  await pass(1_000, [settled]);

  assert.deepEqual(calls.filter(call => call.op !== 'pipeline_followup').map(call => call.op), ['authorize', 'dispatch']);
  const [dispatched] = ops('dispatch');
  assert.deepEqual([dispatched!.operationId, dispatched!.todo, dispatched!.input], [intent.operationId, 'work', intent.input]);
  assert.deepEqual((await committed()).map(effect => [effect.operationId, effect.kind, effect.target, effect.control, effect.maxAttempts,
    effect.state, effect.attempts, effect.receipt]),
  [[intent.operationId, 'hoopoe.dispatch', receipt.task, 'delivery.reconcile', 1, 'confirmed', 1, receipt]]);

  const checks = ops('pipeline_followup');
  const events = checks.map(check => check.event as string);
  assert.ok(events.includes('effect:' + intent.operationId + ':1:confirmed'), 'the settlement is a control event of the same follow-up');
  assert.equal(events.filter(event => event === settled.eventId).length, 1);
  const before = checks[0]!.effects as Seen[];
  const afterSettlement = checks.find(check => (check.event as string).startsWith('effect:'))!.effects as Seen[];
  assert.deepEqual(before, [], 'the first check sees no dispatch');
  assert.deepEqual(afterSettlement.map(effect => [effect.state, effect.receipt, effect.input.turn]), [['confirmed', receipt, turn]]);
  assert.deepEqual(afterSettlement[0]!.authorization, intent.authorization, 'the decider tells an old plan by its authorization');
  assert.deepEqual(Object.keys(afterSettlement[0]!).sort(), ['authorization', 'error', 'input', 'operationId', 'receipt', 'settledBy', 'state'],
    'the fields of WIRE in hoopoe/tests/test_dispatch_effect.py');
  assert.equal('text' in afterSettlement[0]!.input, false, 'the prompt is not sent back on every check');

  // The same settled receipt again, a new fallback timer and a decider that still asks: no second effect.
  await pass(70_000, [settled]);
  await pass(140_000, [settled]);
  assert.equal(ops('dispatch').length, 1);
  assert.equal((await committed()).length, 1);
  assert.equal(ops('pipeline_followup').filter(check => check.event === settled.eventId).length, 1, 'a replayed receipt is one event');
});

test('one settled receipt dispatches the next stage in its own pass, before the fallback timer is due', async () => {
  const next = 'pipeline-plan-verification';
  const calls: Array<Record<string, unknown>> = [];
  const bridge: Bridge = async request => {
    calls.push(request);
    if (request.op === 'pipeline_followup') {
      return { code: 0, reply: (request.event as string).startsWith('native-turn:')
        ? { state: 'watching', advanced: ['implementation'], intent: { ...intent, operationId: 'hoopoe.dispatch:' + next, input: { ...intent.input, turn: next } } }
        : { state: 'watching' } };
    }
    if (request.op === 'authorize') return { code: 0, reply: { decision: 'allow' } };
    return { code: 0, reply: { status: 'confirmed', receipt: { ...receipt, turn: next } } };
  };
  const pass = (now: number, receipts: Array<{ todo: string; eventId: string }> = []) =>
    supervise({ root: join(dir, 'chained'), profile, tasks: [{ todo: 'work', intervalMs: 60_000 }], receipts }, now, bridge);
  await pass(1_000);
  calls.length = 0;
  await pass(2_000, [{ todo: 'work', eventId: 'native-turn:profile-1:work:' + turn + ':settled' }]);
  assert.deepEqual(calls.filter(call => call.op === 'dispatch').map(call => call.operationId), ['hoopoe.dispatch:' + next]);
  assert.deepEqual(calls.filter(call => call.op === 'pipeline_followup').map(call => (call.event as string).split(':')[0]), ['native-turn', 'effect']);
});

test('a dispatch whose outcome is unknown is probed, stays unknown and is never executed again', async () => {
  const { pass, ops, committed } = host('unknown', () => ({ code: 3, reply: { message: 'native command result unconfirmed' } }));
  await pass(1_000);
  await pass(70_000);
  await pass(140_000);

  assert.equal(ops('dispatch').length, 1, 'one attempt, whatever the decider asks afterwards');
  assert.ok(ops('dispatch_status').length >= 2, 'each pass asks the host about the original turn');
  assert.deepEqual((await committed()).map(effect => [effect.state, effect.attempts, effect.uncertain]), [['unknown', 1, true]]);
  const last = ops('pipeline_followup').at(-1)!.effects as Seen[];
  assert.deepEqual(last.map(effect => effect.state), ['unknown'], 'the decider is told the dispatch is unknown');
});

test('a dispatch the host withdrew is settled as never sent and the decider is told at once', async () => {
  const { pass, ops, committed } = host('withdrawn', () => ({ code: 3, reply: { message: 'native command result unconfirmed' } }), 'absent');
  await pass(1_000);
  await pass(2_000);
  assert.equal(ops('dispatch').length, 1);
  assert.deepEqual((await committed()).map(effect => [effect.state, effect.settledBy]), [['failed', 'status']]);
  const told = ops('pipeline_followup').find(check => (check.event as string).endsWith(':failed'))!.effects as Array<Record<string, unknown>>;
  assert.deepEqual([told[0]!.state, told[0]!.settledBy], ['failed', 'status']);
});

// The Chief's own dispatch: what one decision records, and when it records nothing.

const chiefScope: Scope = { module: 'hoopoe', owner: profile, workRef: 'work' };
const action = (kind: Action['kind'], fields: Partial<Action> = {}): Action => ({ kind, target: null, text: null, argv: null, status: null,
  nextAction: null, evidence: null, delivery: null, question: null, basis: null, options: null, seconds: null, ...fields });
const facts = { work_revision: 1, answered: '', message: '', turn: null as string[] | null };

/**
 * A Chief that returns the same actions on every event, over a Core that answers `dispatch_basis` and `open_mr_basis` with `basis()`.
 * `state` is what a test changes on the way: `actions`, `once` to decide them only once, what `brief` says about the lane, and whether the Chief's model answers.
 */
function chiefHost(name: string, actions: Action[], basis: () => { code: number; reply: Record<string, unknown> },
  execute: (input: Record<string, unknown>) => { code: number; reply: Record<string, unknown> } = () => ({ code: 0, reply: { status: 'confirmed', receipt } })) {
  const calls: Array<Record<string, any>> = [];
  const state = { actions, once: false, native: {} as object, down: false, decided: [] as string[] };
  const bridge: Bridge = async request => {
    calls.push(request);
    if (request.op === 'brief') return { code: 0, reply: { inspect: { todo: { revision: 3, goal_revision: 1 } }, native: state.native } };
    if (request.op === 'dispatch_basis' || request.op === 'open_mr_basis') return basis();
    if (request.op === 'authorize') return { code: 0, reply: { decision: 'allow' } };
    if (request.op === 'dispatch' || request.op === 'open_mr') return execute(request.input as Record<string, unknown>);
    if (request.op === 'dispatch_status' || request.op === 'open_mr_status') return { code: 0, reply: { status: 'unknown' } };
    if (request.op === 'ask' || request.op === 'update') return { code: 0, reply: { status: 'confirmed', receipt: { revision: 1 } } };
    return { code: 2, reply: { message: 'unexpected ' + request.op } };
  };
  const chief: NativeChief = { async decide(_session, prompt) {
    if (state.down) throw new Error('model unavailable');
    state.decided.push(...JSON.parse(prompt.split('# This turn\n\n').at(-1)!).events.map((event: { eventId: string }) => event.eventId));
    const decided = state.actions;
    if (state.once) state.actions = [];
    return { summary: 'decided', actions: decided };
  } };
  const summaries: string[] = [];
  const store = new SqliteDocumentStore(join(dir, name + '.db'));
  const agent: SuperAgent = new SuperAgent({ store, instanceId: name, scopes: [chiefScope], effectRetryDelayMs: 10,
    definition: { ...hoopoeDefinition(bridge, chief, () => agent, 'soul'),
      onOutcome: (_scope, _event, outcome) => { summaries.push(outcome.state === 'completed' ? outcome.summary ?? '' : outcome.state); } },
    effects: { ...hoopoeExecutors(bridge, () => agent), [DISPATCH]: dispatchExecutor(bridge), [OPEN_MR]: dispatchExecutor(bridge, 'open_mr') } });
  const wake = async (eventId: string, kind = 'human.message', before: string[] = []) => {
    for (const earlier of before) await agent.submit(chiefScope, { eventId: earlier, source: 'hoopoe', kind: earlier, occurredAt: 1, payload: {} });
    await agent.submit(chiefScope, { eventId, source: 'hoopoe', kind, occurredAt: 1, payload: {} });
    await settle();
  };
  const settle = async () => { for (let round = 0; round < 6; round++) { await agent.drain(); await agent.dispatchEffects(); } };
  /** Lets `ms` pass and delivers what became due. */
  const later = async (t: TestContext, ms: number) => { t.mock.timers.tick(ms); await agent.tick(); await settle(); };
  const timers = async () => Object.entries(await agent.timers.list(chiefScope)).map(([id, timer]) => [id, timer.dueAt - Date.now()]);
  const dispatches = async (kind = DISPATCH) => (await agent.effects.list(chiefScope)).filter(effect => effect.kind === kind);
  return { wake, later, timers, state, dispatches, summaries, ops: (op: string) => calls.filter(call => call.op === op) };
}

const pinned = { socket: '/native.sock', task: receipt.task, turn: 'chief-1', work_revision: 1, answered: '', facts, instance: 'host-1' };

test('one decision records at most one dispatch, with the facts Core pinned and one attempt', async t => {
  const { wake, dispatches, summaries, ops } = chiefHost('one', [action('dispatch', { text: 'First' }), action('dispatch', { text: 'Second' })],
    () => ({ code: 0, reply: pinned }), () => ({ code: 3, reply: { message: 'unconfirmed' } }));
  await wake('message-1');
  const recorded = await dispatches();
  assert.deepEqual(recorded.map(effect => [effect.input, effect.target, effect.maxAttempts, effect.state]),
    [[{ ...pinned, text: 'First' }, 'work', 1, 'unknown']]);
  assert.match(summaries[0]!, /dispatch dropped: an earlier dispatch is unresolved/);
  assert.equal(ops('dispatch_basis')[0]!.goal_revision, 1);
  assert.equal(ops('dispatch_basis')[0]!.operationId, recorded[0]!.operationId, 'the turn is derived from the Effect that sends it');

  await t.test('and none while that one is unresolved', async () => {
    await wake('message-2');
    assert.equal((await dispatches()).length, 1);
    assert.equal(ops('dispatch').length, 1);
  });
});

test('a refusal is a failed Effect whose reason wakes the Chief, and a Chief that repeats itself is stopped after two', async t => {
  let refused: string | undefined = '没有 native host';
  let now = facts;
  const fail = (input: Record<string, unknown>) => ({ code: 2, reply: { message: (input.refused as string | undefined) ?? 'Goal 在决定派发之后改了' } });
  const { wake, dispatches, summaries } = chiefHost('refused', [action('dispatch', { text: 'Go' }), action('update', { nextAction: 'wait' })],
    () => ({ code: 0, reply: refused === undefined ? { ...pinned, facts: now } : { refused, facts: now } }), fail);
  await wake('message-1');
  assert.deepEqual((await dispatches()).map(effect => [effect.state, effect.error, effect.input]),
    Array(2).fill(['failed', '没有 native host', { refused: '没有 native host', facts }]), 'the settlements and the update all woke it again');
  assert.ok(summaries.some(summary => summary.includes('it failed twice for the same reason and nothing changed since: 没有 native host')));

  const settle = async (event: string) => { await wake(event); return (await dispatches()).length; };
  await t.test('nothing new: still two', async () => { assert.equal(await settle('timer-1'), 2); });
  await t.test('a new fact allows two more', async () => {
    now = { ...facts, turn: ['turn-1', 'settled'] };
    assert.equal(await settle('turn-1'), 4);
  });
  await t.test('so does a refusal that is over, although the facts are the same', async () => {
    refused = undefined;
    assert.equal(await settle('timer-2'), 6);
  });
});

test('one decision opens at most one MR, with the facts Core pinned, and none while that one is unresolved', async () => {
  const commit = { candidate: 'c1', turn: 'operation', facts: { candidate: 'c1', granted: null, answered: '', message: '' } };
  const { wake, dispatches, summaries, ops } = chiefHost('mr', [action('open_mr'), action('open_mr'), action('dispatch', { text: 'Go on' })],
    () => ({ code: 0, reply: commit }), input => input.text ? { code: 0, reply: { status: 'confirmed', receipt } } : { code: 3, reply: { message: 'unconfirmed' } });
  await wake('message-1');
  await wake('message-2');
  const recorded = await dispatches(OPEN_MR);
  assert.deepEqual(recorded.map(effect => [effect.input, effect.target, effect.maxAttempts, effect.state]), [[commit, 'work', 1, 'unknown']]);
  assert.equal(ops('open_mr_basis')[0]!.goal_revision, 1);
  assert.equal(ops('open_mr_basis')[0]!.operationId, recorded[0]!.operationId);
  assert.deepEqual([ops('open_mr').length, ops('open_mr')[0]!.operationId], [1, recorded[0]!.operationId]);
  assert.match(summaries[0]!, /open_mr dropped: an earlier open_mr is unresolved/);
  assert.ok((await dispatches()).length > 1, 'an open MR request does not hold back a dispatch');
});

test('an MR request that fails twice for the same reason is stopped until the commit, the grant, an answer or a message changes', async () => {
  const start = { candidate: 'c1', granted: 1, answered: '', message: '' };
  let now: Record<string, unknown> = start;
  const { wake, dispatches, summaries, ops } = chiefHost('mr-refused', [action('open_mr'), action('update', { nextAction: 'wait' })],
    () => ({ code: 0, reply: { candidate: now.candidate, facts: now } }), () => ({ code: 2, reply: { message: 'pre-receive hook declined' } }));
  await wake('message-1');
  await wake('timer-1');
  assert.deepEqual((await dispatches(OPEN_MR)).map(effect => [effect.state, effect.error]), Array(2).fill(['failed', 'pre-receive hook declined']));
  assert.ok(summaries.some(summary => summary.includes('open_mr dropped: it failed twice for the same reason')));
  for (const [change, pushes] of [[{ candidate: 'c2' }, 4], [{ granted: 2 }, 6], [{ answered: 'q1' }, 8], [{ message: 'm1' }, 10]] as const) {
    now = { ...now, ...change };
    await wake('timer-' + pushes);
    assert.equal(ops('open_mr').length, pushes, Object.keys(change)[0]);
  }
});

test('Core not answering dispatch_basis fails the run, not the dispatch', async () => {
  const { wake, dispatches, summaries } = chiefHost('silent', [action('dispatch', { text: 'Go' })], () => ({ code: 2, reply: { message: 'busy' } }));
  await wake('message-1');
  assert.deepEqual([await dispatches(), summaries[0]], [[], 'failed']);
});

test('a question is about the request or the turn its target names, whatever event woke the Chief', async () => {
  const native = { pending: [{ id: 'turn-1' }], requests: [{ id: 'A', state: 'open' }, { id: 'B', state: 'open' }, { id: 'old', state: 'answered' }] };
  const cases: Array<[string | null, string | undefined]> = [['A', 'native-request:A'], ['turn-1', 'native-turn:profile-1:work:turn-1:unconfirmed'],
    ['old', undefined], ['work', undefined], [null, undefined]];
  for (const [target, about] of cases) {
    const { wake, state, ops } = chiefHost('about-' + target, [action('ask', { target, question: 'Approve?', basis: 'It waits' })], () => ({ code: 2, reply: {} }));
    state.native = native;
    await wake('native-request:B', 'native.request');
    assert.equal(ops('ask')[0]!.about, about, 'target ' + target);
  }
});

const HOUR = 3_600_000;

test('a turn without a result wakes the Chief after an hour, again while it still runs, and not once it settled', async t => {
  t.mock.timers.enable({ apis: ['Date'], now: Date.now() });
  const { wake, later, timers, state } = chiefHost('fallback', [], () => ({ code: 2, reply: {} }));
  state.native = { pending: [{ id: 'turn-1' }] };
  await wake('message-1');
  assert.deepEqual(await timers(), [['chief:fallback', HOUR]]);

  await later(t, HOUR - 1);
  assert.equal(state.decided.filter(id => id.startsWith('timer:')).length, 0);
  assert.deepEqual(await timers(), [['chief:fallback', 1]]);
  await later(t, 1);
  assert.equal(state.decided.filter(id => id.startsWith('timer:chief:fallback:')).length, 1);
  assert.deepEqual(await timers(), [['chief:fallback', HOUR]], 'the turn still runs');
  await later(t, 1_000);
  await wake('message-2');
  assert.deepEqual(await timers(), [['chief:fallback', HOUR]], 'one timer per Todo: the new one replaces the old');

  state.native = { pending: [] };
  await wake('native-turn:t:turn-1:settled', 'native.settled');
  assert.deepEqual(await timers(), []);
});

test('the fallback timer follows the dispatch, the lane and the Chief\'s own followup', async t => {
  t.mock.timers.enable({ apis: ['Date'], now: Date.now() });
  const { wake, timers, state } = chiefHost('fallback-rule', [], () => ({ code: 0, reply: pinned }), () => ({ code: 3, reply: { message: 'unconfirmed' } }));
  const cases: Array<[string, object, Action[], unknown[]]> = [
    ['an idle lane', { pending: [] }, [], []],
    ['a turn of the user', { pending: [{ id: 'turn-1' }] }, [], [['chief:fallback', HOUR]]],
    ['a followup of the Chief', { pending: [{ id: 'turn-1' }] }, [action('followup', { seconds: 60 })], [60_000]],
    ['a lane nobody can read', { error: 'native host is not running' }, [], [['chief:fallback', HOUR]]],
    ['a dispatch in this decision, then unsettled', { pending: [] }, [action('dispatch', { text: 'Go' })], [['chief:fallback', HOUR]]],
    ['an unsettled dispatch of an earlier decision', { pending: [] }, [], [['chief:fallback', HOUR]]],
  ];
  for (const [name, native, actions, expected] of cases) {
    Object.assign(state, { native, actions });
    await wake('message ' + name);
    const left = await timers();
    assert.deepEqual(name.startsWith('a followup') ? left.map(([, due]) => due) : left.filter(([id]) => id === 'chief:fallback'), expected, name);
  }
});

test('an MR request without a result wakes the Chief after an hour, and one with a result does not', async t => {
  t.mock.timers.enable({ apis: ['Date'], now: Date.now() });
  for (const [name, code, expected] of [['unsettled', 3, [['chief:fallback', HOUR]]], ['settled', 0, []]] as const) {
    const { wake, later, timers, state } = chiefHost('fallback-mr-' + name, [action('open_mr')], () => ({ code: 0, reply: { candidate: 'c1', facts: {} } }),
      () => ({ code, reply: code ? { message: 'unconfirmed' } : { status: 'confirmed', receipt: { mr: 7 } } }));
    state.native = { pending: [] };
    state.once = true;
    await wake('message-1');
    assert.deepEqual(await timers(), expected, name);
    await later(t, HOUR);
    assert.equal(state.decided.filter(id => id.startsWith('timer:chief:fallback:')).length, expected.length, name);
    assert.deepEqual(await timers(), expected, name);
  }
});

test('events that arrive while the Chief\'s model is down are each decided once when it is back', async t => {
  t.mock.timers.enable({ apis: ['Date'], now: Date.now() });
  const { wake, later, state } = chiefHost('down', [], () => ({ code: 2, reply: {} }));
  state.down = true;
  await wake('message-1', 'human.message', ['effect.confirmed', 'native.settled']);
  for (let failure = 0; failure < 8; failure++) await later(t, 30 * 60_000);
  assert.deepEqual(state.decided, []);
  state.down = false;
  await later(t, 30 * 60_000);
  await later(t, 30 * 60_000);
  assert.deepEqual(state.decided.sort(), ['effect.confirmed', 'message-1', 'native.settled']);
});
