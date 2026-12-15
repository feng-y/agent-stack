import { test } from 'node:test';
import { openMysqlDocumentStore } from '../src/adapters/mysql.js';
import { documentStoreContract } from './store-contract.js';
import { snapshotStoreContract } from './snapshot-contract.js';

const url = process.env.SUPERAGENT_TEST_MYSQL_URL;
const moduleName = 'mysql2/promise';
let counter = 0;

test('mysql: contract is skipped without SUPERAGENT_TEST_MYSQL_URL', { skip: !url }, () => {});

async function mysqlModule() {
  return await import(moduleName) as { createPool(path: string): any };
}

function withDatabase(name: string): string {
  const parsed = new URL(url!);
  parsed.pathname = '/' + name;
  return parsed.toString();
}

async function freshDatabase(): Promise<{ pool: any; admin: any; name: string }> {
  const mysql = await mysqlModule();
  const base = new URL(url!).pathname.slice(1);
  const name = base + '_snap_' + process.pid + '_' + (++counter);
  if (!/^[a-z0-9_]+$/.test(name)) throw new Error('test database name must be lowercase alphanumeric or underscore');
  const admin = mysql.createPool(withDatabase(''));
  await admin.query('CREATE DATABASE `' + name + '`');
  return { pool: mysql.createPool(withDatabase(name)), admin, name };
}

async function drop(admin: any, name: string): Promise<void> {
  await admin.query('DROP DATABASE IF EXISTS `' + name + '`');
  await admin.end();
}

if (url) {
  documentStoreContract('mysql', async () => {
    const { pool, admin, name } = await freshDatabase();
    const { store, close } = await openMysqlDocumentStore(pool);
    return { store, close: async () => { await close(); await drop(admin, name); } };
  });

  snapshotStoreContract('mysql snapshot', async () => {
    const { pool, admin, name } = await freshDatabase();
    const { store, close } = await openMysqlDocumentStore(pool);
    return { store, close: async () => { await close(); await drop(admin, name); } };
  });
}
