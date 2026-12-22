import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, test } from 'node:test';
import { listCommittedEffects, type Scope } from '@superagent/core';
import { openSqliteDocumentReader } from '@superagent/core/adapters/sqlite';
import type { Bridge } from './chief.ts';
import { supervise, type Resolution } from './supervision.ts';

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
  const pass = (now: number, receipts: Array<{ todo: string; eventId: string }> = [], resolutions: Resolution[] = []) =>
    supervise({ root, profile, tasks: [{ todo: 'work', intervalMs: 60_000 }], receipts, resolutions }, now, bridge);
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

test('a person rules out a dispatch the host cannot speak for', async () => {
  const { pass, ops, committed } = host('person', () => ({ code: 3, reply: { message: 'native command result unconfirmed' } }));
  await pass(1_000);
  const word = { todo: 'work', operationId: intent.operationId, evidence: 'no Worker process is left' };
  await pass(2_000, [], [word]);
  await pass(3_000, [], [word]);
  assert.deepEqual((await committed()).map(effect => [effect.state, effect.settledBy, effect.personEvidence]),
    [['failed', 'person', word.evidence]]);
  assert.equal(ops('pipeline_followup').filter(check => (check.event as string).endsWith(':failed')).length, 1);
  assert.equal(ops('dispatch').length, 1);
});
