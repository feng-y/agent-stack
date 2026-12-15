import type { ConfigurationDocument, DocumentReadLock, DocumentStore, TransactionContext } from './ports.js';

type Entry = { revision: number; value: unknown };
const keyOf = (scope: string, id: string, owner: string) => scope + '\0' + id + '\0' + owner;
const clone = <T>(value: T): T => structuredClone(value);

/**
 * A durable-in-process DocumentStore for contract tests and standalone acceptance hosts.
 * It enforces the same revision check and transaction serialization the SQLite adapter does.
 */
export class MemoryDocumentStore implements DocumentStore {
  private readonly entries = new Map<string, Entry>();
  private queue: Promise<unknown> = Promise.resolve();
  private inTransaction = false;
  private readonly db: TransactionContext = { handle: null };

  async transaction<T>(action: (db: TransactionContext) => Promise<T>, connection?: TransactionContext): Promise<T> {
    if (connection || this.inTransaction) return action(connection ?? this.db);
    const run = this.queue.then(async () => {
      this.inTransaction = true;
      try { return await action(this.db); }
      finally { this.inTransaction = false; }
    });
    this.queue = run.then(() => undefined, () => undefined);
    return run;
  }

  async read<T>(scope: string, id: string, ownerId: string, initial: () => T, _db?: TransactionContext,
    _current?: DocumentReadLock): Promise<ConfigurationDocument<T>> {
    const entry = this.entries.get(keyOf(scope, id, ownerId));
    return entry ? { revision: entry.revision, value: clone(entry.value as T) } : { revision: 0, value: initial() };
  }

  async readForUpdate<T>(scope: string, id: string, ownerId: string, initial: () => T,
    _db: TransactionContext): Promise<ConfigurationDocument<T>> {
    return this.read(scope, id, ownerId, initial);
  }

  async write<T>(scope: string, id: string, ownerId: string, expected: number, value: T,
    _connection?: TransactionContext, _options?: { clearPrevious?: boolean }): Promise<ConfigurationDocument<T>> {
    const key = keyOf(scope, id, ownerId);
    const current = this.entries.get(key)?.revision ?? 0;
    if (current !== expected) throw new Error('configuration_conflict');
    this.entries.set(key, { revision: expected + 1, value: clone(value) });
    return { revision: expected + 1, value };
  }

  /** Test introspection: every stored document for one scope. */
  snapshot(scope: string): Record<string, unknown> {
    const result: Record<string, unknown> = {};
    for (const [key, entry] of this.entries) {
      const [storedScope, id] = key.split('\0');
      if (storedScope === scope) result[id!] = clone(entry.value);
    }
    return result;
  }
}
