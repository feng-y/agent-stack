import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { isSuperAgentError, listCommittedTimers, SuperAgent, type EffectAuthorization, type EffectExecutor, type Scope } from '@superagent/core';
import { openSqliteDocumentReader, SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { bridgeFor } from './bridge.ts';
import { probe, viaBridge, type Bridge, type Input } from './chief.ts';

export type FollowupTask = { todo: string; intervalMs: number };
/** A settled native turn, identified as `native-turn:<task>:<turn>:settled`, that should check its Todo now. */
export type SettledReceipt = { todo: string; eventId: string };
/** The user's word that a dispatch the host cannot speak for never ran. */
export type Resolution = { todo: string; operationId: string; evidence: string };
type Profile = { root: string; profile: string; tasks: FollowupTask[]; receipts?: SettledReceipt[]; resolutions?: Resolution[] };
const scheduleId = 'hoopoe.followup';
const scopeFor = (owner: string, todo: string): Scope => ({ module: 'hoopoe-followup', owner, workRef: todo });

export async function readFollowupTimer(root: string, profile: string, todo: string) {
  const reader = openSqliteDocumentReader(join(root, 'superagent', 'superagent.db'));
  try {
    const timer = (await listCommittedTimers(reader, scopeFor(profile, todo)))[scheduleId];
    return timer?.workRef === todo && timer.control === 'delivery.reconcile'
      ? { dueAt: timer.dueAt, paused: !!timer.paused }
      : null;
  } finally {
    reader.close();
  }
}

const DISPATCH = 'hoopoe.dispatch';

/** One turn for a native Worker. It has one attempt: for an unknown outcome the host shows the turn or withdraws it. */
export function dispatchExecutor(bridge: Bridge): EffectExecutor {
  const input: Input = async effect => ({ todo: effect.scope.workRef, input: effect.input, authorization: effect.authorization });
  return {
    idempotent: false,
    async authorize(effect): Promise<EffectAuthorization> {
      // With one attempt, a check that could not answer defers; failing here would end the dispatch unsent.
      const { code, reply } = await bridge({ op: 'authorize', kind: effect.kind, ...(await input(effect)) })
        .catch(() => ({ code: 3, reply: {} as Record<string, unknown> }));
      if (code === 0) return reply.decision === 'allow' ? 'allow' : reply.decision === 'defer' ? 'defer' : 'deny';
      return code === 2 ? 'deny' : 'defer';
    },
    execute: viaBridge(bridge, 'dispatch', input),
    status: probe(bridge, 'dispatch_status', input),
  };
}

export async function supervise({ root, profile, tasks, receipts = [], resolutions = [] }: Profile, now = Date.now(), bridge: Bridge = bridgeFor(root)) {
  if (!tasks.length) return;
  const directory = join(root, 'superagent');
  mkdirSync(directory, { recursive: true, mode: 0o700 });
  const store = new SqliteDocumentStore(join(directory, 'superagent.db'));
  const agent: SuperAgent = new SuperAgent({ store, instanceId: 'hoopoe-followup-' + process.pid,
    scopes: tasks.map(task => scopeFor(profile, task.todo)), effects: { [DISPATCH]: dispatchExecutor(bridge) }, definition: {
      instructions: () => '',
      runtime: () => { throw new Error('Pipeline follow-up cannot start a model Run'); },
      control: async (scope, event) => {
        // An effect settlement carries no workRef of its own; its scope names the Todo.
        if ((event.workRef ?? scope.workRef) !== scope.workRef || event.control !== 'delivery.reconcile')
          return { state: 'failed', detail: 'unknown_followup_control' };
        const timer = (await agent.timers.list(scope))[scheduleId];
        if (!timer) return { state: 'failed', detail: 'followup_timer_missing' };
        try {
          // The decider needs each dispatch's state, pins and the plan that authorized it, not its prompt.
          const effects = (await agent.effects.list(scope)).filter(effect => effect.kind === DISPATCH)
            .map(({ operationId, state, input, authorization, receipt, error, settledBy }) => {
              const { text: _text, ...pins } = input as Record<string, unknown>;
              return { operationId, state, receipt, error, settledBy, authorization, input: pins };
            });
          const { code, reply } = await bridge({ op: 'pipeline_followup', profile, todo: scope.workRef,
            event: event.eventId, nextDue: timer.dueAt, effects });
          if (code !== 0) return { state: 'failed', retryable: true, detail: reply.message };
          if (reply.intent) {
            await agent.effects.record(scope, { ...reply.intent, control: 'delivery.reconcile', maxAttempts: 1 }, { eventId: event.eventId })
              .catch(error => {
                // Another check recorded this turn first with other notes; its dispatch stands.
                if (!isSuperAgentError(error) || error.code !== 'effect_conflict') throw error;
              });
          }
          return { state: 'handled', detail: reply.reason ?? reply.state };
        } catch (error) {
          return { state: 'failed', retryable: true, detail: String(error) };
        }
      },
    },
  });
  try {
    for (const task of tasks) {
      await agent.cancelTimer({ module: 'hoopoe', owner: profile, workRef: task.todo }, 'hoopoe.delivery');
      await store.transaction(async db => {
        const scope = scopeFor(profile, task.todo);
        const prior = (await agent.timers.list(scope, db))[scheduleId];
        if (prior?.intervalMs === task.intervalMs) return;
        await agent.timers.put(scope, {
          scheduleId, intervalMs: task.intervalMs, workRef: task.todo, control: 'delivery.reconcile', payload: {},
          dueAt: Math.min(prior?.dueAt ?? now, now + task.intervalMs),
        }, db);
      });
    }
    const watched = new Set(tasks.map(task => task.todo));
    for (const receipt of receipts) {
      // The timer above is the fallback for a Todo that is not followed; its handler needs that timer.
      if (!watched.has(receipt.todo) || !receipt.eventId.startsWith('native-turn:')) continue;
      await agent.submitControl(scopeFor(profile, receipt.todo), { eventId: receipt.eventId, source: 'native', kind: 'native.settled',
        occurredAt: now, workRef: receipt.todo, payload: {} }, 'delivery.reconcile');
    }
    for (const { todo, operationId, evidence } of resolutions) {
      if (watched.has(todo) && operationId.startsWith(DISPATCH + ':'))
        await agent.resolveEffect(scopeFor(profile, todo), operationId, 'absent', evidence);
    }
    await agent.tick(now);
    // The first pass may dispatch; its settlement is a control event, checked now and not at the next fallback.
    await agent.tick(now);
  } finally {
    await agent.stop();
    store.close();
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  if (process.argv[2] === '--read-timer') {
    const [root, profile, todo] = process.argv.slice(3);
    console.log(JSON.stringify(await readFollowupTimer(root, profile, todo)));
  } else {
    let data = '';
    for await (const chunk of process.stdin) data += chunk;
    const profiles: Profile[] = JSON.parse(data);
    const results = await Promise.allSettled(profiles.map(profile => supervise(profile)));
    for (const result of results) if (result.status === 'rejected') {
      console.error(result.reason);
      process.exitCode = 1;
    }
  }
}
