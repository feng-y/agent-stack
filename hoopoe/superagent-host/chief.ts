import { spawn } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { isDeepStrictEqual } from 'node:util';
import type {
  AgentDefinition, AgentEvent, DeferredAnswer, EffectAuthorization, EffectExecutor, EffectIntent, EffectProbe, EffectRecord, EffectResult, RuntimeInput,
  RuntimeOutcome, RuntimeWait, Scope, SuperAgent,
} from '@superagent/core';
import { isSuperAgentError, SuperAgentError } from '@superagent/core';
import {
  nativeDecisionExecutor, nativeOperation, nativeRequestOf, nativeWait, type NativeInteractionPort, type NativeLookupReceipt, type NativeReceipt,
  type NativeRequest,
} from '@superagent/core/adapters/native-interaction';
import type { BridgeReply } from './host.ts';

export type Bridge = (request: Record<string, unknown>) => Promise<BridgeReply>;

type ActionKind = 'send' | 'dispatch' | 'open_mr' | 'check' | 'update' | 'ask' | 'followup' | 'repair' | 'permission' | 'pipeline';
const PIPELINE_OPERATIONS = ['phase', 'review', 'merge', 'reconcile', 'spec'] as const;
export type Action = {
  kind: ActionKind; target: string | null; text: string | null; argv: string[] | null; status: string | null;
  nextAction: string | null; evidence: string[] | null; delivery: string | null; question: string | null; basis: string | null;
  options: string[] | null; seconds: number | null; operation?: typeof PIPELINE_OPERATIONS[number] | 'repair' | null; phaseKey?: string | null;
};
export type Decision = { summary: string; actions: Action[] };

const nullable = (type: object) => ({ anyOf: [type, { type: 'null' }] });
const strings = { type: 'array', items: { type: 'string' } };
export const DECISION_SCHEMA = {
  type: 'object', additionalProperties: false, required: ['summary', 'actions'],
  properties: {
    summary: { type: 'string' },
    actions: { type: 'array', items: {
      type: 'object', additionalProperties: false,
      required: ['kind', 'target', 'text', 'argv', 'status', 'nextAction', 'evidence', 'delivery', 'question', 'basis', 'options', 'seconds', 'operation', 'phaseKey'],
      properties: {
        kind: { type: 'string', enum: ['send', 'dispatch', 'open_mr', 'check', 'update', 'ask', 'followup', 'repair', 'permission', 'pipeline'] },
        target: nullable({ type: 'string' }), text: nullable({ type: 'string' }), argv: nullable(strings),
        status: nullable({ type: 'string', enum: ['active', 'reviewing', 'blocked', 'completed'] }),
        nextAction: nullable({ type: 'string' }), evidence: nullable(strings), delivery: nullable({ type: 'string' }), question: nullable({ type: 'string' }),
        basis: nullable({ type: 'string' }), options: nullable(strings), seconds: nullable({ type: 'number' }),
        operation: nullable({ type: 'string', enum: [...PIPELINE_OPERATIONS, 'repair'] }), phaseKey: nullable({ type: 'string' }),
      },
    } },
  },
};

/** A real native agent that answers one decision per turn and keeps its own conversation per session. */
export interface NativeChief { decide(sessionId: string, prompt: string, signal: AbortSignal): Promise<Decision> }

const turns = new Set<number>();
process.on('exit', () => { for (const pid of turns) try { process.kill(-pid, 'SIGKILL'); } catch { /* it ended first */ } });

/** Its process group ends with this Host: the next one runs an unfinished turn again. */
function exec(command: string, args: string[], stdin: string, signal: AbortSignal, cwd: string): Promise<string> {
  return new Promise((done, fail) => {
    const child = spawn(command, args, { cwd, signal, stdio: ['pipe', 'pipe', 'pipe'], detached: true });
    const { pid } = child;
    if (pid) { turns.add(pid); child.on('exit', () => turns.delete(pid)); }
    let out = '';
    let err = '';
    child.stdout.on('data', chunk => { out += chunk; });
    child.stderr.on('data', chunk => { err += chunk; });
    child.on('error', fail);
    child.on('close', code => code === 0 ? done(out) : fail(new Error(`${command} exited ${code}: ${err.slice(-500)}`)));
    child.stdin.end(stdin);
  });
}

function sessionMap(path: string) {
  const read = (): Record<string, string> => { try { return JSON.parse(readFileSync(path, 'utf8')); } catch { return {}; } };
  return {
    get: (sessionId: string): string | undefined => read()[sessionId],
    set(sessionId: string, native: string): void {
      writeFileSync(path + '.tmp', JSON.stringify({ ...read(), [sessionId]: native }, null, 2));
      renameSync(path + '.tmp', path);
    },
  };
}

// Verified on Codex 0.177: with these off and MCP servers cleared, exec and apply_patch fail closed.
const CODEX_ISOLATION = ['--ignore-rules', '-c', 'mcp_servers={}', '-c', 'sandbox_mode="read-only"',
  ...['shell_tool', 'unified_exec', 'code_mode_host', 'plugins', 'remote_plugin', 'apps', 'browser_use', 'hooks',
    'multi_agent', 'image_generation', 'goals'].flatMap(feature => ['--disable', feature])];

export function codexChief(dir: string, bin = process.env.CHIEF_CODEX_BIN ?? 'codex'): NativeChief {
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  const schema = join(dir, 'decision.schema.json');
  writeFileSync(schema, JSON.stringify(DECISION_SCHEMA));
  const sessions = sessionMap(join(dir, 'chief-sessions.json'));
  return {
    async decide(sessionId, prompt, signal) {
      const thread = sessions.get(sessionId);
      const args = thread
        ? ['exec', 'resume', '--json', '--skip-git-repo-check', '--output-schema', schema, ...CODEX_ISOLATION, thread, '-']
        : ['exec', '--json', '--skip-git-repo-check', '--output-schema', schema, ...CODEX_ISOLATION, '-C', dir, '-'];
      const profile = process.env.CHIEF_CODEX_PROFILE;
      const out = await exec(bin, profile ? ['-m', 'chief_time.bound_chief', profile, ...args] : args, prompt, signal, dir);
      let text = '';
      for (const line of out.split('\n')) {
        if (!line.startsWith('{')) continue;
        const event = JSON.parse(line) as { type?: string; thread_id?: string; item?: { type?: string; text?: string } };
        if (event.type === 'thread.started' && event.thread_id && !thread) sessions.set(sessionId, event.thread_id);
        if (event.type === 'item.completed' && event.item?.type === 'agent_message' && event.item.text) text = event.item.text;
      }
      return JSON.parse(text) as Decision;
    },
  };
}

export function claudeChief(dir: string, bin = process.env.CHIEF_CLAUDE_BIN ?? 'claude'): NativeChief {
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  const sessions = sessionMap(join(dir, 'chief-sessions.json'));
  return {
    async decide(sessionId, prompt, signal) {
      const known = sessions.get(sessionId);
      const session = known ?? randomUUID();
      const out = await exec(bin, ['-p', '--output-format', 'json', '--tools', '', '--strict-mcp-config', '--setting-sources', '',
        '--json-schema', JSON.stringify(DECISION_SCHEMA), ...(known ? ['--resume', session] : ['--session-id', session])],
      prompt, signal, dir);
      if (!known) sessions.set(sessionId, session);
      const parsed = JSON.parse(out) as { structured_output?: Decision } | Array<{ type?: string; structured_output?: Decision }>;
      const result = Array.isArray(parsed) ? parsed.find(event => event.type === 'result') : parsed;
      if (!result?.structured_output) throw new Error('claude returned no structured decision');
      return result.structured_output;
    },
  };
}

const OPEN = new Set(['pending', 'claimed', 'unknown']);
export const DISPATCH = 'hoopoe.dispatch';
export const OPEN_MR = 'hoopoe.open_mr';
type PinnedInput = { refused?: string; facts?: unknown };
/** What `brief.native` says about the lane; `error` when its host did not answer. */
type NativeBrief = { error?: string; pending?: Array<{ id: string }>; requests?: Array<{ id: string; state: string }> };
/** The actions that report back by themselves, so the Chief adds no followup for them. */
const REPORTS_BACK = new Set([DISPATCH, OPEN_MR]);
/** One timer per Todo that only wakes the Chief to check an action that never reported back. */
const FALLBACK = 'chief:fallback';
const FALLBACK_MS = 60 * 60_000;
// Effects whose receipt may move the Todo revision; a later effect of the same run chains on their fences.
const FENCED = new Set(['hoopoe.update', 'hoopoe.ask', 'hoopoe.pipeline']);
/** `seq` is the effect's place in its decision's execution order. */
type Basis = { todo: string; revision: number; run: string; seq?: number };
type Fence = { from: number; to: number };
const brief = (effect: EffectRecord) => ({ operationId: effect.operationId, kind: effect.kind, target: effect.target,
  state: effect.state, input: effect.input, receipt: effect.receipt, error: effect.error, settledBy: effect.settledBy,
  personEvidence: effect.personEvidence });

export function hoopoeDefinition(bridge: Bridge, chief: NativeChief, agent: () => SuperAgent, soul: string): AgentDefinition {
  async function run(input: RuntimeInput): Promise<RuntimeOutcome> {
    const todo = input.scope.workRef!;
    if (todo === 'profile') return { state: 'completed', summary: 'Profile-level events have no Todo Chief' };
    const facts = await bridge({ op: 'brief', todo });
    if (facts.code !== 0) return { state: 'failed', retryable: true, error: 'brief: ' + facts.reply.message };
    const current = facts.reply.inspect.todo;
    const events = input.events.filter(event => {
      if (event.kind !== 'workflow.receipt') return true;
      const row = event.payload as { todo: string; payload: { workRevision: number; reopened: number | null } };
      return row.todo === todo && row.payload.workRevision === current.work_revision && row.payload.reopened === current.reopened;
    });
    if (!events.length && input.events.length) return { state: 'completed', summary: 'Workflow receipt belongs to an earlier Goal' };
    const effects = await agent().effects.list(input.scope);
    const prompt = [soul, '# This turn', JSON.stringify({
      todo, events: events.map((event: AgentEvent) => ({ eventId: event.eventId, kind: event.kind, payload: event.payload })),
      brief: facts.reply, effects: effects.map(brief),
    }, null, 1)].join('\n\n');
    let decision: Decision;
    try { decision = await chief.decide(input.sessionId, prompt, input.signal); }
    catch (error) { return { state: 'failed', retryable: true, error: 'chief: ' + (error as Error).message.slice(0, 500) }; }

    const revision = current.revision as number;
    const goal_revision = current.goal_revision;
    const intents: EffectIntent[] = [];
    const waits: RuntimeWait[] = [];
    const dropped: string[] = [];
    const native = facts.reply.native as NativeBrief | undefined;
    /** What a question is about, in the form `followLanes` compares: it withdraws the question once exactly that is over. */
    const aboutOf = (target: string | null): string | undefined =>
      native?.requests?.some(request => request.id === target && request.state === 'open') ? 'native-request:' + target
        : native?.pending?.some(turn => turn.id === target) ? `native-turn:${input.scope.owner}:${todo}:${target}:unconfirmed` : undefined;
    const eventDigest = createHash('sha256').update(todo + '\0' + input.event.eventId).digest('hex').slice(0, 16);
    for (const [index, action] of decision.actions.entries()) {
      const operationId = `hoopoe:${todo}:${eventDigest}:${index}:${action.kind}`;
      const authorization = { todo, revision, run: input.runId };
      if (action.kind === 'send' && action.target && action.text) {
        if (effects.some(effect => effect.kind === 'hoopoe.send' && effect.target === action.target && OPEN.has(effect.state))) {
          dropped.push(`send to ${action.target} dropped: an earlier send is unresolved`);
          continue;
        }
        const worker = await bridge({ op: 'worker_binding', todo, target: action.target });
        if (worker.code !== 0 || !worker.reply.workerId || !worker.reply.routeEpoch) {
          dropped.push(`send to ${action.target} dropped: Worker binding is not pinned`);
          continue;
        }
        intents.push({ operationId, kind: 'hoopoe.send', target: action.target,
          input: { todo, revision, text: action.text, worker_id: worker.reply.workerId, route_epoch: worker.reply.routeEpoch },
          authorization });
      } else if (action.kind === 'open_mr' || action.kind === 'dispatch' && action.text) {
        const kind = action.kind === 'open_mr' ? OPEN_MR : DISPATCH;
        const earlier = effects.filter(effect => effect.kind === kind);
        if (earlier.some(effect => OPEN.has(effect.state)) || intents.some(intent => intent.kind === kind)) {
          dropped.push(`${action.kind} dropped: an earlier ${action.kind} is unresolved`);
          continue;
        }
        const basis = await bridge({ op: action.kind + '_basis', todo, goal_revision, operationId,
          ...(action.kind === 'dispatch' && action.target === 'review' ? { review: true } : {}) });
        if (basis.code !== 0) return { state: 'failed', retryable: true, error: `${action.kind}_basis: ` + basis.reply.message };
        const { refused, facts } = basis.reply as PinnedInput;
        const last = earlier.slice(-2);
        if (last.length === 2 && last.every(effect => effect.state === 'failed' && effect.error === last[0].error
          && isDeepStrictEqual((effect.input as PinnedInput).facts, facts) && (effect.input as PinnedInput).refused === refused)) {
          dropped.push(`${action.kind} dropped: it failed twice for the same reason and nothing changed since: ${last[0].error}`);
          continue;
        }
        // A refusal is recorded too: its failure wakes this session with the reason.
        intents.push({ operationId, kind, target: todo, authorization, maxAttempts: 1,
          input: refused !== undefined ? { refused, facts } : kind === DISPATCH ? { ...basis.reply, text: action.text } : basis.reply });
      } else if (action.kind === 'check' && action.target && action.argv?.length) {
        intents.push({ operationId, kind: 'hoopoe.check', target: action.target, input: { todo, argv: action.argv }, authorization });
      } else if (action.kind === 'repair' && action.target) {
        intents.push({ operationId, kind: 'hoopoe.environment', target: action.target, input: { todo, revision }, authorization });
      } else if (action.kind === 'permission' && action.target) {
        const native = await bridge({ op: 'native_request', todo, target: action.target });
        if (native.code !== 0) {
          dropped.push(`permission for ${action.target} dropped: ${native.reply.message}`);
          continue;
        }
        let wait: RuntimeWait;
        try { wait = nativeWait(input.scope, native.reply as NativeRequest, NATIVE); }
        catch (error) {
          dropped.push(`permission for ${action.target} dropped: ${(error as Error).message}`);
          continue;
        }
        if (waits.some(other => other.waitId === wait.waitId) || await agent().deferred.get(input.scope, wait.waitId)) {
          dropped.push(`permission for ${action.target}: the person's decision on this request is already requested`);
          continue;
        }
        waits.push(wait);
      } else if (action.kind === 'update') {
        intents.push({ operationId, kind: 'hoopoe.update', target: todo, authorization, input: { todo, revision,
          status: action.status, next_action: action.nextAction, evidence: action.evidence, delivery: action.delivery } });
      } else if (action.kind === 'ask' && action.question && action.basis) {
        const about = aboutOf(action.target);
        intents.push({ operationId, kind: 'hoopoe.ask', target: todo, authorization,
          input: { todo, revision, question: action.question, basis: action.basis, options: action.options ?? [],
            ...(about ? { about } : {}),
            ...(action.operation === 'repair' ? { operation: 'repair' } : {}) } });
      } else if (action.kind === 'pipeline' && action.operation) {
        intents.push({ operationId, kind: 'hoopoe.pipeline', target: todo, authorization,
          input: { todo, revision, operation: action.operation, target: action.target, text: action.text, argv: action.argv,
            evidence: action.evidence, phaseKey: action.phaseKey, status: action.status } });
      } else if (action.kind === 'followup' && action.seconds) {
        await input.followUp({ scheduleId: `chief:${eventDigest}:${index}`, workRef: todo,
          dueAt: Date.now() + Math.max(30, action.seconds) * 1000, payload: { reason: action.text ?? 'Chief follow-up' } });
      } else {
        dropped.push(`${action.kind} dropped: required fields missing`);
      }
    }
    // A lane whose host does not answer may have a turn in flight.
    const waiting = !!native?.pending?.length || !!native?.error || intents.some(intent => REPORTS_BACK.has(intent.kind))
      || effects.some(effect => REPORTS_BACK.has(effect.kind) && OPEN.has(effect.state));
    if (waiting && !decision.actions.some(action => action.kind === 'followup' && action.seconds)) {
      await input.followUp({ scheduleId: FALLBACK, workRef: todo, dueAt: Date.now() + FALLBACK_MS,
        payload: { reason: 'An action has not reported back for an hour. Only check it: do not dispatch the work or open the MR again.' } });
    } else await agent().cancelTimer(input.scope, FALLBACK);
    const ordered = [...intents.filter(intent => intent.kind !== 'hoopoe.update'), ...intents.filter(intent => intent.kind === 'hoopoe.update')]
      .map((intent, seq) => ({ ...intent, authorization: { ...(intent.authorization as Basis), seq } }));
    return { state: 'completed', summary: [decision.summary, ...dropped].join(' | '), effects: ordered, waits };
  }
  return {
    instructions: () => soul,
    batch: (_scope, events) => [events],
    runtime: () => ({ run }),
    // An event of this Todo may be the only one that says a turn ended: it outlives an outage of the Chief.
    retry: { delayMs: attempts => Math.min(5_000 * 2 ** (attempts - 1), 30 * 60_000) },
  };
}

const NATIVE = 'hoopoe.native';

export type PersonDecision = { decision: 'allow_once' | 'deny' | 'answer' | 'revoke'; request: NativeRequest; answers?: DeferredAnswer[] };

export async function decideNative(agent: SuperAgent, scope: Scope, eventId: string, { decision, request, answers }: PersonDecision) {
  let wait: RuntimeWait;
  try { wait = nativeWait(scope, nativeRequestOf(nativeOperation(request)), NATIVE); }
  catch { throw new SuperAgentError(400, 'invalid_native_decision'); }
  const { waitId } = wait;
  if (decision === 'revoke') {
    const revoke = () => agent.deferred.revoke(scope, waitId, 'revoked by the person');
    const state = await revoke();
    if (state === 'consumed') {
      const delivery = await agent.effects.get(scope, 'deferred:' + waitId);
      if (delivery?.state === 'claimed') return { waitId, state, retry: true };
      // A proven pre-key defer may have committed since the first revoke read the Wait.
      if (delivery?.state === 'pending') return { waitId, state: await revoke() };
    }
    return { waitId, state };
  }
  // A conflict means the Chief or an earlier decision opened this wait first.
  await agent.deferred.open(scope, { ...wait, runId: eventId, eventId }).catch((error: unknown) => {
    if (!isSuperAgentError(error) || error.code !== 'deferred_request_conflict') throw error;
  });
  const text = decision === 'answer' ? 'answer' : decision === 'allow_once' ? 'approve' : 'deny';
  return { waitId, ...(await agent.answer(scope, waitId, text, answers ? { answers } : {})) };
}

function nativePort(bridge: Bridge): NativeInteractionPort {
  const respond = async (request: NativeRequest, choice: { decision: string } | { answers: DeferredAnswer[] }) => {
    const { code, reply } = await bridge({ op: 'native_decide', worker: request.worker, binding: request.binding, request: request.request, ...choice });
    if (code !== 0) throw new Error('native decision outcome unknown: ' + reply.message);
    return reply as NativeReceipt;
  };
  return {
    decide: (request, decision) => respond(request, { decision }),
    answer: (request, answers) => respond(request, { answers }),
    async receipt(request, scope) {
      const { code, reply } = await bridge({ op: 'native_receipt', todo: scope.workRef,
        worker: request.worker, binding: request.binding, request: request.request, tool: request.tool });
      if (code !== 0) throw new Error('native receipt unavailable: ' + reply.message);
      return reply.receipt as NativeLookupReceipt | null;
    },
  };
}

export type Input = (effect: EffectRecord) => Promise<object>;

/**
 * If-Match chaining (RFC 9110 conditional requests): a decision's later effect expects the revision its own
 * earlier writes produced, proved by their receipt fences. A write by anyone else still fails the fence.
 */
function fenced(agent: () => SuperAgent): Input {
  return async effect => {
    const input = effect.input as { revision?: unknown };
    const basis = effect.authorization as Basis | undefined;
    if (typeof input?.revision !== 'number' || typeof basis?.seq !== 'number') return input as object;
    const earlier = (await agent().effects.list(effect.scope))
      .map(other => ({ other, b: other.authorization as Basis | undefined }))
      .filter(({ other, b }) => other.state === 'confirmed' && b?.run === basis.run && typeof b.seq === 'number' && b.seq < basis.seq!)
      .sort((x, y) => x.b!.seq! - y.b!.seq!);
    let revision = input.revision;
    for (const { other } of earlier) {
      const fence = (other.receipt as { fence?: Fence } | undefined)?.fence;
      if (fence?.from === revision) revision = fence.to;
    }
    return { ...input, revision };
  };
}

export function viaBridge(bridge: Bridge, op: string, input: Input) {
  return async (effect: EffectRecord) => {
    const { code, reply } = await bridge({ op, operationId: effect.operationId, target: effect.target,
      attempts: effect.attempts, maxAttempts: effect.maxAttempts, ...(await input(effect)) });
    if (code !== 0 && code !== 2) throw new Error(`${op} outcome unknown: ${reply.message ?? 'bridge exited ' + code}`);
    if (code !== 0) return { status: 'failed' as const, retryable: false, error: reply.message as string };
    return reply as EffectResult;
  };
}

export function probe(bridge: Bridge, op: string, input: Input) {
  return async (effect: EffectRecord): Promise<EffectProbe> => {
    const { code, reply } = await bridge({ op, operationId: effect.operationId, ...(await input(effect)) });
    if (code !== 0) throw new Error(`${op} unavailable: ${reply.message}`);
    return reply as EffectProbe;
  };
}

export function hoopoeExecutors(bridge: Bridge, agent: () => SuperAgent): Record<string, EffectExecutor> {
  const input = fenced(agent);
  const authorize = async (effect: EffectRecord): Promise<EffectAuthorization> => {
    // A person's queued message is authorized by its own action row in human_send.
    if (effect.kind === 'hoopoe.human') return 'allow';
    const others = (await agent().effects.list(effect.scope)).filter(other => other.operationId !== effect.operationId);
    const basis = effect.authorization as Basis | undefined;
    // A write must not advance the revision while an earlier send of this run still needs it.
    if (FENCED.has(effect.kind) && typeof basis?.seq === 'number' && others.some(other => {
      const b = other.authorization as Basis | undefined;
      return (FENCED.has(other.kind) || other.kind === 'hoopoe.send') && OPEN.has(other.state)
        && b?.run === basis.run && typeof b.seq === 'number' && b.seq < basis.seq!;
    })) return 'defer';
    const completionBlocked = effect.kind === 'hoopoe.update' && (effect.input as { status?: string }).status === 'completed'
      && others.some(other => OPEN.has(other.state));
    const { code, reply } = await bridge({ op: 'authorize', kind: effect.kind, todo: effect.scope.workRef, target: effect.target,
      input: effect.input, ...(effect.wait ? { request: nativeRequestOf(effect.wait.operation) } : {}) });
    if (code === 3) throw new Error('authorize unknown: ' + reply.message);
    if (code === 0 && reply.decision === 'defer') return 'defer';
    return code === 0 && reply.decision === 'allow' && !completionBlocked ? 'allow' : 'deny';
  };
  return {
    'hoopoe.send': { idempotent: false, authorize, execute: viaBridge(bridge, 'send', input), status: probe(bridge, 'status', input) },
    'hoopoe.human': { idempotent: false, authorize, execute: viaBridge(bridge, 'human_send', input), status: probe(bridge, 'human_status', input) },
    'hoopoe.environment': { idempotent: true, authorize, execute: viaBridge(bridge, 'repair', input), status: probe(bridge, 'repair_status', input) },
    [NATIVE]: nativeDecisionExecutor(nativePort(bridge), authorize),
    'hoopoe.update': { idempotent: true, authorize, execute: viaBridge(bridge, 'update', input) },
    'hoopoe.ask': { idempotent: true, authorize, execute: viaBridge(bridge, 'ask', input) },
    'hoopoe.pipeline': { idempotent: true, authorize, execute: viaBridge(bridge, 'pipeline', input), status: probe(bridge, 'pipeline_status', input) },
    'hoopoe.check': { idempotent: true, authorize, execute: viaBridge(bridge, 'check', input) },
  };
}
