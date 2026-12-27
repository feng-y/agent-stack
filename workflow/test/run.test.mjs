import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mayExecute } from '../dist/engine.js';
import { D1, D2, publish, release, start, world } from './fixture.mjs';

const at = run => [run.status, run.at, run.nodes[run.at].status];
/** To the approval, then approved and past the observation window. */
async function toGate(w, id) {
  let run = await w.go(id);
  assert.deepEqual(at(run), ['running', 'approve', 'waiting']);
  await w.service.decide(id, 'approve', 1, 'approve', 'yan');
  run = await w.go(id);
  assert.deepEqual([...at(run), run.nodes.observe.waits], ['running', 'observe', 'waiting', 'time']);
  w.now += 5 * 60_000;
  return w.go(id);
}

test('a release runs from build to all, and what was approved is what is deployed', async t => {
  const w = await world(t); await publish(w.service, release());
  const { id } = await start(w.service);
  await w.go(id);
  assert.equal((await w.done('release.deploy@1')).length, 0, 'nothing is deployed before the approval');
  assert.equal((await w.done('monitor.read@1')).length, 0);
  const run = await toGate(w, id);
  assert.deepEqual([run.status, run.outputs], ['succeeded', { imageDigest: D1 }]);
  assert.deepEqual((await w.done('release.deploy@1')).map(d => [d.args.batch, d.args.imageDigest, d.args.approvalReceipt.by]), [['1', D1, 'yan'], ['100%', D1, 'yan']]);
  assert.deepEqual((await w.service.runs()).map(r => r.id), [id], 'a child run is not listed on its own');
});

test('dispatch requires the exact approved attempt and target of the current step', async t => {
  const w = await world(t); await publish(w.service, release());
  const { id } = await start(w.service);
  await w.go(id);
  w.service.stopped = true;
  const run = await w.service.decide(id, 'approve', 1, 'approve', 'yan');
  const [effect] = (await w.service.agent.effects.list({ module: 'workflow', owner: 'workspace', workRef: id }))
    .filter(item => item.target === 'release.deploy@1');
  const call = effect.input, { args } = call;
  assert.equal(mayExecute(run, call), true);
  assert.equal(mayExecute(run, { ...call, op: 'release.order@1' }), false);
  assert.equal(mayExecute(run, { ...call, args: { ...args, batch: '100%' } }), false);
  assert.equal(mayExecute(run, { ...call, args: { ...args, approvalReceipt: { ...args.approvalReceipt, attempt: 0 } } }), false);
  const effects = w.service.agent.effects, claim = effects.claim.bind(effects);
  let injected = false;
  effects.claim = async (...parameters) => (await claim(...parameters)).map(record => {
    if (record.operationId !== effect.operationId) return record;
    injected = true;
    return { ...record, input: { ...call, args: { ...args, batch: '100%' } } };
  });
  const rejected = await w.go(id);
  assert.equal(injected, true);
  assert.equal(rejected.nodes.single.note, '执行前复核没有通过，没有执行');
  assert.equal((await w.done('release.deploy@1')).length, 0);
});

test('R1: new versions and a moved build reach only the next run', async t => {
  const w = await world(t);
  await publish(w.service, { ...JSON.parse(JSON.stringify((await import('../dist/templates.js')).BUILD)), id: 'my-build' });
  await publish(w.service, release('my-build@v1'));
  const { id } = await start(w.service); await w.go(id);
  await w.platform(db => { db.digest = D2; });
  const next = JSON.parse(JSON.stringify((await w.service.definition('my-build')).draft)); next.nodes.splice(2, 1); next.edges = [{ from: 'source', to: 'image', when: 'next' }, { from: 'image', to: 'result', when: 'next' }]; delete next.outputs.tag; delete next.inputs.version;
  assert.equal(await publish(w.service, next), 2);
  const changed = release('my-build@v2'); delete changed.nodes[0].bindings.version; assert.equal(await publish(w.service, changed), 2);
  await w.crash();
  const old = await toGate(w, id);
  assert.deepEqual([old.status, old.outputs.imageDigest, old.definition.nodes[0].call], ['succeeded', D1, 'my-build@v1']);
  const fresh = await toGate(w, (await start(w.service, { workflow: 'release@v2' })).id);
  assert.equal(fresh.outputs.imageDigest, D2);
});

test('an order that was created but not answered is found, not created again', async t => {
  const w = await world(t); await publish(w.service, release()); await w.platform(db => { db.behave['release.order@1'] = 'lost'; });
  const { id } = await start(w.service);
  assert.deepEqual(at(await w.go(id)), ['running', 'approve', 'waiting']);
  assert.equal((await w.done('release.order@1')).length, 1);
});

test('a call that provably never arrived is sent once more; noise is not success', async t => {
  const w = await world(t); await publish(w.service, release()); await w.platform(db => { db.behave['release.order@1'] = 'noise'; });
  const { id } = await start(w.service), run = await w.go(id);
  assert.deepEqual([run.status, run.at, run.nodes.order.status, run.retry], ['failed', 'order', 'failed', 'order']);
  await w.platform(db => { db.behave = {}; });
  await w.service.retry(id, 'yan');
  assert.deepEqual(at(await w.go(id)), ['running', 'approve', 'waiting']);
  assert.equal((await w.done('release.order@1')).length, 1);
});

test('when the platform cannot say, only a person settles it, with results that fit', async t => {
  const w = await world(t); await publish(w.service, release()); await w.platform(db => { db.behave['release.order@1'] = 'mute'; });
  const { id } = await start(w.service);
  assert.deepEqual(at(await w.go(id)), ['running', 'order', 'unknown']);
  await assert.rejects(w.service.resolve(id, 'order', true, '看过平台', { orderId: 'O-7' }, 'yan'), /orderRevision/);
  await assert.rejects(w.service.resolve(id, 'order', true, ' ', { orderId: 'O-7', orderRevision: 'r' }, 'yan'), /核实到了什么/);
  await w.service.resolve(id, 'order', true, '看过平台', { orderId: 'O-7', orderRevision: 'r' }, 'yan');
  const run = await w.go(id);
  assert.deepEqual([...at(run), run.nodes.approve.subject.orderId], ['running', 'approve', 'waiting', 'O-7']);
  assert.equal((await w.done('release.order@1')).length, 1);
});

test('a refused or expired approval deploys nothing and cannot be retried', async t => {
  const w = await world(t); await publish(w.service, release());
  const a = (await start(w.service)).id, b = (await start(w.service)).id; await w.go(a); await w.go(b);
  await w.service.decide(a, 'approve', 1, 'reject', 'yan');
  await assert.rejects(w.service.decide(a, 'approve', 1, 'approve', 'yan'), /已经处理过/);
  w.now += 25 * 3600_000;
  for (const id of [a, b]) { const run = await w.go(id); assert.deepEqual([run.status, run.at, run.retry], ['failed', 'approve', undefined]); await assert.rejects(w.service.retry(id, 'yan'), /不能重试/); }
  assert.equal((await w.done('release.deploy@1')).length, 0);
});

test('the approval deadline holds even when the timer has not been delivered', async t => {
  const w = await world(t); await publish(w.service, release());
  const id = (await start(w.service)).id, waiting = (await w.go(id)).nodes.approve;
  assert.equal(waiting.waits, 'approval');
  w.now = waiting.until;
  assert.equal((await w.service.run(id)).nodes.approve.waits, 'approval');
  await assert.rejects(w.service.decide(id, 'approve', waiting.attempt, 'approve', 'yan'), { status: 409 });
  const scope = { module: 'workflow', owner: 'workspace', workRef: id };
  await w.store.transaction(db => w.service.agent.events.submitControlWithin(db, scope, {
    eventId: 'legacy-late-approval', kind: 'workflow.input', source: 'workflow', occurredAt: w.now,
    payload: { type: 'decision', node: 'approve', attempt: waiting.attempt, decision: 'approve', by: 'yan' },
  }, 'workflow'));
  await w.service.agent.drain();
  assert.equal((await w.service.run(id)).nodes.approve.status, 'failed');
  assert.equal((await w.done('release.deploy@1')).length, 0);
});

test('over the limit stops at one instance; too few samples is not a pass and can be read again', async t => {
  const w = await world(t); await publish(w.service, release());
  await w.platform(db => { db.measurements = { value: 0.004, samples: 5000 }; });
  const bad = await toGate(w, (await start(w.service)).id);
  assert.deepEqual([bad.status, bad.nodes.gate.outputs.decision, bad.retry], ['failed', 'fail', undefined]);
  await w.platform(db => { db.measurements = { value: 0, samples: 10 }; db.done = []; });
  const { id } = await start(w.service), thin = await toGate(w, id);
  assert.deepEqual([thin.status, thin.nodes.gate.outputs.decision, thin.retry], ['failed', 'unknown', 'observe']);
  assert.deepEqual((await w.done('release.deploy@1')).map(d => d.args.batch), ['1']);
  await w.platform(db => { db.measurements = { value: 0, samples: 5000 }; });
  await w.service.retry(id, 'yan'); await w.go(id); w.now += 5 * 60_000;
  assert.equal((await w.go(id)).status, 'succeeded');
  assert.deepEqual((await w.done('release.deploy@1')).map(d => d.args.batch), ['1', '100%']);
});

test('a persisted Run with an invalid observation minimum cannot advance to the next batch', async t => {
  const w = await world(t); await publish(w.service, release());
  const { id } = await start(w.service);
  await w.go(id);
  await w.service.decide(id, 'approve', 1, 'approve', 'yan');
  assert.equal((await w.go(id)).nodes.observe.waits, 'time');
  const saved = await w.store.read('workflow-run', id, 'workspace', () => null);
  saved.value.definition.nodes.find(node => node.id === 'gate').config.minSamples = 'missing';
  await w.store.write('workflow-run', id, 'workspace', saved.revision, saved.value);
  await w.platform(db => { db.measurements = { value: 0, samples: 0 }; });
  await w.crash();
  w.now += 5 * 60_000;
  const run = await w.go(id);
  assert.equal(run.nodes.gate.outputs.decision, 'unknown');
  assert.deepEqual((await w.done('release.deploy@1')).map(effect => effect.args.batch), ['1']);
});

test('killed at every step, the same run goes on and nothing happens twice', async t => {
  const w = await world(t); await publish(w.service, release());
  const { id } = await start(w.service);
  for (let i = 0; i < 60; i++) {
    await w.crash(); await w.service.tick();
    const run = await w.service.run(id);
    if (run.status !== 'running') break;
    if (run.nodes.approve.status === 'waiting') await w.service.decide(id, 'approve', 1, 'approve', 'yan');
    if (run.nodes.observe.waits === 'time') w.now += 5 * 60_000;
  }
  assert.equal((await w.service.run(id)).status, 'succeeded');
  const all = (await w.platform()).done; assert.equal(new Set(all.map(d => d.operationId)).size, all.length); assert.equal(all.length, 7);
});

test('a process that died during a call finds the result after the lease and does not repeat it', async t => {
  const w = await world(t); await publish(w.service, release());
  w.service.stopped = true; // no background work: this test takes each step itself
  const again = (await start(w.service)).id, scope = { module: 'workflow', owner: 'workspace', workRef: again }, { agent } = w.service;
  // As a crash leaves it: the platform has done the work and the record still says claimed.
  const { EffectStore } = await import('@superagent/core'), effects = new EffectStore(w.store, () => w.now);
  let order;
  for (let i = 0; i < 30 && !order; i++) { await agent.drain(); order = (await agent.effects.list(scope)).find(e => e.target === 'release.order@1' && e.state === 'pending'); if (!order) await agent.dispatchEffects(); }
  assert.ok(order, 'the order is recorded but not sent');
  assert.equal((await effects.claim(scope, { instance: 'dead', leaseMs: 120_000 })).length, 1);
  await w.platform(db => { db.done.push({ operationId: order.operationId, op: 'release.order@1', args: {} }); });
  await w.crash(); assert.deepEqual(at(await w.go(again)).slice(1), ['order', 'running'], 'nobody else sends it while the claim lives');
  w.now += 121_000;
  assert.deepEqual(at(await w.go(again)), ['running', 'approve', 'waiting']);
  assert.equal((await w.done('release.order@1')).filter(d => d.operationId.startsWith(again)).length, 1);
});

test('a long job is followed until the platform says how it ended', async t => {
  const w = await world(t); await publish(w.service, release()); await w.platform(db => { db.behave['release.order@1'] = 'running'; });
  const { id } = await start(w.service), run = await w.go(id);
  assert.deepEqual([...at(run), run.nodes.order.note], ['running', 'order', 'running', '外部平台正在执行']);
  await w.platform(db => { db.behave = { 'release.order@1': 'fail' }; });
  const failed = await w.go(id); assert.deepEqual([failed.status, failed.nodes.order.note], ['failed', 'platform said no']);
  assert.equal((await w.done('release.order@1')).length, 1);
});

test('a tag returned as a digest stops the run even though the call happened', async t => {
  const w = await world(t); await publish(w.service, release()); await w.platform(db => { db.behave['container.build@1'] = 'bad'; });
  const run = await w.go((await start(w.service)).id);
  assert.equal(run.status, 'failed'); assert.match(run.note, /imageDigest 不符合契约/);
  assert.equal((await w.done('release.order@1')).length, 0);
});

test('cancel stops the child too and still learns what an open call did', async t => {
  const w = await world(t); await publish(w.service, release()); await w.platform(db => { db.behave['container.build@1'] = 'mute'; });
  const { id } = await start(w.service), run = await w.go(id), child = run.nodes.build.childRun;
  await w.service.cancel(id, 'yan'); await w.go(id);
  assert.deepEqual([(await w.service.run(id)).status, (await w.service.run(child)).status], ['cancelled', 'cancelled']);
  await w.platform(db => { db.behave = {}; });
  const settled = await w.go(child);
  assert.deepEqual([settled.nodes.image.status, settled.nodes.image.note, settled.nodes.tag.status], ['succeeded', '取消之后确认已生效', 'pending']);
});

test('a failed child is retried where it failed, and its parent goes on', async t => {
  const w = await world(t); await publish(w.service, release()); await w.platform(db => { db.behave['git.tag@1'] = 'fail'; });
  const { id } = await start(w.service), run = await w.go(id);
  assert.deepEqual([run.status, run.retry], ['failed', undefined]);
  await w.platform(db => { db.behave = {}; });
  await w.service.retry(run.nodes.build.childRun, 'yan');
  assert.deepEqual(at(await w.go(id)), ['running', 'approve', 'waiting']);
  assert.equal((await w.done('container.build@1')).length, 1);
});

test('an adapter that changes after the start is not used by that run', async t => {
  const w = await world(t); await publish(w.service, release());
  const { id } = await start(w.service); await w.go(id);
  const ops = { 'git.checkout@1': 0, 'container.build@1': 0, 'git.tag@1': 0, 'release.order@1': 0, 'monitor.read@1': 0 }; for (const k in ops) ops[k] = { command: w.command };
  await w.adapters({ ...ops, 'release.deploy@1': { command: [...w.command, 'other'] } });
  await w.service.decide(id, 'approve', 1, 'approve', 'yan');
  const run = await w.go(id); assert.deepEqual([run.status, run.at, run.nodes.single.note], ['failed', 'single', '执行前复核没有通过，没有执行']);
  assert.equal((await w.done('release.deploy@1')).length, 0);
});

test('a simulation takes a draft, each gate has its own result, and nothing outside is called', async t => {
  const w = await world(t);
  for (const [gate, end] of [['pass', 'succeeded'], ['fail', 'failed'], ['unknown', 'failed']]) {
    const { id } = await start(w.service, { workflow: undefined, definition: release(), mode: 'simulate', scenarios: { gate } });
    await w.go(id); await w.service.decide(id, 'approve', 1, 'approve', 'yan');
    const run = await w.go(id); assert.deepEqual([run.status, run.nodes.gate.outputs.decision], [end, gate]);
  }
  assert.deepEqual((await w.platform()).done, []);
  await assert.rejects(start(w.service, { workflow: undefined, definition: release() }), /只能使用已发布/);
});

test('one key is one run; a missing adapter or a bad input starts nothing', async t => {
  const w = await world(t); await publish(w.service, release());
  const key = 'caller-operation-1', one = await start(w.service, { key }), two = await start(w.service, { key });
  assert.equal(one.id, two.id); await assert.rejects(start(w.service, { key, inputs: { branch: 'dev' } }), /已经启动过另一个/);
  await assert.rejects(start(w.service, { inputs: { nope: 'x' } }), /没有这些输入/);
  await w.adapters({ 'release.order@1': { command: w.command } });
  await assert.rejects(start(w.service), /还没有适配器.*container\.build@1/);
  assert.equal((await w.service.runs()).length, 1);
});

test('drafts and versions: stale edits lose, the same content is the same version, a version never changes', async t => {
  const w = await world(t), first = await w.service.save(release(), 0);
  await assert.rejects(w.service.save({ ...release(), title: 'x' }, 0), /别处改过/);
  assert.equal(await publish(w.service, release()), 1); assert.equal(await publish(w.service, release()), 1); assert.equal(first.revision, 1);
  assert.equal(await publish(w.service, { ...release(), title: '二' }), 2);
  const bad = release(); delete bad.nodes[3].bindings; const saved = await w.service.save(bad, 2);
  await assert.rejects(w.service.publish('release', saved.revision, 'yan'), /没有通过编译/);
  const now = await w.service.definition('release'); assert.deepEqual([now.versions.map(v => v.definition.title), now.default], [['发布', '二'], 2]);
  assert.equal((await w.service.setDefault('release', 1)).default, 1);
});

test('a new op joins by its contract, and a broken ops.json disables adapters instead of guessing', async t => {
  const w = await world(t), contract = { command: w.command, title: '我的', in: { a: 'string' }, out: { word: 'string' } };
  await w.adapters({ 'my.op@1': contract });
  const mine = { id: 'mine', title: 'm', description: 'd', entry: 'a', inputs: { a: { type: 'string', default: '1' } }, outputs: { word: { type: 'string', from: 'a.word' } },
    nodes: [{ id: 'a', call: 'my.op@1', title: 'a', bindings: { a: '$inputs.a' } }, { id: 'r', call: 'tool.report@1', title: 'r' }], edges: [{ from: 'a', to: 'r', when: 'next' }] };
  await publish(w.service, mine);
  assert.deepEqual((await w.go((await start(w.service, { workflow: 'mine@v1' })).id)).outputs, { word: 'hi' });
  for (const bad of [{ 'my.op@1': { ...contract, command: ['relative'] } }, { 'release.deploy@1': { command: w.command, in: {} } }, { 'control.gate@1': { command: w.command } }]) {
    await w.adapters(bad); const { problem, ready } = await w.service.catalog(); assert.match(problem, /ops\.json 不可用/); assert.ok(!ready.includes('release.deploy@1'));
  }
});

test('a repeated workflow runs a round at a time, each with its own approval, until it says there is no more', async t => {
  const w = await world(t), node = (id, call, bindings, config = {}) => ({ id, call, title: id, config, ...(bindings ? { bindings } : {}) }), edges = (...ids) => ids.slice(1).map((to, i) => ({ from: ids[i], to, when: 'next' }));
  // The platform's `my.op@1` answers `word`: yes while another round is due.
  const contract = { title: '一段', in: { approvalReceipt: 'Approval', what: 'string' }, out: { word: 'string' }, approved: ['what'] };
  await w.adapters({ 'my.op@1': { command: w.command, ...contract } });
  await publish(w.service, { id: 'round', title: '一轮', description: 'd', entry: 'ok', inputs: { what: { type: 'string' } }, outputs: { more: { type: 'string', from: 'go.word' } },
    nodes: [node('ok', 'control.confirm@1', { what: '$inputs.what' }), node('go', 'my.op@1', { what: '$inputs.what', approvalReceipt: '$step.ok.approvalReceipt' }), node('end', 'tool.report@1')], edges: edges('ok', 'go', 'end') });
  const outer = repeat => ({ id: 'outer', title: '全部', description: 'd', entry: 'each', inputs: { what: { type: 'string', default: 'x' } }, outputs: { more: { type: 'string', from: 'each.more' } }, nodes: [node('each', 'round@v1', { what: '$inputs.what' }, repeat ? { repeat } : {}), node('end', 'tool.report@1')], edges: edges('each', 'end') });
  assert.match((await w.service.compile(outer('nothing'))).errors.join(), /repeat/); assert.deepEqual((await w.service.compile(outer('more'))).errors, []);
  await publish(w.service, outer('more')); await w.platform(db => { db.words = ['yes', 'yes', 'no']; });
  const { id } = await start(w.service, { workflow: 'outer@v1' }), rounds = [];
  for (let i = 0; i < 3; i++) { const { nodes: { each } } = await w.go(id); assert.equal((await w.done('my.op@1')).length, i, 'nothing goes before this round is approved'); rounds.push(each.childRun); assert.deepEqual(each.rounds ?? [], rounds.slice(0, -1)); if (i === 1) await w.crash(); await w.service.decide(each.childRun, 'ok', 1, 'approve', 'yan'); }
  const run = await w.go(id); assert.deepEqual([run.status, run.outputs, new Set(rounds).size], ['succeeded', { more: 'no' }, 3]);
  assert.deepEqual((await w.done('my.op@1')).map(d => d.args.approvalReceipt.run), rounds);
  const sim = await w.service.startRun({ workflow: 'outer@v1', mode: 'simulate', key: 'simulated-1' }, 'yan'); let s = await w.go(sim.id); await w.service.decide(s.nodes.each.childRun, 'ok', 1, 'approve', 'yan'); s = await w.go(sim.id); assert.equal(s.status, 'succeeded', 'a simulation shows one round');
  await w.platform(db => { db.words = Array(99).fill('yes'); }); let r = await start(w.service, { workflow: 'outer@v1' }), n = 0; const first = r.id;
  while ((r = await w.go(first)).status === 'running') { n++; await w.service.decide(r.nodes.each.childRun, 'ok', 1, 'approve', 'yan'); } assert.deepEqual([r.status, n], ['failed', 20]); assert.match(r.note, /20 轮/);
});

test('a workflow is deleted only when no other calls it, and its runs stay', async t => {
  const w = await world(t), s = w.service, node = (id, call) => ({ id, call, title: id }), end = node('end', 'tool.report@1');
  const plain = id => ({ id, title: id, description: id, entry: 'end', inputs: {}, outputs: {}, nodes: [end], edges: [] });
  await publish(s, plain('inner')); await publish(s, { ...plain('outer'), entry: 'in', nodes: [node('in', 'inner@v1'), end], edges: [{ from: 'in', to: 'end', when: 'next' }] });
  const { id } = await start(s, { workflow: 'inner@v1' }); await w.go(id);
  const revision = async x => (await s.definition(x)).revision;
  await assert.rejects(s.remove('inner', await revision('inner')), { status: 409, message: /outer/ }); await assert.rejects(s.remove('outer', 99), { status: 409 });
  await s.remove('outer', await revision('outer')); await s.remove('inner', await revision('inner'));
  assert.deepEqual([await s.definitions(), (await s.run(id)).status], [[], 'succeeded']); await assert.rejects(s.definition('inner'), { status: 404 });
  assert.equal((await s.save(plain('inner'), 0)).versions.length, 0);
});

test('a conversation can link independent runs without reusing a key across conversations', async t => {
  const w = await world(t);
  await publish(w.service, release());
  const first = await start(w.service);
  const ask = { key: 'same-request', correlation: { workflowRoot: first.id } };
  const next = await start(w.service, ask);
  assert.equal((await start(w.service, ask)).id, next.id);
  await w.crash();
  assert.equal((await w.service.runs()).find(r => r.id === next.id).thread, first.id);
  await assert.rejects(start(w.service, { ...ask, correlation: { workflowRoot: next.id } }), { status: 409 });
});

test('a host retry stays in its original Channel and Thread across restart', async t => {
  const w = await world(t);
  await publish(w.service, release());
  const key = 'host-event-01';
  const root = await start(w.service, { key, correlation: { projectId: 'team', taskId: 'one' } });
  await w.crash();
  assert.equal((await start(w.service, { key, correlation: { taskId: 'one', projectId: 'team' } })).id, root.id);
  for (const correlation of [{ projectId: 'team', taskId: 'two' }, { projectId: 'elsewhere', taskId: 'one' }, undefined])
    await assert.rejects(start(w.service, { key, correlation }), { status: 409 });
  await assert.rejects(start(w.service, { correlation: { workflowRoot: 'invalid' } }), { status: 400 });
  assert.equal((await w.service.runs()).length, 1);
  await assert.rejects(start(w.service, { correlation: { workflowRoot: root.id, projectId: 'team', taskId: 'two' } }), { status: 409 });
  const linked = await start(w.service, { correlation: { workflowRoot: root.id, projectId: 'team', taskId: 'one' } });
  assert.equal(linked.correlation.workflowRoot, root.id);
});
