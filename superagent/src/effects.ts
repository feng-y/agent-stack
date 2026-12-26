import { createHash, randomUUID } from 'node:crypto';
import { SuperAgentError } from './errors.js';
import type { Clock, DocumentStore, Logger, TransactionContext } from './ports.js';
import { checkedScope, scopeId, type Scope } from './scope.js';
import type { DeferredAdmission, DeferredAnswer, DeferredDecision, DeferredOperation } from './deferred.js';
import { controlName } from './event-log.js';

/**
 * One authorized external operation. Everything except `operationId` and `kind` is opaque to core
 * and immutable once recorded; the same id with different content is a conflict.
 */
export type EffectIntent = {
  /** Stable and caller-derived, so a re-run records the same operation instead of a second one. */
  operationId: string;
  /** Selects the host executor. */
  kind: string;
  target: string;
  input?: unknown;
  /** The basis the host rechecks before every attempt (grant ref, wait id, actor). */
  authorization: unknown;
  maxAttempts?: number;
  /** Delivers a person's answer to this wait; the dispatcher claims it right before the call. */
  wait?: EffectWait;
  /** Routes this effect's settlement event to the model-free control lane under this name, as a control timer does. */
  control?: string;
};
export type EffectWait = { waitId: string; decision: DeferredDecision; operation: DeferredOperation; answers?: DeferredAnswer[] };
/** The dispatcher's view of Deferred: spend the answer of one wait, or learn that nothing may be delivered. */
export type EffectWaits = {
  claimDecision(scope: Scope, waitId: string, operation: DeferredOperation): Promise<DeferredDecision | undefined>;
  admitDecision?(scope: Scope, waitId: string, operation: DeferredOperation): Promise<DeferredAdmission | undefined>;
};
export type EffectState = 'pending' | 'claimed' | 'confirmed' | 'failed' | 'unknown' | 'denied';
export type EffectSource = { runId?: string; eventId?: string; sessionId?: string };
export type EffectRecord = EffectIntent & {
  scope: Scope;
  state: EffectState;
  digest: string;
  attempts: number;
  maxAttempts: number;
  dueAt: number;
  /** An earlier attempt may have reached the receiver; only a status `absent` clears it. */
  uncertain: boolean;
  claim?: { id: string; instance: string; until: number };
  receipt?: unknown;
  error?: string;
  settledBy?: 'execute' | 'status' | 'person';
  /** What the person checked when they settled an unknown effect. Kept after later status evidence. */
  personEvidence?: string;
  source?: EffectSource;
  createdAt: number;
  updatedAt: number;
};

/**
 * `failed` claims the external call provably did not happen. Throwing means the outcome is unknown.
 * `deferred` claims the host paused admission before any call; the attempt is returned, not spent.
 */
export type EffectResult =
  | { status: 'confirmed'; receipt?: unknown }
  | { status: 'failed'; retryable: boolean; error?: string }
  | { status: 'deferred' };
/** `absent` is allowed only when no earlier attempt can still reach the receiver. Its `error` says why, when the receiver knows. */
export type EffectProbe = { status: 'confirmed'; receipt?: unknown } | { status: 'absent'; error?: string } | { status: 'unknown' };

export interface EffectExecutor {
  /** Two executions with the same operationId have one external effect. */
  readonly idempotent: boolean;
  /** Re-reads live authorization immediately before execute. `defer` pauses it without spending the attempt. */
  authorize(effect: EffectRecord): Promise<EffectAuthorization> | EffectAuthorization;
  execute(effect: EffectRecord, signal: AbortSignal): Promise<EffectResult>;
  status?(effect: EffectRecord): Promise<EffectProbe>;
}

export type EffectAuthorization = 'allow' | 'deny' | 'defer';

type Settlement =
  | { state: 'deferred'; retryDelayMs: number }
  | { state: 'confirmed'; receipt?: unknown }
  | { state: 'failed'; retryable: boolean; error?: string; retryDelayMs: number }
  | { state: 'denied'; error?: string };

const effectScope = 'superagent-effect';
const indexScope = 'superagent-effect-index';
const sensitive = /[\uD800-\uDFFF\x00-\x1f\x7f]/u;
const settledStates: ReadonlySet<EffectState> = new Set(['confirmed', 'failed', 'denied']);
const inProgress: ReadonlySet<EffectState> = new Set(['pending', 'claimed']);

const text = (value: unknown, max: number) =>
  typeof value === 'string' && !!value && value.length <= max && !sensitive.test(value);

function checkedIntent(intent: EffectIntent): number {
  const maxAttempts = intent?.maxAttempts ?? 3;
  if (!intent || !text(intent.operationId, 200) || !text(intent.kind, 100) || !text(intent.target, 500) ||
    intent.authorization === undefined || !Number.isSafeInteger(maxAttempts) || maxAttempts < 1 || maxAttempts > 10 ||
    intent.control !== undefined && (typeof intent.control !== 'string' || !controlName.test(intent.control))) {
    throw new SuperAgentError(400, 'invalid_effect');
  }
  return maxAttempts;
}

const digestOf = (intent: EffectIntent, maxAttempts: number) => createHash('sha256')
  .update(JSON.stringify([intent.kind, intent.target, intent.input ?? null, intent.authorization, maxAttempts,
    ...(intent.wait ? [intent.wait] : []), ...(intent.control ? [{ control: intent.control }] : [])])).digest('hex');
const documentId = (scope: Scope, operationId: string) =>
  scopeId(scope) + ':' + createHash('sha256').update(operationId).digest('hex').slice(0, 40);

/** Read the committed effects of a scope without joining or starting a write transaction, in record order. */
export async function listCommittedEffects(documents: Pick<DocumentStore, 'read'>, scope: Scope): Promise<EffectRecord[]> {
  checkedScope(scope);
  const { value: index } = await documents.read<string[]>(indexScope, scopeId(scope), scope.owner, () => []);
  const records: EffectRecord[] = [];
  for (const operationId of index) {
    const { value } = await documents.read<EffectRecord | null>(effectScope, documentId(scope, operationId), scope.owner, () => null);
    if (value) records.push(value);
  }
  return records;
}

export class EffectStore {
  constructor(private readonly documents: DocumentStore, private readonly clock: Clock = () => Date.now()) {}

  async transaction<T>(action: (db: TransactionContext) => Promise<T>): Promise<T> {
    return this.documents.transaction(action);
  }

  async record(scope: Scope, intent: EffectIntent, source?: EffectSource, connection?: TransactionContext):
  Promise<{ duplicate: boolean; record: EffectRecord }> {
    checkedScope(scope);
    const maxAttempts = checkedIntent(intent);
    const digest = digestOf(intent, maxAttempts);
    return this.documents.transaction(async db => {
      const id = documentId(scope, intent.operationId);
      const index = await this.documents.readForUpdate<string[]>(indexScope, scopeId(scope), scope.owner, () => [], db);
      const existing = await this.documents.readForUpdate<EffectRecord | null>(effectScope, id, scope.owner, () => null, db);
      if (existing.value) {
        if (existing.value.digest !== digest) throw new SuperAgentError(409, 'effect_conflict');
        return { duplicate: true, record: existing.value };
      }
      const now = this.clock();
      const record: EffectRecord = {
        operationId: intent.operationId, kind: intent.kind, target: intent.target,
        ...(intent.input !== undefined ? { input: intent.input } : {}), authorization: intent.authorization,
        ...(intent.wait ? { wait: intent.wait } : {}), ...(intent.control ? { control: intent.control } : {}),
        scope, state: 'pending', digest, attempts: 0, maxAttempts, dueAt: now, uncertain: false,
        ...(source ? { source } : {}), createdAt: now, updatedAt: now,
      };
      await this.documents.write(effectScope, id, scope.owner, 0, record, db, { clearPrevious: true });
      await this.documents.write(indexScope, scopeId(scope), scope.owner, index.revision,
        [...index.value, intent.operationId], db, { clearPrevious: true });
      return { duplicate: false, record };
    }, connection);
  }

  /** Claims due pending effects. An expired claim is never re-claimed: it becomes unknown. */
  async claim(scope: Scope, options: { instance: string; limit?: number; leaseMs?: number; now?: number;
    /** Operations to leave pending in this claim. */
    exclude?: ReadonlySet<string>;
    /** Runs in the claim transaction for each expired claim that became unknown. */
    onExpired?: (record: EffectRecord, db: TransactionContext) => Promise<void> | void }):
  Promise<Array<EffectRecord & { claim: NonNullable<EffectRecord['claim']> }>> {
    checkedScope(scope);
    if (!text(options?.instance, 200)) throw new SuperAgentError(400, 'invalid_instance');
    const limit = options.limit ?? 10;
    const leaseMs = options.leaseMs ?? 120_000;
    return this.documents.transaction(async db => {
      const now = options.now ?? this.clock();
      const index = await this.documents.readForUpdate<string[]>(indexScope, scopeId(scope), scope.owner, () => [], db);
      const claimed: Array<EffectRecord & { claim: NonNullable<EffectRecord['claim']> }> = [];
      for (const operationId of index.value) {
        if (claimed.length >= limit) break;
        const id = documentId(scope, operationId);
        const { revision, value } = await this.documents.readForUpdate<EffectRecord | null>(effectScope, id, scope.owner, () => null, db);
        if (!value) continue;
        if (value.state === 'claimed' && value.claim && value.claim.until <= now) {
          const { claim: _claim, ...base } = value;
          const expired: EffectRecord = { ...base, state: 'unknown', uncertain: true, error: 'claim_expired', updatedAt: now };
          await this.documents.write(effectScope, id, scope.owner, revision, expired, db, { clearPrevious: true });
          await options.onExpired?.(expired, db);
          continue;
        }
        if (value.state !== 'pending' || value.dueAt > now || value.attempts >= value.maxAttempts || options.exclude?.has(operationId)) continue;
        const claim = { id: randomUUID(), instance: options.instance, until: now + leaseMs };
        const next: EffectRecord = { ...value, state: 'claimed', claim, attempts: value.attempts + 1, updatedAt: now };
        await this.documents.write(effectScope, id, scope.owner, revision, next, db, { clearPrevious: true });
        claimed.push({ ...next, claim });
      }
      return claimed;
    });
  }

  /** True while this claim is the live owner. */
  async holds(scope: Scope, operationId: string, claimId: string): Promise<boolean> {
    const record = await this.get(scope, operationId);
    return record?.state === 'claimed' && record.claim?.id === claimId && record.claim.until > this.clock();
  }

  /** Settles an attempt under a live claim. A failed or denied retry after an uncertain attempt stays unknown. */
  async settle(scope: Scope, operationId: string, claimId: string, outcome: Settlement,
    connection?: TransactionContext): Promise<EffectRecord> {
    checkedScope(scope);
    return this.mutate(scope, operationId, connection, (value, now) => {
      if (value.state !== 'claimed' || value.claim?.id !== claimId || value.claim.until <= now) {
        throw new SuperAgentError(409, 'effect_claim_lost');
      }
      const { claim: _claim, ...base } = value;
      if (outcome.state === 'deferred') {
        return { ...base, state: 'pending', attempts: value.attempts - 1, dueAt: now + outcome.retryDelayMs, updatedAt: now };
      }
      if (outcome.state === 'confirmed') {
        return { ...base, state: 'confirmed', uncertain: false, settledBy: 'execute',
          ...(outcome.receipt !== undefined ? { receipt: outcome.receipt } : {}), updatedAt: now };
      }
      const retryDelayMs = outcome.state === 'failed' && outcome.retryable && value.attempts < value.maxAttempts
        ? outcome.retryDelayMs : undefined;
      const giveUp: EffectState = value.uncertain ? 'unknown' : outcome.state;
      return { ...base, state: retryDelayMs === undefined ? giveUp : 'pending',
        dueAt: retryDelayMs === undefined ? value.dueAt : now + retryDelayMs * value.attempts,
        ...(outcome.error ? { error: outcome.error } : {}), updatedAt: now };
    });
  }

  /** The call may have happened. Accepts a late report from the sender's own expired claim. */
  async unknown(scope: Scope, operationId: string, claimId: string, error?: string,
    connection?: TransactionContext): Promise<EffectRecord | undefined> {
    checkedScope(scope);
    let changed = true;
    const record = await this.mutate(scope, operationId, connection, (value, now) => {
      if (value.state === 'unknown' || settledStates.has(value.state)) { changed = false; return value; }
      if (value.state !== 'claimed' || value.claim?.id !== claimId) throw new SuperAgentError(409, 'effect_claim_lost');
      const { claim: _claim, ...base } = value;
      return { ...base, state: 'unknown', uncertain: true, ...(error ? { error } : {}), updatedAt: now };
    });
    return changed ? record : undefined;
  }

  /**
   * Settles an unknown effect from evidence. `status` answers come from the executor; `person`
   * answers from a human who checked the receiver; `requeue` is allowed only for idempotent
   * executors and keeps the record uncertain. Returns undefined when nothing changed.
   */
  async resolve(scope: Scope, operationId: string,
    answer: { status: 'confirmed'; receipt?: unknown; evidence?: string } | { status: 'absent'; error?: string; evidence?: string } | { status: 'requeue' },
    by: 'status' | 'person', connection?: TransactionContext): Promise<EffectRecord | undefined> {
    checkedScope(scope);
    let changed = true;
    const record = await this.mutate(scope, operationId, connection, (value, now) => {
      if (value.state !== 'unknown') { changed = false; return value; }
      if (answer.status === 'confirmed') {
        return { ...value, state: 'confirmed', uncertain: false, settledBy: by,
          ...(answer.receipt !== undefined ? { receipt: answer.receipt } : {}),
          ...(answer.evidence ? { personEvidence: answer.evidence } : {}), updatedAt: now };
      }
      const canRetry = value.attempts < value.maxAttempts;
      if (answer.status === 'requeue') {
        if (!canRetry) { changed = false; return value; }
        return { ...value, state: 'pending', dueAt: now, updatedAt: now };
      }
      const statusRetries = by === 'status' && canRetry;
      return { ...value, state: statusRetries ? 'pending' : 'failed', uncertain: false,
        dueAt: now, settledBy: by, ...(answer.error ? { error: answer.error } : {}),
        ...(answer.evidence ? { personEvidence: answer.evidence } : {}), updatedAt: now };
    });
    return changed ? record : undefined;
  }

  async get(scope: Scope, operationId: string): Promise<EffectRecord | undefined> {
    checkedScope(scope);
    return (await this.documents.read<EffectRecord | null>(effectScope, documentId(scope, operationId), scope.owner, () => null)).value ?? undefined;
  }

  async list(scope: Scope): Promise<EffectRecord[]> {
    checkedScope(scope);
    return this.documents.transaction(async db => {
      const index = await this.documents.read<string[]>(indexScope, scopeId(scope), scope.owner, () => [], db);
      const records: EffectRecord[] = [];
      for (const operationId of index.value) {
        const record = (await this.documents.read<EffectRecord | null>(effectScope, documentId(scope, operationId), scope.owner, () => null, db)).value;
        if (record) records.push(record);
      }
      return records;
    });
  }

  private async mutate(scope: Scope, operationId: string, connection: TransactionContext | undefined,
    change: (value: EffectRecord, now: number) => EffectRecord): Promise<EffectRecord> {
    return this.documents.transaction(async db => {
      const id = documentId(scope, operationId);
      const { revision, value } = await this.documents.readForUpdate<EffectRecord | null>(effectScope, id, scope.owner, () => null, db);
      if (!value) throw new SuperAgentError(404, 'effect_not_found');
      const next = change(value, this.clock());
      if (next !== value) await this.documents.write(effectScope, id, scope.owner, revision, next, db, { clearPrevious: true });
      return next;
    }, connection);
  }
}

export type EffectDispatcherOptions = {
  effects: EffectStore;
  executors: Record<string, EffectExecutor>;
  instance: string;
  leaseMs?: number;
  retryDelayMs?: number;
  clock?: Clock;
  logger?: Logger;
  /** Runs in the same transaction as every settlement, including entering unknown. */
  onSettled?: (scope: Scope, record: EffectRecord, db: TransactionContext) => Promise<void> | void;
  /** Required for effects that deliver a wait's answer. */
  waits?: EffectWaits;
};

export class EffectDispatcher {
  constructor(private readonly options: EffectDispatcherOptions) {}

  async dispatch(scope: Scope, signal: AbortSignal = new AbortController().signal): Promise<void> {
    // One claim per execution: a batch shares one lease, and a slow effect would expire the ones behind it.
    const attempted = new Set<string>();
    while (!signal.aborted) {
      const [effect] = await this.options.effects.claim(scope, {
        instance: this.options.instance, limit: 1, exclude: attempted, ...(this.options.leaseMs ? { leaseMs: this.options.leaseMs } : {}),
        onExpired: (record, db) => this.options.onSettled?.(scope, record, db),
      });
      if (!effect) return;
      attempted.add(effect.operationId);
      await this.attempt(scope, effect, signal).catch(error => this.log('superagent_effect_failed', error));
    }
  }

  async reconcile(scope: Scope): Promise<void> {
    for (const effect of (await this.options.effects.list(scope)).filter(item => item.state === 'unknown')) {
      const executor = this.options.executors[effect.kind];
      if (!executor) continue;
      try {
        const probe: EffectProbe = executor.status ? await executor.status(effect) : { status: 'unknown' };
        if (probe.status !== 'unknown') {
          await this.commit(scope, db => this.options.effects.resolve(scope, effect.operationId, probe, 'status', db));
        } else if (executor.idempotent) {
          await this.commit(scope, db => this.options.effects.resolve(scope, effect.operationId, { status: 'requeue' }, 'status', db));
        }
      } catch (error) {
        this.log('superagent_effect_reconcile_failed', error);
      }
    }
  }

  private async attempt(scope: Scope, effect: EffectRecord & { claim: NonNullable<EffectRecord['claim']> }, signal: AbortSignal) {
    const { effects } = this.options;
    const claimId = effect.claim.id;
    const priorUncertain = effect.uncertain;
    const executor = this.options.executors[effect.kind];
    if (!executor) {
      await this.commit(scope, db => effects.settle(scope, effect.operationId, claimId,
        { state: 'failed', retryable: false, error: 'effect_executor_missing', retryDelayMs: 0 }, db));
      return;
    }
    if (effect.wait && !executor.idempotent && priorUncertain) {
      await this.commit(scope, db => effects.unknown(scope, effect.operationId, claimId, 'effect_wait_prior_uncertainty', db));
      return;
    }
    let decision: EffectAuthorization;
    try { decision = await executor.authorize(effect); }
    catch (error) {
      await this.commit(scope, db => effects.settle(scope, effect.operationId, claimId,
        { state: 'failed', retryable: true, error: message(error, 'effect_authorize_failed'), retryDelayMs: this.retryDelayMs }, db));
      return;
    }
    if (decision === 'defer') {
      await this.commit(scope, db => effects.settle(scope, effect.operationId, claimId, { state: 'deferred', retryDelayMs: this.retryDelayMs }, db));
      return;
    }
    if (decision !== 'allow') {
      await this.commit(scope, db => effects.settle(scope, effect.operationId, claimId, { state: 'denied', error: 'effect_denied' }, db));
      return;
    }
    let admission: DeferredAdmission | undefined;
    if (effect.wait) {
      if (!this.options.waits) {
        await this.commit(scope, db => effects.settle(scope, effect.operationId, claimId, { state: 'failed', retryable: false, error: 'effect_waits_not_configured', retryDelayMs: 0 }, db));
        return;
      }
      const { waits } = this.options;
      const { waitId, operation } = effect.wait;
      try {
        if (waits.admitDecision) admission = await waits.admitDecision(scope, waitId, operation);
        else {
          const permit = await waits.claimDecision(scope, waitId, operation);
          if (permit) admission = { decision: permit };
        }
      } catch (error) {
        await this.commit(scope, db => effects.settle(scope, effect.operationId, claimId,
          { state: 'failed', retryable: true, error: message(error, 'effect_wait_unavailable'), retryDelayMs: this.retryDelayMs }, db));
        return;
      }
      if (admission?.alreadySpent && !executor.idempotent) {
        await this.commit(scope, db => effects.unknown(scope, effect.operationId, claimId, 'effect_wait_already_spent', db));
        return;
      }
      if (admission?.decision !== effect.wait.decision) {
        await this.commit(scope, db => effects.settle(scope, effect.operationId, claimId, { state: 'denied', error: 'effect_wait_withdrawn' }, db));
        return;
      }
    }
    // The receiver cannot check our fencing token: the lease must outlast this check-to-call gap.
    if (!(await effects.holds(scope, effect.operationId, claimId))) return;
    let result: EffectResult;
    try {
      result = await executor.execute(effect, signal);
    } catch (error) {
      await this.commit(scope, db => effects.unknown(scope, effect.operationId, claimId, message(error, 'effect_outcome_unknown'), db));
      return;
    }
    try {
      const notSent = result.status === 'deferred' || (result.status === 'failed' && result.retryable);
      await this.commit(scope, async db => {
        // A release exists only when this attempt spent the Wait, so no earlier attempt delivered it.
        // Match answer's Wait-before-Effect lock order. A lost claim rolls back the release.
        if (notSent) await admission?.release?.(db);
        return effects.settle(scope, effect.operationId, claimId, result.status === 'confirmed'
          ? { state: 'confirmed', ...(result.receipt !== undefined ? { receipt: result.receipt } : {}) }
          : result.status === 'deferred' ? { state: 'deferred', retryDelayMs: this.retryDelayMs }
          : { state: 'failed', retryable: result.retryable, retryDelayMs: this.retryDelayMs, ...(result.error ? { error: result.error } : {}) }, db);
      });
    } catch (error) {
      this.log('superagent_effect_receipt_failed', error);
      await this.commit(scope, db => effects.unknown(scope, effect.operationId, claimId, 'effect_receipt_lost', db));
    }
  }

  private async commit(scope: Scope, change: (db: TransactionContext) => Promise<EffectRecord | undefined>) {
    await this.options.effects.transaction(async db => {
      const record = await change(db);
      if (record && !inProgress.has(record.state)) await this.options.onSettled?.(scope, record, db);
    });
  }

  private get retryDelayMs() { return this.options.retryDelayMs ?? 30_000; }

  private log(text: string, error: unknown) { (this.options.logger ?? console).error(text, error); }
}

const message = (error: unknown, fallback: string) => error instanceof Error ? error.message : fallback;
