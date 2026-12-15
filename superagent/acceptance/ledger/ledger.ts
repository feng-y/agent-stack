import { createServer } from 'node:http';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import type { AddressInfo } from 'node:net';
import { SqliteDocumentStore } from '../../src/adapters/sqlite.js';
import {
  SuperAgent, type AgentDefinition, type EffectExecutor, type EffectIntent, type RuntimeOutcome, type Scope,
} from '../../src/index.js';

/**
 * Second public-API consumer with different effect semantics. This is a test-only ledger, not a
 * Rook module and not a Rook integration. Its upstream dedupes an Idempotency-Key and answers a
 * status query, so unknown effects may be requeued; Hoopoe's HC send can do neither.
 */

const entries = new Map<string, { id: number; account: string; amount: number }>();
const posts: Array<{ key: string; replay: boolean }> = [];
let statusDown = false;
const upstream = createServer(async (request, response) => {
  const url = new URL(request.url ?? '/', 'http://ledger');
  if (request.method === 'GET' && url.pathname.startsWith('/entries/')) {
    if (statusDown) { response.writeHead(503).end(); return; }
    const entry = entries.get(decodeURIComponent(url.pathname.slice('/entries/'.length)));
    response.writeHead(entry ? 200 : 404, { 'content-type': 'application/json' }).end(JSON.stringify(entry ?? {}));
    return;
  }
  const chunks: Buffer[] = [];
  for await (const chunk of request) chunks.push(chunk as Buffer);
  const key = String(request.headers['idempotency-key'] ?? '');
  const body = JSON.parse(Buffer.concat(chunks).toString('utf8')) as { account: string; amount: number };
  const replay = entries.has(key);
  if (!replay) entries.set(key, { id: entries.size + 1, ...body });
  posts.push({ key, replay });
  response.writeHead(200, { 'content-type': 'application/json' }).end(JSON.stringify({ ...entries.get(key), replay }));
});
await new Promise<void>(done => upstream.listen(0, '127.0.0.1', done));
const base = `http://127.0.0.1:${(upstream.address() as AddressInfo).port}`;

const dir = mkdtempSync(join(tmpdir(), 'superagent-ledger-'));
const path = join(dir, 'state.db');
const ledger: Scope = { module: 'ledger', owner: 'sa-p1', workRef: 'invoice-7' };
const hoopoe: Scope = { module: 'hoopoe', owner: 'sa-p1', workRef: 'todo-a' };
const allowedAccounts = new Set(['acct-1']);
const checks: Array<{ name: string; ok: boolean }> = [];
const check = (name: string, ok: boolean, detail: unknown) => {
  checks.push({ name, ok });
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}: ${JSON.stringify(detail)}`);
};

function poster(hang: boolean): EffectExecutor {
  return {
    idempotent: true,
    authorize: effect => allowedAccounts.has((effect.authorization as { account: string }).account) ? 'allow' : 'deny',
    async execute(effect) {
      const result = await fetch(base + '/entries', { method: 'POST', headers: { 'idempotency-key': effect.operationId },
        body: JSON.stringify(effect.input) });
      if (hang) return new Promise<never>(() => {});
      return { status: 'confirmed', receipt: await result.json() };
    },
    async status(effect) {
      const result = await fetch(base + '/entries/' + encodeURIComponent(effect.operationId));
      if (result.status === 200) return { status: 'confirmed', receipt: await result.json() };
      return result.status === 404 ? { status: 'absent' } : { status: 'unknown' };
    },
  };
}

const post = (invoice: string, account: string, amount: number): EffectIntent => ({
  operationId: 'ledger:' + invoice, kind: 'ledger.post', target: account, input: { account, amount },
  authorization: { grant: 'ledger.post', account },
});
const clock = { now: 1_000_000 };
function host(executor: EffectExecutor, scopes: Scope[] = [ledger]) {
  const store = new SqliteDocumentStore(path);
  const definition: AgentDefinition = {
    instructions: () => 'Post approved invoices to the ledger.',
    runtime: () => ({ run: async (input): Promise<RuntimeOutcome> => {
      const { invoice, account, amount, kind } = input.event.payload as { invoice: string; account: string; amount: number; kind?: string };
      if (input.event.kind !== 'invoice.approved') return { state: 'completed' };
      return { state: 'completed', effects: [kind ? { ...post(invoice, account, amount), kind } : post(invoice, account, amount)] };
    } }),
  };
  const agent = new SuperAgent({ store, instanceId: 'ledger-' + clock.now, scopes, definition, clock: () => clock.now,
    effects: { 'ledger.post': executor }, claimLeaseMs: 1_000, runLeaseMs: 1_000, effectLeaseMs: 1_000, effectRetryDelayMs: 10 });
  return { agent, store };
}
const approved = (invoice: string, account: string, amount: number, kind?: string) => ({ eventId: 'approved:' + invoice,
  source: 'billing', kind: 'invoice.approved', occurredAt: clock.now, payload: { invoice, account, amount, ...(kind ? { kind } : {}) } });

try {
  const first = host(poster(true));
  await first.agent.submit(ledger, approved('inv-1', 'acct-1', 120));
  await first.agent.drain(ledger);
  void first.agent.dispatchEffects();
  while (!posts.length) await new Promise(done => setTimeout(done, 5));
  clock.now += 5_000;
  const second = host(poster(false));
  await second.agent.dispatchEffects();
  const l1 = await second.agent.effects.get(ledger, 'ledger:inv-1');
  check('L1 crash after POST: status confirms, one entry', l1?.state === 'confirmed' && l1.settledBy === 'status' && posts.length === 1, { l1: l1?.state, posts });

  statusDown = true;
  const hung = host(poster(true));
  await hung.agent.submit(ledger, approved('inv-2', 'acct-1', 80));
  await hung.agent.drain(ledger);
  void hung.agent.dispatchEffects();
  while (posts.length < 2) await new Promise(done => setTimeout(done, 5));
  clock.now += 5_000;
  const third = host(poster(false));
  await third.agent.dispatchEffects();
  clock.now += 100;
  await third.agent.dispatchEffects();
  const l2 = await third.agent.effects.get(ledger, 'ledger:inv-2');
  check('L2 status down: idempotent requeue replays one entry', l2?.state === 'confirmed' && posts.filter(p => p.key === 'ledger:inv-2').map(p => p.replay).join() === 'false,true'
    && [...entries.keys()].filter(key => key === 'ledger:inv-2').length === 1, { l2: l2?.state, attempts: l2?.attempts, posts });
  statusDown = false;

  await third.agent.submit(ledger, approved('inv-3', 'acct-9', 999));
  await third.agent.drain(ledger);
  await third.agent.dispatchEffects();
  check('L3 frozen authorization denies another account', (await third.agent.effects.get(ledger, 'ledger:inv-3'))?.state === 'denied' && !entries.has('ledger:inv-3'),
    (await third.agent.effects.get(ledger, 'ledger:inv-3'))?.state);

  await third.agent.effects.record(hoopoe, { operationId: 'hoopoe:todo-a:x', kind: 'hoopoe.send', target: 't1', input: { text: 'hi' }, authorization: { grant: 'send' } });
  await third.agent.dispatchEffects();
  const foreign = await third.agent.effects.get(hoopoe, 'hoopoe:todo-a:x');
  const resolve = await third.agent.resolveEffect(ledger, 'hoopoe:todo-a:x', 'confirmed', 'ledger operator').then(() => 'resolved', error => error.message);
  check('L4 ledger host never dispatches or resolves a Hoopoe effect', foreign?.state === 'pending' && resolve === 'effect_not_found', { foreign: foreign?.state, resolve });

  await third.agent.submit(ledger, approved('inv-4', 'acct-1', 5, 'hoopoe.send'));
  await third.agent.drain(ledger);
  await third.agent.dispatchEffects();
  const borrowed = await third.agent.effects.get(ledger, 'ledger:inv-4');
  check('L5 a ledger intent cannot borrow the Hoopoe executor', borrowed?.state === 'failed' && borrowed.error === 'effect_executor_missing', borrowed?.error);
  for (const opened of [first, second, hung, third]) opened.store.close();
} finally {
  upstream.close();
  rmSync(dir, { recursive: true, force: true });
}
const failed = checks.filter(item => !item.ok).length;
console.log(`${checks.length - failed}/${checks.length} checks passed`);
process.exitCode = failed ? 1 : 0;
