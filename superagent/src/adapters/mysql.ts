import { AsyncLocalStorage } from 'node:async_hooks';
import { SuperAgentError } from '../errors.js';
import type { ConfigurationDocument, DocumentCodec, DocumentReadLock, TransactionContext } from '../ports.js';
import { jsonDocumentCodec } from '../ports.js';
import {
  buildSnapshot, documentKey, sameDocuments, verifySnapshot,
  type DocumentSnapshot, type SnapshotDocument, type SnapshotImportResult, type SnapshotStore,
} from '../snapshot.js';

export type MysqlRow = Record<string, unknown>;
/** The small part of a mysql2 connection this adapter uses. The host creates the pool. */
export interface MysqlQueryable {
  query(sql: string, values?: unknown[]): Promise<[MysqlRow[], unknown]>;
}
export interface MysqlConnection extends MysqlQueryable {
  beginTransaction(): Promise<void>;
  commit(): Promise<void>;
  rollback(): Promise<void>;
  release(): void;
}
export interface MysqlPool extends MysqlQueryable {
  getConnection(): Promise<MysqlConnection>;
  end(): Promise<void>;
}

/**
 * The optional MySQL DocumentStore. It owns its table and never reads an application business
 * table. The host passes a mysql2 pool, so this package does not depend on mysql2.
 */
export class MysqlDocumentStore implements SnapshotStore {
  private readonly contexts = new WeakMap<TransactionContext, MysqlConnection>();
  private readonly inAction = new AsyncLocalStorage<true>();

  constructor(private readonly pool: MysqlPool, private readonly codec: DocumentCodec = jsonDocumentCodec) {}

  async transaction<T>(action: (db: TransactionContext) => Promise<T>, connection?: TransactionContext): Promise<T> {
    if (connection) {
      this.connection(connection);
      return action(connection);
    }
    if (this.inAction.getStore()) throw new Error('superagent_transaction_context_required');
    const db = await this.pool.getConnection();
    const context: TransactionContext = { handle: db };
    this.contexts.set(context, db);
    try {
      await db.query('SET TRANSACTION ISOLATION LEVEL READ COMMITTED');
      await db.beginTransaction();
      const result = await this.inAction.run(true, () => action(context));
      await db.commit();
      return result;
    } catch (error) {
      await db.rollback().catch(() => {});
      throw error;
    } finally {
      this.contexts.delete(context);
      db.release();
    }
  }

  async read<T>(scope: string, id: string, ownerId: string, initial: () => T, db?: TransactionContext,
    current: DocumentReadLock = false): Promise<ConfigurationDocument<T>> {
    if (current && !db) throw new Error('configuration_current_read_requires_transaction');
    if (db) return this.readDocument(scope, id, ownerId, initial, this.connection(db), current);
    if (this.inAction.getStore()) throw new Error('superagent_transaction_context_required');
    return this.readDocument(scope, id, ownerId, initial, this.pool, current);
  }

  private connection(db: TransactionContext): MysqlConnection {
    const connection = this.contexts.get(db);
    if (!connection) throw new Error('superagent_transaction_context_invalid');
    return connection;
  }

  private async readDocument<T>(scope: string, id: string, ownerId: string, initial: () => T, db: MysqlQueryable,
    current: DocumentReadLock): Promise<ConfigurationDocument<T>> {
    const lock = current === 'shared-nowait' ? ' LOCK IN SHARE MODE NOWAIT'
      : current === 'shared' ? ' LOCK IN SHARE MODE' : current ? ' FOR UPDATE' : '';
    const [rows] = await db.query(
      'SELECT document_scope,document_id,owner_id,revision,content FROM superagent_document_v1 WHERE document_key=? LIMIT 1' + lock,
      [documentKey(scope, id, ownerId)]);
    const row = rows[0];
    if (!row) return { revision: 0, value: initial() };
    if (row.document_scope !== scope || row.document_id !== id || row.owner_id !== ownerId) {
      throw new Error('superagent_document_unavailable');
    }
    return { revision: Number(row.revision), value: this.codec.decode(String(row.content)) as T };
  }

  async readForUpdate<T>(scope: string, id: string, ownerId: string, initial: () => T,
    db: TransactionContext): Promise<ConfigurationDocument<T>> {
    return this.readDocument(scope, id, ownerId, initial, this.connection(db), true);
  }

  async write<T>(scope: string, id: string, ownerId: string, expected: number, value: T,
    connection?: TransactionContext, _options?: { clearPrevious?: boolean }): Promise<ConfigurationDocument<T>> {
    if (!Number.isSafeInteger(expected) || expected < 0) throw new Error('invalid_revision');
    if (connection) return this.writeWithin(this.connection(connection), scope, id, ownerId, expected, value);
    if (this.inAction.getStore()) throw new Error('superagent_transaction_context_required');
    return this.transaction(db => this.writeWithin(this.connection(db), scope, id, ownerId, expected, value));
  }

  private async writeWithin<T>(db: MysqlConnection, scope: string, id: string, ownerId: string,
    expected: number, value: T): Promise<ConfigurationDocument<T>> {
    const key = documentKey(scope, id, ownerId);
    const [rows] = await db.query(
      'SELECT revision,document_scope,document_id,owner_id FROM superagent_document_v1 WHERE document_key=? LIMIT 1 FOR UPDATE', [key]);
    const row = rows[0];
    if (!row) {
      if (expected !== 0) throw new Error('configuration_conflict');
      await db.query('INSERT INTO superagent_document_v1 (document_key,document_scope,document_id,owner_id,revision,content,updated_at) VALUES (?,?,?,?,?,?,?)',
        [key, scope, id, ownerId, 1, this.codec.encode(value), Date.now()]);
      return { revision: 1, value };
    }
    if (row.document_scope !== scope || row.document_id !== id || row.owner_id !== ownerId) {
      throw new Error('superagent_document_unavailable');
    }
    if (Number(row.revision) !== expected) throw new Error('configuration_conflict');
    await db.query('UPDATE superagent_document_v1 SET revision=?,content=?,updated_at=? WHERE document_key=?',
      [expected + 1, this.codec.encode(value), Date.now(), key]);
    return { revision: expected + 1, value };
  }

  async snapshot(): Promise<DocumentSnapshot> {
    if (this.inAction.getStore()) throw new Error('superagent_transaction_context_required');
    const [rows] = await this.pool.query(
      'SELECT document_key,document_scope,document_id,owner_id,revision,content,updated_at FROM superagent_document_v1 ORDER BY document_key');
    return buildSnapshot(this.codec.id, rows.map(row => ({
      key: String(row.document_key), scope: String(row.document_scope), id: String(row.document_id),
      ownerId: String(row.owner_id), revision: Number(row.revision), content: String(row.content),
      updatedAt: Number(row.updated_at),
    })));
  }

  async importSnapshot(snapshot: DocumentSnapshot): Promise<SnapshotImportResult> {
    const documents = verifySnapshot(snapshot, this.codec.id);
    return this.transaction(async db => {
      const connection = this.connection(db);
      const existing = await this.readAll(connection, true);
      if (existing.length) {
        if (sameDocuments(existing, documents)) return { inserted: 0, skipped: documents.length };
        throw new SuperAgentError(409, 'snapshot_target_conflict', undefined,
          { cause: new Error('target already contains different documents') });
      }
      for (const document of documents) {
        await connection.query(
          'INSERT INTO superagent_document_v1 (document_key,document_scope,document_id,owner_id,revision,content,updated_at) VALUES (?,?,?,?,?,?,?)',
          [document.key, document.scope, document.id, document.ownerId, document.revision,
            document.content, document.updatedAt]);
      }
      return { inserted: documents.length, skipped: 0 };
    });
  }

  private async readAll(db: MysqlQueryable, lock: boolean): Promise<SnapshotDocument[]> {
    const [rows] = await db.query(
      'SELECT document_key,document_scope,document_id,owner_id,revision,content,updated_at FROM superagent_document_v1 ORDER BY document_key' +
      (lock ? ' FOR UPDATE' : ''));
    return rows.map(row => ({
      key: String(row.document_key), scope: String(row.document_scope), id: String(row.document_id),
      ownerId: String(row.owner_id), revision: Number(row.revision), content: String(row.content),
      updatedAt: Number(row.updated_at),
    }));
  }

  async reset(): Promise<void> {
    await this.pool.query('DELETE FROM superagent_document_v1');
  }
}

export async function ensureMysqlSchema(pool: MysqlQueryable): Promise<void> {
  await pool.query(`CREATE TABLE IF NOT EXISTS superagent_document_v1 (
    document_key CHAR(64) NOT NULL PRIMARY KEY,
    document_scope VARCHAR(100) NOT NULL,
    document_id VARCHAR(255) NOT NULL,
    owner_id VARCHAR(255) NOT NULL,
    revision BIGINT NOT NULL,
    content LONGTEXT NOT NULL,
    updated_at BIGINT NOT NULL
  ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4`);
}

export async function openMysqlDocumentStore(pool: MysqlPool, codec: DocumentCodec = jsonDocumentCodec):
Promise<{ store: MysqlDocumentStore; close(): Promise<void> }> {
  await ensureMysqlSchema(pool);
  return { store: new MysqlDocumentStore(pool, codec), close: () => pool.end() };
}
