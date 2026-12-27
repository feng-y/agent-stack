import { createHash, randomUUID } from 'node:crypto';
import { SuperAgentError } from './errors.js';
import type { Clock, DocumentStore, TransactionContext } from './ports.js';
import { checkedScope, scopeId, type Scope } from './scope.js';

export type AgentEvent = {
  eventId: string;
  source: string;
  kind: string;
  occurredAt: number;
  /** Opaque to the component. Applications own the meaning. */
  payload: unknown;
  workRef?: string;
  /** Continue this session instead of starting a new one. Crash replay keeps the active session. */
  sessionId?: string;
};

export type EventState = 'pending' | 'claimed' | 'retry' | 'done' | 'failed' | 'deferred';

export type EventClaim = { id: string; instance: string; until: number };

export type EventRecord = AgentEvent & {
  scope: Scope;
  /** Set only by `submitControl`/`submitControlWithin`, never from event fields: the record takes the model-free control lane. */
  control?: string;
  state: EventState;
  attempts: number;
  claim?: EventClaim;
  nextAttemptAt?: number;
  ack?: { outcome: AckOutcome; at: number; detail?: string; runId?: string };
  createdAt: number;
  updatedAt: number;
};

/** A record the host marked for the control lane. */
export type ControlEvent = EventRecord & { control: string };

export type AckOutcome = 'done' | 'failed' | 'deferred';
export type ClaimOptions = { instance: string; limit?: number; leaseMs?: number };
/** How long a failed event waits after `attempts` tries, in milliseconds. It is retried until it succeeds. */
export type RetryRule = { delayMs(attempts: number): number };
/** `retry` replaces the attempt limit and its delay. */
export type AckOptions = { detail?: string; runId?: string; maxAttempts?: number; retryDelayMs?: number; retry?: RetryRule };

export const defaultClaimLeaseMs = 60_000;
export const defaultMaxAttempts = 5;
const eventScope = 'superagent-event';
const indexScope = 'superagent-event-index';
const sensitive = /[\uD800-\uDFFF\x00-\x1f\x7f]/u;

function checkedEvent(event: AgentEvent): AgentEvent {
  if (!event || typeof event.eventId !== 'string' || !event.eventId || event.eventId.length > 200 || sensitive.test(event.eventId) ||
    typeof event.source !== 'string' || !event.source || event.source.length > 100 || sensitive.test(event.source) ||
    typeof event.kind !== 'string' || !event.kind || event.kind.length > 100 || sensitive.test(event.kind) ||
    !Number.isSafeInteger(event.occurredAt) || event.occurredAt <= 0 ||
    event.workRef !== undefined && (typeof event.workRef !== 'string' || !event.workRef || event.workRef.length > 200 || sensitive.test(event.workRef)) ||
    event.sessionId !== undefined && (typeof event.sessionId !== 'string' || !event.sessionId || event.sessionId.length > 200 || sensitive.test(event.sessionId))) {
    throw new SuperAgentError(400, 'invalid_event');
  }
  return event;
}

function eventDocumentId(scope: Scope, eventId: string) {
  return scopeId(scope) + ':' + createHash('sha256').update(eventId).digest('hex').slice(0, 40);
}

/** The name a host gives a control route. */
export const controlName = /^[a-z][a-z0-9.-]{0,63}$/;

function sameEvent(record: EventRecord, event: AgentEvent, control: string | undefined) {
  return (record.control ?? '') === (control ?? '') && record.source === event.source && record.kind === event.kind &&
    (record.workRef ?? '') === (event.workRef ?? '') &&
    JSON.stringify(record.payload) === JSON.stringify(event.payload);
}

/**
 * Per-event durable log: stable id, duplicate detection, lease claim, fenced ack and retry.
 * The key/work index in event-inbox.ts is a consumer convenience, not this log.
 */
export class EventLog {
  constructor(private readonly documents: DocumentStore, private readonly clock: Clock = () => Date.now()) {}

  async submit(scope: Scope, event: AgentEvent): Promise<{ duplicate: boolean; record: EventRecord }> {
    checkedScope(scope);
    checkedEvent(event);
    return this.documents.transaction(db => this.submitWithin(db, scope, event));
  }

  /** Same transaction as the caller. */
  async submitWithin(db: TransactionContext, scope: Scope, event: AgentEvent): Promise<{ duplicate: boolean; record: EventRecord }> {
    return this.write(db, scope, event, undefined);
  }

  /** Host entry for the control lane. Application ingress uses `submit`, which can never mark a record as control. */
  async submitControl(scope: Scope, event: AgentEvent, control: string): Promise<{ duplicate: boolean; record: EventRecord }> {
    checkedScope(scope);
    checkedEvent(event);
    return this.documents.transaction(db => this.submitControlWithin(db, scope, event, control));
  }

  /** Same transaction as the caller, used by timer delivery. */
  async submitControlWithin(db: TransactionContext, scope: Scope, event: AgentEvent, control: string): Promise<{ duplicate: boolean; record: EventRecord }> {
    if (typeof control !== 'string' || !controlName.test(control)) throw new SuperAgentError(400, 'invalid_control');
    return this.write(db, scope, event, control);
  }

  private async write(db: TransactionContext, scope: Scope, event: AgentEvent, control: string | undefined) {
    checkedScope(scope);
    checkedEvent(event);
    const id = eventDocumentId(scope, event.eventId);
    const index = await this.documents.readForUpdate<string[]>(indexScope, scopeId(scope), scope.owner, () => [], db);
    const existing = await this.documents.readForUpdate<EventRecord | null>(eventScope, id, scope.owner, () => null, db);
    if (existing.value) {
      if (!sameEvent(existing.value, event, control)) throw new SuperAgentError(409, 'event_id_conflict');
      return { duplicate: true, record: existing.value };
    }
    const now = this.clock();
    // An extra `control` key on the event is dropped, so only the host entries can set it.
    const { control: _forged, ...fields } = event as AgentEvent & { control?: unknown };
    const record: EventRecord = {
      ...fields, scope, state: 'pending', attempts: 0, createdAt: now, updatedAt: now, ...(control ? { control } : {}),
    };
    await this.documents.write(eventScope, id, scope.owner, 0, record, db, { clearPrevious: true });
    if (!index.value.includes(event.eventId)) {
      await this.documents.write(indexScope, scopeId(scope), scope.owner, index.revision,
        [...index.value, event.eventId], db, { clearPrevious: true });
    }
    return { duplicate: false, record };
  }

  async claim(scope: Scope, options: ClaimOptions): Promise<Array<EventRecord & { claim: EventClaim }>> {
    checkedScope(scope);
    if (!options?.instance || options.instance.length > 200) throw new SuperAgentError(400, 'invalid_instance');
    const limit = options.limit ?? 10;
    if (!Number.isSafeInteger(limit) || limit <= 0 || limit > 100) throw new SuperAgentError(400, 'invalid_limit');
    const leaseMs = options.leaseMs ?? defaultClaimLeaseMs;
    if (!Number.isSafeInteger(leaseMs) || leaseMs <= 0) throw new SuperAgentError(400, 'invalid_lease');
    return this.documents.transaction(async db => {
      const id = scopeId(scope);
      const index = await this.documents.readForUpdate<string[]>(indexScope, id, scope.owner, () => [], db);
      const now = this.clock();
      const claimed: Array<EventRecord & { claim: EventClaim }> = [];
      for (const eventId of index.value) {
        if (claimed.length >= limit) break;
        const documentId = eventDocumentId(scope, eventId);
        const { revision, value } = await this.documents.readForUpdate<EventRecord | null>(eventScope, documentId, scope.owner, () => null, db);
        if (!value) continue;
        const retryReady = value.state === 'retry' && (value.nextAttemptAt ?? 0) <= now;
        const expired = value.state === 'claimed' && !!value.claim && value.claim.until <= now;
        if (!(value.state === 'pending' || retryReady || expired)) continue;
        const claim = { id: randomUUID(), instance: options.instance, until: now + leaseMs };
        const { nextAttemptAt: _nextAttemptAt, ...base } = value;
        const next: EventRecord = { ...base, state: 'claimed', claim, attempts: value.attempts + 1, updatedAt: now };
        await this.documents.write(eventScope, documentId, scope.owner, revision, next, db, { clearPrevious: true });
        claimed.push({ ...next, claim });
      }
      return claimed;
    });
  }

  async ack(scope: Scope, eventId: string, claimId: string, outcome: AckOutcome, options: AckOptions = {},
    connection?: TransactionContext): Promise<EventRecord> {
    checkedScope(scope);
    if (!claimId) throw new SuperAgentError(400, 'invalid_claim');
    if (!['done', 'failed', 'deferred'].includes(outcome)) throw new SuperAgentError(400, 'invalid_ack');
    return this.documents.transaction(async db => {
      const now = this.clock();
      const indexId = scopeId(scope);
      const index = await this.documents.readForUpdate<string[]>(indexScope, indexId, scope.owner, () => [], db);
      const documentId = eventDocumentId(scope, eventId);
      const { revision, value } = await this.documents.readForUpdate<EventRecord | null>(eventScope, documentId, scope.owner, () => null, db);
      if (!value) throw new SuperAgentError(404, 'event_not_found');
      if (value.state !== 'claimed' || value.claim?.id !== claimId || value.claim.until <= now) {
        throw new SuperAgentError(409, 'event_claim_lost');
      }
      const maxAttempts = options.maxAttempts ?? defaultMaxAttempts;
      const retry = outcome === 'failed' && (!!options.retry || value.attempts < maxAttempts);
      const state: EventState = outcome === 'done' ? 'done' : outcome === 'deferred' ? 'deferred' : retry ? 'retry' : 'failed';
      const { claim: _claim, nextAttemptAt: _nextAttemptAt, ...base } = value;
      const next: EventRecord = {
        ...base, state, updatedAt: now,
        ack: { outcome, at: now, ...(options.detail ? { detail: options.detail } : {}),
          ...(options.runId ? { runId: options.runId } : {}) },
        ...(retry ? { nextAttemptAt: now + (options.retry?.delayMs(value.attempts) ?? (options.retryDelayMs ?? 5_000) * value.attempts) } : {}),
      };
      await this.documents.write(eventScope, documentId, scope.owner, revision, next, db, { clearPrevious: true });
      if (state === 'done' || state === 'failed' || state === 'deferred') {
        const kept = index.value.filter(id => id !== eventId);
        if (kept.length !== index.value.length) {
          await this.documents.write(indexScope, indexId, scope.owner, index.revision, kept, db, { clearPrevious: true });
        }
      }
      return next;
    }, connection);
  }

  /** Returns a claim that could not run (for example a busy scope) to pending without counting a failure. */
  async release(scope: Scope, eventId: string, claimId: string): Promise<boolean> {
    checkedScope(scope);
    return this.documents.transaction(async db => {
      const now = this.clock();
      const documentId = eventDocumentId(scope, eventId);
      const { revision, value } = await this.documents.readForUpdate<EventRecord | null>(eventScope, documentId, scope.owner, () => null, db);
      if (!value || value.state !== 'claimed' || value.claim?.id !== claimId || value.claim.until <= now) return false;
      const { claim: _claim, ...base } = value;
      await this.documents.write(eventScope, documentId, scope.owner, revision,
        { ...base, state: 'pending', updatedAt: now }, db, { clearPrevious: true });
      return true;
    });
  }

  async extend(scope: Scope, eventId: string, claimId: string, leaseMs = defaultClaimLeaseMs): Promise<boolean> {
    checkedScope(scope);
    if (!Number.isSafeInteger(leaseMs) || leaseMs <= 0) throw new SuperAgentError(400, 'invalid_lease');
    return this.documents.transaction(async db => {
      const now = this.clock();
      const documentId = eventDocumentId(scope, eventId);
      const { revision, value } = await this.documents.readForUpdate<EventRecord | null>(eventScope, documentId, scope.owner, () => null, db);
      if (!value || value.state !== 'claimed' || value.claim?.id !== claimId || value.claim.until <= now) return false;
      await this.documents.write(eventScope, documentId, scope.owner, revision,
        { ...value, claim: { ...value.claim, until: now + leaseMs }, updatedAt: now }, db, { clearPrevious: true });
      return true;
    });
  }

  async get(scope: Scope, eventId: string): Promise<EventRecord | undefined> {
    checkedScope(scope);
    return (await this.documents.read<EventRecord | null>(eventScope, eventDocumentId(scope, eventId), scope.owner, () => null)).value ?? undefined;
  }

  async list(scope: Scope): Promise<EventRecord[]> {
    checkedScope(scope);
    return this.documents.transaction(async db => {
      const index = await this.documents.read<string[]>(indexScope, scopeId(scope), scope.owner, () => [], db);
      const records: EventRecord[] = [];
      for (const eventId of index.value) {
        const record = (await this.documents.read<EventRecord | null>(eventScope, eventDocumentId(scope, eventId), scope.owner, () => null, db)).value;
        if (record) records.push(record);
      }
      return records;
    });
  }

  async pending(scope: Scope): Promise<number> {
    return (await this.list(scope)).filter(record => record.state === 'pending' || record.state === 'retry' || record.state === 'claimed').length;
  }
}
