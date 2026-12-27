import { test } from 'node:test';
import assert from 'node:assert/strict';
import { appendFile, copyFile, mkdir, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { Refused, WorkflowReceiptStore, WorkflowService } from '../dist/index.js';
import { publish, release, start, world } from './fixture.mjs';

const check = (id, call = 'control.confirm@1') => ({
  id, title: id, description: 'Verify result', entry: 'step', inputs: {}, outputs: {},
  nodes: [{ id: 'step', title: 'Check', call }, { id: 'done', title: 'Done', call: 'tool.report@1' }],
  edges: [{ from: 'step', to: 'done', when: 'next' }],
});

test('prepared start survives restart, a lost reply keeps the same Run, and sibling Threads cannot approve a child', async t => {
  const w = await world(t);
  await publish(w.service, check('inner'));
  await publish(w.service, check('outer', 'inner@v1'));
  const request = { workflow: 'outer@v1', mode: 'real', key: 'prepared-key', correlation: { taskId: 'same' } };
  const write = w.store.write.bind(w.store);
  let blocked = false;
  w.store.write = async (...args) => {
    if (args[0] === 'workflow-runs' && args[4].prepared?.length === 0 && !blocked) {
      blocked = true;
      throw new Error('crash between startup transactions');
    }
    return write(...args);
  };
  await assert.rejects(w.service.startRun(request, 'yan'), /crash between startup/);
  assert.equal(blocked, true);
  assert.deepEqual(await w.service.runs(), []);
  await w.crash();
  await w.service.tick();
  const [restored] = await w.service.runs();
  assert.ok(restored?.id);
  const a = await w.service.startRun(request, 'yan');
  assert.equal(a.id, restored.id);
  assert.equal(a.correlation.threadId, a.id);
  const child = (await w.go(a.id)).nodes.step.childRun;
  const b = await w.service.startRun({ ...request, key: 'second-key' }, 'yan');
  const bChild = (await w.go(b.id)).nodes.step.childRun;
  await assert.rejects(w.service.threadRun(b.id, a.id), { status: 404 });
  await assert.rejects(w.service.threadRun(b.id, child), { status: 404 });
  await assert.rejects(w.service.threadRuns(a.id, 'other-user'), { status: 404 });
  assert.equal((await w.go(bChild)).nodes.step.waits, 'approval');
  await w.service.decide((await w.service.threadRun(b.id, bChild)).id, 'step', 1, 'approve', 'yan');
  assert.equal((await w.go(b.id)).status, 'succeeded');
  assert.equal((await w.service.run(child)).nodes.step.waits, 'approval');
  await w.crash();
  assert.equal((await w.service.startRun(request, 'yan')).id, a.id);
  await assert.rejects(w.service.startRun({ ...request, scenarios: { step: 'fail' } }, 'yan'), { status: 409 });
});

test('a terminal Run keeps its receipt through lost deliveries before and after durable acknowledgement', async t => {
  const attempts = new Map(), terminalIds = new Set(), received = new Map();
  let w, sending = false;
  const receiver = () => new WorkflowReceiptStore(w.store);
  const sink = {
    async status(id) { return receiver().status(id); },
    async record(receipt) {
      attempts.set(receipt.id, (attempts.get(receipt.id) ?? 0) + 1);
      if (receipt.status === 'succeeded') {
        terminalIds.add(receipt.id);
        if (!sending || attempts.get(receipt.id) === 1) throw new Error('lost before receiver');
      }
      await receiver().record(receipt);
      received.set(receipt.id, receipt);
      if (receipt.status === 'succeeded') throw new Error('lost receiver reply');
    },
  };
  w = await world(t, { receipts: sink });
  await publish(w.service, check('gated'));
  const run = await start(w.service, { workflow: 'gated@v1' });
  await w.service.decide(run.id, 'step', 1, 'approve', 'yan');
  assert.equal((await w.go(run.id)).status, 'succeeded');
  assert.equal(terminalIds.size, 1);
  const [terminal] = terminalIds;
  assert.equal(await receiver().status(terminal), 'failed');
  assert.ok(attempts.get(terminal) >= 1);
  await w.crash();
  sending = true;
  for (let i = 0; i < 5; i++) await w.service.tick();
  const latest = await receiver().latest(run.id);
  assert.equal(latest.id, terminal);
  assert.equal(latest.status, 'succeeded');
  assert.equal(terminalIds.size, 1);
  const sends = attempts.get(terminal);
  await w.service.tick();
  assert.equal(attempts.get(terminal), sends, 'the lost ACK is recovered by lookup, not duplicate delivery');
  await receiver().record([...received.values()].find(r => r.id !== terminal));
  assert.equal((await receiver().latest(run.id)).id, terminal);
});

test('the bundle round-trips across separate SQLite stores and refuses a conflicting child and OP', async t => {
  const a = await world(t), b = await world(t), collision = await world(t);
  await publish(a.service, check('inner'));
  await publish(a.service, check('outer', 'inner@v1'));
  const bundle = await a.service.exportVersion('outer', 1);
  const preview = await b.service.previewImport(JSON.parse(JSON.stringify(bundle)));
  assert.deepEqual(preview.blockers, []);
  assert.deepEqual(await b.service.definitions(), []);
  const draft = await b.service.importBundle(bundle, preview.digest, 'receiver');
  assert.deepEqual(draft.versions, []);
  await assert.rejects(start(b.service, { workflow: 'outer@v1' }), { status: 404 });
  await b.service.publish(draft.id, draft.revision, 'receiver');
  assert.equal((await b.service.exportVersion('outer', 1)).workflows['outer@v1'].digest, preview.digest);
  await publish(collision.service, { ...check('inner'), description: 'Collision' });
  assert.match((await collision.service.previewImport(bundle)).blockers[0], /同名 Workflow/);
  const contract = { command: a.command, title: 'My op', in: {}, out: { word: 'string' } };
  await a.adapters({ 'my.op@1': contract });
  await publish(a.service, check('custom', 'my.op@1'));
  await collision.adapters({ 'my.op@1': { ...contract, command: collision.command, out: { word: 'CommitSha' } } });
  assert.match((await collision.service.previewImport(await a.service.exportVersion('custom', 1))).blockers[0], /OP 契约不同/);
  const exported = await a.service.exportVersion('custom', 1);
  await a.adapters({ 'my.op@1': { ...contract, out: { word: 'CommitSha' } } });
  assert.deepEqual(await a.service.exportVersion('custom', 1), exported);
  await assert.rejects(start(a.service, { workflow: 'custom@v1' }), /契约已变/);
  await assert.rejects(a.service.save({ ...check('private'), description: 'token: glpat-fake-test-secret' }, 0), { status: 400 });
  assert.ok((await a.service.definitions()).every(d => d.id !== 'private'));
});

test('revoked execution is refused and a protected unknown cannot be manually settled', async t => {
  let permit = true;
  const protection = {
    protected: op => op === 'release.order@1',
    async publish({ definition }) {
      if (definition.nodes.some(n => n.call === 'release.order@1') && !definition.nodes.some(n => n.call === 'monitor.read@1'))
        throw new Refused(409, 'missing observation');
    },
    async authorize(_run, call) { return permit || call.op !== 'release.order@1'; },
  };
  const w = await world(t, { protection });
  const broken = release();
  broken.nodes = broken.nodes.filter(n => !['single', 'observe', 'gate', 'all', 'stop'].includes(n.id));
  broken.edges = broken.edges.filter(e => ['build', 'order'].includes(e.from)).concat({ from: 'approve', to: 'report', when: 'next' });
  await assert.rejects(publish(w.service, broken), /missing observation/);
  await publish(w.service, release());
  permit = false;
  const denied = await start(w.service);
  assert.equal((await w.go(denied.id)).status, 'failed');
  assert.deepEqual(await w.done('release.order@1'), []);
  permit = true;
  await w.platform(db => { db.behave['release.order@1'] = 'mute'; });
  const run = await start(w.service);
  assert.equal((await w.go(run.id)).nodes.order.status, 'unknown');
  await assert.rejects(w.service.resolve(run.id, 'order', false, 'invented absence', {}, 'yan'), { status: 409 });
  assert.equal((await w.done('release.order@1')).length, 1);
});

test('program edits are detected and reconciliation after restart uses the pinned revision', async t => {
  const w = await world(t);
  await publish(w.service, release());
  await w.platform(db => { db.behave['release.order@1'] = 'mute'; });
  const run = await start(w.service);
  assert.equal((await w.go(run.id)).nodes.order.status, 'unknown');
  const revision = run.adapters['release.order@1'];
  const dir = join(w.root, 'revisions'), old = join(dir, 'recording-adapter.mjs');
  await mkdir(dir);
  await copyFile(w.command[0], old);
  await appendFile(w.command[0], '\n// a different installed revision\n');
  await w.platform(db => { db.behave['release.order@1'] = 'ok'; });
  await w.crash();
  w.now += 5000;
  assert.equal((await w.go(run.id)).nodes.order.status, 'unknown');
  await writeFile(join(dir, revision + '.json'), JSON.stringify({ ops: { 'release.order@1': { command: [old, w.command[1]] } } }));
  w.now += 5000;
  assert.equal((await w.go(run.id)).nodes.approve.waits, 'approval');
  assert.equal((await w.done('release.order@1')).length, 1);
});
