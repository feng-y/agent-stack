import assert from 'node:assert/strict';
import { test } from 'node:test';
import { chat, WORKFLOW_ROLE } from '../dist/index.js';
import { publish, release, world } from './fixture.mjs';

test('a proposal that does not compile goes back once with its reasons; only a valid one comes out', async t => {
  const w = await world(t); await publish(w.service, release()); await publish(w.service, { ...release(), title: '二' });
  const bad = release(); bad.nodes[1].bindings.imageDigest = '$step.build.tag';
  const talk = async (...answers) => { const asked = []; const out = await chat(w.service, async (request, input) => { asked.push({ request, ...input }); return { message: 'm' + asked.length, remembered: [{ id: 'n' + asked.length, text: '' }], value: { workflow: answers.shift() } }; }, { request: 'request-1', text: '改', draft: null, history: [] }); return { out, asked }; };
  const fixed = await talk(bad, release());
  assert.deepEqual([fixed.out.message, fixed.out.workflow, fixed.out.errors, fixed.out.remembered.length], ['m2', release(), [], 2]);
  assert.deepEqual([fixed.asked[1].errors, fixed.asked[1].rejected, fixed.asked[1].request], [['order.imageDigest: 需要 ImageDigest，得到 ImageTag'], bad, '改']);
  assert.ok('release@v2' in fixed.asked[0].catalog && !('release@v1' in fixed.asked[0].catalog), 'only the default version is offered');
  const twice = await talk(bad, bad); assert.deepEqual([twice.out.workflow, twice.out.errors.length], [null, 1]);
  const words = await talk(null); assert.deepEqual([words.out.workflow, words.out.errors, words.asked.length], [null, [], 1]);
  assert.match(WORKFLOW_ROLE, /`rejected` and `errors`/);
});

test('questions read persisted progress without disclosing adapter values or accepting commands', async t => {
  const w = await world(t);
  await publish(w.service, release());
  const run = await w.service.startRun({ workflow: 'release@v1', key: 'chat-progress', mode: 'simulate', inputs: { repo: 'private-input' } }, 'test');
  await w.go(run.id);
  const ask = async (_, input) => {
    assert.equal(input.progress[0].mode, 'simulate');
    assert.equal(input.progress[0].steps.at(-1).waits, 'approval');
    assert.ok(!JSON.stringify(input).includes('private-input'));
    return { message: '等待审批', remembered: [{ text: 'ignored' }], value: { workflow: release() } };
  };
  const reply = await chat(w.service, ask, { runs: [run.id], text: '批准', draft: null, history: [], request: 'check-progress' });
  assert.deepEqual(reply, { message: '等待审批', workflow: null, remembered: [], errors: [] });
  assert.equal((await w.service.run(run.id)).nodes.approve.waits, 'approval');
});

test('chat can propose one published Run without starting, publishing or approving anything', async t => {
  const w = await world(t);
  await publish(w.service, release());
  await publish(w.service, { ...release(), title: '二' });
  const ask = async start => chat(w.service, async (_, input) => {
    assert.deepEqual(Object.keys(input.runnable), ['release@v2']);
    return { message: '核对后运行', remembered: [], value: { start } };
  }, { request: 'chat-start', text: '运行发布流程', draft: null, history: [] });
  const proposal = { version: 'release@v2', inputs: { repo: 'project' } };
  const reply = await ask(proposal);
  assert.deepEqual(reply.start, { ...proposal, versionHash: (await w.service.definition('release')).versions[1].hash });
  assert.equal(reply.workflow, null);
  assert.equal((await ask({ ...proposal, version: 'release@v1' })).start, undefined);
  assert.equal((await ask({ ...proposal, inputs: { unknown: 'value' } })).start, undefined);
  const saved = await w.service.definition('release');
  await w.service.remove(saved.id, saved.revision);
  await publish(w.service, release());
  await publish(w.service, { ...release(), title: '同版本号的新定义' });
  await assert.rejects(w.service.startRun({
    workflow: reply.start.version, inputs: reply.start.inputs, versionHash: reply.start.versionHash,
    mode: 'real', key: 'chat-confirm',
  }, 'test'), /已发布版本已改变/);
  assert.deepEqual(await w.service.runs(), []);
});
