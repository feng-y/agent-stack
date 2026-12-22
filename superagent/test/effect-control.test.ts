import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { DatabaseSync } from 'node:sqlite';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, test } from 'node:test';
import {
  listCommittedEffects, SuperAgent, type AgentDefinition, type ControlEvent, type EffectExecutor, type EffectIntent, type Scope,
} from '../src/index.js';
import { openSqliteDocumentReader, SqliteDocumentStore } from '../src/adapters/sqlite.js';

const dir = mkdtempSync(join(tmpdir(), 'superagent-effect-control-'));
after(() => rmSync(dir, { recursive: true, force: true }));
let files = 0;
const dbPath = () => join(dir, `state-${++files}.db`);

const scope: Scope = { module: 'followup', owner: 'profile-a', workRef: 'todo-a' };
const other: Scope = { module: 'followup', owner: 'profile-a', workRef: 'todo-b' };
const intent = (operationId: string, extra: Partial<EffectIntent> = {}): EffectIntent =>
  ({ operationId, kind: 'native.dispatch', target: 'turn-1', input: { text: 'go' }, authorization: { plan: 'p' }, ...extra });
const confirming: EffectExecutor = {
  idempotent: false, authorize: () => 'allow', execute: async () => ({ status: 'confirmed', receipt: { turn: 'turn-1' } }),
};

function controlOnly(store: SqliteDocumentStore, controls: ControlEvent[], runs: string[]) {
  const definition: AgentDefinition = {
    instructions: () => '',
    runtime: () => ({ async run(input) { runs.push(input.event.eventId); return { state: 'completed' }; } }),
    control: async (_scope, event) => { controls.push(event); return { state: 'handled' }; },
  };
  return new SuperAgent({ store, instanceId: 'control-only', scopes: [scope], definition,
    effects: { 'native.dispatch': confirming } });
}

test('the settlement of an effect recorded with control reaches the control lane, not a Run', async () => {
  const store = new SqliteDocumentStore(dbPath());
  const controls: ControlEvent[] = [];
  const runs: string[] = [];
  const agent = controlOnly(store, controls, runs);
  try {
    await agent.effects.record(scope, intent('dispatch:1', { control: 'delivery.reconcile' }));
    await agent.tick();
    await agent.tick();
    assert.deepEqual(runs, [], 'a receipt of a control effect starts no Run');
    assert.deepEqual(controls.map(event => [event.kind, event.control, (event.payload as { operationId: string }).operationId]),
      [['effect.confirmed', 'delivery.reconcile', 'dispatch:1']]);
  } finally {
    await agent.stop();
    store.close();
  }
});

test('the settlement of an effect without control still starts a Run', async () => {
  const store = new SqliteDocumentStore(dbPath());
  const controls: ControlEvent[] = [];
  const runs: string[] = [];
  const agent = controlOnly(store, controls, runs);
  try {
    await agent.effects.record(scope, intent('dispatch:2'));
    await agent.tick();
    await agent.tick();
    assert.deepEqual(controls, []);
    assert.deepEqual(runs, ['effect:dispatch:2:1:confirmed']);
  } finally {
    await agent.stop();
    store.close();
  }
});

test('control is part of the recorded intent and must be a control name', async () => {
  const store = new SqliteDocumentStore(dbPath());
  const agent = controlOnly(store, [], []);
  try {
    await assert.rejects(agent.effects.record(scope, intent('bad', { control: 'Not A Name' })), /invalid_effect/);
    await agent.effects.record(scope, intent('same', { control: 'delivery.reconcile' }));
    await assert.rejects(agent.effects.record(scope, intent('same')), /effect_conflict/);
    assert.equal((await agent.effects.get(scope, 'same'))?.control, 'delivery.reconcile');
  } finally {
    await agent.stop();
    store.close();
  }
});

test('committed effects are readable without a writer, through the TS reader and the documented SQL contract', async () => {
  const path = dbPath();
  const store = new SqliteDocumentStore(path);
  const agent = controlOnly(store, [], []);
  try {
    await agent.effects.record(scope, intent('dispatch:a', { control: 'delivery.reconcile' }));
    await agent.effects.record(other, intent('dispatch:b'));
    await agent.tick();
  } finally {
    await agent.stop();
    store.close();
  }

  const reader = openSqliteDocumentReader(path);
  try {
    const committed = await listCommittedEffects(reader, scope);
    assert.deepEqual(committed.map(effect => [effect.operationId, effect.state, effect.receipt]),
      [['dispatch:a', 'confirmed', { turn: 'turn-1' }]]);
  } finally {
    reader.close();
  }

  // The language-neutral contract a non-TypeScript reader relies on (see README "Committed reads").
  const db = new DatabaseSync(path, { readOnly: true });
  try {
    const rows = db.prepare("SELECT content FROM superagent_document_v1 WHERE document_scope='superagent-effect' AND owner_id=?")
      .all('profile-a') as Array<{ content: string }>;
    const records = rows.map(row => JSON.parse(row.content))
      .filter(record => record.scope.module === 'followup' && record.scope.workRef === 'todo-a');
    assert.deepEqual(records.map(record => [record.operationId, record.kind, record.target, record.state, record.control,
      record.input, record.receipt, record.attempts, record.uncertain]),
    [['dispatch:a', 'native.dispatch', 'turn-1', 'confirmed', 'delivery.reconcile', { text: 'go' }, { turn: 'turn-1' }, 1, false]]);
    assert.equal(typeof records[0].createdAt, 'number');
    assert.equal(typeof records[0].updatedAt, 'number');
  } finally {
    db.close();
  }
});
