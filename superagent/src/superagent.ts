import { createHash } from 'node:crypto';
import { DeferredRequests, type DeferredChoice } from './deferred.js';
import { EffectDispatcher, EffectStore, type EffectExecutor, type EffectRecord } from './effects.js';
import { EventLog, type AgentEvent } from './event-log.js';
import { ScopeLanes } from './lanes.js';
import { MemoryStore } from './memory.js';
import { OutboxDispatcher, OutboxStore, type OutboxTransport } from './outbox.js';
import type { Clock, DocumentStore, Logger, TransactionContext } from './ports.js';
import {
  DeferredCoordinator, RunHost, RunPipeline, RunScheduler, type AgentDefinition, type RunLease,
} from './run.js';
import { SuperAgentError } from './errors.js';
import { checkedScope, type Scope } from './scope.js';
import { TimerScheduler, TimerStore, type TimerSpec } from './timer-delivery.js';

export type SuperAgentOptions = {
  store: DocumentStore;
  instanceId: string;
  scopes: Scope[] | (() => Promise<Scope[]>);
  /** Scopes whose effects dispatch; defaults to `scopes`. Lets a host pause Runs while chosen effects still drain. */
  effectScopes?: () => Promise<Scope[]>;
  definition: AgentDefinition;
  outbox?: OutboxTransport;
  /** One executor per effect kind. Without it, Runs cannot record effects. */
  effects?: Record<string, EffectExecutor>;
  effectLeaseMs?: number;
  effectRetryDelayMs?: number;
  effectIntervalMs?: number;
  clock?: Clock;
  logger?: Logger;
  timerIntervalMs?: number;
  runIntervalMs?: number;
  outboxIntervalMs?: number;
  outboxRetryDelayMs?: number;
  claimLeaseMs?: number;
  runLeaseMs?: number;
};

export type Health = {
  events: number;
  timers: number;
  runs: number;
  outbox: number;
  unconfirmed: number;
  effects: number;
  unknownEffects: number;
  scheduler: { ticks: number; deliveries: number; cycles: number };
};

/**
 * The public component facade. Hosts create one or more instances; each instance owns the
 * generic lifecycle for the scopes it is given and never reads application business tables.
 */
export class SuperAgent {
  readonly events: EventLog;
  readonly timers: TimerStore;
  readonly memory: MemoryStore;
  readonly outbox: OutboxStore;
  readonly effects: EffectStore;
  readonly runs: RunHost;
  readonly deferred: DeferredCoordinator;
  private readonly pipeline: RunPipeline;
  private readonly timerScheduler: TimerScheduler;
  private readonly runScheduler: RunScheduler;
  private readonly dispatcher?: OutboxDispatcher;
  private readonly effectDispatcher?: EffectDispatcher;
  private readonly effectLanes = new ScopeLanes();
  private effectTimer: NodeJS.Timeout | undefined;
  private outboxTimer: NodeJS.Timeout | undefined;
  private outboxRunning: Promise<void> | undefined;
  private started = false;
  private readonly scopes: () => Promise<Scope[]>;
  private readonly clock: Clock;

  constructor(private readonly options: SuperAgentOptions) {
    if (!options.instanceId) throw new Error('instanceId is required');
    this.clock = options.clock ?? (() => Date.now());
    const list = options.scopes;
    this.scopes = typeof list === 'function' ? list : async () => list;
    this.events = new EventLog(options.store, this.clock);
    this.timers = new TimerStore(options.store, this.clock);
    this.memory = new MemoryStore(options.store, this.clock);
    this.outbox = new OutboxStore(options.store, this.clock);
    this.effects = new EffectStore(options.store, this.clock);
    this.runs = new RunHost(options.store, this.clock, options.runLeaseMs ?? 120_000);
    this.deferred = new DeferredCoordinator(new DeferredRequests(options.store), this.clock);
    this.pipeline = new RunPipeline({
      store: options.store,
      events: this.events, timers: this.timers, runs: this.runs, memory: this.memory, deferred: this.deferred,
      outbox: this.outbox, ...(options.effects ? { effects: this.effects } : {}), definition: options.definition, instance: options.instanceId,
      clock: this.clock, logger: options.logger ?? { error: console.error }, claimLeaseMs: options.claimLeaseMs ?? 60_000,
    });
    this.timerScheduler = new TimerScheduler({
      timers: this.timers, events: this.events, scopes: this.scopes,
      clock: this.clock, logger: options.logger ?? { error: console.error }, intervalMs: options.timerIntervalMs ?? 5_000,
    });
    this.runScheduler = new RunScheduler({
      pipeline: this.pipeline, scopes: this.scopes, intervalMs: options.runIntervalMs ?? 5_000, logger: options.logger ?? { error: console.error },
    });
    if (options.outbox) {
      this.dispatcher = new OutboxDispatcher({
        outbox: this.outbox, transport: options.outbox, instance: options.instanceId,
        scopes: this.scopes, clock: this.clock, logger: options.logger ?? { error: console.error },
        ...(options.outboxRetryDelayMs ? { retryDelayMs: options.outboxRetryDelayMs } : {}),
        onSent: async (scope, message, db) => this.memory.recordReported(scope, { messageId: message.messageId, body: message.body }, db),
      });
    }
    if (options.effects) {
      this.effectDispatcher = new EffectDispatcher({
        effects: this.effects, executors: options.effects, instance: options.instanceId, clock: this.clock,
        logger: options.logger ?? { error: console.error },
        ...(options.effectLeaseMs ? { leaseMs: options.effectLeaseMs } : {}),
        ...(options.effectRetryDelayMs ? { retryDelayMs: options.effectRetryDelayMs } : {}),
        onSettled: (scope, record, db) => this.submitReceipt(scope, record, db),
        waits: this.deferred,
      });
    }
  }

  private async submitReceipt(scope: Scope, record: EffectRecord, db: TransactionContext): Promise<void> {
    const event = {
      eventId: 'effect:' + record.operationId + ':' + record.attempts + ':' + record.state,
      source: 'effect', kind: 'effect.' + record.state, occurredAt: record.updatedAt,
      payload: { operationId: record.operationId, kind: record.kind, target: record.target, state: record.state,
        attempts: record.attempts, ...(record.receipt !== undefined ? { receipt: record.receipt } : {}),
        ...(record.error ? { error: record.error } : {}), ...(record.settledBy ? { settledBy: record.settledBy } : {}),
        ...(record.personEvidence ? { personEvidence: record.personEvidence } : {}) },
      ...(record.source?.sessionId ? { sessionId: record.source.sessionId } : {}),
    };
    if (record.control) await this.events.submitControlWithin(db, scope, event, record.control);
    else await this.events.submitWithin(db, scope, event);
  }

  /** Executes due effects and reconciles unknown ones. */
  async dispatchEffects(): Promise<void> {
    const dispatcher = this.effectDispatcher;
    if (!dispatcher) return;
    const scopes = await (this.options.effectScopes ?? this.scopes)();
    await Promise.all(scopes.map(scope => this.effectLanes.joinOrStart(scope, async () => {
      await dispatcher.dispatch(scope).catch(error => (this.options.logger ?? console).error('superagent_effects_failed', error));
      await dispatcher.reconcile(scope).catch(error => (this.options.logger ?? console).error('superagent_effects_reconcile_failed', error));
    })));
    this.runScheduler.wake();
  }

  /** A person checked the receiver. The receipt event and the evidence commit with the resolution. */
  async resolveEffect(scope: Scope, operationId: string, outcome: 'confirmed' | 'absent', evidence: string): Promise<EffectRecord | undefined> {
    checkedScope(scope);
    const checked = evidence.trim();
    if (!checked) throw new SuperAgentError(400, 'effect_evidence_required');
    const record = await this.effects.transaction(async db => {
      const resolved = await this.effects.resolve(scope, operationId,
        outcome === 'confirmed' ? { status: 'confirmed', receipt: { evidence: checked }, evidence: checked } : { status: 'absent', evidence: checked },
        'person', db);
      if (resolved) await this.submitReceipt(scope, resolved, db);
      return resolved;
    });
    this.runScheduler.wake();
    return record;
  }

  async submit(scope: Scope, event: AgentEvent) {
    const result = await this.events.submit(scope, event);
    this.runScheduler.wake();
    return result;
  }

  /** Host-only entry for the model-free control lane; application events go through `submit`. */
  async submitControl(scope: Scope, event: AgentEvent, control: string) {
    const result = await this.events.submitControl(scope, event, control);
    this.runScheduler.wake();
    return result;
  }

  async schedule(scope: Scope, timer: TimerSpec): Promise<void> {
    checkedScope(scope);
    await this.timers.put(scope, timer);
  }

  async cancelTimer(scope: Scope, scheduleId: string): Promise<boolean> {
    return this.timers.cancel(scope, scheduleId);
  }

  /**
   * Records the answer and enqueues its event. The resume Run rechecks permission before continuing.
   * A wait with a delivery instead records one delivery Effect with the answer; that Effect's
   * settlement event is the continuation, so no resume Run spends the approval before the dispatcher.
   */
  async answer(scope: Scope, waitId: string, text: string, choice: DeferredChoice = {}): Promise<{ eventId: string } | { operationId: string }> {
    checkedScope(scope);
    const request = await this.deferred.get(scope, waitId);
    if (request?.delivery && request.operation) {
      const { delivery, operation } = request;
      if (!this.options.effects?.[delivery.kind]) throw new SuperAgentError(400, 'effects_not_configured');
      const operationId = 'deferred:' + waitId;
      const decision = request.kind === 'input' ? 'answer' : text === 'approve' ? 'approve' : 'deny';
      await this.options.store.transaction(async db => {
        await this.deferred.answer(scope, waitId, text, choice, db);
        await this.effects.record(scope, { operationId, kind: delivery.kind, target: delivery.target, authorization: { waitId },
          wait: { waitId, decision, operation, ...(choice.answers ? { answers: choice.answers } : {}) } },
        { runId: request.sourceRunId, ...(request.sourceSessionId ? { sessionId: request.sourceSessionId } : {}) }, db);
      });
      return { operationId };
    }
    const eventId = 'deferred-answer:' + waitId;
    // The answer and its wake event commit together; a crash cannot leave an approval without work.
    await this.options.store.transaction(async db => {
      await this.deferred.answer(scope, waitId, text, choice, db);
      await this.events.submitWithin(db, scope, {
        eventId, source: 'deferred', kind: 'deferred.answer', occurredAt: this.clock(),
        payload: { waitId, text, ...choice },
        ...(request?.sourceSessionId ? { sessionId: request.sourceSessionId } : {}),
      });
    });
    this.runScheduler.wake();
    return { eventId };
  }

  /** One explicit cycle for standalone hosts and tests. */
  async tick(now = this.clock()): Promise<void> {
    await this.timerScheduler.tick(now);
    await this.runScheduler.tick();
    await this.runOutbox(now, false);
    await this.dispatchEffects();
  }

  async dispatchOutbox(now = this.clock()): Promise<void> {
    return this.runOutbox(now, true);
  }

  private runOutbox(now: number | undefined, reconcile: boolean): Promise<void> {
    if (!this.dispatcher) return Promise.resolve();
    if (this.outboxRunning) return this.outboxRunning;
    this.outboxRunning = (async () => {
      await this.dispatcher!.dispatch(now)
        .catch(error => (this.options.logger ?? console).error('superagent_outbox_failed', error));
      if (reconcile) await this.dispatcher!.reconcile()
        .catch(error => (this.options.logger ?? console).error('superagent_outbox_reconcile_failed', error));
    })().finally(() => { this.outboxRunning = undefined; });
    return this.outboxRunning;
  }

  async drain(scope?: Scope, limit?: number): Promise<number> {
    if (scope) return this.pipeline.drain(scope, limit);
    let total = 0;
    for (const item of await this.scopes()) total += await this.pipeline.drain(item, limit);
    return total;
  }

  async recover(scope?: Scope): Promise<RunLease[]> {
    if (scope) return [await this.runs.recover(scope)].filter((lease): lease is RunLease => !!lease);
    const leases: RunLease[] = [];
    for (const item of await this.scopes()) {
      const lease = await this.runs.recover(item);
      if (lease) leases.push(lease);
    }
    return leases;
  }

  start(): void {
    if (this.started) return;
    this.started = true;
    this.timerScheduler.start();
    this.runScheduler.start();
    if (this.dispatcher) {
      const interval = this.options.outboxIntervalMs ?? 5_000;
      this.outboxTimer = setInterval(() => { void this.dispatchOutbox(); }, interval);
      this.outboxTimer.unref();
    }
    if (this.effectDispatcher) {
      this.effectTimer = setInterval(() => { void this.dispatchEffects(); }, this.options.effectIntervalMs ?? 5_000);
      this.effectTimer.unref();
    }
  }

  async stop(): Promise<void> {
    this.started = false;
    if (this.outboxTimer) clearInterval(this.outboxTimer);
    this.outboxTimer = undefined;
    if (this.effectTimer) clearInterval(this.effectTimer);
    this.effectTimer = undefined;
    await Promise.all([this.timerScheduler.stop(), this.runScheduler.stop(), this.outboxRunning, this.effectLanes.idle()]);
  }

  async health(scope?: Scope): Promise<Health> {
    const scopes = scope ? [scope] : await this.scopes();
    let events = 0, timers = 0, runs = 0, outbox = 0, unconfirmed = 0, effects = 0, unknownEffects = 0;
    for (const item of scopes) {
      events += await this.events.pending(item);
      timers += Object.keys(await this.timers.list(item)).length;
      runs += (await this.runs.list(item)).filter(run => run.state === 'running').length;
      const messages = await this.outbox.list(item);
      outbox += messages.filter(message => message.state === 'pending' || message.state === 'claimed').length;
      unconfirmed += messages.filter(message => message.state === 'unconfirmed').length;
      const records = await this.effects.list(item);
      effects += records.filter(record => record.state === 'pending' || record.state === 'claimed').length;
      unknownEffects += records.filter(record => record.state === 'unknown').length;
    }
    return {
      events, timers, runs, outbox, unconfirmed, effects, unknownEffects,
      scheduler: { ticks: this.timerScheduler.ticks, deliveries: this.timerScheduler.deliveries, cycles: this.runScheduler.cycles },
    };
  }

  /** A stable id for an application-provided message. */
  static messageId(...parts: string[]): string {
    return createHash('sha256').update(parts.join('\0')).digest('hex').slice(0, 40);
  }
}
