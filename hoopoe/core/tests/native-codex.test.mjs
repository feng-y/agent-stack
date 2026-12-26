import assert from 'node:assert/strict';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { openCodex } from '../dist/native/codex.js';

const server = String.raw`
import assert from 'node:assert/strict';
import readline from 'node:readline';
const mode = process.argv[2];
let threadId, nativeTurn, count = 0;
const send = (message) => console.log(JSON.stringify(message));
const note = (method, params, id) => send({method, params: { threadId, ...params }, ...(id ? { id } : {})});
const turn = (status) => ({id: nativeTurn, status});
for await (const input of readline.createInterface({input: process.stdin})) {
  const msg = JSON.parse(input);
  const {id, method, params} = msg;
  const result = (value) => send({ id, result: value });
  if (method === 'initialize') {
    assert.equal(params.clientInfo.name, 'hoopoe');
    result({});
  } else if (method === 'initialized') {
    assert.equal(id, undefined);
  } else if (method === 'thread/start' || method === 'thread/resume') {
    if (mode.startsWith('read-only')) {
      assert.equal(params.approvalPolicy, 'never');
      assert.equal(params.sandbox, 'read-only');
      const args = process.argv.slice(3);
      for (const flag of ['mcp_servers={}', 'shell_tool', 'unified_exec', 'code_mode_host', 'plugins', 'apps', 'hooks', 'multi_agent']) assert.ok(args.includes(flag));
    } else assert.ok(!('approvalPolicy' in params) && !('sandbox' in params));
    assert.equal(params.model, method === 'thread/start' ? 'initial' : undefined);
    threadId = params.threadId ?? 'fresh';
    result({ thread: { id: threadId, status: { type: 'idle' } }, model: 'initial',
      ...(mode.startsWith('read-only') ? {approvalPolicy:'never',sandbox:{type:'readOnly',networkAccess:mode==='read-only-unconfirmed'}} : {}) });
  } else if (method === 'turn/start') {
    assert.equal(params.threadId, threadId);
    assert.ok(!('approvalPolicy' in params) && !('sandboxPolicy' in params));
    assert.deepEqual(params.input, [{ type: 'text', text: 'task', text_elements: [] }]);
    ++count;
    nativeTurn = 'native-' + count;
    if (mode === 'disconnect') process.exit(1);
    assert.equal(params.effort, count === 1 ? 'high' : undefined);
    assert.equal(params.model, count === 1 ? 'switched' : undefined);
    // Native events may beat the JSON-RPC response. The unrelated turn and thread must not leak.
    note('item/agentMessage/delta', { turnId: 'stale', delta: 'bad stale' });
    note('item/agentMessage/delta', { threadId: 'other', turnId: nativeTurn, delta: 'bad thread' });
    note('item/agentMessage/delta', { turnId: nativeTurn, delta: 'early' });
    result({ turn: turn('inProgress') });
    if (count === 1) note('item/commandExecution/requestApproval', { turnId: nativeTurn, command: 'do not leak provider-secret' }, 'approval');
  } else if (id === 'approval') {
    assert.deepEqual(msg.result, { decision: 'decline' });
    note('item/tool/requestUserInput', { turnId: nativeTurn, questions: [{id:'unit', question:'Which unit?'},{id:'secret',question:'body must not leak',isSecret:true}] }, 'input');
  } else if (id === 'input') {
    assert.deepEqual(msg.result, { answers: { unit: { answers: ['milliseconds'] },secret:{answers:['fixture-value']} } });
    note('turn/completed', { turn: turn('completed') });
  } else if (method === 'thread/read') {
    assert.deepEqual(params, { threadId, includeTurns: true });
    result({thread: {id: threadId, turns: [
      {id:'native-1',status:'completed'}, {id:'native-2',status:'interrupted'}
    ]}});
  } else if (method === 'turn/interrupt') {
    assert.equal(params.threadId, threadId);
    assert.equal(params.turnId, nativeTurn);
    result({});
    note('turn/completed', { turn: turn('interrupted') });
  } else assert.fail(JSON.stringify(msg));
}
`;

async function prepare(t, mode, resume = false) {
  const cwd = await mkdtemp(join(tmpdir(), 'hoopoe-native-codex-'));
  const path = join(cwd, 'server.mjs');
  await writeFile(path, server);
  t.after(() => rm(cwd, {recursive:true,force:true}));
  const options = { executable: process.execPath, args: [path, mode], cwd, model: 'initial', readOnly:mode.startsWith('read-only'),
    ...(resume ? { nativeSessionId: 'exact-thread' } : {}) };
  const events = [];
  const wait = (predicate) => new Promise((resolve, reject) => {
    const timer = setInterval(() => {
      const found = events.find(predicate);
      if (found) { clearInterval(timer); clearTimeout(timeout); resolve(found); }
    }, 5);
    const timeout = setTimeout(() => { clearInterval(timer); reject(new Error(JSON.stringify(events))); }, 2000);
  });
  const runtime = await openCodex(options, (event) => events.push(event));
  t.after(() => runtime.close());
  return {runtime, events, wait};
}

test('Codex must confirm the read-only network-disabled Review sandbox', async t => {
  const {events} = await prepare(t,'read-only');
  assert.equal(events[0].kind,'session');
  await assert.rejects(prepare(t,'read-only-unconfirmed'),/did not confirm read-only/);
});

test('Codex resumes the exact thread, changes next turn model, correlates events and handles native questions', async (t) => {
  const {runtime, events, wait} = await prepare(t, 'normal', true);
  assert.deepEqual(events[0], { kind: 'session', sessionId: 'exact-thread', model: 'initial' });
  await runtime.submit({id:'op-1', text:'task', model:'switched', effort:'high'});
  const ask = await wait(e => e.requestKind === 'approval');
  assert.equal(ask.turnId, 'op-1');
  assert.ok(!ask.detail.includes('provider-secret'));
  await runtime.answer(ask.requestId, {kind:'deny'});
  await assert.rejects(runtime.answer(ask.requestId, {kind:'allow'}), /no longer pending/);
  const question = await wait(e => e.requestKind === 'input');
  assert.deepEqual(question.questions,[{prompt:'Which unit?'},{prompt:'Codex 请求保密输入',secret:true}]);
  assert.ok(!JSON.stringify(question).includes('body must not leak'));
  await runtime.answer(question.requestId, {kind:'input', answers:[['milliseconds'],['fixture-value']]});
  await wait(e => e.outcome === 'succeeded');
  assert.deepEqual(events.filter(e => e.kind === 'input' || e.kind === 'text'), [
    {kind:'input', turnId:'op-1', nativeTurnId:'native-1'},
    {kind:'text', turnId:'op-1', text:'early'}
  ]);
  await runtime.submit({id:'op-2', text:'task'});
  await runtime.interrupt();
  await wait(e => e.outcome === 'interrupted');
  assert.equal(events.at(-1).turnId, 'op-2');
  assert.equal(await runtime.lookup({id:'op-1', nativeTurnId:'native-1'}), 'succeeded');
  assert.equal(await runtime.lookup({id:'op-2', nativeTurnId:'native-2'}), 'interrupted');
  assert.equal(await runtime.lookup({id:'op-3', nativeTurnId:'not-in-history'}), 'unknown');
});

test('Codex treats process loss after submit as unknown and never retries the send', async (t) => {
  const {runtime, events} = await prepare(t, 'disconnect');
  await assert.rejects(runtime.submit({id:'op-1', text:'task'}));
  await assert.rejects(runtime.submit({id:'op-1', text:'task'}), /closed/);
  assert.deepEqual(events.filter(e => e.kind === 'settled').map(e => [e.turnId,e.outcome]), [['op-1','unknown']]);
  assert.ok(!events.some(e => e.kind === 'input'));
});
