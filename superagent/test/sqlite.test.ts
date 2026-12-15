import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdtempSync, rmSync, symlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { promisify } from 'node:util';
import { test } from 'node:test';
import { SqliteDocumentStore } from '../src/adapters/sqlite.js';
import { documentStoreContract } from './store-contract.js';

const dirs: string[] = [];
const run = promisify(execFile);

function databasePath(): string {
  const dir = mkdtempSync(join(tmpdir(), 'superagent-sqlite-'));
  dirs.push(dir);
  return join(dir, 'state.db');
}

documentStoreContract('sqlite', () => {
  const store = new SqliteDocumentStore(databasePath());
  return { store, close: () => store.close() };
});

test('sqlite: two store instances share one file and keep revision fencing', async () => {
  const path = databasePath();
  const first = new SqliteDocumentStore(path);
  const second = new SqliteDocumentStore(path);
  try {
    await first.write('shared', 'doc', 'owner', 0, { n: 1 });
    assert.deepEqual(await second.read('shared', 'doc', 'owner', () => ({ n: 0 })),
      { revision: 1, value: { n: 1 } });
    const results = await Promise.allSettled([
      first.write('shared', 'doc', 'owner', 1, { n: 2 }),
      second.write('shared', 'doc', 'owner', 1, { n: 3 }),
    ]);
    assert.equal(results.filter(result => result.status === 'fulfilled').length, 1);
    assert.equal((await first.read('shared', 'doc', 'owner', () => ({ n: 0 }))).revision, 2);
  } finally {
    first.close();
    second.close();
  }
});

test.after(() => {
  for (const dir of dirs) rmSync(dir, { recursive: true, force: true });
});

test('sqlite: a second instance through a symlinked directory shares the write queue', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'superagent-sqlite-'));
  dirs.push(dir);
  const path = join(dir, 'state.db');
  const aliasDir = join(dir, 'alias');
  symlinkSync(dir, aliasDir);
  const first = new SqliteDocumentStore(path);
  const second = new SqliteDocumentStore(join(aliasDir, 'state.db'));
  try {
    let release!: () => void;
    const gate = new Promise<void>(resolve => { release = resolve; });
    let entered!: () => void;
    const started = new Promise<void>(resolve => { entered = resolve; });
    const transaction = first.transaction(async db => {
      await first.write('alias', 'a', 'owner', 0, { n: 1 }, db);
      entered();
      await gate;
    });
    await started;
    const secondWrite = second.write('alias', 'b', 'owner', 0, { n: 2 });
    release();
    await Promise.all([transaction, secondWrite]);
    assert.equal((await second.read('alias', 'a', 'owner', () => ({ n: 0 }))).revision, 1);
    assert.equal((await first.read('alias', 'b', 'owner', () => ({ n: 0 }))).revision, 1);
  } finally {
    first.close();
    second.close();
  }
});

test('sqlite: close is refused during a transaction and rejects later calls', async () => {
  const store = new SqliteDocumentStore(databasePath());
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  let entered!: () => void;
  const started = new Promise<void>(resolve => { entered = resolve; });
  const transaction = store.transaction(async () => {
    entered();
    await gate;
  });
  await started;
  assert.throws(() => store.close(), /superagent_store_transaction_active/);
  release();
  await transaction;
  store.close();
  await assert.rejects(store.read('closed', 'doc', 'owner', () => ({ n: 0 })), /superagent_store_closed/);
});

test('sqlite: a writer in another process waits for the in-process transaction', async () => {
  const path = databasePath();
  const store = new SqliteDocumentStore(path);
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  let entered!: () => void;
  const started = new Promise<void>(resolve => { entered = resolve; });
  const transaction = store.transaction(async () => {
    entered();
    await gate;
  });
  await started;
  const child = run(process.execPath, ['--import', 'tsx', '--input-type=module', '-e', `
    const { SqliteDocumentStore } = await import(process.env.SUPERAGENT_SQLITE_MODULE);
    const store = new SqliteDocumentStore(process.env.SUPERAGENT_SQLITE_PATH);
    await store.write('proc', 'doc', 'owner', 0, { n: 1 });
    store.close();
  `], {
    env: { ...process.env, SUPERAGENT_SQLITE_MODULE: new URL('../src/adapters/sqlite.ts', import.meta.url).href,
      SUPERAGENT_SQLITE_PATH: path },
    timeout: 15_000,
  });
  await new Promise(resolve => setTimeout(resolve, 200));
  release();
  await transaction;
  await child;
  assert.equal((await store.read('proc', 'doc', 'owner', () => ({ n: 0 }))).revision, 1);
  store.close();
});
