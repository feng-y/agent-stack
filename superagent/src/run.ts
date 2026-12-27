import { randomUUID } from 'node:crypto';
import { DeferredRequests, operationDigest, type DeferredChoice, type DeferredDecision, type DeferredDelivery, type DeferredOperation,
  type DeferredQuestion } from './deferred.js';
import { SuperAgentError } from './errors.js';
import type { AckOptions, AckOutcome, AgentEvent, ControlEvent, EventLog, EventRecord, RetryRule } from './event-log.js';
import type { Clock, DocumentStore, Logger, TransactionContext } from './ports.js';
import { checkedScope, scopeId, type Scope } from './scope.js';
import type { EffectIntent, EffectStore } from './effects.js';
import { ScopeLanes } from './lanes.js';
import type { MemoryContext, MemoryFact, MemoryStore } from './memory.js';
import type { OutboxStore } from './outbox.js';
import type { TimerStore } from './timer-delivery.js';

export type ToolSpec = { name: string; description?: string; inputSchema?: unknown };
export type ToolCall = { name: string; args: unknown };
export type PermissionDecision = 'allow' | 'deny' | 'ask';

export type FollowUpRequest = {
  scheduleId?: string; dueAt: number; payload: unknown; workRef?: string; intervalMinutes?: number;
};

export type RuntimeInput = {
  scope: Scope;
  /** Every event folded into this Run, in claim order. `event` is the first. */
  events: AgentEvent[];
  event: AgentEvent;
  runId: string;
  sessionId: string;
  resumed: boolean;
  instructions: string;
  tools: ToolSpec[];
  memory: MemoryContext;
  policy(call: ToolCall): Promise<PermissionDecision>;
  /** Sets a durable timer that wakes this session later, without the user sending another message. */
  followUp(request: FollowUpRequest): Promise<string>;
  signal: AbortSignal;
};

export type RuntimeWait = Omit<DeferredOpenRequest, 'runId' | 'eventId' | 'sessionId'> & { waitId: string };
export type RuntimeReply = { recipient: string; body: string; workRef?: string; messageId?: string };
export type RuntimeOutcome =
  | { state: 'completed'; reply?: RuntimeReply; memory?: MemoryFact[]; summary?: string;
      /** External operations, recorded with the event ack and executed after commit. */
      effects?: EffectIntent[];
      /** Waits opened with the event ack; unlike a deferred outcome they do not end this Run's other work. */
      waits?: RuntimeWait[] }
  | { state: 'deferred'; question: string; kind?: 'input' | 'approval'; operation?: DeferredOperation;
      options?: Array<{ id?: string; label: string; description?: string; recommended?: boolean }> }
  | { state: 'failed'; error?: string; retryable?: boolean };

export interface RuntimeAdapter {
  run(input: RuntimeInput): Promise<RuntimeOutcome>;
  cancel?(runId: string): Promise<void>;
}

export type ControlOutcome = { state: 'handled'; detail?: string } |
  { state: 'failed'; detail?: string; retryable?: boolean };

export type AgentDefinition = {
  instructions(scope: Scope, event: AgentEvent, memory: MemoryContext): Promise<string> | string;
  /** Groups a claimed batch into Runs. Absent groups each event alone; a deferred answer always runs alone. */
  batch?(scope: Scope, events: AgentEvent[]): AgentEvent[][];
  tools?(scope: Scope, event: AgentEvent): Promise<ToolSpec[]> | ToolSpec[];
  policy?(scope: Scope, event: AgentEvent, call: ToolCall): Promise<PermissionDecision> | PermissionDecision;
  /** Rechecks an approval against current permission before the resume Run consumes it. */
  approve?(scope: Scope, event: AgentEvent, operation: DeferredOperation): Promise<'allow' | 'deny'> | 'allow' | 'deny';
  runtime(scope: Scope): RuntimeAdapter;
  /**
   * With it, a Run that failed with `retryable: true` is retried until it succeeds, and any other failure ends its events at once.
   * Without it, every failure is retried up to `defaultMaxAttempts`. Control events keep their own rule.
   */
  retry?: RetryRule;
  /**
   * The application writes its own business state here; the component never interprets it.
   * The Run may lose its lease while this callback works: fence each business write with
   * `runs.assertLease(scope, lease, db)` inside the write's own transaction.
   */
  onOutcome?(scope: Scope, event: AgentEvent, outcome: RuntimeOutcome, lease: RunLease): Promise<void> | void;
  /** Events the host submitted with `submitControl`, or a timer with `control`, bypass Runs. The handler must tolerate replay after a lost ack. */
  control?(scope: Scope, event: ControlEvent): Promise<ControlOutcome> | ControlOutcome;
};

export type RunLease = { runId: string; sessionId: string; resumed: boolean; claimId: string; until: number };
type RunRecord = {
  runId: string; scope: Scope; sessionId: string; state: 'running' | 'completed' | 'failed' | 'deferred';
  claim: { id: string; until: number }; startedAt: number; updatedAt: number; eventId: string; outcome?: string;
};
type SessionRecord = { sessionId: string; activeRunId?: string; leaseUntil?: number; updatedAt: number };

const runScope = 'superagent-run';
const sessionScope = 'superagent-session';
const runIndexScope = 'superagent-run-index';

/** Durable Run/Session leases. One active Run per scope; an expired lease can be recovered. */
export class RunHost {
  constructor(private readonly documents: DocumentStore, private readonly clock: Clock = () => Date.now(),
    private readonly leaseMs = 120_000) {}

  async admit(scope: Scope, event: AgentEvent): Promise<RunLease> {
    checkedScope(scope);
    return this.documents.transaction(async db => {
      const now = this.clock();
      const id = scopeId(scope);
      const session = await this.documents.readForUpdate<SessionRecord | null>(sessionScope, id, scope.owner, () => null, db);
      const current = session.value;
      if (current?.activeRunId && (current.leaseUntil ?? 0) > now) {
        throw new SuperAgentError(409, 'run_busy');
      }
      const resumed = !!current?.activeRunId;
      const runId = current?.activeRunId ?? randomUUID();
      // A crash replay keeps the interrupted session; a follow-up continues the event's session;
      // unrelated new work starts a fresh session.
      const sessionId = resumed ? current!.sessionId : event.sessionId ?? randomUUID();
      const claimId = randomUUID();
      const existing = await this.documents.readForUpdate<RunRecord | null>(runScope, id + ':' + runId, scope.owner, () => null, db);
      const run: RunRecord = {
        runId, scope, sessionId, state: 'running', claim: { id: claimId, until: now + this.leaseMs },
        startedAt: existing.value?.startedAt ?? now, updatedAt: now, eventId: event.eventId,
      };
      await this.documents.write(runScope, id + ':' + runId, scope.owner, existing.revision, run, db, { clearPrevious: true });
      await this.documents.write(sessionScope, id, scope.owner, session.revision, {
        sessionId, activeRunId: runId, leaseUntil: now + this.leaseMs, updatedAt: now,
      }, db, { clearPrevious: true });
      const index = await this.documents.readForUpdate<string[]>(runIndexScope, id, scope.owner, () => [], db);
      if (!index.value.includes(runId)) {
        await this.documents.write(runIndexScope, id, scope.owner, index.revision, [...index.value, runId], db, { clearPrevious: true });
      }
      return { runId, sessionId, resumed, claimId, until: now + this.leaseMs };
    });
  }

  async release(scope: Scope, lease: RunLease, state: 'completed' | 'failed' | 'deferred', outcome?: string,
    connection?: TransactionContext): Promise<void> {
    checkedScope(scope);
    await this.documents.transaction(async db => {
      const now = this.clock();
      const id = scopeId(scope);
      const run = await this.documents.readForUpdate<RunRecord | null>(runScope, id + ':' + lease.runId, scope.owner, () => null, db);
      const session = await this.documents.readForUpdate<SessionRecord | null>(sessionScope, id, scope.owner, () => null, db);
      // An expired owner must not settle or ack work another host may already own.
      if (!run.value || run.value.state !== 'running' || run.value.claim.id !== lease.claimId || run.value.claim.until <= now ||
        session.value?.activeRunId !== lease.runId || (session.value.leaseUntil ?? 0) <= now) {
        throw new SuperAgentError(409, 'run_claim_lost');
      }
      await this.documents.write(runScope, id + ':' + lease.runId, scope.owner, run.revision, {
        ...run.value, state, claim: { ...run.value.claim, until: 0 }, updatedAt: now,
        ...(outcome ? { outcome } : {}),
      }, db, { clearPrevious: true });
      await this.documents.write(sessionScope, id, scope.owner, session.revision, {
        ...session.value, activeRunId: undefined, leaseUntil: 0, updatedAt: now,
      }, db, { clearPrevious: true });
    }, connection);
  }

  /** True only while this exact run, claim, session, and both leases are still live. */
  async assertLease(scope: Scope, lease: RunLease, connection?: TransactionContext): Promise<boolean> {
    checkedScope(scope);
    return this.documents.transaction(async db => {
      const now = this.clock();
      const id = scopeId(scope);
      const run = await this.documents.readForUpdate<RunRecord | null>(runScope, id + ':' + lease.runId, scope.owner, () => null, db);
      if (!run.value || run.value.state !== 'running' || run.value.claim.id !== lease.claimId ||
        run.value.claim.until <= now) return false;
      const session = await this.documents.readForUpdate<SessionRecord | null>(sessionScope, id, scope.owner, () => null, db);
      return session.value?.activeRunId === lease.runId && (session.value.leaseUntil ?? 0) > now;
    }, connection);
  }

  /** Extends the live Run lease and its Session while the runtime is still working. */
  async extend(scope: Scope, lease: RunLease): Promise<boolean> {
    checkedScope(scope);
    return this.documents.transaction(async db => {
      const now = this.clock();
      const id = scopeId(scope);
      const session = await this.documents.readForUpdate<SessionRecord | null>(sessionScope, id, scope.owner, () => null, db);
      if (session.value?.activeRunId !== lease.runId) return false;
      const run = await this.documents.readForUpdate<RunRecord | null>(runScope, id + ':' + lease.runId, scope.owner, () => null, db);
      if (!run.value || run.value.claim.id !== lease.claimId || run.value.claim.until <= now) return false;
      const until = now + this.leaseMs;
      await this.documents.write(runScope, id + ':' + lease.runId, scope.owner, run.revision, {
        ...run.value, claim: { id: lease.claimId, until }, updatedAt: now,
      }, db, { clearPrevious: true });
      await this.documents.write(sessionScope, id, scope.owner, session.revision, {
        ...session.value, leaseUntil: until, updatedAt: now,
      }, db, { clearPrevious: true });
      return true;
    });
  }

  /** Returns the expired active Run, if the previous host died. */
  async recover(scope: Scope): Promise<RunLease | undefined> {
    checkedScope(scope);
    return this.documents.transaction(async db => {
      const now = this.clock();
      const id = scopeId(scope);
      const session = await this.documents.readForUpdate<SessionRecord | null>(sessionScope, id, scope.owner, () => null, db);
      if (!session.value?.activeRunId || (session.value.leaseUntil ?? 0) > now) return undefined;
      const claimId = randomUUID();
      const lease: RunLease = {
        runId: session.value.activeRunId, sessionId: session.value.sessionId, resumed: true,
        claimId, until: now + this.leaseMs,
      };
      await this.documents.write(sessionScope, id, scope.owner, session.revision, {
        ...session.value, leaseUntil: lease.until, updatedAt: now,
      }, db, { clearPrevious: true });
      const run = await this.documents.readForUpdate<RunRecord | null>(runScope, id + ':' + lease.runId, scope.owner, () => null, db);
      if (run.value) {
        await this.documents.write(runScope, id + ':' + lease.runId, scope.owner, run.revision, {
          ...run.value, claim: { id: claimId, until: lease.until }, updatedAt: now,
        }, db, { clearPrevious: true });
      }
      return lease;
    });
  }

  async list(scope: Scope): Promise<RunRecord[]> {
    checkedScope(scope);
    const id = scopeId(scope);
    return this.documents.transaction(async db => {
      const index = await this.documents.read<string[]>(runIndexScope, id, scope.owner, () => [], db);
      const runs: RunRecord[] = [];
      for (const runId of index.value) {
        const run = (await this.documents.read<RunRecord | null>(runScope, id + ':' + runId, scope.owner, () => null, db)).value;
        if (run) runs.push(run);
      }
      return runs;
    });
  }
}

export type DeferredOpenRequest = {
  runId: string;
  eventId: string;
  sessionId?: string;
  question: string;
  kind?: 'input' | 'approval';
  operation?: DeferredOperation;
  options?: Array<{ id?: string; label: string; description?: string; recommended?: boolean }>;
  questions?: DeferredQuestion[];
  /** Caller-chosen UUID, so a Run that opens a wait can name it in the same outcome. */
  waitId?: string;
  delivery?: DeferredDelivery;
};

const deferredScopePrefix = 'superagent';
const deferredRef = (scope: Scope) => ({ owner: scope.owner,
  workRefPrefix: deferredScopePrefix + ':' + scopeId(scope) });

export class DeferredCoordinator {
  constructor(private readonly waits: DeferredRequests, private readonly clock: Clock = () => Date.now()) {}

  async open(scope: Scope, request: DeferredOpenRequest, connection?: TransactionContext): Promise<string> {
    checkedScope(scope);
    const waitId = request.waitId ?? randomUUID();
    const operation = request.operation;
    await this.waits.open(deferredRef(scope), {
      waitId,
      workRef: deferredScopePrefix + ':' + scopeId(scope) + ':' + (request.eventId ?? ''),
      sourceRunId: request.runId,
      kind: request.kind ?? (operation ? 'approval' : 'input'),
      recipientRole: 'owner',
      question: request.question,
      targetRevision: 1,
      ...(operation ? { operation, operationDigest: operationDigest(operation) } : {}),
      ...(request.options ? { ask: { options: request.options.map((option, index) => ({
        id: option.id ?? 'opt' + (index + 1), label: option.label,
        ...(option.description ? { description: option.description } : {}),
        ...(option.recommended === true ? { recommended: true as const } : {}),
      })) } } : {}),
      ...(request.questions ? { ask: { questions: request.questions } } : {}),
      sourceRequestId: request.eventId,
      ...(request.sessionId ? { sourceSessionId: request.sessionId } : {}),
      ...(request.delivery ? { delivery: request.delivery } : {}),
    }, connection);
    return waitId;
  }

  async revoke(scope: Scope, waitId: string, reason = 'revoked', connection?: TransactionContext) {
    checkedScope(scope);
    return this.waits.revoke(deferredRef(scope), waitId, reason, connection);
  }

  async claimDecision(scope: Scope, waitId: string, operation: DeferredOperation, connection?: TransactionContext):
  Promise<DeferredDecision | undefined> {
    return (await this.admitDecision(scope, waitId, operation, connection))?.decision;
  }

  async admitDecision(scope: Scope, waitId: string, operation: DeferredOperation, connection?: TransactionContext) {
    checkedScope(scope);
    return this.waits.admitDecision(deferredRef(scope), waitId, operation, connection);
  }

  async answer(scope: Scope, waitId: string, text: string, choice: DeferredChoice = {}, connection?: TransactionContext): Promise<void> {
    checkedScope(scope);
    await this.waits.answer(deferredRef(scope), { waitId, role: 'owner', text,
      answerMessageId: 'deferred-answer:' + waitId, ...choice }, connection);
  }

  async recheck(scope: Scope, waitId: string, policy?: (operation: DeferredOperation) => Promise<'allow' | 'deny'>):
  Promise<{ waitId: string; runId: string; workRef: string; answerText?: string; state: string; operation?: DeferredOperation }> {
    checkedScope(scope);
    const request = await this.waits.read(deferredRef(scope), waitId);
    if (!request) throw new SuperAgentError(404, 'deferred_request_not_found');
    if (request.state === 'invalidated') throw new SuperAgentError(409, 'deferred_request_closed');
    if (request.operation && policy) {
      const decision = await policy(request.operation);
      if (decision !== 'allow') {
        await this.waits.invalidate(deferredRef(scope), request.workRef, 'permission_denied');
        throw new SuperAgentError(403, 'deferred_permission_denied');
      }
    }
    return { waitId, runId: request.sourceRunId, workRef: request.workRef,
      ...(request.answerText !== undefined ? { answerText: request.answerText } : {}), state: request.state,
      ...(request.operation ? { operation: request.operation } : {}) };
  }

  async get(scope: Scope, waitId: string) {
    checkedScope(scope);
    return this.waits.read(deferredRef(scope), waitId);
  }

  async list(scope: Scope, eventId: string) {
    checkedScope(scope);
    return this.waits.list(deferredRef(scope), deferredScopePrefix + ':' + scopeId(scope) + ':' + eventId);
  }

  async consume(scope: Scope, waitId: string, operation: DeferredOperation, connection?: TransactionContext): Promise<boolean> {
    checkedScope(scope);
    return this.waits.consume(deferredRef(scope), waitId, operation, connection);
  }

  async consumeAnswer(scope: Scope, waitId: string, eventId: string, connection?: TransactionContext): Promise<boolean> {
    checkedScope(scope);
    return this.waits.consumeInput(deferredRef(scope), waitId, eventId, connection);
  }
}

export type RunPipelineOptions = {
  store: DocumentStore;
  events: EventLog;
  timers: TimerStore;
  runs: RunHost;
  memory: MemoryStore;
  deferred: DeferredCoordinator;
  outbox?: OutboxStore;
  effects?: EffectStore;
  definition: AgentDefinition;
  instance: string;
  clock?: Clock;
  logger?: Logger;
  claimLeaseMs?: number;
};

/** Trust comes from the record, which only `submitControl` and control timers mark; event fields are never trusted. */
function isControl(record: EventRecord): record is ControlEvent {
  return typeof record.control === 'string';
}

export class RunPipeline {
  constructor(private readonly options: RunPipelineOptions) {}

  async drain(scope: Scope, limit = 10, signal = new AbortController().signal): Promise<number> {
    checkedScope(scope);
    const claimed = await this.options.events.claim(scope, {
      instance: this.options.instance, limit, leaseMs: this.options.claimLeaseMs ?? 60_000,
    });
    if (!claimed.length) return 0;
    const normal = claimed.filter(record => !isControl(record));
    const batches = normal.length ? (this.options.definition.batch?.(scope, normal) ?? normal.map(record => [record])) : [];
    const groups = batches
      .flatMap(group => group.some(event => event.kind === 'deferred.answer') ? group.map(event => [event]) : [group]);
    const byId = new Map(claimed.map(record => [record.eventId, record]));
    groups.unshift(...claimed.filter(isControl).map(record => [record]));
    const used = new Set<string>();
    let ran = 0;
    for (const group of groups) {
      if (signal.aborted) break;
      const records = group.filter(event => !used.has(event.eventId))
        .map(event => byId.get(event.eventId)).filter(record => record !== undefined);
      for (const record of records) used.add(record.eventId);
      if (!records.length) continue;
      await this.execute(scope, records, signal).catch(async error => {
        if (error instanceof SuperAgentError && error.code === 'run_busy') {
          for (const record of records) await this.options.events.release(scope, record.eventId, record.claim!.id).catch(() => {});
        }
        (this.options.logger ?? console).error('superagent_run_failed', error);
      });
      ran++;
    }
    // The batch function must cover every claimed event; anything it dropped is retried now.
    for (const record of claimed) {
      if (!used.has(record.eventId)) {
        await this.options.events.release(scope, record.eventId, record.claim!.id).catch(() => {});
      }
    }
    return ran;
  }

  private async execute(scope: Scope, records: EventRecord[], signal: AbortSignal): Promise<void> {
    const claimLeaseMs = this.options.claimLeaseMs ?? 60_000;
    // A batch claim may wait behind an earlier long Run; never execute an expired claim.
    const held: EventRecord[] = [];
    for (const record of records) {
      if (await this.options.events.extend(scope, record.eventId, record.claim!.id, claimLeaseMs)) held.push(record);
    }
    if (!held.length) return;
    const event = held[0]!;
    if (isControl(event)) {
      await this.runControl(scope, event);
      return;
    }
    const waitId = event.kind === 'deferred.answer'
      ? (event.payload as { waitId?: unknown })?.waitId : undefined;
    if (event.kind === 'deferred.answer' && typeof waitId !== 'string') {
      await this.options.events.ack(scope, event.eventId, event.claim!.id, 'failed',
        { detail: 'deferred_answer_without_wait', maxAttempts: 0 });
      return;
    }
    const lease = await this.options.runs.admit(scope, event);
    if (event.kind === 'deferred.answer') {
      try {
        const checked = await this.options.deferred.recheck(scope, waitId as string, this.options.definition.approve
          ? async operation => this.options.definition.approve!(scope, event, operation) : undefined);
        const consumed = checked.operation
          ? await this.options.deferred.consume(scope, waitId as string, checked.operation)
          : await this.options.deferred.consumeAnswer(scope, waitId as string, event.eventId);
        if (!consumed) throw new SuperAgentError(409, 'deferred_answer_not_consumed');
      } catch (error) {
        const detail = error instanceof Error ? error.message : 'deferred_recheck_failed';
        await this.options.store.transaction(async db => {
          await this.options.runs.release(scope, lease, 'failed', detail, db);
          await this.options.events.ack(scope, event.eventId, event.claim!.id, 'failed', { detail, maxAttempts: 0 }, db);
        }).catch(ackError => (this.options.logger ?? console).error('superagent_deferred_failed', ackError));
        return;
      }
    }
    const events = held;
    const memory = await this.options.memory.context(scope);
    const instructions = await this.options.definition.instructions(scope, event, memory);
    const tools = (await this.options.definition.tools?.(scope, event)) ?? [];
    const policy = async (call: ToolCall): Promise<PermissionDecision> =>
      (await this.options.definition.policy?.(scope, event, call)) ?? 'deny';
    const followUp = async (request: FollowUpRequest): Promise<string> => {
      const scheduleId = request.scheduleId ?? 'follow-up:' + lease.runId + ':' + request.dueAt;
      // The timer write is fenced: an expired Run cannot enqueue work for its old session.
      await this.options.store.transaction(async db => {
        if (!(await this.options.runs.assertLease(scope, lease, db))) {
          throw new SuperAgentError(409, 'run_lease_lost');
        }
        await this.options.timers.put(scope, { ...request, scheduleId, sessionId: lease.sessionId }, db);
      });
      return scheduleId;
    };
    // Keep every held claim and the Run lease alive while a long runtime works. If any is lost,
    // abort the runtime so it cannot report a result under a claim another host now owns.
    const controller = new AbortController();
    const heartbeat = setInterval(() => {
      void (async () => {
        try {
          const extensions = await Promise.all([
            ...held.map(record => this.options.events.extend(scope, record.eventId, record.claim!.id, claimLeaseMs)),
            this.options.runs.extend(scope, lease),
          ]);
          if (extensions.some(extended => !extended)) controller.abort(new SuperAgentError(409, 'run_lease_lost'));
        } catch (error) { controller.abort(error); }
      })();
    }, Math.max(50, Math.floor(claimLeaseMs / 3)));
    heartbeat.unref();
    let outcome: RuntimeOutcome;
    try {
      outcome = await this.options.definition.runtime(scope).run({
        scope, events, event, runId: lease.runId, sessionId: lease.sessionId, resumed: lease.resumed,
        instructions, tools, memory, policy, followUp, signal: AbortSignal.any([signal, controller.signal]),
      });
    } catch (error) {
      outcome = { state: 'failed', error: error instanceof Error ? error.message : 'runtime_failed', retryable: true };
    } finally {
      clearInterval(heartbeat);
    }
    try {
      await this.apply(scope, held, lease, outcome);
    } catch (error) {
      const detail = error instanceof Error ? error.message : 'outcome_failed';
      await this.options.store.transaction(async db => {
        await this.options.runs.release(scope, lease, 'failed', 'outcome_failed', db);
        for (const record of held) {
          await this.options.events.ack(scope, record.eventId, record.claim!.id, 'failed', this.failure(true, detail), db);
        }
      }).catch(ackError => (this.options.logger ?? console).error('superagent_outcome_failed', ackError));
      throw error;
    }
  }

  /** What the application's retry rule makes of a failed Run. A thrown error counts as retryable, like one from the runtime. */
  private failure(retryable: boolean | undefined, detail: string | undefined): AckOptions {
    const { retry } = this.options.definition;
    return { ...(detail ? { detail } : {}), ...(!retry ? {} : retryable ? { retry } : { maxAttempts: 0 }) };
  }

  private async fence(scope: Scope, lease: RunLease): Promise<void> {
    if (!(await this.options.runs.assertLease(scope, lease))) {
      throw new SuperAgentError(409, 'run_lease_lost');
    }
  }

  private async runControl(scope: Scope, event: ControlEvent): Promise<void> {
    let outcome: ControlOutcome;
    const leaseMs = this.options.claimLeaseMs ?? 60_000;
    const heartbeat = setInterval(() => {
      void this.options.events.extend(scope, event.eventId, event.claim!.id, leaseMs)
        .catch(error => (this.options.logger ?? console).error('superagent_control_heartbeat_failed', error));
    }, Math.max(50, Math.floor(leaseMs / 3)));
    heartbeat.unref();
    try {
      outcome = await this.options.definition.control?.(scope, event)
        ?? { state: 'failed', detail: 'control_handler_missing' };
    } catch (error) {
      outcome = { state: 'failed', detail: error instanceof Error ? error.message : 'control_failed' };
    } finally {
      clearInterval(heartbeat);
    }
    await this.options.events.ack(scope, event.eventId, event.claim!.id,
      outcome.state === 'handled' ? 'done' : 'failed',
      { ...(outcome.detail ? { detail: outcome.detail } : {}),
        ...(outcome.state === 'failed' && outcome.retryable ? {} : { maxAttempts: 0 }) });
  }

  private async apply(scope: Scope, records: EventRecord[], lease: RunLease, outcome: RuntimeOutcome): Promise<void> {
    const first = records[0]!;
    // The host callback has no transaction hook of its own; gate it immediately before the
    // attempt, and let release() revalidate in the terminal transaction.
    await this.fence(scope, lease);
    if (outcome.state === 'completed') {
      await this.options.definition.onOutcome?.(scope, first, outcome, lease);
      await this.options.store.transaction(async db => {
        for (const fact of outcome.memory ?? []) {
          try {
            await this.options.memory.remember(scope, fact, { sessionId: lease.sessionId, runId: lease.runId, messageId: first.eventId }, db);
          } catch (error) {
            if (!(error instanceof SuperAgentError && error.code === 'memory_contains_secret')) throw error;
          }
        }
        if (outcome.summary) {
          await this.options.memory.progress(scope, scopeId(scope), { runId: lease.runId, sessionId: lease.sessionId, summary: outcome.summary }, db);
        }
        if (outcome.reply && this.options.outbox) {
          await this.options.outbox.enqueue(scope, {
            messageId: outcome.reply.messageId ?? 'reply:' + lease.runId,
            recipient: outcome.reply.recipient,
            body: outcome.reply.body,
            ...(outcome.reply.workRef ?? first.workRef ? { workRef: outcome.reply.workRef ?? first.workRef! } : {}),
          }, db);
        }
        if (outcome.effects?.length && !this.options.effects) throw new SuperAgentError(400, 'effects_not_configured');
        for (const intent of outcome.effects ?? []) {
          await this.options.effects!.record(scope, intent, { runId: lease.runId, eventId: first.eventId, sessionId: lease.sessionId }, db);
        }
        for (const wait of outcome.waits ?? []) {
          await this.options.deferred.open(scope, { ...wait, runId: lease.runId, eventId: first.eventId, sessionId: lease.sessionId }, db);
        }
        await this.options.runs.release(scope, lease, 'completed', outcome.summary, db);
        for (const record of records) {
          await this.options.events.ack(scope, record.eventId, record.claim!.id, 'done', { runId: lease.runId }, db);
        }
      });
      return;
    }
    if (outcome.state === 'deferred') {
      await this.options.definition.onOutcome?.(scope, first, outcome, lease);
      await this.options.store.transaction(async db => {
        const waitId = await this.options.deferred.open(scope, {
          runId: lease.runId, eventId: first.eventId, sessionId: lease.sessionId, question: outcome.question,
          ...(outcome.kind ? { kind: outcome.kind } : {}),
          ...(outcome.operation ? { operation: outcome.operation } : {}),
          ...(outcome.options ? { options: outcome.options } : {}),
        }, db);
        await this.options.runs.release(scope, lease, 'deferred', waitId, db);
        for (const record of records) {
          await this.options.events.ack(scope, record.eventId, record.claim!.id, 'deferred', { detail: waitId, runId: lease.runId }, db);
        }
      });
      return;
    }
    await this.options.definition.onOutcome?.(scope, first, outcome, lease);
    await this.options.store.transaction(async db => {
      await this.options.runs.release(scope, lease, 'failed', outcome.error, db);
      for (const record of records) {
        await this.options.events.ack(scope, record.eventId, record.claim!.id, 'failed', { ...this.failure(outcome.retryable, outcome.error), runId: lease.runId }, db);
      }
    });
  }
}

export type RunSchedulerOptions = {
  pipeline: RunPipeline;
  scopes: () => Promise<Scope[]>;
  intervalMs?: number;
  logger?: Logger;
};

/** Drains ready events on a fixed cadence; no event means no model call. */
export class RunScheduler {
  private timer: NodeJS.Timeout | undefined;
  private readonly lanes = new ScopeLanes();
  private stopping = false;
  private started = false;
  cycles = 0;

  constructor(private readonly options: RunSchedulerOptions) {}

  start() {
    if (this.started) return;
    this.started = true;
    this.stopping = false;
    this.timer = setInterval(() => { void this.tick(); }, this.options.intervalMs ?? 5_000);
    this.timer.unref();
    void this.tick();
  }

  /** A fast ingress wake: the inbox is durable, but the worker should not wait for the next poll. */
  wake() {
    if (this.started) void this.tick();
  }

  async tick(): Promise<void> {
    if (this.stopping) return;
    this.cycles++;
    const scopes = await this.options.scopes();
    await Promise.all(scopes.map(scope => this.lanes.joinOrStart(scope, () => this.options.pipeline.drain(scope).then(() => {}, error => {
      (this.options.logger ?? console).error('superagent_drain_failed', error);
    }))));
  }

  async stop(): Promise<void> {
    this.stopping = true;
    this.started = false;
    if (this.timer) clearInterval(this.timer);
    this.timer = undefined;
    await this.lanes.idle();
  }
}
