import type { DocumentStore, TransactionContext } from './ports.js';

/** Each source keeps its pending index separate. Older Workers still read the numeric Task index. */
export class AgentEventInbox<Key extends number | string, Work> {
  constructor(private readonly documents: DocumentStore, private readonly partition: string, private readonly initial: () => Work,
    private readonly owner = 'default') {}

  read(key: Key, db: TransactionContext, lock: boolean | 'snapshot' = false) {
    return lock === true ? this.documents.readForUpdate('agent-inbox', String(key), this.owner, this.initial, db)
      : this.documents.read('agent-inbox', String(key), this.owner, this.initial, db, lock === 'snapshot' ? false : 'shared');
  }

  write(key: Key, revision: number, value: Work, db: TransactionContext) {
    return this.documents.write('agent-inbox', String(key), this.owner, revision, value, db, { clearPrevious: true });
  }

  index(db: TransactionContext, lock: boolean | 'snapshot' = false) {
    return lock === true ? this.documents.readForUpdate<Key[]>('agent-inbox-index', this.partition, this.owner, () => [], db)
      : this.documents.read<Key[]>('agent-inbox-index', this.partition, this.owner, () => [], db, lock === 'snapshot' ? false : 'shared');
  }

  writeIndex(revision: number, keys: Key[], db: TransactionContext) {
    return this.documents.write('agent-inbox-index', this.partition, this.owner, revision, keys, db, { clearPrevious: true });
  }

  async advance(step: (key: Key) => Promise<void>, reportError: (error: unknown) => void, concurrent = false) {
    const { value } = await this.documents.transaction(db => this.index(db));
    const advance = async (key: Key) => {
      try { await step(key); }
      catch (error) { reportError(error); }
    };
    if (concurrent) await Promise.all(value.map(advance));
    else for (const key of value) await advance(key);
  }
}
