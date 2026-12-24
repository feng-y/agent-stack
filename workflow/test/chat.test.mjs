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
