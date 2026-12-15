import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { documentKey, readSnapshotFile, snapshotChecksum, verifySnapshot, writeSnapshotFile,
  type DocumentSnapshot } from '../src/snapshot.js';

const root = new URL('..', import.meta.url).pathname;
const host = join(root, 'acceptance/host.ts');
const tsx = join(root, 'node_modules/.bin/tsx');
const codex = process.env.SUPERAGENT_CODEX_BIN ?? 'codex';
const workspace = await mkdtemp(join(tmpdir(), 'superagent-migration-'));
const runs = join(workspace, 'runs.log');
const sourceDb = join(workspace, 'source.db');
const rollbackDb = join(workspace, 'rollback.db');
const mysqlAdminUrl = process.env.SUPERAGENT_MYSQL_ADMIN_URL ??
  'mysql://root@localhost/?socketPath=/run/mysqld/mysqld.sock';
const databaseName = 'superagent_migrate_test_' + process.pid + '_' + Date.now();
if (!/^[a-z0-9_]+$/.test(databaseName)) throw new Error('isolated test database name is invalid');
const mysqlUrl = (() => {
  const parsed = new URL(mysqlAdminUrl);
  parsed.pathname = '/' + databaseName;
  return parsed.toString();
})();

const baseEnv = {
  ...process.env,
  SUPERAGENT_WORKSPACE: workspace,
  SUPERAGENT_RUNS_LOG: runs,
  SUPERAGENT_CODEX_BIN: codex,
  SUPERAGENT_CLAIM_LEASE_MS: '300000',
  SUPERAGENT_RUN_LEASE_MS: '300000',
};
const sqliteEnv = { ...baseEnv, SUPERAGENT_STORE: 'sqlite', SUPERAGENT_SQLITE_PATH: sourceDb };
const mysqlEnv = { ...baseEnv, SUPERAGENT_STORE: 'mysql', SUPERAGENT_MYSQL_URL: mysqlUrl };

async function call(args: string[], env: Record<string, string | undefined>): Promise<string> {
  const result = spawnSync(tsx, [host, ...args], { cwd: root, env, encoding: 'utf8', timeout: 180_000 });
  if (result.status !== 0) throw new Error(args.join(' ') + ' failed: ' + (result.stderr || result.stdout));
  return result.stdout;
}

function failed(args: string[], env: Record<string, string | undefined>): { status: number | null; output: string } {
  const result = spawnSync(tsx, [host, ...args], { cwd: root, env, encoding: 'utf8', timeout: 180_000 });
  return { status: result.status, output: (result.stderr || '') + (result.stdout || '') };
}

async function status(eventId: string | undefined, env: Record<string, string | undefined>) {
  return JSON.parse(await call(['status', ...(eventId ? [eventId] : [])], env)) as {
    health: { events: number; timers: number; runs: number; outbox: number; unconfirmed: number };
    event?: { state: string; ack?: { detail?: string } };
    timers: Record<string, unknown>;
    outbox: Array<{ messageId: string; state: string }>;
  };
}

const starts = async (prefix: string) => (existsSync(runs) ? (await readFile(runs, 'utf8')).split('\n')
  .filter(line => line.startsWith('start ' + prefix)).length : 0);

async function verified(path: string): Promise<DocumentSnapshot> {
  const snapshot = await readSnapshotFile(path);
  verifySnapshot(snapshot, 'json');
  return snapshot;
}

async function snapshot(target: string, env: Record<string, string | undefined>): Promise<DocumentSnapshot> {
  const summary = JSON.parse(await call(['snapshot', target], env)) as { codec: string; count: number; checksum: string };
  const stored = await verified(target);
  assert.equal(summary.count, stored.count);
  assert.equal(summary.checksum, stored.checksum);
  return stored;
}

const mysql = await import('mysql2/promise') as { createPool(url: string): any };
const admin = mysql.createPool(mysqlAdminUrl);
let dropped = false;

try {
  await admin.query('CREATE DATABASE `' + databaseName + '`');

  // Source: SQLite with completed, deferred, pending-timer, uncertain-outbox and crashed-claim state.
  await call(['reset'], sqliteEnv);
  await call(['submit', 'done1', 'message', JSON.stringify({
    instruction: 'Write the exact text MIGRATE_ONE to migrate-one.txt and reply MIGRATE_ONE', memory: ['migrated fact'],
  })], sqliteEnv);
  await call(['run', '--once'], sqliteEnv);
  await call(['outbox'], sqliteEnv);
  await call(['submit', 'defer1', 'message', JSON.stringify({
    needsApproval: true, path: 'migrated-approval.txt', instruction: 'Write the exact text MIGRATED_APPROVAL to migrated-approval.txt',
  })], sqliteEnv);
  await call(['run', '--once'], sqliteEnv);
  await call(['submit', 'unknown1', 'message', JSON.stringify({
    instruction: 'Write the exact text OUTBOX_MIGRATED to outbox-migrated.txt',
  })], sqliteEnv);
  await call(['run', '--once'], { ...sqliteEnv, SUPERAGENT_OUTBOX_UNKNOWN: '1' });
  await call(['submit', 'crash1', 'message', JSON.stringify({
    instruction: 'Write the exact text CRASH_RESUMED to crash-migrated.txt',
  })], sqliteEnv);
  const crashed = spawnSync(tsx, [host, 'run', '--once'], { cwd: root, encoding: 'utf8',
    env: { ...sqliteEnv, SUPERAGENT_CRASH_AFTER_START: '1', SUPERAGENT_CLAIM_LEASE_MS: '1500', SUPERAGENT_RUN_LEASE_MS: '1500' } });
  assert.equal(crashed.status, 77);
  assert.equal((await status('done1', sqliteEnv)).event?.state, 'done');
  assert.equal((await status('defer1', sqliteEnv)).event?.state, 'deferred');
  assert.equal((await status('crash1', sqliteEnv)).event?.state, 'claimed');
  await call(['timer', 'migrate-timer', String(Date.now()), '0', JSON.stringify({
    instruction: 'Write the exact text TIMER_MIGRATED to timer-migrated.txt',
  })], sqliteEnv);
  assert.equal((await status('unknown1', sqliteEnv)).outbox.some(message => message.state === 'unconfirmed'), true);
  assert.equal(Object.keys((await status(undefined, sqliteEnv)).timers).length, 1);

  const snapshotA = await snapshot(join(workspace, 'snapshot-a.json'), sqliteEnv);
  assert.ok(snapshotA.count > 0);
  console.log('PASS source SQLite holds completed, deferred, pending, uncertain and crashed state');

  // SQLite -> isolated test MySQL.
  const imported = JSON.parse(await call(['import', join(workspace, 'snapshot-a.json')], mysqlEnv)) as
    { inserted: number; skipped: number };
  assert.deepEqual(imported, { inserted: snapshotA.count, skipped: 0 });
  const retried = JSON.parse(await call(['import', join(workspace, 'snapshot-a.json')], mysqlEnv)) as
    { inserted: number; skipped: number };
  assert.deepEqual(retried, { inserted: 0, skipped: snapshotA.count });
  const [rows] = await admin.query('SELECT COUNT(*) AS count FROM `' + databaseName + '`.superagent_document_v1') as any;
  assert.equal(Number(rows[0].count), snapshotA.count);
  assert.equal((await snapshot(join(workspace, 'snapshot-mysql.json'), mysqlEnv)).checksum, snapshotA.checksum);
  console.log('PASS SQLite -> isolated test MySQL round-trip and idempotent retry');

  // Resume on MySQL: reclaim the crashed claim, fire the pending timer, keep the approval waiting.
  await new Promise(resolve => setTimeout(resolve, 1_800));
  await call(['run', '--once'], mysqlEnv);
  assert.equal(await starts('done1'), 1);
  assert.equal(await starts('crash1'), 2);
  assert.equal(await starts('timer:migrate-timer'), 1);
  assert.equal((await status('done1', mysqlEnv)).event?.state, 'done');
  assert.equal((await status('crash1', mysqlEnv)).event?.state, 'done');
  assert.equal((await status('defer1', mysqlEnv)).event?.state, 'deferred');
  assert.equal(existsSync(join(workspace, 'timer-migrated.txt')), true);

  const answer = JSON.parse(await call(['answer', (await status('defer1', mysqlEnv)).event?.ack?.detail!, 'approve'], mysqlEnv)) as
    { eventId: string };
  await call(['run', '--once'], mysqlEnv);
  assert.equal((await status(answer.eventId, mysqlEnv)).event?.state, 'done');
  assert.equal(existsSync(join(workspace, 'migrated-approval.txt')), true);

  const outboxLines = async () => (await readFile(join(workspace, 'outbox.jsonl'), 'utf8')).split('\n').filter(Boolean).length;
  const outboxBefore = await outboxLines();
  await call(['outbox'], mysqlEnv);
  assert.equal(await outboxLines(), outboxBefore);
  const reconciledOutbox = (await status('unknown1', mysqlEnv)).outbox;
  assert.ok(reconciledOutbox.length > 0);
  assert.equal(reconciledOutbox.every(message => message.state === 'sent'), true);
  console.log('PASS resumed runs, timer, approval and Outbox on MySQL without duplicate effects');

  // New writes on the target, then roll back by migrating the latest target state to a fresh SQLite.
  await call(['submit', 'mysql-new', 'message', JSON.stringify({
    instruction: 'Write the exact text MYSQL_NEW to mysql-new.txt',
  })], mysqlEnv);
  await call(['run', '--once'], mysqlEnv);
  assert.equal((await status('mysql-new', mysqlEnv)).event?.state, 'done');
  const snapshotC = await snapshot(join(workspace, 'snapshot-c.json'), mysqlEnv);

  const rollbackEnv = { ...baseEnv, SUPERAGENT_STORE: 'sqlite', SUPERAGENT_SQLITE_PATH: rollbackDb };
  const rollbackImport = JSON.parse(await call(['import', join(workspace, 'snapshot-c.json')], rollbackEnv)) as
    { inserted: number; skipped: number };
  assert.deepEqual(rollbackImport, { inserted: snapshotC.count, skipped: 0 });
  assert.equal((await snapshot(join(workspace, 'snapshot-rollback.json'), rollbackEnv)).checksum, snapshotC.checksum);
  const beforeRollbackRun = {
    done1: await starts('done1'), crash1: await starts('crash1'), timer: await starts('timer:migrate-timer'),
    answer: await starts(answer.eventId), mysqlNew: await starts('mysql-new'),
  };
  await call(['run', '--once'], rollbackEnv);
  assert.equal(await starts('done1'), beforeRollbackRun.done1);
  assert.equal(await starts('crash1'), beforeRollbackRun.crash1);
  assert.equal(await starts('timer:migrate-timer'), beforeRollbackRun.timer);
  assert.equal(await starts(answer.eventId), beforeRollbackRun.answer);
  assert.equal(await starts('mysql-new'), beforeRollbackRun.mysqlNew);
  assert.equal((await status('mysql-new', rollbackEnv)).event?.state, 'done');
  console.log('PASS MySQL -> fresh SQLite rollback keeps the latest state without replay');

  // Conflicts and invalid snapshots must leave the target unchanged.
  const beforeConflict = (await snapshot(join(workspace, 'before-conflict.json'), rollbackEnv)).checksum;
  const conflict = failed(['import', join(workspace, 'snapshot-a.json')], rollbackEnv);
  assert.notEqual(conflict.status, 0);
  assert.match(conflict.output, /snapshot_target_conflict/);
  assert.equal((await snapshot(join(workspace, 'after-conflict.json'), rollbackEnv)).checksum, beforeConflict);

  const tamperedPath = join(workspace, 'tampered.json');
  await writeFile(tamperedPath, JSON.stringify({ ...snapshotC, checksum: '0'.repeat(64) }));
  const emptyEnv = { ...baseEnv, SUPERAGENT_STORE: 'sqlite', SUPERAGENT_SQLITE_PATH: join(workspace, 'empty.db') };
  const tampered = failed(['import', tamperedPath], emptyEnv);
  assert.notEqual(tampered.status, 0);
  assert.match(tampered.output, /invalid_snapshot/);
  assert.equal((await snapshot(join(workspace, 'empty-after.json'), emptyEnv)).count, 0);

  const codecPath = join(workspace, 'codec.json');
  await writeFile(codecPath, JSON.stringify({ ...snapshotC, codec: 'other-codec' }));
  const codec = failed(['import', codecPath], emptyEnv);
  assert.notEqual(codec.status, 0);
  assert.match(codec.output, /snapshot_codec_mismatch/);

  const oversized = (() => {
    const document = { key: documentKey('x'.repeat(101), 'doc', 'owner'), scope: 'x'.repeat(101), id: 'doc',
      ownerId: 'owner', revision: 1, content: '{}', updatedAt: 1 };
    return { format: 'superagent-documents', version: 1, codec: 'json', count: 1,
      checksum: snapshotChecksum('json', [document]), documents: [document] };
  })();
  const oversizedPath = join(workspace, 'oversized.json');
  await writeSnapshotFile(oversizedPath, oversized as DocumentSnapshot);
  const mysqlBefore = await snapshot(join(workspace, 'mysql-before-invalid.json'), mysqlEnv);
  const rejected = failed(['import', oversizedPath], mysqlEnv);
  assert.notEqual(rejected.status, 0);
  assert.match(rejected.output, /invalid_snapshot/);
  assert.equal((await snapshot(join(workspace, 'mysql-after-invalid.json'), mysqlEnv)).checksum, mysqlBefore.checksum);
  console.log('PASS conflict, tamper, codec and MySQL-limit imports reject with no partial writes');

  assert.equal(existsSync(join(workspace, 'mysql-new.txt')), true);
  console.log(JSON.stringify({ snapshotRecords: snapshotC.count, runs: (await readFile(runs, 'utf8')).split('\n').filter(Boolean).length }));
} finally {
  if (!dropped) {
    dropped = true;
    await admin.query('DROP DATABASE IF EXISTS `' + databaseName + '`').catch(() => {});
    await admin.end().catch(() => {});
  }
  await rm(workspace, { recursive: true, force: true });
}
