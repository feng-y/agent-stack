import { createHash, randomUUID } from 'node:crypto';
import { SuperAgentError } from './errors.js';
import type { Clock, DocumentStore, TransactionContext } from './ports.js';
import { checkedScope, scopeId, type Scope } from './scope.js';

export type MemorySource = { sessionId: string; runId: string; messageId?: number | string };
export type MemoryFact = { topic?: string; text: string };
export type MemoryRecord = {
  id: string;
  topic: string;
  text: string;
  source: MemorySource;
  createdAt: number;
  updatedAt: number;
};
export type MemoryProgress = { runId: string; sessionId: string; summary?: string; updatedAt: number };
export type MemoryReport = { messageId: string; body: string; at: number };
export type MemoryState = {
  entries: MemoryRecord[];
  progress: Record<string, MemoryProgress>;
  processed: Record<string, string[]>;
  /** User instructions, loaded at the start of every Run. */
  instructions?: string[];
  /** Messages the dispatcher actually delivered, so the agent does not repeat them. */
  reported?: MemoryReport[];
};
export type MemoryContext = {
  entries: MemoryRecord[];
  progress: Record<string, MemoryProgress>;
  instructions: string[];
  reported: MemoryReport[];
};
export type MemoryBrief = {
  instructions: string[];
  notes: Array<{ id: string; topic: string; chars: number; updatedAt: number }>;
  progress: Array<{ key: string; runId: string; sessionId: string; updatedAt: number }>;
  reported: MemoryReport[];
};

/** Who changed a fact: the Run that learned it, an Undo of row `undo`, or nobody named when the host itself did. */
export type MemoryAuthor = MemorySource | { undo: string };
/** One change to the facts of a scope. Rows live in their own document, which no Runtime outcome writes. */
export type MemoryHistoryRow = { id: string; at: number; by?: MemoryAuthor; added: MemoryRecord[]; removed: MemoryRecord[] };

const memoryScope = 'superagent-memory', historyScope = 'superagent-memory-history';
// Same bounds as Orca's Bot memory history.
const historyRows = 1_000, historyMs = 90 * 24 * 60 * 60 * 1000;
const sensitive = /[\uD800-\uDFFF\x00-\x1f\x7f]/u;

function sourceKey(source: MemorySource) {
  return [source.sessionId, source.runId, source.messageId ?? ''].join('\0');
}

function checkedFact(fact: MemoryFact): MemoryFact {
  if (!fact || typeof fact.text !== 'string' || !fact.text.trim() || fact.text.length > 20_000 || sensitive.test(fact.text) ||
    fact.topic !== undefined && (typeof fact.topic !== 'string' || fact.topic.length > 200 || sensitive.test(fact.topic))) {
    throw new SuperAgentError(400, 'invalid_memory');
  }
  return fact;
}

/**
 * Durable cross-Run, cross-Session Memory. The application decides what a fact means and when to
 * learn it; the component stores facts, per-Session progress and the processed watermark.
 */
export class MemoryStore {
  constructor(private readonly documents: DocumentStore, private readonly clock: Clock = () => Date.now()) {}

  private read(scope: Scope, db?: Parameters<DocumentStore['read']>[4], lock = false) {
    const initial = () => ({ entries: [], progress: {}, processed: {} }) as MemoryState;
    return lock
      ? this.documents.readForUpdate<MemoryState>(memoryScope, scopeId(scope), scope.owner, initial, db!)
      : this.documents.read<MemoryState>(memoryScope, scopeId(scope), scope.owner, initial, db);
  }

  private async record(scope: Scope, db: TransactionContext, by: MemoryAuthor | undefined, added: MemoryRecord[], removed: MemoryRecord[]) {
    const { revision, value } = await this.documents.readForUpdate<{ rows: MemoryHistoryRow[] }>(historyScope, scopeId(scope), scope.owner, () => ({ rows: [] }), db);
    const at = this.clock(), rows = [...value.rows, { id: randomUUID(), at, ...(by ? { by } : {}), added, removed }].filter(row => row.at > at - historyMs).slice(-historyRows);
    await this.documents.write(historyScope, scopeId(scope), scope.owner, revision, { rows }, db, { clearPrevious: true });
  }

  /** Every change to the facts of this scope, newest first. */
  async history(scope: Scope): Promise<MemoryHistoryRow[]> {
    checkedScope(scope);
    const { value } = await this.documents.transaction(db => this.documents.read<{ rows: MemoryHistoryRow[] }>(historyScope, scopeId(scope), scope.owner, () => ({ rows: [] }), db));
    return value.rows.toReversed();
  }

  /** Puts back what history row `rowId` changed, leaving alone any fact a later change touched. False when nothing was left to undo. */
  async undo(scope: Scope, rowId: string): Promise<boolean> {
    checkedScope(scope);
    return this.documents.transaction(async db => {
      const { revision, value } = await this.read(scope, db, true);
      const { value: { rows } } = await this.documents.readForUpdate<{ rows: MemoryHistoryRow[] }>(historyScope, scopeId(scope), scope.owner, () => ({ rows: [] }), db);
      const index = rows.findIndex(row => row.id === rowId);
      if (index < 0) return false;
      const later = new Set(rows.slice(index + 1).flatMap(row => [...row.added, ...row.removed]).map(entry => entry.id));
      const present = new Set(value.entries.map(entry => entry.id));
      const gone = rows[index]!.added.filter(entry => present.has(entry.id) && !later.has(entry.id));
      const back = rows[index]!.removed.filter(entry => !present.has(entry.id) && !later.has(entry.id));
      if (!gone.length && !back.length) return false;
      const drop = new Set(gone.map(entry => entry.id));
      const entries = [...value.entries.filter(entry => !drop.has(entry.id)), ...back].sort((left, right) => left.createdAt - right.createdAt);
      await this.documents.write(memoryScope, scopeId(scope), scope.owner, revision, { ...value, entries }, db, { clearPrevious: true });
      await this.record(scope, db, { undo: rowId }, back, gone);
      return true;
    });
  }

  async context(scope: Scope): Promise<MemoryContext> {
    checkedScope(scope);
    const { value } = await this.documents.transaction(db => this.read(scope, db));
    return { entries: value.entries, progress: value.progress,
      instructions: value.instructions ?? [], reported: value.reported ?? [] };
  }

  /** Index-only view: long notes and progress load their detail on demand. */
  async brief(scope: Scope): Promise<MemoryBrief> {
    checkedScope(scope);
    const { value } = await this.documents.transaction(db => this.read(scope, db));
    return {
      instructions: value.instructions ?? [],
      notes: value.entries.map(entry => ({ id: entry.id, topic: entry.topic, chars: entry.text.length, updatedAt: entry.updatedAt })),
      progress: Object.entries(value.progress).map(([key, progress]) => ({ key, runId: progress.runId,
        sessionId: progress.sessionId, updatedAt: progress.updatedAt, })),
      reported: value.reported ?? [],
    };
  }

  async note(scope: Scope, id: string): Promise<MemoryRecord | undefined> {
    return (await this.context(scope)).entries.find(entry => entry.id === id);
  }

  progressOf(scope: Scope, key: string): Promise<MemoryProgress | undefined> {
    return this.context(scope).then(context => context.progress[key]);
  }

  async setInstructions(scope: Scope, instructions: string[]): Promise<void> {
    checkedScope(scope);
    if (!Array.isArray(instructions) || instructions.length > 20 || instructions.some(text =>
      typeof text !== 'string' || !text.trim() || text.length > 2_000 || sensitive.test(text))) {
      throw new SuperAgentError(400, 'invalid_memory_instructions');
    }
    await this.documents.transaction(async db => {
      const { revision, value } = await this.read(scope, db, true);
      await this.documents.write(memoryScope, scopeId(scope), scope.owner, revision,
        { ...value, instructions: instructions.map(text => text.trim()) }, db, { clearPrevious: true });
    });
  }

  /** Called after the dispatcher observed a successful delivery, never at enqueue time. */
  async recordReported(scope: Scope, report: { messageId: string; body: string }, connection?: TransactionContext): Promise<void> {
    checkedScope(scope);
    if (!report?.messageId || !report.body) return;
    await this.documents.transaction(async db => {
      const { revision, value } = await this.read(scope, db, true);
      const reported = (value.reported ?? []).filter(item => item.messageId !== report.messageId);
      reported.push({ messageId: report.messageId, body: report.body, at: this.clock() });
      await this.documents.write(memoryScope, scopeId(scope), scope.owner, revision,
        { ...value, reported: reported.slice(-20) }, db, { clearPrevious: true });
    }, connection);
  }

  async remember(scope: Scope, fact: MemoryFact, source: MemorySource,
    connection?: TransactionContext): Promise<{ duplicate: boolean; record?: MemoryRecord }> {
    checkedScope(scope);
    checkedFact(fact);
    if (!source?.sessionId || !source.runId) throw new SuperAgentError(400, 'invalid_memory_source');
    return this.documents.transaction(async db => {
      const { revision, value } = await this.read(scope, db, true);
      const key = sourceKey(source);
      const seen = value.processed[key] ?? [];
      const digest = createHash('sha256').update(fact.text).digest('hex').slice(0, 32);
      if (seen.includes(digest)) return { duplicate: true };
      const now = this.clock();
      const record: MemoryRecord = {
        id: randomUUID(), topic: fact.topic ?? '', text: fact.text, source, createdAt: now, updatedAt: now,
      };
      value.processed[key] = [...seen, digest];
      value.entries = [...value.entries, record];
      await this.documents.write(memoryScope, scopeId(scope), scope.owner, revision, value, db, { clearPrevious: true });
      await this.record(scope, db, source, [record], []);
      return { duplicate: false, record };
    }, connection);
  }

  /** Removes one fact. Its source stays processed, so a replay of the same event does not bring it back. */
  async forget(scope: Scope, id: string, by?: MemorySource): Promise<boolean> {
    checkedScope(scope);
    return this.documents.transaction(async db => {
      const { revision, value } = await this.read(scope, db, true);
      const entries = value.entries.filter(entry => entry.id !== id);
      if (entries.length === value.entries.length) return false;
      await this.documents.write(memoryScope, scopeId(scope), scope.owner, revision, { ...value, entries }, db, { clearPrevious: true });
      await this.record(scope, db, by, [], value.entries.filter(entry => entry.id === id));
      return true;
    });
  }

  async progress(scope: Scope, key: string, progress: Omit<MemoryProgress, 'updatedAt'>,
    connection?: TransactionContext): Promise<void> {
    checkedScope(scope);
    if (!key || key.length > 200) throw new SuperAgentError(400, 'invalid_memory_progress');
    await this.documents.transaction(async db => {
      const { revision, value } = await this.read(scope, db, true);
      value.progress[key] = { ...progress, updatedAt: this.clock() };
      await this.documents.write(memoryScope, scopeId(scope), scope.owner, revision, value, db, { clearPrevious: true });
    }, connection);
  }

  async unprocessed(scope: Scope, sources: readonly MemorySource[]): Promise<MemorySource[]> {
    checkedScope(scope);
    const { value } = await this.documents.transaction(db => this.read(scope, db));
    return sources.filter(source => !(value.processed[sourceKey(source)]?.length));
  }
}
