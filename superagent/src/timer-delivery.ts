import { createHash } from 'node:crypto';
import { SuperAgentError } from './errors.js';
import type { EventLog } from './event-log.js';
import type { Clock, DocumentStore, Logger, TransactionContext } from './ports.js';
import { checkedScope, scopeId, type Scope } from './scope.js';
import { nextAgentTimerAt } from './timers.js';

export type TimerSpec = {
  scheduleId: string;
  /** Epoch ms. */
  dueAt: number;
  /** Fixed interval in minutes; absent means one-shot. */
  intervalMinutes?: number;
  /** Fixed interval in milliseconds, for cadences below one minute; mutually exclusive with intervalMinutes. */
  intervalMs?: number;
  payload: unknown;
  workRef?: string;
  /** The Run that set this follow-up; its native session is continued when the timer fires. */
  sessionId?: string;
  /** Deterministic control lane: the event is handled by AgentDefinition.control, never by the model. */
  control?: string;
};

export type StoredTimer = TimerSpec & { paused?: boolean; missed?: number };

export type TimerOccurrence = {
  scheduleId: string;
  occurrenceId: string;
  dueAt: number;
  missed: number;
  payload: unknown;
  workRef?: string;
};

const timerScope = 'superagent-timer';

/** Read the committed schedule without joining or starting a write transaction. */
export async function listCommittedTimers(documents: Pick<DocumentStore, 'read'>, scope: Scope) {
  const { value } = await documents.read<Record<string, StoredTimer>>(timerScope, scopeId(scope), scope.owner, () => ({}));
  return value;
}

const sensitive = /[\uD800-\uDFFF\x00-\x1f\x7f]/u;

function checkedTimer(timer: TimerSpec): TimerSpec {
  if (!timer || typeof timer.scheduleId !== 'string' || !timer.scheduleId || timer.scheduleId.length > 64 || sensitive.test(timer.scheduleId) ||
    !Number.isSafeInteger(timer.dueAt) || timer.dueAt <= 0 ||
    timer.intervalMinutes !== undefined && (!Number.isSafeInteger(timer.intervalMinutes) || timer.intervalMinutes <= 0) ||
    timer.intervalMs !== undefined && (!Number.isSafeInteger(timer.intervalMs) || timer.intervalMs <= 0) ||
    timer.intervalMinutes !== undefined && timer.intervalMs !== undefined ||
    timer.workRef !== undefined && (typeof timer.workRef !== 'string' || !timer.workRef || timer.workRef.length > 200 || sensitive.test(timer.workRef)) ||
    timer.sessionId !== undefined && (typeof timer.sessionId !== 'string' || !timer.sessionId || timer.sessionId.length > 200 || sensitive.test(timer.sessionId)) ||
    timer.control !== undefined && (typeof timer.control !== 'string' || !/^[a-z][a-z0-9.-]{0,63}$/.test(timer.control))) {
    throw new SuperAgentError(400, 'invalid_timer');
  }
  return timer;
}

function occurrenceId(scheduleId: string, dueAt: number) {
  return createHash('sha256').update(scheduleId + '\0' + dueAt).digest('hex').slice(0, 40);
}

/**
 * Durable timer definitions per scope. Delivery is a single transaction that writes the
 * occurrence event and advances/deletes the timer together.
 */
export class TimerStore {
  constructor(private readonly documents: DocumentStore, private readonly clock: Clock = () => Date.now()) {}

  private read(db: TransactionContext, scope: Scope, lock = false) {
    return lock
      ? this.documents.readForUpdate<Record<string, StoredTimer>>(timerScope, scopeId(scope), scope.owner, () => ({}), db)
      : this.documents.read<Record<string, StoredTimer>>(timerScope, scopeId(scope), scope.owner, () => ({}), db, 'shared');
  }

  async put(scope: Scope, timer: TimerSpec, connection?: TransactionContext): Promise<void> {
    checkedScope(scope);
    checkedTimer(timer);
    await this.documents.transaction(async db => {
      const { revision, value } = await this.read(db, scope, true);
      const key = timer.scheduleId;
      const prior = value[key];
      value[key] = { ...timer, paused: prior?.paused ?? false, missed: prior?.missed ?? 0 };
      await this.documents.write(timerScope, scopeId(scope), scope.owner, revision, value, db, { clearPrevious: true });
    }, connection);
  }

  async due(scope: Scope, now = this.clock()): Promise<Array<[string, StoredTimer]>> {
    checkedScope(scope);
    const { value } = await this.documents.transaction(db => this.read(db, scope));
    return Object.entries(value).filter(([, timer]) => !timer.paused && timer.dueAt <= now)
      .sort(([leftKey, left], [rightKey, right]) => left.dueAt - right.dueAt || leftKey.localeCompare(rightKey));
  }

  async list(scope: Scope, connection?: TransactionContext): Promise<Record<string, StoredTimer>> {
    checkedScope(scope);
    return (await this.documents.transaction(db => this.read(db, scope), connection)).value;
  }

  async cancel(scope: Scope, scheduleId: string): Promise<boolean> {
    checkedScope(scope);
    return this.documents.transaction(async db => {
      const { revision, value } = await this.read(db, scope, true);
      if (!value[scheduleId]) return false;
      delete value[scheduleId];
      await this.documents.write(timerScope, scopeId(scope), scope.owner, revision, value, db, { clearPrevious: true });
      return true;
    });
  }

  async pause(scope: Scope, scheduleId: string): Promise<boolean> {
    return this.setPaused(scope, scheduleId, true);
  }

  async resume(scope: Scope, scheduleId: string): Promise<boolean> {
    return this.setPaused(scope, scheduleId, false);
  }

  private async setPaused(scope: Scope, scheduleId: string, paused: boolean): Promise<boolean> {
    checkedScope(scope);
    return this.documents.transaction(async db => {
      const { revision, value } = await this.read(db, scope, true);
      const timer = value[scheduleId];
      if (!timer) return false;
      value[scheduleId] = { ...timer, paused };
      await this.documents.write(timerScope, scopeId(scope), scope.owner, revision, value, db, { clearPrevious: true });
      return true;
    });
  }

  /**
   * Delivers each due timer once. An overdue periodic timer is coalesced into one delivery and
   * skips to the next occurrence after `now`; `missed` records the occurrences not delivered.
   */
  async deliverDue(scope: Scope, events: EventLog, now = this.clock()): Promise<TimerOccurrence[]> {
    checkedScope(scope);
    return this.documents.transaction(async db => {
      const { revision, value } = await this.read(db, scope, true);
      const delivered: TimerOccurrence[] = [];
      for (const [scheduleId, timer] of Object.entries(value)) {
        if (timer.paused || timer.dueAt > now) continue;
        const step = timer.intervalMs ?? (timer.intervalMinutes ? timer.intervalMinutes * 60_000 : 0);
        const missed = step ? Math.floor((now - timer.dueAt) / step) : now > timer.dueAt ? 1 : 0;
        const occurrence: TimerOccurrence = {
          scheduleId, occurrenceId: occurrenceId(scheduleId, timer.dueAt), dueAt: timer.dueAt,
          missed, payload: timer.payload, ...(timer.workRef ? { workRef: timer.workRef } : {}),
        };
        const event = {
          eventId: 'timer:' + scheduleId + ':' + timer.dueAt,
          source: 'timer',
          kind: 'timer.due',
          occurredAt: timer.dueAt,
          payload: { timer: true, ...occurrence, ...(timer.control ? { control: timer.control } : {}) },
          ...(timer.workRef ? { workRef: timer.workRef } : {}),
          ...(timer.sessionId ? { sessionId: timer.sessionId } : {}),
        };
        if (timer.control) await events.submitControlWithin(db, scope, event, timer.control);
        else await events.submitWithin(db, scope, event);
        delivered.push(occurrence);
        if (timer.intervalMs) {
          value[scheduleId] = { ...timer, dueAt: timer.dueAt + (Math.floor((now - timer.dueAt) / timer.intervalMs) + 1) * timer.intervalMs, missed };
        } else if (timer.intervalMinutes) {
          value[scheduleId] = { ...timer, dueAt: nextAgentTimerAt(timer.dueAt, timer.intervalMinutes, now), missed };
        } else {
          delete value[scheduleId];
        }
      }
      if (delivered.length) {
        await this.documents.write(timerScope, scopeId(scope), scope.owner, revision, value, db, { clearPrevious: true });
      }
      return delivered;
    });
  }
}

export type TimerSchedulerOptions = {
  timers: TimerStore;
  events: EventLog;
  scopes: () => Promise<Scope[]>;
  clock?: Clock;
  logger?: Logger;
  intervalMs?: number;
};

/** Independent scheduler. It scans durable due times; it never starts a model directly. */
export class TimerScheduler {
  private timer: NodeJS.Timeout | undefined;
  private running: Promise<void> | undefined;
  private stopping = false;
  private started = false;
  ticks = 0;
  deliveries = 0;

  constructor(private readonly options: TimerSchedulerOptions) {}

  start() {
    if (this.started) return;
    this.started = true;
    this.stopping = false;
    const interval = this.options.intervalMs ?? 5_000;
    this.timer = setInterval(() => { void this.tick(); }, interval);
    this.timer.unref();
    void this.tick();
  }

  async tick(now = (this.options.clock ?? Date.now)()): Promise<void> {
    if (this.stopping) return;
    if (this.running) return this.running;
    this.running = (async () => {
      this.ticks++;
      for (const scope of await this.options.scopes()) {
        try {
          const delivered = await this.options.timers.deliverDue(scope, this.options.events, now);
          this.deliveries += delivered.length;
        } catch (error) {
          (this.options.logger ?? { error: console.error }).error('superagent_timer_scan_failed', error);
        }
      }
    })().finally(() => { this.running = undefined; });
    return this.running;
  }

  async stop(): Promise<void> {
    this.stopping = true;
    this.started = false;
    if (this.timer) clearInterval(this.timer);
    this.timer = undefined;
    await this.running;
  }
}
