import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { SuperAgent, type AgentDefinition, type RuntimeInput, type Scope } from '../src/index.js';
import { SqliteDocumentStore } from '../src/adapters/sqlite.js';

const dir = mkdtempSync(join(tmpdir(), 'superagent-p1-ce-'));
const results: Array<{ probe: string; defect: boolean; observed: string; contract?: boolean }> = [];
const event = (id: string) => ({ eventId: id, source: 'probe', kind: 'worker.blocked', occurredAt: 1_000, payload: { id } });
const definition = (run: (input: RuntimeInput) => Promise<never | { state: 'completed' }>): AgentDefinition =>
  ({ instructions: () => 'probe', runtime: () => ({ run }) });

async function ce1() {
  const path = join(dir, 'ce1.db');
  const scope: Scope = { module: 'hoopoe', owner: 'probe', workRef: 'todo-1' };
  const upstream: string[] = [];
  let now = 1_000_000;
  const first = new SqliteDocumentStore(path);
  const dying = new SuperAgent({ store: first, instanceId: 'host-a', scopes: [scope], clock: () => now,
    claimLeaseMs: 1_000, runLeaseMs: 1_000,
    definition: definition(async input => {
      upstream.push('send:' + input.runId);
      return new Promise<never>(() => {});
    }) });
  await dying.submit(scope, event('obs-1'));
  void dying.drain(scope);
  while (!upstream.length) await new Promise(resolve => setTimeout(resolve, 5));
  now += 10_000;
  const second = new SqliteDocumentStore(path);
  const restarted = new SuperAgent({ store: second, instanceId: 'host-b', scopes: [scope], clock: () => now,
    claimLeaseMs: 1_000, runLeaseMs: 1_000,
    definition: definition(async input => { upstream.push('send:' + input.runId); return { state: 'completed' }; }) });
  await restarted.drain(scope);
  const sameRun = upstream.length === 2 && upstream[0] === upstream[1];
  results.push({ probe: 'CE1 run recovery re-executes external call', defect: upstream.length > 1, contract: true,
    observed: `upstream calls=${upstream.length} sameRunId=${sameRun}` });
  second.close();
}

async function ce2() {
  const path = join(dir, 'ce2.db');
  const slow: Scope = { module: 'hoopoe', owner: 'probe', workRef: 'todo-a' };
  const fast: Scope = { module: 'hoopoe', owner: 'probe', workRef: 'todo-b' };
  const store = new SqliteDocumentStore(path);
  let release!: () => void;
  const hold = new Promise<void>(resolve => { release = resolve; });
  const ran: string[] = [];
  const agent = new SuperAgent({ store, instanceId: 'host', scopes: [slow, fast], runIntervalMs: 60_000,
    definition: definition(async input => {
      if (input.scope.workRef === 'todo-a') await hold;
      ran.push(input.scope.workRef!);
      return { state: 'completed' };
    }) });
  await agent.submit(slow, event('a-1'));
  await agent.submit(fast, event('b-1'));
  const tick = agent.tick();
  await new Promise(resolve => setTimeout(resolve, 500));
  const fastDone = (await agent.events.get(fast, 'b-1'))?.state === 'done';
  results.push({ probe: 'CE2 one scope blocks another', defect: !fastDone,
    observed: `while todo-a waits 500ms: todo-b state=${(await agent.events.get(fast, 'b-1'))?.state} ran=[${ran}]` });
  release();
  await tick;
  await agent.stop();
  store.close();
}

try {
  await ce1();
  await ce2();
} finally {
  rmSync(dir, { recursive: true, force: true });
}
for (const result of results) console.log(`${result.defect ? 'DEFECT' : 'OK    '} ${result.probe}: ${result.observed}`
  + (result.contract && result.defect ? ' (direct call in a Run; use an effect intent)' : ''));
process.exitCode = results.some(result => result.defect && !result.contract) ? 1 : 0;
