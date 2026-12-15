import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { TransactionContext } from '../src/ports.js';
import type { SnapshotStore } from '../src/snapshot.js';

type Opened = { store: SnapshotStore; close(): Promise<void> | void };

function parked() {
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  let entered!: () => void;
  const started = new Promise<void>(resolve => { entered = resolve; });
  return { gate, release, started, entered };
}

/** The behaviour every DocumentStore backend must share. */
export function documentStoreContract(name: string, open: () => Promise<Opened> | Opened): void {
  test(`${name}: revision compare-and-set rejects a stale writer`, async () => {
    const { store, close } = await open();
    try {
      assert.deepEqual(await store.read('scope', 'doc', 'owner', () => ({ n: 0 })),
        { revision: 0, value: { n: 0 } });
      assert.deepEqual(await store.write('scope', 'doc', 'owner', 0, { n: 1 }),
        { revision: 1, value: { n: 1 } });
      assert.deepEqual(await store.read('scope', 'doc', 'owner', () => ({ n: 0 })),
        { revision: 1, value: { n: 1 } });
      await assert.rejects(store.write('scope', 'doc', 'owner', 0, { n: 9 }), /configuration_conflict/);
    } finally {
      await close();
    }
  });

  test(`${name}: a failed transaction leaves the stored revision unchanged`, async () => {
    const { store, close } = await open();
    try {
      await store.write('rollback', 'doc', 'owner', 0, { n: 1 });
      await assert.rejects(store.transaction(async db => {
        const current = await store.readForUpdate('rollback', 'doc', 'owner', () => ({ n: 0 }), db);
        await store.write('rollback', 'doc', 'owner', current.revision, { n: 2 }, db);
        throw new Error('boom');
      }), /boom/);
      assert.deepEqual(await store.read('rollback', 'doc', 'owner', () => ({ n: 0 })),
        { revision: 1, value: { n: 1 } });
    } finally {
      await close();
    }
  });

  test(`${name}: concurrent stale writers cannot both commit`, async () => {
    const { store, close } = await open();
    try {
      await store.write('race', 'doc', 'owner', 0, { n: 1 });
      const results = await Promise.allSettled([
        store.write('race', 'doc', 'owner', 1, { n: 2 }),
        store.write('race', 'doc', 'owner', 1, { n: 3 }),
      ]);
      assert.equal(results.filter(result => result.status === 'fulfilled').length, 1);
      const rejected = results.find(result => result.status === 'rejected');
      assert.ok(rejected && rejected.status === 'rejected');
      assert.match(String(rejected.reason), /configuration_conflict/);
      assert.equal((await store.read('race', 'doc', 'owner', () => ({ n: 0 }))).revision, 2);
    } finally {
      await close();
    }
  });

  test(`${name}: reads and snapshots without a context see committed rows only`, async () => {
    const { store, close } = await open();
    try {
      await store.write('commit', 'doc', 'owner', 0, { n: 1 });
      const { gate, release, started, entered } = parked();
      const transaction = store.transaction(async db => {
        const current = await store.readForUpdate('commit', 'doc', 'owner', () => ({ n: 0 }), db);
        await store.write('commit', 'doc', 'owner', current.revision, { n: 2 }, db);
        entered();
        await gate;
      });
      await started;
      assert.deepEqual(await store.read('commit', 'doc', 'owner', () => ({ n: 0 })),
        { revision: 1, value: { n: 1 } });
      const snapshot = await store.snapshot();
      const document = snapshot.documents.find(item => item.id === 'doc');
      assert.equal(document?.revision, 1);
      assert.deepEqual(JSON.parse(document!.content), { n: 1 });
      release();
      await transaction;
      assert.deepEqual(await store.read('commit', 'doc', 'owner', () => ({ n: 0 })),
        { revision: 2, value: { n: 2 } });
    } finally {
      await close();
    }
  });

  test(`${name}: an independent write survives another transaction's rollback`, async () => {
    const { store, close } = await open();
    try {
      const { gate, release, started, entered } = parked();
      const transaction = store.transaction(async db => {
        await store.write('tx', 'doomed', 'owner', 0, { n: 1 }, db);
        entered();
        await gate;
        throw new Error('rollback');
      });
      await started;
      const independent = store.write('tx', 'kept', 'owner', 0, { n: 9 });
      release();
      await assert.rejects(transaction, /rollback/);
      assert.deepEqual(await independent, { revision: 1, value: { n: 9 } });
      assert.deepEqual(await store.read('tx', 'kept', 'owner', () => ({ n: 0 })),
        { revision: 1, value: { n: 9 } });
      assert.deepEqual(await store.read('tx', 'doomed', 'owner', () => ({ n: 0 })),
        { revision: 0, value: { n: 0 } });
    } finally {
      await close();
    }
  });

  test(`${name}: independent transactions run concurrently instead of nesting`, async () => {
    const { store, close } = await open();
    try {
      const { gate, release, started, entered } = parked();
      const first = store.transaction(async db => {
        await store.write('parallel', 'a', 'owner', 0, { n: 1 }, db);
        entered();
        await gate;
      });
      await started;
      const second = store.transaction(async db => {
        await store.write('parallel', 'b', 'owner', 0, { n: 2 }, db);
      });
      release();
      await Promise.all([first, second]);
      assert.equal((await store.read('parallel', 'a', 'owner', () => ({ n: 0 }))).revision, 1);
      assert.equal((await store.read('parallel', 'b', 'owner', () => ({ n: 0 }))).revision, 1);
    } finally {
      await close();
    }
  });

  test(`${name}: a transaction context is single-use and store-owned`, async () => {
    const { store, close } = await open();
    const other = await open();
    try {
      let finished!: TransactionContext;
      await store.transaction(async db => { finished = db; });
      await assert.rejects(store.write('context', 'doc', 'owner', 0, { n: 1 }, finished),
        /transaction_context_invalid/);
      await assert.rejects(store.readForUpdate('context', 'doc', 'owner', () => ({ n: 0 }), finished),
        /transaction_context_invalid/);

      let foreign!: TransactionContext;
      const { gate, release, started, entered } = parked();
      const foreignTransaction = other.store.transaction(async db => {
        foreign = db;
        entered();
        await gate;
      });
      await started;
      await assert.rejects(store.transaction(async () => 1, foreign), /transaction_context_invalid/);
      await assert.rejects(store.write('context', 'doc', 'owner', 0, { n: 1 }, foreign),
        /transaction_context_invalid/);
      release();
      await foreignTransaction;
    } finally {
      await close();
      await other.close();
    }
  });

  test(`${name}: a no-context call inside a transaction is rejected`, async () => {
    const { store, close } = await open();
    try {
      await store.transaction(async () => {
        await assert.rejects(store.read('nested', 'doc', 'owner', () => ({ n: 0 })),
          /transaction_context_required/);
        await assert.rejects(store.write('nested', 'doc', 'owner', 0, { n: 1 }),
          /transaction_context_required/);
        await assert.rejects(store.transaction(async () => 1), /transaction_context_required/);
        await assert.rejects(store.snapshot(), /transaction_context_required/);
      });
    } finally {
      await close();
    }
  });
}
