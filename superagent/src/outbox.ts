import { randomUUID } from 'node:crypto';
import { SuperAgentError } from './errors.js';
import type { Clock, DocumentStore, Logger, TransactionContext } from './ports.js';
import { checkedScope, scopeId, type Scope } from './scope.js';

export type OutboxInput = {
  messageId: string;
  recipient: string;
  body: string;
  workRef?: string;
};
export type OutboxState = 'pending' | 'claimed' | 'sent' | 'failed' | 'unconfirmed';
export type OutboxMessage = OutboxInput & {
  scope: Scope;
  state: OutboxState;
  attempts: number;
  dueAt: number;
  claim?: { id: string; instance: string; until: number };
  receipt?: unknown;
  error?: string;
  createdAt: number;
  updatedAt: number;
};
export type SendResult = { status: 'sent'; receipt?: unknown } | { status: 'failed'; retryable: boolean; error?: string };
export type OutboxTransport = {
  send(message: OutboxMessage): Promise<SendResult>;
  /** Resolves a send whose outcome was unknown, without sending again. */
  status(message: OutboxMessage): Promise<'sent' | 'failed' | 'unknown'>;
};

const outboxScope = 'superagent-outbox';
const indexScope = 'superagent-outbox-index';
const sensitive = /[\uD800-\uDFFF\x00-\x1f\x7f]/u;

function checkedMessage(message: OutboxInput) {
  if (!message || typeof message.messageId !== 'string' || !message.messageId || message.messageId.length > 200 || sensitive.test(message.messageId) ||
    typeof message.recipient !== 'string' || !message.recipient || message.recipient.length > 200 || sensitive.test(message.recipient) ||
    typeof message.body !== 'string' || !message.body || message.body.length > 100_000 ||
    message.workRef !== undefined && (typeof message.workRef !== 'string' || !message.workRef || message.workRef.length > 200)) {
    throw new SuperAgentError(400, 'invalid_outbox_message');
  }
}

/** Durable outgoing messages per scope. Sending is separate from the business result. */
export class OutboxStore {
  constructor(private readonly documents: DocumentStore, private readonly clock: Clock = () => Date.now()) {}

  async enqueue(scope: Scope, message: OutboxInput, connection?: TransactionContext): Promise<{ duplicate: boolean }> {
    checkedScope(scope);
    checkedMessage(message);
    return this.documents.transaction(async db => {
      const indexId = scopeId(scope);
      const index = await this.documents.readForUpdate<string[]>(indexScope, indexId, scope.owner, () => [], db);
      if (index.value.includes(message.messageId)) return { duplicate: true };
      const now = this.clock();
      const record: OutboxMessage = { ...message, scope, state: 'pending', attempts: 0, dueAt: now, createdAt: now, updatedAt: now };
      await this.documents.write(outboxScope, indexId + ':' + message.messageId, scope.owner, 0, record, db, { clearPrevious: true });
      await this.documents.write(indexScope, indexId, scope.owner, index.revision, [...index.value, message.messageId], db, { clearPrevious: true });
      return { duplicate: false };
    }, connection);
  }

  async claim(scope: Scope, options: { instance: string; limit?: number; leaseMs?: number; now?: number }):
  Promise<Array<OutboxMessage & { claim: NonNullable<OutboxMessage['claim']> }>> {
    checkedScope(scope);
    if (!options?.instance) throw new SuperAgentError(400, 'invalid_instance');
    const limit = options.limit ?? 10;
    const leaseMs = options.leaseMs ?? 60_000;
    const now = options.now ?? this.clock();
    return this.documents.transaction(async db => {
      const indexId = scopeId(scope);
      const index = await this.documents.readForUpdate<string[]>(indexScope, indexId, scope.owner, () => [], db);
      const claimed: Array<OutboxMessage & { claim: NonNullable<OutboxMessage['claim']> }> = [];
      for (const messageId of index.value) {
        if (claimed.length >= limit) break;
        const { revision, value } = await this.documents.readForUpdate<OutboxMessage | null>(outboxScope, indexId + ':' + messageId, scope.owner, () => null, db);
        if (!value) continue;
        if (value.state === 'claimed' && !!value.claim && value.claim.until <= now) {
          // The old owner may have sent it. Keep the uncertainty visible; only status() may settle it.
          await this.documents.write(outboxScope, indexId + ':' + messageId, scope.owner, revision, {
            ...value, state: 'unconfirmed', claim: undefined, updatedAt: now,
          }, db, { clearPrevious: true });
          continue;
        }
        if (value.state !== 'pending' || value.dueAt > now) continue;
        const claim = { id: randomUUID(), instance: options.instance, until: now + leaseMs };
        const next: OutboxMessage = { ...value, state: 'claimed', claim, attempts: value.attempts + 1, updatedAt: now };
        await this.documents.write(outboxScope, indexId + ':' + messageId, scope.owner, revision, next, db, { clearPrevious: true });
        claimed.push({ ...next, claim });
      }
      return claimed;
    });
  }

  async sent(scope: Scope, messageId: string, claimId: string, receipt?: unknown,
    connection?: TransactionContext): Promise<boolean> {
    return this.finish(scope, messageId, claimId, 'sent', { receipt }, connection);
  }

  async failed(scope: Scope, messageId: string, claimId: string, retryable: boolean, error?: string,
    maxAttempts = 3, retryDelayMs = 300_000, connection?: TransactionContext): Promise<OutboxState> {
    checkedScope(scope);
    return this.documents.transaction(async db => {
      const now = this.clock();
      const indexId = scopeId(scope);
      const { revision, value } = await this.documents.readForUpdate<OutboxMessage | null>(outboxScope, indexId + ':' + messageId, scope.owner, () => null, db);
      if (!value || value.state !== 'claimed' || value.claim?.id !== claimId || value.claim.until <= now) {
        throw new SuperAgentError(409, 'outbox_claim_lost');
      }
      const retry = retryable && value.attempts < maxAttempts;
      const state: OutboxState = retry ? 'pending' : 'failed';
      await this.documents.write(outboxScope, indexId + ':' + messageId, scope.owner, revision, {
        ...value, state, claim: undefined, dueAt: retry ? now + retryDelayMs * value.attempts : value.dueAt,
        ...(error ?? value.error ? { error: error ?? value.error } : {}), updatedAt: now,
      }, db, { clearPrevious: true });
      return state;
    }, connection);
  }

  /** The send may have happened. Never resend automatically; wait for reconciliation. */
  async unconfirmed(scope: Scope, messageId: string, claimId: string, error?: string): Promise<void> {
    checkedScope(scope);
    await this.documents.transaction(async db => {
      const now = this.clock();
      const indexId = scopeId(scope);
      const { revision, value } = await this.documents.readForUpdate<OutboxMessage | null>(outboxScope, indexId + ':' + messageId, scope.owner, () => null, db);
      if (!value) throw new SuperAgentError(409, 'outbox_claim_lost');
      if (value.state === 'unconfirmed' || value.state === 'sent' || value.state === 'failed') return;
      // The sender still reports on its own expired claim: the send outcome is unknown, not lost.
      if (value.state !== 'claimed' || value.claim?.id !== claimId) {
        throw new SuperAgentError(409, 'outbox_claim_lost');
      }
      await this.documents.write(outboxScope, indexId + ':' + messageId, scope.owner, revision, {
        ...value, state: 'unconfirmed', claim: undefined, ...(error ? { error } : {}), updatedAt: now,
      }, db, { clearPrevious: true });
    });
  }

  /** Joins the dispatcher's receipt and its report to one transaction. */
  async transaction<T>(action: (db: TransactionContext) => Promise<T>): Promise<T> {
    return this.documents.transaction(action);
  }

  async resolve(scope: Scope, messageId: string, outcome: 'sent' | 'failed' | 'pending', receipt?: unknown,
    connection?: TransactionContext): Promise<boolean> {
    checkedScope(scope);
    return this.documents.transaction(async db => {
      const indexId = scopeId(scope);
      const { revision, value } = await this.documents.readForUpdate<OutboxMessage | null>(outboxScope, indexId + ':' + messageId, scope.owner, () => null, db);
      if (!value || value.state !== 'unconfirmed') return false;
      await this.documents.write(outboxScope, indexId + ':' + messageId, scope.owner, revision, {
        ...value, state: outcome, claim: undefined, receipt, ...(outcome === 'pending' ? { dueAt: this.clock() } : {}), updatedAt: this.clock(),
      }, db, { clearPrevious: true });
      return true;
    }, connection);
  }

  private async finish(scope: Scope, messageId: string, claimId: string, state: 'sent', extra: { receipt?: unknown; error?: string },
    connection?: TransactionContext): Promise<boolean> {
    checkedScope(scope);
    return this.documents.transaction(async db => {
      const now = this.clock();
      const indexId = scopeId(scope);
      const { revision, value } = await this.documents.readForUpdate<OutboxMessage | null>(outboxScope, indexId + ':' + messageId, scope.owner, () => null, db);
      if (!value || value.state !== 'claimed' || value.claim?.id !== claimId || value.claim.until <= now) {
        throw new SuperAgentError(409, 'outbox_claim_lost');
      }
      await this.documents.write(outboxScope, indexId + ':' + messageId, scope.owner, revision, {
        ...value, state, claim: undefined, ...extra, updatedAt: now,
      }, db, { clearPrevious: true });
      return true;
    }, connection);
  }

  async list(scope: Scope): Promise<OutboxMessage[]> {
    checkedScope(scope);
    const indexId = scopeId(scope);
    const index = await this.documents.transaction(db => this.documents.read<string[]>(indexScope, indexId, scope.owner, () => [], db));
    const result: OutboxMessage[] = [];
    for (const messageId of index.value) {
      const record = (await this.documents.read<OutboxMessage | null>(outboxScope, indexId + ':' + messageId, scope.owner, () => null)).value;
      if (record) result.push(record);
    }
    return result;
  }
}

export class OutboxDispatcher {
  constructor(private readonly options: {
    outbox: OutboxStore;
    transport: OutboxTransport;
    instance: string;
    scopes: () => Promise<Scope[]>;
    clock?: Clock;
    logger?: Logger;
    retryDelayMs?: number;
    /** Keep trying. For this transport, 'failed' from status must prove the receiver did not record the message. */
    durable?: boolean;
    /** Runs inside the same transaction as the durable sent receipt. */
    onSent?: (scope: Scope, message: OutboxMessage, db: TransactionContext) => Promise<void> | void;
  }) {}

  async dispatch(now = (this.options.clock ?? Date.now)()): Promise<void> {
    for (const scope of await this.options.scopes()) {
      let claimed;
      try {
        claimed = await this.options.outbox.claim(scope, { instance: this.options.instance, now });
      } catch (error) {
        (this.options.logger ?? console).error('superagent_outbox_claim_failed', error);
        continue;
      }
      for (const message of claimed) {
        try {
          const result = await this.options.transport.send(message);
          if (result.status === 'sent') {
            // Receipt and report commit together: a failed report rolls the receipt back to the
            // claim, which then expires into unconfirmed and is settled by status().
            await this.options.outbox.transaction(async db => {
              await this.options.outbox.sent(scope, message.messageId, message.claim.id, result.receipt, db);
              await this.options.onSent?.(scope, message, db);
            });
          } else if (this.options.durable && !result.retryable) {
            await this.options.outbox.unconfirmed(scope, message.messageId, message.claim.id);
          } else await this.options.outbox.failed(scope, message.messageId, message.claim.id, result.retryable, result.error,
            this.options.durable ? Infinity : 3, this.options.retryDelayMs ?? 300_000);
        } catch (error) {
          // The receiver may have accepted it. Mark unknown and let status() decide.
          await this.options.outbox.unconfirmed(scope, message.messageId, message.claim.id,
            error instanceof Error ? error.message : 'send_failed').catch(() => {});
        }
      }
    }
  }

  async reconcile(): Promise<void> {
    for (const scope of await this.options.scopes()) {
      for (const message of (await this.options.outbox.list(scope)).filter(item => item.state === 'unconfirmed')) {
        const status = await this.options.transport.status(message).catch(error => {
          (this.options.logger ?? console).error('superagent_outbox_status_failed', error);
          return 'unknown' as const;
        });
        if (status === 'sent') {
          // Resolution is a confirmed delivery, so it owes the same atomic report as a direct send.
          try {
            await this.options.outbox.transaction(async db => {
              const resolved = await this.options.outbox.resolve(scope, message.messageId, 'sent', undefined, db);
              if (resolved) await this.options.onSent?.(scope, message, db);
            });
          } catch (error) {
            // Rolled back to unconfirmed; the next reconcile pass retries both writes together.
            (this.options.logger ?? console).error('superagent_outbox_reconcile_failed', error);
          }
        } else if (status === 'failed') await this.options.outbox.resolve(scope, message.messageId, this.options.durable ? 'pending' : 'failed');
      }
    }
  }
}
