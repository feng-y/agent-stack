import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { SnapshotStore } from '../src/snapshot.js';

type Opened = { store: SnapshotStore; close(): Promise<void> | void };

/** Migration behaviour every SnapshotStore backend must share. */
export function snapshotStoreContract(name: string, open: () => Promise<Opened> | Opened): void {
  test(`${name}: snapshot round-trip preserves every durable field`, async () => {
    const source = await open();
    const target = await open();
    try {
      const first = await source.store.write('alpha', 'one', 'owner-a', 0, { n: 1 });
      await source.store.write('alpha', 'one', 'owner-a', first.revision, { n: 2 });
      await source.store.write('beta', 'two', 'owner-b', 0, { text: 'β' });
      const snapshot = await source.store.snapshot();
      assert.equal(snapshot.count, 2);
      assert.equal(snapshot.checksum.length, 64);

      const imported = await target.store.importSnapshot(snapshot);
      assert.deepEqual(imported, { inserted: 2, skipped: 0 });
      assert.deepEqual(await target.store.snapshot(), snapshot);

      const second = await target.store.importSnapshot(snapshot);
      assert.deepEqual(second, { inserted: 0, skipped: 2 });
      assert.deepEqual(await target.store.snapshot(), snapshot);
    } finally {
      await source.close();
      await target.close();
    }
  });

  test(`${name}: a different non-empty target is rejected without overwriting`, async () => {
    const source = await open();
    const target = await open();
    try {
      await source.store.write('scope', 'doc', 'owner', 0, { from: 'source' });
      await target.store.write('scope', 'doc', 'owner', 0, { from: 'target' });
      const before = await target.store.snapshot();
      const snapshot = await source.store.snapshot();
      await assert.rejects(target.store.importSnapshot(snapshot), (error: any) => error.code === 'snapshot_target_conflict');
      assert.deepEqual(await target.store.snapshot(), before);
    } finally {
      await source.close();
      await target.close();
    }
  });
}
