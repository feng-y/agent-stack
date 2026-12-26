import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, test } from 'node:test';
import { SuperAgent, type AgentDefinition } from '@superagent/core';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { hoopoeExecutors, OPEN_MR, type Bridge } from './chief.ts';
import {
  effectScopesFor, humanIntent, recordCiFeedback, recordHumanSends, resolveFromInbox, scopeOf, scopesFor, settleFromInbox, type HumanSend, type Poll,
} from './host.ts';

const dir = mkdtempSync(join(tmpdir(), 'hoopoe-human-'));
after(() => rmSync(dir, { recursive: true, force: true }));
const profile = 'profile-1';
const todoA = scopeOf(profile, 'todo-a');
const human: HumanSend = { id: 'message-1', todo: 'todo-a', address: 'w1', message: 'inspect the failure', revision: 3 };
const definition: AgentDefinition = { instructions: () => 'test', runtime: () => ({ run: async () => ({ state: 'completed' }) }), approve: () => 'allow' };

test('a person message becomes one effect and its action journal owns the send', async () => {
  const sends: string[] = [];
  let authorizes = 0;
  const bridge: Bridge = async request => {
    if (request.op === 'authorize') { authorizes++; return { code: 0, reply: { decision: 'allow' } }; }
    if (request.op === 'human_send') { sends.push(request.actionId as string); return { code: 0, reply: { status: 'confirmed', receipt: { action: request.actionId } } }; }
    if (request.op === 'human_status') return { code: 0, reply: { status: 'confirmed' } };
    return { code: 2, reply: { message: 'unexpected ' + request.op } };
  };
  const store = new SqliteDocumentStore(join(dir, 'human.db'));
  const agent: SuperAgent = new SuperAgent({ store, instanceId: 'hoopoe-human', scopes: [todoA],
    definition, effects: hoopoeExecutors(bridge, () => agent) });

  await recordHumanSends(agent, profile, [human]);
  await recordHumanSends(agent, profile, [human]);
  const recorded = await agent.effects.list(todoA);
  assert.deepEqual(recorded.map(effect => [effect.operationId, effect.kind, effect.state, effect.maxAttempts]),
    [['hoopoe:human:message-1', 'hoopoe.human', 'pending', 10]]);
  await agent.dispatchEffects();
  await agent.dispatchEffects();
  assert.deepEqual(sends, ['message-1'], 'the action journal sends once for repeated polls');
  assert.equal(authorizes, 0, 'a person message is authorized by its action row, not the Chief gate');
  assert.equal((await agent.effects.get(todoA, 'hoopoe:human:message-1'))?.state, 'confirmed');
  store.close();
});

test('manual mode removes every Todo scope and auto restores the same pending effects', () => {
  const manual: Poll = { profile, mode: 'manual', todos: ['todo-a'], events: [] };
  assert.deepEqual(scopesFor(manual), [scopeOf(profile, null)]);
  const auto: Poll = { ...manual, mode: 'auto' };
  assert.deepEqual(scopesFor(auto), [scopeOf(profile, null), todoA]);
});

test('manual pauses Chief Runs but still dispatches the effects of a Todo with a queued person message', () => {
  const manual: Poll = { profile, mode: 'manual', todos: [], events: [], human: [human, { ...human, id: 'message-2' }] };
  assert.deepEqual(scopesFor(manual), [scopeOf(profile, null)]);
  assert.deepEqual(effectScopesFor(manual), [scopeOf(profile, null), todoA]);
  const recovering = { ...manual, todos: ['todo-b'], human: [] };
  assert.deepEqual(scopesFor(recovering), [scopeOf(profile, null)]);
  assert.deepEqual(effectScopesFor(recovering), [scopeOf(profile, null), scopeOf(profile, 'todo-b')]);
  const auto: Poll = { profile, mode: 'auto', todos: ['todo-a', 'todo-b'], events: [], human: [] };
  assert.deepEqual(effectScopesFor(auto), scopesFor(auto));
  const ended: Poll = { ...auto, todos: ['todo-b'], settling: ['todo-a'] };
  assert.deepEqual(scopesFor(ended), [scopeOf(profile, null), scopeOf(profile, 'todo-b')]);
  assert.deepEqual(effectScopesFor(ended), [scopeOf(profile, null), scopeOf(profile, 'todo-b'), todoA]);
});

test('a manual Profile delivers the person message and preserves the last completion attempt', async () => {
  const poll: Poll = { profile, mode: 'manual', todos: ['todo-a'], events: [], human: [human] };
  let now = 1000;
  const calls: string[] = [];
  const bridge: Bridge = async request => {
    if (request.op === 'authorize') return { code: 0, reply: { decision: poll.mode === 'manual' ? 'defer' : 'allow' } };
    calls.push(String(request.op));
    return { code: 0, reply: { status: 'confirmed' } };
  };
  const store = new SqliteDocumentStore(join(dir, 'manual-completion.db'));
  const agent: SuperAgent = new SuperAgent({ store, instanceId: 'manual-completion', definition, clock: () => now,
    scopes: () => Promise.resolve(scopesFor(poll)), effectScopes: () => Promise.resolve(effectScopesFor(poll)),
    effectRetryDelayMs: 10, effects: hoopoeExecutors(bridge, () => agent) });
  const completion = { kind: 'hoopoe.update', target: 'todo-a', input: { status: 'completed' }, authorization: {}, maxAttempts: 1 };
  try {
    await agent.effects.record(todoA, { ...completion, operationId: 'complete' });
    await recordHumanSends(agent, profile, [human]);
    await agent.dispatchEffects();
    const held = await agent.effects.get(todoA, 'complete');
    assert.deepEqual([held?.state, held?.attempts, calls], ['pending', 0, ['human_send']]);
    poll.mode = 'auto';
    now += 10;
    await agent.dispatchEffects();
    assert.deepEqual(calls, ['human_send', 'update']);
    assert.equal((await agent.effects.get(todoA, 'complete'))?.state, 'confirmed');

    await agent.effects.record(todoA, { ...completion, operationId: 'blocked-complete' });
    await recordHumanSends(agent, profile, [{ ...human, id: 'next' }]);
    await agent.dispatchEffects();
    assert.equal((await agent.effects.get(todoA, 'blocked-complete'))?.state, 'denied');
    assert.deepEqual(calls, ['human_send', 'update', 'human_send']);
  } finally { store.close(); }
});

test('a person settlement closes the action only when it settled the effect, or replays that same settlement', async () => {
  const settles: unknown[] = [];
  const bridge: Bridge = async request => {
    if (request.op === 'human_settle') { settles.push([request.outcome, request.evidence]); return { code: 0, reply: { state: request.outcome } }; }
    return { code: 2, reply: { message: 'unexpected ' + request.op } };
  };
  const store = new SqliteDocumentStore(join(dir, 'settle.db'));
  const agent: SuperAgent = new SuperAgent({ store, instanceId: 'hoopoe-settle', scopes: [todoA], definition, effects: hoopoeExecutors(bridge, () => agent) });
  const operationId = humanIntent(human).operationId;
  await agent.effects.record(todoA, humanIntent(human));
  const [claimed] = await agent.effects.claim(todoA, { instance: 'in-flight' });
  assert.deepEqual(await settleFromInbox(agent, bridge, todoA, { operationId, outcome: 'absent', evidence: 'no message on screen' }), { state: 'claimed' });
  assert.deepEqual(settles, [], 'an in-flight send keeps its action');
  await agent.effects.unknown(todoA, operationId, claimed!.claim!.id, 'receipt lost');
  assert.deepEqual(await settleFromInbox(agent, bridge, todoA, { operationId, outcome: 'absent', evidence: ' no message on screen ' }),
    { state: 'failed', humanAction: 'absent' });
  assert.deepEqual(await settleFromInbox(agent, bridge, todoA, { operationId, outcome: 'absent', evidence: 'no message on screen' }),
    { state: 'failed', humanAction: 'absent' }, 'a crash replay of the same settlement closes the action again');
  assert.deepEqual(await settleFromInbox(agent, bridge, todoA, { operationId, outcome: 'confirmed', evidence: 'it arrived' }), { state: 'failed' });
  assert.deepEqual(settles, [['absent', ' no message on screen '], ['absent', 'no message on screen']]);
  store.close();
});

test('a person settlement of an unknown open_mr closes the action row of its push too, also when the first try failed', async () => {
  const settles: unknown[] = [];
  let down = true;
  const bridge: Bridge = async request => {
    settles.push(request);
    return down ? { code: 3, reply: { message: 'killed' } } : { code: 0, reply: { state: request.outcome } };
  };
  const store = new SqliteDocumentStore(join(dir, 'settle-mr.db'));
  const agent: SuperAgent = new SuperAgent({ store, instanceId: 'hoopoe-settle-mr', scopes: [todoA], definition, effects: hoopoeExecutors(bridge, () => agent) });
  const operationId = 'hoopoe:message-1:0:open_mr', payload = { operationId, outcome: 'absent', evidence: 'no MR in GitLab' } as const;
  await agent.effects.record(todoA, { operationId, kind: OPEN_MR, target: 'todo-a', input: { candidate: 'c1' }, authorization: {}, maxAttempts: 1 });
  const [claimed] = await agent.effects.claim(todoA, { instance: 'in-flight' });
  await agent.effects.unknown(todoA, operationId, claimed!.claim!.id, 'receipt lost');
  await assert.rejects(settleFromInbox(agent, bridge, todoA, payload), /human_settle: killed/);
  assert.equal((await agent.effects.get(todoA, operationId))?.state, 'failed', 'the Effect is settled first');
  down = false;
  for (let again = 0; again < 2; again++) assert.deepEqual(await settleFromInbox(agent, bridge, todoA, payload), { state: 'failed', humanAction: 'absent' });
  assert.deepEqual(settles, Array(3).fill({ op: 'human_settle', todo: 'todo-a', turn: operationId, input: { candidate: 'c1' },
    outcome: 'absent', evidence: 'no MR in GitLab' }));
  store.close();
});

test('an inbox resolution is validated before it reaches the effect store', async () => {
  const store = new SqliteDocumentStore(join(dir, 'resolve.db'));
  const agent: SuperAgent = new SuperAgent({ store, instanceId: 'hoopoe-resolve', scopes: [todoA], definition,
    effects: hoopoeExecutors(async () => ({ code: 2, reply: { message: 'unused' } }), () => agent) });
  await agent.effects.record(todoA, humanIntent(human));
  await assert.rejects(resolveFromInbox(agent, todoA, { operationId: humanIntent(human).operationId, outcome: 'unknown', evidence: 'checked' }),
    { code: 'effect_outcome_invalid' });
  await assert.rejects(resolveFromInbox(agent, todoA, { operationId: humanIntent(human).operationId, outcome: 'absent', evidence: ' ' }),
    { code: 'effect_evidence_required' });
  await assert.rejects(resolveFromInbox(agent, todoA, { outcome: 'absent', evidence: 'checked' }),
    { code: 'effect_operation_required' });
  assert.equal(await resolveFromInbox(agent, todoA, { operationId: humanIntent(human).operationId, outcome: 'absent', evidence: 'worker has no such message' }), undefined);
  store.close();
});


test('Pipeline actions use the existing Core bridge under a durable SuperAgent effect', async () => {
  const calls: string[] = [];
  const authorized: unknown[] = [];
  const bridge: Bridge = async request => {
    if (request.op === 'authorize') {
      authorized.push(request.input);
      return { code: 0, reply: { decision: 'allow' } };
    }
    if (request.op === 'pipeline') {
      calls.push(String(request.operation));
      return { code: 0, reply: { status: 'confirmed', receipt: { operation: request.operation } } };
    }
    return { code: 2, reply: { message: 'unexpected ' + request.op } };
  };
  const store = new SqliteDocumentStore(join(dir, 'pipeline-effect.db'));
  const agent: SuperAgent = new SuperAgent({ store, instanceId: 'hoopoe-pipeline', scopes: [todoA], definition,
    effects: hoopoeExecutors(bridge, () => agent) });
  try {
    await agent.effects.record(todoA, { operationId: 'pipeline-phase', kind: 'hoopoe.pipeline', target: 'todo-a',
      input: { operation: 'phase', phaseKey: 'review' }, authorization: {}, maxAttempts: 1 });
    await agent.dispatchEffects();
    assert.deepEqual(calls, ['phase']);
    assert.deepEqual(authorized, [{ operation: 'phase', phaseKey: 'review' }]);
    assert.equal((await agent.effects.get(todoA, 'pipeline-phase'))?.state, 'confirmed');
  } finally { store.close(); }
});

test('an unknown merge stays unknown until the status probe reads its Core row', async () => {
  const probes: unknown[] = [];
  let remote = 'unknown';
  let executed = 0;
  const bridge: Bridge = async request => {
    if (request.op === 'authorize') return { code: 0, reply: { decision: 'allow' } };
    if (request.op === 'pipeline') {
      executed += 1;
      return { code: 3, reply: { error: 'unknown', message: 'merge action m1: remote outcome is unknown' } };
    }
    if (request.op === 'pipeline_status') {
      probes.push({ operationId: request.operationId, operation: request.operation, revision: request.revision });
      return { code: 0, reply: remote === 'merged' ? { status: 'confirmed', receipt: { action: 'm1' } } : { status: 'unknown' } };
    }
    return { code: 2, reply: { message: 'unexpected ' + request.op } };
  };
  const store = new SqliteDocumentStore(join(dir, 'pipeline-merge.db'));
  const agent: SuperAgent = new SuperAgent({ store, instanceId: 'hoopoe-merge', scopes: [todoA], definition,
    effects: hoopoeExecutors(bridge, () => agent) });
  try {
    await agent.effects.record(todoA, { operationId: 'pipeline-merge', kind: 'hoopoe.pipeline', target: 'todo-a',
      input: { operation: 'merge', revision: 7 }, authorization: {}, maxAttempts: 1 });
    await agent.dispatchEffects();
    assert.equal((await agent.effects.get(todoA, 'pipeline-merge'))?.state, 'unknown');
    remote = 'merged';
    await agent.dispatchEffects();
    const probe = { operationId: 'pipeline-merge', operation: 'merge', revision: 7 };
    assert.deepEqual({ executed, probes }, { executed: 1, probes: [probe, probe] });
    assert.equal((await agent.effects.get(todoA, 'pipeline-merge'))?.state, 'confirmed');
  } finally { store.close(); }
});

test("a decision's later effects expect the revision its own earlier writes proved, never another run's", async () => {
  const seen: Array<[string, unknown]> = [];
  let phaseFence: object | undefined = { from: 5, to: 6 };
  const bridge: Bridge = async request => {
    if (request.op === 'authorize') return { code: 0, reply: { decision: 'allow' } };
    seen.push([String(request.operationId), request.revision]);
    if (request.operationId === 'other-update') return { code: 0, reply: { status: 'confirmed', receipt: { revision: 9, fence: { from: 5, to: 9 } } } };
    if (request.op === 'pipeline') return { code: 0, reply: { status: 'confirmed', receipt: { operation: 'phase', ...(phaseFence ? { fence: phaseFence } : {}) } } };
    if (request.op === 'send') return { code: 0, reply: { status: 'confirmed', receipt: { action: 'a1' } } };
    if (request.op === 'update') return { code: 0, reply: { status: 'confirmed', receipt: { revision: 7, fence: { from: 6, to: 7 } } } };
    return { code: 2, reply: { message: 'unexpected ' + request.op } };
  };
  for (const [name, fence] of [['fenced', { from: 5, to: 6 }], ['unfenced', undefined]] as const) {
    seen.length = 0;
    phaseFence = fence;
    const store = new SqliteDocumentStore(join(dir, `fence-${name}.db`));
    const agent: SuperAgent = new SuperAgent({ store, instanceId: 'hoopoe-fence-' + name, scopes: [todoA], definition,
      effects: hoopoeExecutors(bridge, () => agent) });
    const basis = (run: string, seq: number) => ({ todo: 'todo-a', revision: 5, run, seq });
    try {
      await agent.effects.record(todoA, { operationId: 'other-update', kind: 'hoopoe.update', target: 'todo-a',
        input: { todo: 'todo-a', revision: 5, status: 'active' }, authorization: basis('r0', 0), maxAttempts: 1 });
      await agent.effects.record(todoA, { operationId: 'phase', kind: 'hoopoe.pipeline', target: 'todo-a',
        input: { todo: 'todo-a', revision: 5, operation: 'phase' }, authorization: basis('r1', 0), maxAttempts: 1 });
      await agent.effects.record(todoA, { operationId: 'send', kind: 'hoopoe.send', target: 't1',
        input: { todo: 'todo-a', revision: 5, text: 'go' }, authorization: basis('r1', 1), maxAttempts: 1 });
      await agent.effects.record(todoA, { operationId: 'update', kind: 'hoopoe.update', target: 'todo-a',
        input: { todo: 'todo-a', revision: 5, status: 'reviewing' }, authorization: basis('r1', 2), maxAttempts: 1 });
      await agent.dispatchEffects();
      const expected = fence ? 6 : 5;
      assert.deepEqual(seen, [['other-update', 5], ['phase', 5], ['send', expected], ['update', expected]], name);
    } finally { store.close(); }
  }
});

test("a decision's later write waits for its earlier write's unknown outcome instead of using the old revision", async () => {
  let now = 1_000_000;
  const updates: Array<[string, unknown]> = [];
  let lost = true;
  const bridge: Bridge = async request => {
    if (request.op === 'authorize') return { code: 0, reply: { decision: 'allow' } };
    if (request.op !== 'update') return { code: 2, reply: { message: 'unexpected ' + request.op } };
    updates.push([String(request.operationId), request.revision]);
    if (request.operationId === 'first' && lost) { lost = false; return { code: 3, reply: { message: 'receipt lost' } }; }
    const revision = request.revision as number;
    return { code: 0, reply: { status: 'confirmed', receipt: { revision: revision + 1, fence: { from: revision, to: revision + 1 } } } };
  };
  const store = new SqliteDocumentStore(join(dir, 'fence-wait.db'));
  const agent: SuperAgent = new SuperAgent({ store, instanceId: 'hoopoe-fence-wait', scopes: [todoA], definition, clock: () => now,
    effects: hoopoeExecutors(bridge, () => agent) });
  const basis = (seq: number) => ({ todo: 'todo-a', revision: 5, run: 'r1', seq });
  try {
    await agent.effects.record(todoA, { operationId: 'first', kind: 'hoopoe.update', target: 'todo-a',
      input: { todo: 'todo-a', revision: 5, status: 'active' }, authorization: basis(0), maxAttempts: 3 });
    await agent.effects.record(todoA, { operationId: 'second', kind: 'hoopoe.update', target: 'todo-a',
      input: { todo: 'todo-a', revision: 5, status: 'reviewing' }, authorization: basis(1), maxAttempts: 3 });
    await agent.dispatchEffects();
    assert.deepEqual(updates, [['first', 5]], 'the second write did not run behind an unknown first write');
    now += 60_000;
    await agent.dispatchEffects();
    assert.deepEqual(updates, [['first', 5], ['first', 5], ['second', 6]]);
    assert.equal((await agent.effects.get(todoA, 'second'))?.state, 'confirmed');
  } finally { store.close(); }
});

test('only confirmed failures reach the reporting Worker once, including after an unknown result', async () => {
  const sends: unknown[] = [];
  const bridge: Bridge = async request => {
    if (request.op === 'authorize') return { code: 0, reply: { decision: 'allow' } };
    if (request.op === 'status') return { code: 0, reply: { status: 'unknown' } };
    assert.equal(request.op, 'send');
    sends.push(request);
    return { code: 3, reply: { message: 'receipt lost' } };
  };
  const store = new SqliteDocumentStore(join(dir, 'ci.db'));
  const agent: SuperAgent = new SuperAgent({ store, instanceId: 'ci', scopes: [todoA], definition,
    effects: hoopoeExecutors(bridge, () => agent) });
  const fact = { todo: 'todo-a', workerId: 'dev', address: 'w1', routeEpoch: 'epoch', goalRevision: 3,
    dispatch: 'launch', candidate: 'a'.repeat(40), worktree: '/work', checks: { test: { status: 'running' } } };
  try {
    await recordCiFeedback(agent, profile, [fact]);
    assert.equal((await agent.effects.list(todoA)).length, 0);
    const red = { ...fact, checks: { test: { status: 'failed' }, build: { status: 'timed_out' }, lint: { status: 'running' } } };
    await recordCiFeedback(agent, profile, [red, red]);
    await agent.dispatchEffects();
    await recordCiFeedback(agent, profile, [{ ...red, checks: { ...red.checks, lint: { status: 'failed' } } }]);
    await agent.dispatchEffects();
    assert.equal(sends.length, 1);
    const sent = sends[0] as { text: string; ciFeedback: { checks: object } };
    assert.match(sent.text, /test.*failed/);
    assert.match(sent.text, /只分析|不授权修改/);
    assert.ok(!('repair_of' in sent));
    assert.doesNotMatch(sent.text, /lint/);
    assert.deepEqual(Object.keys(sent.ciFeedback.checks).sort(), ['build', 'test']);
    assert.equal((await agent.effects.list(todoA))[0]?.state, 'unknown');
    const authorized = { ...red, canRepair: true, candidate: 'b'.repeat(40), dispatch: 'revision' };
    await recordCiFeedback(agent, profile, [authorized, authorized]);
    await agent.dispatchEffects();
    assert.equal(sends.length, 2);
    const repair = sends[1] as { text: string; repair_of: string };
    assert.equal(repair.repair_of, 'revision');
    assert.match(repair.text, /修复.*测试.*SHA/);
    assert.match(repair.text, /禁止推送/);
    await recordCiFeedback(agent, profile, [{ ...authorized, dispatch: 'cancelled', candidate: 'c'.repeat(40),
      checks: { test: { status: 'canceled' }, build: { status: 'timed_out' } } }]);
    await agent.dispatchEffects();
    assert.equal(sends.length, 3);
    assert.ok(!('repair_of' in (sends[2] as object)));
  } finally { store.close(); }
});

test('busy Workers preserve both sends beyond the retry limit and across a host restart', async () => {
  let now = 1000;
  let busy = true;
  const sent: string[] = [];
  const bridge: Bridge = async request => {
    if (request.op === 'authorize') return { code: 0, reply: { decision: 'allow' } };
    if (busy) return { code: 0, reply: { status: 'deferred' } };
    sent.push(String(request.op));
    return { code: 0, reply: { status: 'confirmed' } };
  };
  for (const instanceId of ['before', 'after']) {
    const store = new SqliteDocumentStore(join(dir, 'busy.db'));
    const agent: SuperAgent = new SuperAgent({ store, instanceId, definition, clock: () => now,
      scopes: [todoA], effectRetryDelayMs: 10, effects: hoopoeExecutors(bridge, () => agent) });
    try {
      if (busy) {
        await recordHumanSends(agent, profile, [human]);
        await agent.effects.record(todoA, { operationId: 'chief', kind: 'hoopoe.send', target: 'w2',
          input: { todo: 'todo-a', text: 'go' }, authorization: {} });
        for (let i = 0; i < 11; i++) {
          await agent.dispatchEffects();
          now += 10;
          assert.deepEqual((await agent.effects.list(todoA)).map(e => [e.state, e.attempts, e.dueAt]),
            [['pending', 0, now], ['pending', 0, now]]);
        }
        busy = false;
      } else {
        await agent.dispatchEffects();
        await agent.dispatchEffects();
        assert.deepEqual(sent.sort(), ['human_send', 'send']);
        assert.deepEqual((await agent.effects.list(todoA)).map(e => e.state), ['confirmed', 'confirmed']);
      }
    } finally { store.close(); }
  }
});

test('an active update waits for its own deferred send without adopting external revisions', async () => {
  for (const external of [false, true]) {
    let now = 1000;
    let revision = 1;
    const calls: string[] = [];
    const bridge: Bridge = async request => {
      if (request.op === 'authorize') return { code: 0, reply: { decision: 'allow' } };
      if (request.revision !== revision) return { code: 0, reply: { status: 'failed', retryable: false, error: 'stale' } };
      if (request.op === 'send' && now === 1000) return { code: 0, reply: { status: 'deferred' } };
      calls.push(String(request.op));
      if (request.op === 'update') revision++;
      return { code: 0, reply: { status: 'confirmed' } };
    };
    const store = new SqliteDocumentStore(join(dir, `send-before-update-${external}.db`));
    const agent: SuperAgent = new SuperAgent({ store, instanceId: 'send-before-update', scopes: [todoA], definition,
      clock: () => now, effectRetryDelayMs: 10, effects: hoopoeExecutors(bridge, () => agent) });
    const basis = { todo: 'todo-a', revision: 1, run: 'r1' };
    try {
      await agent.effects.record(todoA, { operationId: 'send', kind: 'hoopoe.send', target: 'w1',
        input: { revision: 1, text: 'go' }, authorization: { ...basis, seq: 0 } });
      await agent.effects.record(todoA, { operationId: 'update', kind: 'hoopoe.update', target: 'todo-a',
        input: { revision: 1, status: 'active' }, authorization: { ...basis, seq: 1 } });
      await agent.dispatchEffects();
      assert.deepEqual(calls, []);
      assert.equal((await agent.effects.get(todoA, 'update'))?.attempts, 0);
      if (external) revision++;
      now += 10;
      await agent.dispatchEffects();
      assert.deepEqual(calls, external ? [] : ['send', 'update']);
      const state = external ? 'failed' : 'confirmed';
      assert.deepEqual((await agent.effects.list(todoA)).map(e => e.state), [state, state]);
    } finally { store.close(); }
  }
});
