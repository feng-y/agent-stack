import type { DocumentStore } from '@superagent/core';
import type { NodeStatus, Run } from './types.js';

export type WorkflowReceipt = {
  id: string;
  runId: string;
  threadId: string;
  sequence: number;
  status: Run['status'];
  step: string;
  stepStatus: NodeStatus;
  occurredAt: number;
  evidence: string[];
};
export type WorkflowReceiptSink = {
  record(receipt: WorkflowReceipt): Promise<void>;
  status(id: string): Promise<'sent' | 'failed' | 'unknown'>;
};

const ledger = 'workflow-receipt', heads = 'workflow-receipt-head';

/** The receiver acknowledges only after both the receipt and its projection have committed. */
export class WorkflowReceiptStore implements WorkflowReceiptSink {
  constructor(private readonly store: DocumentStore, private readonly owner = 'workspace') {}

  async record(receipt: WorkflowReceipt) {
    await this.store.transaction(async db => {
      const head = await this.store.readForUpdate<WorkflowReceipt | null>(heads, receipt.runId, this.owner, () => null, db);
      const received = await this.store.readForUpdate<boolean>(ledger, receipt.id, this.owner, () => false, db);
      if (received.value) return;
      await this.store.write(ledger, receipt.id, this.owner, received.revision, true, db);
      if (receipt.sequence > (head.value?.sequence ?? 0))
        await this.store.write(heads, receipt.runId, this.owner, head.revision, receipt, db);
    });
  }

  async status(id: string) {
    return (await this.store.read<boolean>(ledger, id, this.owner, () => false)).value ? 'sent' as const : 'failed' as const;
  }

  async latest(runId: string) {
    return (await this.store.read<WorkflowReceipt | null>(heads, runId, this.owner, () => null)).value;
  }
}
