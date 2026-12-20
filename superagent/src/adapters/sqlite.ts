import { AsyncLocalStorage } from 'node:async_hooks';
import { realpathSync } from 'node:fs';
import { DatabaseSync } from 'node:sqlite';
import { SuperAgentError } from '../errors.js';
import type { ConfigurationDocument, DocumentCodec, DocumentReadLock, TransactionContext } from '../ports.js';
import { jsonDocumentCodec } from '../ports.js';
import {
  buildSnapshot, documentKey, sameDocuments, verifySnapshot,
  type DocumentSnapshot, type SnapshotImportResult, type SnapshotStore,
} from '../snapshot.js';
// SQLite allows one writer. Serialize transactions per canonical file in this process so a second
// store on the same file (including through a symlink or a different path spelling) waits in
// JavaScript instead of blocking the event loop in SQLITE_BUSY. Other processes wait in SQLite.
const writeQueues = new Map<string, Promise<unknown>>();
const selectDocument =
  'SELECT document_scope,document_id,owner_id,revision,content FROM superagent_document_v1 WHERE document_key=? LIMIT 1';

function readDocument<T>(statement: ReturnType<DatabaseSync['prepare']>, codec: DocumentCodec,
  scope: string, id: string, ownerId: string, initial: () => T): ConfigurationDocument<T> {
  const row = statement.get(documentKey(scope, id, ownerId)) as
    { document_scope: string; document_id: string; owner_id: string; revision: number; content: string } | undefined;
  if (!row) return { revision: 0, value: initial() };
  if (row.document_scope !== scope || row.document_id !== id || row.owner_id !== ownerId) {
    throw new Error('superagent_document_unavailable');
  }
  return { revision: Number(row.revision), value: codec.decode(row.content) as T };
}

/** Inspect committed documents from an existing SQLite store without opening a writer. */
export function openSqliteDocumentReader(path: string, codec: DocumentCodec = jsonDocumentCodec) {
  const db = new DatabaseSync(path, { readOnly: true });
  try {
    const select = db.prepare(selectDocument);
    return {
      async read<T>(scope: string, id: string, ownerId: string, initial: () => T) {
        return readDocument(select, codec, scope, id, ownerId, initial);
      },
      close: () => db.close(),
    };
  } catch (error) {
    db.close();
    throw error;
  }
}


/**
 * The local default DocumentStore. It uses node:sqlite in WAL mode, a short BEGIN IMMEDIATE
 * transaction and revision compare-and-set, so several processes can share one database file.
 *
 * A transaction context is a fresh token per transaction, owned by this instance and valid only
 * until that transaction ends. Reads without a context use a separate read-only connection, so
 * they see committed rows only, never the open transaction's writes.
 */
export class SqliteDocumentStore implements SnapshotStore {
  private readonly db: DatabaseSync;
  private readonly reader: DatabaseSync;
  private readonly queueKey: string;
  private readonly select: ReturnType<DatabaseSync['prepare']>;
  private readonly selectRead: ReturnType<DatabaseSync['prepare']>;
  private readonly insert: ReturnType<DatabaseSync['prepare']>;
  private readonly update: ReturnType<DatabaseSync['prepare']>;
  private readonly selectAll: ReturnType<DatabaseSync['prepare']>;
  private readonly selectAllRead: ReturnType<DatabaseSync['prepare']>;
  private readonly contexts = new WeakMap<TransactionContext, true>();
  private readonly inAction = new AsyncLocalStorage<true>();
  private activeTransaction = false;
  private closed = false;

  constructor(private readonly path: string, private readonly codec: DocumentCodec = jsonDocumentCodec) {
    this.db = new DatabaseSync(path);
    this.db.exec('PRAGMA journal_mode = WAL');
    this.db.exec('PRAGMA synchronous = NORMAL');
    this.db.exec('PRAGMA busy_timeout = 5000');
    this.db.exec(`CREATE TABLE IF NOT EXISTS superagent_document_v1 (
      document_key TEXT NOT NULL PRIMARY KEY,
      document_scope TEXT NOT NULL,
      document_id TEXT NOT NULL,
      owner_id TEXT NOT NULL,
      revision INTEGER NOT NULL,
      content TEXT NOT NULL,
      updated_at INTEGER NOT NULL
    )`);
    this.reader = new DatabaseSync(path);
    this.reader.exec('PRAGMA busy_timeout = 5000');
    this.queueKey = realpathSync.native(path);
    this.select = this.db.prepare(selectDocument);
    this.selectRead = this.reader.prepare(selectDocument);
    this.insert = this.db.prepare(
      'INSERT INTO superagent_document_v1 (document_key,document_scope,document_id,owner_id,revision,content,updated_at) VALUES (?,?,?,?,?,?,?)');
    this.update = this.db.prepare(
      'UPDATE superagent_document_v1 SET revision=?,content=?,updated_at=? WHERE document_key=? AND revision=?');
    this.selectAll = this.db.prepare(
      'SELECT document_key,document_scope,document_id,owner_id,revision,content,updated_at FROM superagent_document_v1 ORDER BY document_key');
    this.selectAllRead = this.reader.prepare(
      'SELECT document_key,document_scope,document_id,owner_id,revision,content,updated_at FROM superagent_document_v1 ORDER BY document_key');
  }

  async transaction<T>(action: (db: TransactionContext) => Promise<T>, connection?: TransactionContext): Promise<T> {
    if (connection) return action(this.owned(connection));
    this.assertOpen();
    if (this.inAction.getStore()) throw new Error('superagent_transaction_context_required');
    const run = (writeQueues.get(this.queueKey) ?? Promise.resolve()).then(async () => {
      this.assertOpen();
      this.db.exec('BEGIN IMMEDIATE');
      this.activeTransaction = true;
      const context: TransactionContext = { handle: this.db };
      this.contexts.set(context, true);
      try {
        const result = await this.inAction.run(true, () => action(context));
        this.db.exec('COMMIT');
        return result;
      } catch (error) {
        try { this.db.exec('ROLLBACK'); } catch {}
        throw error;
      } finally {
        this.contexts.delete(context);
        this.activeTransaction = false;
      }
    });
    writeQueues.set(this.queueKey, run.then(() => undefined, () => undefined));
    return run;
  }

  async read<T>(scope: string, id: string, ownerId: string, initial: () => T, db?: TransactionContext,
    current: DocumentReadLock = false): Promise<ConfigurationDocument<T>> {
    if (current && !db) throw new Error('configuration_current_read_requires_transaction');
    this.assertOpen();
    if (db) { this.owned(db); return readDocument(this.select, this.codec, scope, id, ownerId, initial); }
    if (this.inAction.getStore()) throw new Error('superagent_transaction_context_required');
    return readDocument(this.selectRead, this.codec, scope, id, ownerId, initial);
  }

  async readForUpdate<T>(scope: string, id: string, ownerId: string, initial: () => T,
    db: TransactionContext): Promise<ConfigurationDocument<T>> {
    if (!db) throw new Error('configuration_current_read_requires_transaction');
    this.assertOpen();
    this.owned(db);
    return readDocument(this.select, this.codec, scope, id, ownerId, initial);
  }

  private owned(connection: TransactionContext): TransactionContext {
    if (!this.contexts.get(connection)) throw new Error('superagent_transaction_context_invalid');
    return connection;
  }

  async write<T>(scope: string, id: string, ownerId: string, expected: number, value: T,
    connection?: TransactionContext, _options?: { clearPrevious?: boolean }): Promise<ConfigurationDocument<T>> {
    if (!Number.isSafeInteger(expected) || expected < 0) throw new Error('invalid_revision');
    this.assertOpen();
    if (connection) { this.owned(connection); return this.writeWithin(scope, id, ownerId, expected, value); }
    if (this.inAction.getStore()) throw new Error('superagent_transaction_context_required');
    return this.transaction(async () => this.writeWithin(scope, id, ownerId, expected, value));
  }

  private writeWithin<T>(scope: string, id: string, ownerId: string,
    expected: number, value: T): ConfigurationDocument<T> {
    const key = documentKey(scope, id, ownerId);
    const row = this.select.get(key) as
      { document_scope: string; document_id: string; owner_id: string; revision: number } | undefined;
    if (!row) {
      if (expected !== 0) throw new Error('configuration_conflict');
      this.insert.run(key, scope, id, ownerId, 1, this.codec.encode(value), Date.now());
      return { revision: 1, value };
    }
    if (row.document_scope !== scope || row.document_id !== id || row.owner_id !== ownerId) {
      throw new Error('superagent_document_unavailable');
    }
    if (Number(row.revision) !== expected) throw new Error('configuration_conflict');
    const result = this.update.run(expected + 1, this.codec.encode(value), Date.now(), key, expected);
    if (Number(result.changes) !== 1) throw new Error('configuration_conflict');
    return { revision: expected + 1, value };
  }

  async snapshot(): Promise<DocumentSnapshot> {
    this.assertOpen();
    if (this.inAction.getStore()) throw new Error('superagent_transaction_context_required');
    const rows = this.selectAllRead.all() as SnapshotRow[];
    return buildSnapshot(this.codec.id, rows.map(toSnapshotDocument));
  }

  async importSnapshot(snapshot: DocumentSnapshot): Promise<SnapshotImportResult> {
    const documents = verifySnapshot(snapshot, this.codec.id);
    return this.transaction(async () => {
      const existing = (this.selectAll.all() as SnapshotRow[]).map(toSnapshotDocument);
      if (existing.length) {
        if (sameDocuments(existing, documents)) return { inserted: 0, skipped: documents.length };
        throw new SuperAgentError(409, 'snapshot_target_conflict', undefined,
          { cause: new Error('target already contains different documents') });
      }
      for (const document of documents) {
        this.insert.run(document.key, document.scope, document.id, document.ownerId, document.revision,
          document.content, document.updatedAt);
      }
      return { inserted: documents.length, skipped: 0 };
    });
  }

  async reset(): Promise<void> {
    this.assertOpen();
    await this.transaction(async () => { this.db.exec('DELETE FROM superagent_document_v1'); });
  }

  close(): void {
    if (this.closed) return;
    if (this.activeTransaction) throw new Error('superagent_store_transaction_active');
    this.closed = true;
    this.reader.close();
    this.db.close();
  }

  private assertOpen(): void {
    if (this.closed) throw new Error('superagent_store_closed');
  }
}

function toSnapshotDocument(row: SnapshotRow) {
  return {
    key: row.document_key, scope: row.document_scope, id: row.document_id, ownerId: row.owner_id,
    revision: Number(row.revision), content: row.content, updatedAt: Number(row.updated_at),
  };
}

type SnapshotRow = {
  document_key: string; document_scope: string; document_id: string; owner_id: string;
  revision: number; content: string; updated_at: number;
};

export function openSqliteDocumentStore(path: string, codec: DocumentCodec = jsonDocumentCodec):
{ store: SqliteDocumentStore; close(): void } {
  const store = new SqliteDocumentStore(path, codec);
  return { store, close: () => store.close() };
}
