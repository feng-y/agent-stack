import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { SqliteDocumentStore } from '../src/adapters/sqlite.js';
import {
  documentKey, readSnapshotFile, snapshotChecksum, verifySnapshot, writeSnapshotFile,
  type DocumentSnapshot, type SnapshotDocument,
} from '../src/snapshot.js';
import { snapshotStoreContract } from './snapshot-contract.js';

const dirs: string[] = [];
const open = () => {
  const dir = mkdtempSync(join(tmpdir(), 'superagent-snapshot-'));
  dirs.push(dir);
  const store = new SqliteDocumentStore(join(dir, 'state.db'));
  return { store, close: () => store.close() };
};

snapshotStoreContract('sqlite snapshot', open);

function crafted(overrides: Partial<SnapshotDocument>, codec = 'json'): DocumentSnapshot {
  const document: SnapshotDocument = {
    key: documentKey('scope', 'doc', 'owner'), scope: 'scope', id: 'doc', ownerId: 'owner',
    revision: 1, content: '{}', updatedAt: 10, ...overrides,
  };
  return {
    format: 'superagent-documents', version: 1, codec, count: 1,
    checksum: snapshotChecksum(codec, [document]), documents: [document],
  };
}

test('snapshot: checksum, count, codec and MySQL limits are rejected before any write', async () => {
  const target = open();
  try {
    const good = crafted({});
    const badChecksum = { ...good, checksum: '0'.repeat(64) };
    const badCount = { ...good, count: 2 };
    const badCodec = { ...good, codec: 'other' };
    const badLength = crafted({ scope: 'x'.repeat(101) });
    const badSurrogate = crafted({ content: '"\uD800"' });
    const badScopeSurrogate = crafted({ scope: 's\uD800' });
    const badKey = crafted({ key: 'a'.repeat(64) });
    const malformed = { ...good, documents: [{}] as any };

    for (const snapshot of [badChecksum, badCount, badLength, badSurrogate, badScopeSurrogate, badKey, malformed]) {
      await assert.rejects(target.store.importSnapshot(snapshot), (error: any) => error.code === 'invalid_snapshot');
    }
    await assert.rejects(target.store.importSnapshot(badCodec), (error: any) => error.code === 'snapshot_codec_mismatch');
    assert.deepEqual(await target.store.snapshot(), {
      format: 'superagent-documents', version: 1, codec: 'json', count: 0,
      checksum: snapshotChecksum('json', []), documents: [],
    });
  } finally {
    target.close();
  }
});

test('snapshot: documents from a store with another codec id are rejected', async () => {
  const source = open();
  const targetDir = mkdtempSync(join(tmpdir(), 'superagent-snapshot-'));
  dirs.push(targetDir);
  const target = new SqliteDocumentStore(join(targetDir, 'state.db'),
    { id: 'custom-v1', encode: value => JSON.stringify(value), decode: text => JSON.parse(text) });
  try {
    await source.store.write('scope', 'doc', 'owner', 0, { n: 1 });
    await assert.rejects(target.importSnapshot(await source.store.snapshot()),
      (error: any) => error.code === 'snapshot_codec_mismatch');
    assert.equal((await target.snapshot()).count, 0);
  } finally {
    source.close();
    target.close();
  }
});

test('snapshot: a conflicting import does not modify the target', async () => {
  const source = open();
  const target = open();
  try {
    await source.store.write('scope', 'one', 'owner', 0, { from: 'source' });
    await source.store.write('scope', 'two', 'owner', 0, { from: 'source' });
    await target.store.write('scope', 'one', 'owner', 0, { from: 'target' });
    const before = await target.store.snapshot();
    await assert.rejects(target.store.importSnapshot(await source.store.snapshot()),
      (error: any) => error.code === 'snapshot_target_conflict');
    assert.deepEqual(await target.store.snapshot(), before);
  } finally {
    source.close();
    target.close();
  }
});

test('snapshot: file round-trip keeps the checksum and verifySnapshot accepts it', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'superagent-snapshot-file-'));
  dirs.push(dir);
  const source = open();
  try {
    await source.store.write('scope', 'doc', 'owner', 0, { n: 1 });
    const snapshot = await source.store.snapshot();
    const path = join(dir, 'snapshot.json');
    await writeSnapshotFile(path, snapshot);
    const loaded = await readSnapshotFile(path);
    assert.deepEqual(verifySnapshot(loaded, 'json'), snapshot.documents);
  } finally {
    source.close();
  }
});

test.after(() => {
  for (const dir of dirs) rmSync(dir, { recursive: true, force: true });
});
