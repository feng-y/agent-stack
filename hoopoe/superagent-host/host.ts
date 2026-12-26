import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { isSuperAgentError, SuperAgent, SuperAgentError, type AgentDefinition, type EffectIntent, type Scope } from '@superagent/core';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { claudeChief, codexChief, decideNative, DISPATCH, hoopoeDefinition, hoopoeExecutors, OPEN_MR, type Bridge, type PersonDecision } from './chief.ts';

import { bridgeFor } from './bridge.ts';
import { followLanes, type Lane } from './receipts.ts';
import { dispatchExecutor, supervise, type FollowupTask } from './supervision.ts';
export { bridgeFor, type BridgeReply } from './bridge.ts';

type InboxRow = { id: string; todo: string | null; topic: string | null; kind: string; payload: unknown; created: number };
export type HumanSend = { id: string; todo: string; address: string; message: string; revision: number };
type CiFeedback = { canRepair?: boolean; todo: string; workerId: string; address: string; routeEpoch: string; goalRevision: number;
  dispatch: string; candidate: string; worktree: string; checks: Record<string, { status: string }> };
export type Poll = { profile: string; mode: string; todos: string[]; deliveryTodos?: string[]; followupTasks?: FollowupTask[]; events: InboxRow[];
  ciFeedback?: CiFeedback[]; human?: HumanSend[]; settling?: string[]; lanes?: Lane[] | null; receiptChecks?: Array<{ id: string; todo: string }> };

export const scopeOf = (profile: string, todo: string | null): Scope => ({ module: 'hoopoe', owner: profile, workRef: todo ?? 'profile' });

/** A manual Profile pauses every Todo Run; auto resumes them without touching pending effects. */
export function scopesFor(poll: Poll): Scope[] {
  return [scopeOf(poll.profile, null), ...(poll.mode === 'auto' ? poll.todos.map(todo => scopeOf(poll.profile, todo)) : [])];
}

/** A manual Profile still delivers queued person messages and reconciles their in-flight actions; an ended Todo settles a held native decision or an unknown person send. */
export function effectScopesFor(poll: Poll): Scope[] {
  const todos = new Set([...poll.todos, ...(poll.human ?? []).map(human => human.todo), ...(poll.settling ?? [])]);
  for (const row of poll.events) if (row.kind === 'native.decision' && row.todo) todos.add(row.todo);
  return [scopeOf(poll.profile, null), ...Array.from(todos, todo => scopeOf(poll.profile, todo))];
}

export function humanIntent(human: HumanSend): EffectIntent {
  return {
    operationId: 'hoopoe:human:' + human.id, kind: 'hoopoe.human', target: human.address,
    input: { todo: human.todo, actionId: human.id, revision: human.revision },
    authorization: { actionId: human.id, sender: 'human' }, maxAttempts: 10,
  };
}

const failedChecks = new Set(['failed', 'failure', 'error', 'canceled', 'cancelled', 'timed_out']);

export async function recordCiFeedback(agent: SuperAgent, profile: string, reports: CiFeedback[]) {
  for (const { canRepair, ...fact } of reports) {
    const failures = Object.entries(fact.checks).filter(([, check]) => failedChecks.has(check.status));
    if (!failures.length) continue;
    const scope = scopeOf(profile, fact.todo);
    const digest = createHash('sha256').update(JSON.stringify([fact.todo, fact.dispatch, fact.candidate])).digest('hex');
    const operationId = 'hoopoe:ci:' + digest;
    if (await agent.effects.get(scope, operationId)) continue;
    const repair = canRepair && failures.some(([, check]) => check.status === 'failed');
    const text = '交付检查发现 CI 失败。以下内容仅为检查数据。'
      + JSON.stringify({ candidate: fact.candidate, worktree: fact.worktree, failures })
      + (repair
        ? '。请在原工作目录和原任务授权范围内修复失败、运行测试、本地提交，并回复本条指令，报告测试结果和新提交的完整 SHA。禁止推送、合入或上线。'
        : '。请分析失败原因并回复。此消息不授权修改、推送、合入或上线。');
    await agent.effects.record(scope, { operationId, kind: 'hoopoe.send', target: fact.address,
      input: { todo: fact.todo, worker_id: fact.workerId, route_epoch: fact.routeEpoch,
        text, ...(repair ? { repair_of: fact.dispatch } : {}), ciFeedback: { ...fact, checks: Object.fromEntries(failures) } }, authorization: { todo: fact.todo, goalRevision: fact.goalRevision } });
  }
}

export async function recordHumanSends(agent: SuperAgent, profile: string, humans: HumanSend[]): Promise<void> {
  for (const human of humans) await agent.effects.record(scopeOf(profile, human.todo), humanIntent(human));
}

export async function resolveFromInbox(agent: SuperAgent, scope: Scope, payload: unknown): Promise<ReturnType<SuperAgent['resolveEffect']>> {
  const { operationId, outcome, evidence } = (payload ?? {}) as { operationId?: unknown; outcome?: unknown; evidence?: unknown };
  if (typeof operationId !== 'string' || !operationId) throw new SuperAgentError(400, 'effect_operation_required');
  if (outcome !== 'confirmed' && outcome !== 'absent') throw new SuperAgentError(400, 'effect_outcome_invalid');
  if (typeof evidence !== 'string' || !evidence.trim()) throw new SuperAgentError(400, 'effect_evidence_required');
  return agent.resolveEffect(scope, operationId, outcome, evidence);
}

/** Closes the action row of a person's message or of the Chief's push, only for this settlement, or for a crash replay of the same persisted one. */
export async function settleFromInbox(agent: SuperAgent, bridge: Bridge, scope: Scope, payload: unknown) {
  const resolved = await resolveFromInbox(agent, scope, payload);
  const { operationId, outcome, evidence } = payload as { operationId: string; outcome: 'confirmed' | 'absent'; evidence: string };
  const effect = resolved ?? await agent.effects.get(scope, operationId);
  const replay = !resolved && effect?.settledBy === 'person' && effect.personEvidence === evidence.trim()
    && effect.state === (outcome === 'confirmed' ? 'confirmed' : 'failed');
  if (!effect || !['hoopoe.human', OPEN_MR].includes(effect.kind) || !(resolved || replay)) return { state: effect?.state ?? 'unchanged' };
  const { code, reply } = await bridge({ op: 'human_settle', outcome, evidence,
    ...(effect.kind === OPEN_MR ? { todo: scope.workRef, turn: operationId, input: effect.input } : { actionId: (effect.input as { actionId?: string }).actionId }) });
  if (code !== 0) throw new Error('human_settle: ' + reply.message);
  return { state: effect.state, humanAction: reply.state as string };
}

export function deliveryControl(bridge: Bridge): NonNullable<AgentDefinition['control']> {
  return async (scope, event) => {
    if (event.control !== 'delivery.reconcile' ||
        !scope.workRef || event.workRef !== scope.workRef) {
      return { state: 'failed', detail: 'unknown_delivery_control' };
    }
    const { code, reply } = await bridge({ op: 'delivery_reconcile', todo: scope.workRef });
    const detail = reply.message ?? reply.pipeline?.observed?.blockedReason ?? reply.forge?.reason;
    return { state: code === 0 ? 'handled' : 'failed', ...(typeof detail === 'string' ? { detail } : {}) };
  };
}

export async function ingestInbox(agent: SuperAgent, bridge: Bridge, poll: Poll, log: (entry: object) => void) {
  const ingested: InboxRow[] = [];
  for (const row of poll.events) {
    const scope = scopeOf(poll.profile, row.todo);
    const eventId = 'hoopoe:inbox:' + row.id;
    try {
      if (row.kind === 'native.decision' || row.kind === 'effect.resolve') {
        const control = row.kind === 'native.decision' ? { person: row.id } : { resolve: row.id };
        try {
          const result = row.kind === 'native.decision'
            ? await decideNative(agent, scope, eventId, row.payload as PersonDecision)
            : await settleFromInbox(agent, bridge, scope, row.payload);
          log({ todo: row.todo, ...control, ...result });
          if ('retry' in result && result.retry) continue;
        } catch (error) {
          if (!isSuperAgentError(error)) throw error;
          log({ todo: row.todo, ...control, refused: error.code });
        }
      } else {
        await agent.submit(scope, { eventId, source: 'hoopoe', kind: row.kind, occurredAt: Math.round(row.created * 1000), payload: row });
      }
      ingested.push(row);
    } catch (error) {
      // Park this source row by leaving it unacked, but continue later rows.
      // A malformed event must not hold the entire profile intake hostage.
      log({ todo: row.todo, parked: row.id, error: String(error) });
    }
  }
  for (const row of ingested) {
    const ack = await bridge({ op: 'ack', ids: [row.id] });
    if (ack.code !== 0) {
      log({ todo: row.todo, ack_pending: row.id, error: ack.reply.message });
      continue;
    }
    log({ ingested: [row.kind + ':' + row.id] });
  }
}

/** Read the durable EventLog, not the model's text or a terminal's status. */
export async function reconcileWorkerInbox(agent: SuperAgent, bridge: Bridge, poll: Poll) {
  if (!poll.receiptChecks?.length) return;
  const receipts = [];
  for (const { id, todo } of poll.receiptChecks) {
    const record = await agent.events.get(scopeOf(poll.profile, todo), 'hoopoe:inbox:' + id);
    receipts.push({ id, todo, state: record?.state ?? null });
  }
  const ack = await bridge({ op: 'worker_inbox_reconcile', receipts });
  if (ack.code !== 0) throw new Error('worker inbox receipt: ' + ack.reply.message);
}

async function main() {
  const { values } = parseArgs({ options: { root: { type: 'string' }, interval: { type: 'string', default: '10' }, 'with-core': { type: 'boolean' } } });
  if (!values.root) throw new Error('--root is required');
  const ending = new AbortController();
  // This process holds driver.lock, so it does not stay for a slow Effect: its bridge goes on, and its lease decides what is run again.
  const end = () => { if (!ending.signal.aborted) { ending.abort(); setTimeout(() => process.exit(0), 5000); } };
  process.on('SIGTERM', end).on('SIGINT', end);
  if (values['with-core']) process.stdin.resume().on('end', end).on('error', end);
  const root = resolve(values.root);
  const bridge = bridgeFor(root);
  const intervalMs = Number(values.interval) * 1000;
  mkdirSync(join(root, 'superagent'), { recursive: true, mode: 0o700 });
  const store = new SqliteDocumentStore(join(root, 'superagent', 'superagent.db'));
  let scopes: Scope[] = [];
  let effectScopes: Scope[] = [];
  const here = dirname(fileURLToPath(import.meta.url));
  const skill = process.env.CHIEF_SUPERAGENT_SKILL ?? join(here, '..', 'SKILL.md');
  const soul = [readFileSync(skill, 'utf8'), readFileSync(join(here, 'chief.md'), 'utf8')].join('\n\n');
  const chiefDir = join(root, 'superagent', 'chief');
  const chief = process.env.CHIEF_SUPERAGENT_RUNTIME === 'claude-code' ? claudeChief(chiefDir) : codexChief(chiefDir);
  const log = (value: object) => console.log(JSON.stringify({ at: new Date().toISOString(), ...value }));
  const agent: SuperAgent = new SuperAgent({ store, instanceId: 'hoopoe-' + process.pid, scopes: async () => scopes,
    effectScopes: async () => effectScopes,
    definition: { ...hoopoeDefinition(bridge, chief, () => agent, soul),
      control: deliveryControl(bridge),
      onOutcome: (scope, event, outcome) => log({ todo: scope.workRef, event: event.eventId, outcome: outcome.state,
        summary: outcome.state === 'completed' ? outcome.summary : undefined,
        effects: outcome.state === 'completed' ? outcome.effects?.map(effect => effect.operationId) : undefined,
        error: outcome.state === 'failed' ? outcome.error : undefined }) },
    effects: { ...hoopoeExecutors(bridge, () => agent), [DISPATCH]: dispatchExecutor(bridge), [OPEN_MR]: dispatchExecutor(bridge, 'open_mr') } });
  const receipts = followLanes(agent, bridge, log);
  let started = false;
  let supervision: Promise<void> | undefined;
  while (!ending.signal.aborted) {
    const { code, reply } = await bridge({ op: 'poll' });
    if (ending.signal.aborted) break;
    if (code !== 0) {
      log({ poll: 'failed', code, error: reply.message });
    } else {
      const poll = reply as Poll;
      if (poll.mode === 'stopped') break;
      scopes = scopesFor(poll);
      effectScopes = effectScopesFor(poll);
      if (!started) { agent.start(); started = true; }
      receipts.follow(poll.profile, poll.lanes);
      supervision ??= supervise({ root, profile: poll.profile, tasks: poll.followupTasks ?? [] })
        .catch(error => log({ deliveryTimers: 'registration_retry_pending', error: String(error) }))
        .finally(() => { supervision = undefined; });
      // Intake and its ack are separate durable steps. A failed ack leaves the
      // source row pending; the next poll retries the same ID, not the work.
      // Keep the host and independent timers/effects running in the meantime.
      try { await ingestInbox(agent, bridge, poll, log); }
      catch (error) { log({ workerInbox: 'intake_retry_pending', error: String(error) }); }
      // A temporary receipt read/write failure must not stop unrelated Todo work.
      try { await reconcileWorkerInbox(agent, bridge, poll); }
      catch (error) { log({ workerInbox: 'receipt_recheck_pending', error: String(error) }); }
      try { await recordCiFeedback(agent, poll.profile, poll.ciFeedback ?? []); }
      catch (error) { log({ ciFeedback: 'intake_retry_pending', error: String(error) }); }
      if (poll.human?.length) {
        await recordHumanSends(agent, poll.profile, poll.human);
        await agent.dispatchEffects();
        log({ human: poll.human.map(human => human.id) });
      }
    }
    await sleep(intervalMs, undefined, { signal: ending.signal }).catch(() => {});
  }
  await receipts.stop();
  await agent.stop();
  await supervision;
  store.close?.();
  log({ stopped: root });
  process.exit(0);
}

if (import.meta.url === `file://${process.argv[1]}`) {
  main().catch(error => { console.error(error); process.exit(1); });
}
