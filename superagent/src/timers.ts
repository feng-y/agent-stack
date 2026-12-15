import { SuperAgentError } from './errors.js';
import type { DocumentStore, TransactionContext } from './ports.js';

export class AgentTimers<Timer extends { dueAt: number }> {
  constructor(private readonly documents: DocumentStore, private readonly scope: string, private readonly partition = 'default',
    private readonly owner = 'default') {}

  read(db: TransactionContext, lock = false) {
    return lock ? this.documents.readForUpdate<Record<string, Timer>>(this.scope, this.partition, this.owner, () => ({}), db)
      : this.documents.read<Record<string, Timer>>(this.scope, this.partition, this.owner, () => ({}), db, 'shared');
  }

  write(db: TransactionContext, revision: number, timers: Record<string, Timer>) {
    return this.documents.write(this.scope, this.partition, this.owner, revision, timers, db, { clearPrevious: true });
  }

  async due(now: number) {
    const { value } = await this.documents.transaction(db => this.read(db));
    return Object.entries(value).filter(([, timer]) => timer.dueAt <= now)
      .sort(([leftKey, left], [rightKey, right]) => left.dueAt - right.dueAt || leftKey.localeCompare(rightKey));
  }
}

/**
 * The next occurrence strictly after `now`, anchored at `dueAt`. An overdue timer advances past `now`
 * instead of replaying every missed occurrence; callers record the skipped count.
 */
export function nextAgentTimerAt(dueAt: number, intervalMinutes: number, now: number) {
  if (!Number.isSafeInteger(dueAt) || !Number.isSafeInteger(now) ||
    !Number.isSafeInteger(intervalMinutes) || intervalMinutes <= 0) {
    throw new SuperAgentError(400, 'invalid_schedule');
  }
  const step = intervalMinutes * 60_000;
  if (!Number.isSafeInteger(step) || step <= 0) throw new SuperAgentError(400, 'invalid_schedule');
  if (dueAt > now) return dueAt;
  return dueAt + (Math.floor((now - dueAt) / step) + 1) * step;
}
