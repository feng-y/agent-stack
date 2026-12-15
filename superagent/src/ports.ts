/**
 * An opaque transaction handle produced by one DocumentStore and passed back unchanged.
 * Core never inspects it; only the adapter that created it may interpret it.
 *
 * A context belongs to the store instance and the one transaction that created it, and is valid
 * only until that transaction commits or rolls back. The same context is the legal way to reuse
 * the transaction; a transaction that means to nest must pass it explicitly. Calls without a
 * context never join an open transaction and see committed state only.
 */
export interface TransactionContext {
  readonly handle: unknown;
}

export type DocumentCodec = {
  /** Stable identity written into snapshots. Two stores may exchange content only with the same id. */
  readonly id: string;
  encode(value: unknown): string;
  decode(text: string): unknown;
};
export const jsonDocumentCodec: DocumentCodec = {
  id: 'json',
  encode: value => JSON.stringify(value),
  decode: text => JSON.parse(text),
};

export type DocumentReadLock = boolean | 'shared' | 'shared-nowait';
export type ConfigurationDocument<T> = { revision: number; value: T };

/**
 * The storage primitive the component needs. Rook's ConfigurationStore satisfies it structurally;
 * other hosts may provide their own durable document store. The component never imports an application store.
 */
export interface DocumentStore {
  transaction<T>(action: (db: TransactionContext) => Promise<T>, connection?: TransactionContext): Promise<T>;
  read<T>(scope: string, id: string, ownerId: string, initial: () => T, db?: TransactionContext,
    current?: DocumentReadLock): Promise<ConfigurationDocument<T>>;
  readForUpdate<T>(scope: string, id: string, ownerId: string, initial: () => T,
    db: TransactionContext): Promise<ConfigurationDocument<T>>;
  write<T>(scope: string, id: string, ownerId: string, expected: number, value: T,
    connection?: TransactionContext, options?: { clearPrevious?: boolean }): Promise<ConfigurationDocument<T>>;
}

export type Clock = () => number;
export type Logger = {
  error(message: string, detail?: unknown): void;
  warn?(message: string, detail?: unknown): void;
};

export const systemClock: Clock = () => Date.now();
export const silentLogger: Logger = { error() {} };
