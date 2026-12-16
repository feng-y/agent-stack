import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdtemp, writeFile, appendFile, rm, chmod } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { HerdrClient, isResolved } from '../dist/index.js';
import { parseRecord, readEvents } from '../dist/transcript.js';
import { readHistory } from '../dist/history.js';
import { observations } from '../dist/observation.js';
import { HcClient } from '../dist/hc.js';
const exec = promisify(execFile);

const claude = (role, id, content, extra = {}) => ({type: role, uuid: id,
  timestamp: '2026-12-13T00:00:00Z', message: {role, content}, ...extra});
const codex = (type, extra) => ({type: 'response_item', payload: {type, ...extra}});
const lines = values => values.map(x => JSON.stringify(x) + '\n').join('');
async function fixture(t, format = 'claude') {
  const dir = await mkdtemp(join(tmpdir(), 'herdr-tools-'));
  t.after(() => rm(dir, {recursive: true, force: true}));
  const path = join(dir, 'session.jsonl');
  return {dir, path, ref: {format, session: 'session', path, source: 'open_file'}};
}
const isCode = code => e => e.code === code;

test('Claude native tool correlation excludes sidechains and reasoning', () => {
  const rows = [
    claude('user', 'u', 'fix it'),
    claude('assistant', 'a', [{type: 'thinking', thinking: 'hidden'}, {type: 'tool_use', id: 'x', name: 'Bash', input: {command: 'pytest -q'}}]),
    claude('user', 'r', [{type: 'tool_result', tool_use_id: 'x', content: 'failed', is_error: true}]),
    claude('assistant', 'f', 'See https://example.test/pr/1 and /tmp/report.html'),
    claude('assistant', 's', 'sidechain', {isSidechain: true}),
  ].flatMap(x => parseRecord('claude', x));
  assert.deepEqual(rows.map(x => x.kind), ['user', 'tool_call', 'tool_result', 'assistant']);
  const facts = observations(rows);
  assert.equal(facts.tool_calls, 1);
  assert.equal(facts.observed_errors[0].call_id, 'x');
  assert.equal(facts.test_commands[0].state, 'tool_error');
  assert.deepEqual(facts.resources, ['https://example.test/pr/1']);
  assert.deepEqual(facts.artifact_mentions, ['/tmp/report.html']);
  assert.equal(facts.verification, 'not_a_verdict');
});
test('Codex response and tool-result normalization', () => {
  const rows = [
    codex('message', {role: 'user', content: [{type: 'input_text', text: '<environment_context>skip'}]}),
    codex('reasoning', {summary: [{type: 'summary_text', text: 'skip'}]}),
    codex('function_call', {name: 'exec_command', call_id: 'c', arguments: '{"command":"pytest"}'}),
    codex('function_call_output', {call_id: 'c', output: 'Process exited with code 0\nok'}),
    codex('message', {role: 'assistant', content: [{type: 'output_text', text: 'done'}]}),
    {type: 'event_msg', payload: {type: 'task_complete', turn_id: 'turn', last_agent_message: 'done'}},
  ].flatMap(x => parseRecord('codex', x));
  assert.deepEqual(rows.map(x => x.kind), ['tool_call', 'tool_result', 'assistant', 'turn_end']);
  assert.equal(observations(rows).test_commands[0].state, 'tool_returned_without_error');
});
test('tool outcomes distinguish a run, a rejection and an ambiguous abort', () => {
  const outcome = (fmt, row) => parseRecord(fmt, row).find(x => x.kind === 'tool_result').outcome;
  const claudeResult = (text, is_error) => claude('user', 'r',
    [{type: 'tool_result', tool_use_id: 'x', content: text, is_error}]);
  assert.equal(outcome('claude', claudeResult('(Bash completed with no output)', false)), 'ran');
  assert.equal(outcome('claude', claudeResult('Exit code 1\nboom', true)), 'ran');
  assert.equal(outcome('claude', claudeResult(
    "The user doesn't want to proceed with this tool use. The tool use was rejected (eg. if it was a file edit, the new_string was NOT written to the file). STOP", true)), 'rejected');
  assert.equal(outcome('claude', claudeResult('<tool_use_error>blocked</tool_use_error>', true)), 'unknown');
  assert.equal(outcome('claude', claudeResult('PreToolUse:Bash hook error: blocked', true)), 'unknown');
  assert.equal(outcome('claude', claudeResult(
    "The user doesn't want to proceed with this tool use. The tool use was rejected.", undefined)), 'unknown');
  assert.equal(outcome('claude', claudeResult(
    'Your questions have been answered: "Which color?"="Green". You can now continue with these answers in mind.', undefined)), 'ran');

  const codexOutput = output => codex('custom_tool_call_output', {call_id: 'c', output});
  assert.equal(outcome('codex', codexOutput('Process exited with code 0\nok')), 'ran');
  assert.equal(outcome('codex', codexOutput('Exit code: 2\nfail')), 'ran');
  assert.equal(outcome('codex', codexOutput('aborted by user after 4.1s')), 'aborted');
  assert.equal(outcome('codex', codexOutput('Script running with cell ID 1\nWall time 31.0 seconds\nOutput:\n')), 'unknown');
  assert.equal(outcome('codex', codexOutput('Script completed\nWall time 6.3 seconds\nOutput:\n\n' +
    '{"chunk_id":"x","exit_code":1,"output":"fail"}')), 'ran');
  assert.equal(outcome('codex', codexOutput('Script completed\nWall time 0.0 seconds\nOutput:\n\n' +
    '{"chunk_id":"x","output":"no exit code"}')), 'unknown');
  assert.equal(outcome('codex', codex('custom_tool_call_output', {call_id: 'c', output: [
    {type: 'input_text', text: 'Script completed\nWall time 0.3 seconds\nOutput:\n'},
    {type: 'input_text', text: '{"chunk_id":"x","exit_code":0,"output":""}'}]})), 'ran');
  assert.equal(outcome('codex', codexOutput('{"answers":{"color":{"answers":["Green"]}}}')), 'ran');
});
test('Codex long approvals link only a unique wait result to the running cell', async t => {
  const {path, ref} = await fixture(t, 'codex');
  const running = (callId = 'call_A', tool = 'exec') => [
    codex('custom_tool_call', {name: tool, call_id: callId,
      input: 'text(await tools.exec_command({cmd:"touch /tmp/marker"}))'}),
    codex('custom_tool_call_output', {call_id: callId,
      output: 'Script running with cell ID 1\nWall time 31.0 seconds\nOutput:\n'}),
  ];
  const waitCall = (cellId = '1', callId = 'call_B') => codex('function_call',
    {name: 'wait', call_id: callId,
      arguments: JSON.stringify({cell_id: cellId, yield_time_ms: 10000})});
  const waitResult = (callId = 'call_B', output = [
    {type: 'input_text', text: 'Script completed\nWall time 0.0 seconds\nOutput:\n'},
    {type: 'input_text', text: '{"chunk_id":"x","exit_code":0,"output":""}'}]) =>
    codex('function_call_output', {call_id: callId, output});
  const wait = (cellId = '1', callId = 'call_B', output) => [
    waitCall(cellId, callId), waitResult(callId, output)];
  const outcome = async rows => {
    await writeFile(path, rows.map(row => typeof row === 'string' ? row : JSON.stringify(row) + '\n').join(''));
    return (await readEvents(ref, 'same')).events
      .find(e => e.kind === 'tool_result' && e.call_id === 'call_A')?.outcome;
  };

  assert.equal(await outcome([...running(), ...wait()]), 'ran');
  assert.equal(await outcome(running()), 'unknown');
  assert.equal(await outcome([...running(), ...wait('2')]), 'unknown');
  assert.equal(await outcome([...running('call_A', 'shell'), ...wait()]), 'unknown');
  assert.equal(await outcome([...running(), ...running('call_C'), ...wait()]), 'unknown');
  assert.equal(await outcome([...wait(), ...running()]), 'unknown');
  assert.equal(await outcome([...running(),
    {type: 'event_msg', payload: {type: 'task_complete', turn_id: 'next'}}, ...wait()]), 'unknown');
  assert.equal(await outcome([...running(), ...wait(), ...wait('1', 'call_C')]), 'unknown');
  assert.equal(await outcome([...running(), ...wait(), waitCall('1', 'call_C')]), 'unknown');
  assert.equal(await outcome([...running(), waitCall('1', 'call_B'),
    waitCall('2', 'call_B'), waitResult()]), 'unknown');
  assert.equal(await outcome([...running(), waitResult(), ...wait()]), 'unknown');
  assert.equal(await outcome([...running(), waitCall(), waitResult(),
    waitResult('call_B', 'x'.repeat(100000))]), 'unknown');
  const reversed = running();
  assert.equal(await outcome([reversed[1], reversed[0], ...wait()]), 'unknown');
  assert.equal(await outcome([...running(), ...wait('1', 'call_B', [
    {type: 'input_text', text: 'Script completed\nWall time 0.0 seconds\nOutput:\n'},
    {type: 'input_text', text: '{"chunk_id":"x","output":"no exit code"}'}])]), 'unknown');
  assert.equal(await outcome([...running(), ...wait('1', 'call_B', 'Process exited with code 0\nok')]), 'unknown');
  assert.equal(await outcome([...running(), ...wait('1', 'call_B',
    '{"answers":{"color":{"answers":["Green"]}}}')]), 'unknown');
  assert.equal(await outcome([...running(), ...wait('1', 'call_B', 'aborted by user after 2.0s')]), 'unknown');
  assert.equal(await outcome([...running(),
    codex('custom_tool_call_output', {call_id: 'call_A', output: 'Process exited with code 0'}), ...wait()]), 'unknown');
  assert.equal(await outcome([...running(),
    codex('custom_tool_call', {name: 'exec', call_id: 'call_A', input: 'duplicate'}), ...wait()]), 'unknown');
  assert.equal(await outcome([...running(), waitCall(), waitResult(), waitResult()]), 'unknown');
  assert.equal(await outcome([
    codex('custom_tool_call', {name: 'exec', call_id: 'call_A', input: 'x'.repeat(5000)}),
    codex('custom_tool_call_output', {call_id: 'call_A',
      output: 'Script running with cell ID 1\nWall time 31.0 seconds\nOutput:\n'}),
    ...wait()]), 'unknown');
  assert.equal(await outcome([
    codex('custom_tool_call', {name: 'exec', call_id: 'call_A',
      input: 'text(await tools.exec_command({cmd:"touch /tmp/marker"}))'}),
    codex('custom_tool_call_output', {call_id: 'call_A',
      output: 'Script running with cell ID 1\n' + 'x'.repeat(5000)}),
    ...wait()]), 'unknown');
  assert.equal(await outcome([...running(), waitCall(), '{\n', waitResult()]), 'unknown');
  assert.equal(await outcome([...running(), waitCall(),
    {type: 'event_msg', payload: {type: 'task_complete', turn_id: 'next'}}, waitResult()]), 'unknown');

  // An earlier origin outside the returned page still makes the cell id
  // ambiguous when the whole session is read as evidence.
  const filler = Array.from({length: 3}, (_, i) => codex('message',
    {role: 'assistant', content: [{type: 'output_text', text: 'f' + i}]}));
  await writeFile(path, lines([...running(), ...filler, ...running(), ...wait()]));
  const page = await readEvents(ref, 'same', undefined, 4);
  assert.equal(page.events.find(e => e.kind === 'tool_result' && e.call_id === 'call_A')?.outcome,
    'unknown');
});
test('history and live reads expose the same cell-link outcome', async t => {
  const {path, ref} = await fixture(t, 'codex');
  const records = [
    codex('custom_tool_call', {name: 'exec', call_id: 'call_A',
      input: 'text(await tools.exec_command({cmd:"touch /tmp/marker"}))'}),
    codex('custom_tool_call_output', {call_id: 'call_A',
      output: 'Script running with cell ID 1\nWall time 31.0 seconds\nOutput:\n'}),
    codex('function_call', {name: 'wait', call_id: 'call_B',
      arguments: '{"cell_id":"1","yield_time_ms":10000}'}),
    codex('function_call_output', {call_id: 'call_B', output: [
      {type: 'input_text', text: 'Script completed\nWall time 0.0 seconds\nOutput:\n'},
      {type: 'input_text', text: '{"chunk_id":"x","exit_code":0,"output":""}'}]}),
  ];
  await writeFile(path, lines(records));
  const page = await readHistory(ref, 'same');
  assert.equal(page.events.find(e => e.kind === 'tool_result' && e.call_id === 'call_A')?.outcome,
    'ran');
});
test('test execution is not an acceptance verdict, pipelines remain unknown', () => {
  const rows = [
    codex('function_call', {name: 'exec_command', call_id: 'c', arguments: '{"command":"pytest | tee out"}'}),
    codex('function_call_output', {call_id: 'c', output: 'Process exited with code 0'}),
  ].flatMap(x => parseRecord('codex', x));
  assert.equal(observations(rows).test_commands[0].state, 'unknown');
});
test('partial line never advances cursor; truncate and regrow resets', async t => {
  const {path, ref} = await fixture(t), binding = {session: 'one'};
  await writeFile(path, lines([claude('user', 'u', 'one')]));
  const a = await readEvents(ref, binding);
  const raw = lines([claude('assistant', 'a', 'two')]);
  await appendFile(path, raw.slice(0, 20));
  const b = await readEvents(ref, binding, a.cursor);
  assert.equal(b.reset, false); assert.deepEqual(b.events, []); assert.deepEqual(b.cursor, a.cursor);
  await appendFile(path, raw.slice(20));
  const d = await readEvents(ref, binding, b.cursor);
  assert.deepEqual(d.events.map(x => x.text), ['two']);
  await writeFile(path, lines([claude('user', 'new', 'new'.repeat(1000))]));
  const e = await readEvents(ref, binding, d.cursor);
  assert.equal(e.reset, true);
  assert.match(e.events[0].text, /^new/);
});
test('delta pagination and identity binding', async t => {
  const {path, ref} = await fixture(t), binding = {session: 'one'};
  await writeFile(path, lines([claude('user', 'u', 'one')]));
  const a = await readEvents(ref, binding);
  await appendFile(path, lines(Array.from({length: 5}, (_, i) => claude('assistant', String(i), String(i)))));
  const b = await readEvents(ref, binding, a.cursor, 2);
  assert.deepEqual(b.events.map(x => x.text), ['0', '1']); assert.equal(b.more, true);
  const d = await readEvents(ref, binding, b.cursor, 2);
  assert.deepEqual(d.events.map(x => x.text), ['2', '3']);
  assert.equal((await readEvents(ref, {session: 'other'}, d.cursor)).reset, true);
});
test('Pi branch switch resets; ambiguous tip is never guessed', async t => {
  const {path, ref} = await fixture(t, 'pi');
  await writeFile(path, lines([
    {type: 'session', id: 'session'},
    {type: 'message', id: 'u', parentId: null, message: {role: 'user', content: 'first'}},
    {type: 'message', id: 'a', parentId: 'u', message: {role: 'assistant', content: 'A'}},
    {type: 'message', id: 'b', parentId: 'u', message: {role: 'assistant', content: 'B'}},
  ]));
  const a = await readEvents({...ref, leaf: 'a'}, 'same');
  assert.deepEqual(a.events.map(x => x.text), ['first', 'A']);
  const b = await readEvents({...ref, leaf: 'b'}, 'same', a.cursor);
  assert.equal(b.reset, true); assert.deepEqual(b.events.map(x => x.text), ['first', 'B']);
  await assert.rejects(readEvents(ref, 'same'), isCode('ambiguous'));
});
test('HC 0.1.23 list status string; full record preserves managed labels and device scope', async () => {
  const call = async args => args[0] === 'ls' ? {terminals: [
    {address: 't1', state: 'live', agent: 'codex', status: 'done'},
    {address: 'remote/t2', state: 'live', status: {app: 'pi', state: 'working'}},
    {address: 't3', state: 'live', agent: 'zsh'},
  ]} : {address: args[1], state: 'live', reported: true,
    status: {app: args[1] === 't1' ? 'codex' : 'pi', state: 'done'},
    labels: args[1] === 't1' ? {'chief.member': 'm'} : {}, title: 'T'};
  const hc = new HcClient(call);
  const agents = (await hc.listAgents()).agents;
  assert.deepEqual(agents.map(a => a.address), ['t1', 'remote/t2']);
  assert.equal(agents[0].managed, true); assert.equal(agents[1].managed, false);
  assert.deepEqual((await hc.listAgents(true)).agents.map(a => a.address), ['t1']);
});
test('local direct library, read-only projection, guarded send and rebind', async t => {
  const {dir, path, ref} = await fixture(t);
  await writeFile(path, lines([claude('user', 'u', 'one')]));
  let state = 'idle', session = ref.session, sends = 0;
  const call = async args => {
    if (args[0] === 'server') return {core: {id: 'core'}};
    if (args[0] === 'get') return {state: 'live', reported: true, created_ms: 1, pid: 11, foreground: {pid: 12}, status: {app: 'claude-code', state}};
    if (args[0] === 'send') { sends++; assert.deepEqual(args.slice(0, 5), ['send', '--json', '--if', 'idle', 't1']); return {started: true}; }
    throw new Error('unexpected HC call');
  };
  const client = new HerdrClient({hc: call, resolve: async () => ({...ref, session}),
    claimsDir: join(dir, 'claims'), sendClaimsDir: join(dir, 'send-claims')});
  const read = client.readOnly();
  assert.equal('send' in read, false);
  const snap = await read.inspect('t1');
  assert.equal(snap.native.state, 'resolved');
  await assert.rejects(client.send('t1', 'a'.repeat(64), 'hello'), isCode('changed'));
  state = 'working';
  await assert.rejects(client.send('t1', snap.native.binding, 'hello'), isCode('not_ready'));
  state = 'idle';
  const receipt = await client.send('t1', snap.native.binding, 'hello');
  assert.equal(receipt.native_delivery, 'unconfirmed');
  assert.equal(receipt.atomic_session_check, false);
  session = 'new';
  await assert.rejects(client.send('t1', snap.native.binding, 'hello'), isCode('changed'));
  assert.equal(sends, 1);
});
test('send confirms native delivery, queues while working, and refuses an unknown duplicate', async t => {
  const {dir, path, ref} = await fixture(t);
  await writeFile(path, lines([claude('user', 'u', 'one')]));
  let state = 'idle', sends = 0, record = null;
  const call = async args => {
    if (args[0] === 'server') return {core: {id: 'core'}};
    if (args[0] === 'get') return {state: 'live', reported: true, created_ms: 1, pid: 11, foreground: {pid: 12},
      status: {app: 'claude-code', state}};
    if (args[0] === 'send') {
      sends++;
      if (record) {
        const entry = record[0] === 'queued'
          ? {type: 'queue-operation', operation: 'enqueue', timestamp: new Date().toISOString(), sessionId: ref.session, content: record[1]}
          : {type: 'user', uuid: 'u' + sends, timestamp: new Date().toISOString(), message: {role: 'user', content: record[1]}};
        await appendFile(path, JSON.stringify(entry) + '\n');
      }
      return {started: true};
    }
    throw new Error('unexpected HC call');
  };
  const client = new HerdrClient({hc: call, resolve: async () => ({...ref}),
    claimsDir: join(dir, 'claims'), sendClaimsDir: join(dir, 'send-claims')});
  const binding = (await client.inspect('t1')).native.binding;

  record = ['user', 'hello there'];
  const sent = await client.send('t1', binding, 'hello there');
  assert.equal(sent.native_delivery, 'confirmed');
  assert.equal(sent.duplicate, false);

  state = 'working';
  await assert.rejects(client.send('t1', binding, 'not queued'), isCode('not_ready'));
  record = ['queued', 'queued text'];
  const queued = await client.send('t1', binding, 'queued text', {queue: true});
  assert.equal(queued.native_delivery, 'confirmed');
  assert.equal(queued.queue, true);

  // No runtime record: delivery stays unconfirmed, the claim is retained and
  // a retry of the same text does not dispatch again.
  record = null;
  state = 'idle';
  const lost = await client.send('t1', binding, 'lost text');
  assert.equal(lost.native_delivery, 'unconfirmed');
  const duplicate = await client.send('t1', binding, 'lost text');
  assert.equal(duplicate.submission, 'already_sent');
  assert.equal(duplicate.duplicate, true);
  assert.equal(sends, 3);

  await assert.rejects(client.send('t1', binding, '   '), isCode('invalid'));
  await assert.rejects(client.send('t1', binding, '-flag'), isCode('invalid'));
});
test('identity changes in between preflight and send refuse dispatch', async t => {
  const {path, ref} = await fixture(t);
  await writeFile(path, lines([claude('user', 'u', 'one')]));
  let reads = 0, mutate = false, sends = 0;
  const client = new HerdrClient({hc: async args => {
    if (args[0] === 'server') return {core: {id: 'core'}};
    if (args[0] === 'get') return {state: 'live', reported: true, created_ms: 1, pid: 11, foreground: {pid: 12}, status: {app: 'claude-code', state: 'idle'}};
    if (args[0] === 'send') { sends++; return {}; }
    throw new Error('unexpected call');
  }, resolve: async () => ({...ref, session: mutate && ++reads === 2 ? 'changed' : ref.session})});
  const snap = await client.inspect('t1');
  mutate = true;
  await assert.rejects(client.send('t1', snap.native.binding, 'hello'), isCode('changed'));
  assert.equal(sends, 0);
});
test('remote CLI protocol and unknown mutating transport outcome', async () => {
  let fail = false;
  const remote = new HcClient(async args => {
    assert.deepEqual(args.slice(0, 8), ['exec', '--json', '--timeout', '90', '--on', 'other', '--', 'herdr-tools']);
    if (fail) throw new Error('lost response');
    return {code: 0, stdout: Buffer.from(JSON.stringify({protocol: 1, ok: true, result: {native: {state: 'unresolved'}, agent: {address: 't2'}, events: []}})).toString('base64')};
  });
  assert.deepEqual((await remote.remote('other', ['inspect', 't2'])).events, []);
  fail = true;
  await assert.rejects(remote.remote('other', ['send', 't2'], true), isCode('unconfirmed'));
});
test('resolved snapshot guard reaches the cursor page', () => {
  const resolved = {native: {state: 'resolved'}, events: [], cursor: {offset: 0}, reset: false, history_truncated: false, more: false};
  const unresolved = {native: {state: 'unresolved'}, events: [], observation: null};
  assert.equal(isResolved(resolved), true);
  assert.equal(isResolved(unresolved), false);
});
test('CLI uses the same library contract, including HC ls shape', async t => {
  const {dir} = await fixture(t);
  const fake = join(dir, 'hc');
  await writeFile(fake, '#!/usr/bin/env node\nconst a=process.argv.slice(2); console.log(JSON.stringify(a[0]==="ls"?{terminals:[{address:"t1",state:"live",agent:"codex",status:"done"}]}:{state:"live",reported:true,status:{app:"codex",state:"done"},title:"T",labels:{"chief.member":"m"}}));\n');
  await chmod(fake, 0o755);
  const env = {...process.env, HERDR_HC: fake};
  const {stdout} = await exec(process.execPath, ['dist/cli.js', 'list', '--local'], {env});
  const result = JSON.parse(stdout);
  assert.equal(result.protocol, 1); assert.equal(result.ok, true);
  assert.equal(result.result.agents[0].managed, true);
  const direct = await new HerdrClient({hc: (await import('../dist/hc.js')).hcCall(fake)}).listAgents({local: true});
  assert.deepEqual(result.result, direct);
});

test('send receipt uses only exact native input after cursor; retained claims prevent confirmed retry',async t=>{
  const {dir,path,ref}=await fixture(t);
  await writeFile(path,lines([{...claude('user','old','same text'),timestamp:new Date().toISOString()}]));
  let sends=0,record=null,state='idle';
  const c=new HerdrClient({hc:async args=>{
    if(args[0]==='server')return {core:{id:'c'}};
    if(args[0]==='get')return {state:'live',reported:true,created_ms:1,pid:11,foreground:{pid:12},status:{app:'claude-code',state}};
    if(args[0]==='send'){sends++;if(record)await appendFile(path,lines([{...claude('user','new'+sends,record),timestamp:new Date().toISOString()}]));return {started:true};}
    throw Error('unexpected call');
  },resolve:async()=>ref,sendClaimsDir:join(dir,'send-claims')});
  const binding=(await c.inspect('t1')).native.binding;
  assert.equal((await c.send('t1',binding,'same text',{requestId:'old-not-proof'})).native_delivery,'unconfirmed');
  record='prefix exact suffix';
  assert.equal((await c.send('t1',binding,'exact',{requestId:'substring'})).native_delivery,'unconfirmed');
  record='exact';
  const sent=await c.send('t1',binding,'exact',{requestId:'exact'});
  assert.equal(sent.delivery_stage,'accepted');
  state='working';
  const duplicate=await c.send('t1',binding,'exact',{requestId:'exact'});
  assert.equal(duplicate.submission,'already_sent');assert.equal(duplicate.native_delivery,'confirmed');assert.equal(sends,3);
  await assert.rejects(c.send('t1',binding,'other',{requestId:'exact'}),isCode('changed'));
  state='idle';
  const again=await c.send('t1',binding,'exact',{requestId:'deliberate-repeat'});
  assert.equal(again.delivery_stage,'accepted');assert.equal(sends,4);
  const fromNewProcess=new HerdrClient({hc:async()=>{throw Error('lookup must not touch HC');},sendClaimsDir:join(dir,'send-claims')});
  const lookup=await fromNewProcess.sendReceipt('t1',binding,'exact');
  assert.deepEqual(lookup,{terminal:'t1',binding,request_id:'exact',delivery_stage:'accepted'});
  assert.equal((await fromNewProcess.sendReceipt('t1',binding,'old-not-proof')).delivery_stage,'unknown');
  assert.equal(await fromNewProcess.sendReceipt('t1',binding,'missing'),null);
  assert.equal(await fromNewProcess.sendReceipt('t2',binding,'exact'),null);
  assert.equal(await fromNewProcess.sendReceipt('t1','f'.repeat(64),'exact'),null);
  assert.equal(sends,4);
  const auto=await c.send('t1',binding,'exact');
  assert.equal((await fromNewProcess.sendReceipt('t1',binding,auto.request_id)).delivery_stage,'accepted');
  assert.equal(sends,5);

});

test('remote send lookup is read-only, scopes the receipt, and rejects mismatches', async ()=>{
  const binding='1'.repeat(64);
  let stage='queued', request='from-caller', calls=0;
  const client=new HerdrClient({hc:async args=>{
    assert.deepEqual(args,['exec','--json','--timeout','90','--on','lab','--','herdr-tools','send-receipt','t1','--binding='+binding,'--request=from-caller']);
    calls++;
    return {code:0,stdout:Buffer.from(JSON.stringify({protocol:1,ok:true,result:{receipt:{terminal:'t1',binding,request_id:request,delivery_stage:stage,raw:'not part of the receipt'}}})).toString('base64')};
  }});
  const receipt=await client.sendReceipt('lab/t1',binding,'from-caller');
  assert.deepEqual(receipt,{terminal:'lab/t1',binding,request_id:'from-caller',delivery_stage:'queued'});
  request='other';
  await assert.rejects(client.sendReceipt('lab/t1',binding,'from-caller'),isCode('unavailable'));
  request='from-caller';stage='done';
  await assert.rejects(client.sendReceipt('lab/t1',binding,'from-caller'),isCode('unavailable'));
  assert.equal(calls,3);
});

test('send wait recovers a late exact input across client restart without redispatch',async t=>{
  const {dir,path,ref}=await fixture(t);
  const message='late unique dogfood marker';
  await writeFile(path,lines([claude('user','before','old text')]));
  let sends=0;
  const hc=async args=>{
    if(args[0]==='server')return {core:{id:'c'}};
    if(args[0]==='get')return {state:'live',reported:true,created_ms:1,pid:11,foreground:{pid:12},status:{app:'claude-code',state:'idle'}};
    if(args[0]==='send'){sends++;throw Error('caller lost response');}
    throw Error('unexpected call');
  };
  const options={hc,resolve:async()=>ref,sendClaimsDir:join(dir,'send-claims')};
  const c=new HerdrClient(options), binding=(await c.inspect('t1')).native.binding;
  const original=await c.send('t1',binding,message,{requestId:'late'});
  assert.equal(original.delivery_stage,'unknown');
  await appendFile(path,lines([claude('user','late-unrelated','prefix '+message)]));
  const fresh=new HerdrClient(options);
  assert.equal((await fresh.sendWait('t1',binding,'late')).state,'unproven');
  await appendFile(path,lines([claude('user','late-original',message)]));
  const result=await fresh.sendWait('t1',binding,'late');
  assert.deepEqual(result,{terminal:'t1',binding,request_id:'late',delivery_stage:'unknown',state:'unproven',observed_stage:'accepted'});
  assert.equal(sends,1);
  const retry=await fresh.send('t1',binding,message,{requestId:'late'});
  assert.equal(retry.duplicate,true);assert.equal(sends,1);
  assert.equal(await fresh.sendWait('t2',binding,'late'),null);
  await writeFile(path,lines([claude('user','replacement',message)]));
  assert.equal((await fresh.sendWait('t1',binding,'late')).state,'unproven');
  assert.equal(sends,1);
});

test('in-flight dispatch checkpoint can be read before the original caller finishes',async t=>{
  const {dir,path,ref}=await fixture(t);
  await writeFile(path,lines([claude('user','before','old text')]));
  let markBegin,release,sends=0;
  const begun=new Promise(r=>{markBegin=r;});
  const held=new Promise(r=>{release=r;});
  const message='checkpoint accepted before return';
  const scope={hc:async args=>{
    if(args[0]==='server')return {core:{id:'c'}};
    if(args[0]==='get')return {state:'live',reported:true,created_ms:1,pid:11,foreground:{pid:12},status:{app:'claude-code',state:'idle'}};
    if(args[0]==='send'){
      sends++;await appendFile(path,lines([claude('user','actual',message)]));
      markBegin();await held;throw Error('lost original caller reply');
    }
    throw Error('unexpected call');
  },resolve:async()=>ref,sendClaimsDir:join(dir,'send-claims')};
  const first=new HerdrClient(scope), binding=(await first.inspect('t1')).native.binding;
  const pending=first.send('t1',binding,message,{requestId:'checkpoint'});
  try{
    await begun;
    const restarted=new HerdrClient(scope);
    assert.equal((await restarted.sendReceipt('t1',binding,'checkpoint')).delivery_stage,'unknown');
    const lookup=await restarted.sendWait('t1',binding,'checkpoint');
    assert.equal(lookup.state,'unproven');assert.equal(lookup.observed_stage,'accepted');
    assert.equal(sends,1);
  }finally{release();await pending;}
});


test('one late native event cannot settle two different same-text send IDs',async t=>{
  const {dir,path,ref}=await fixture(t);
  const message='same message independent IDs';
  await writeFile(path,lines([claude('user','before','old text')]));
  let sends=0;
  const c=new HerdrClient({hc:async args=>{
    if(args[0]==='server')return {core:{id:'c'}};
    if(args[0]==='get')return {state:'live',reported:true,created_ms:1,pid:11,foreground:{pid:12},status:{app:'claude-code',state:'idle'}};
    if(args[0]==='send'){sends++;throw Error('transport unknown');}
    throw Error('unexpected call');
  },resolve:async()=>ref,sendClaimsDir:join(dir,'send-claims')});
  const binding=(await c.inspect('t1')).native.binding;
  for(const requestId of ['one','two'])
    assert.equal((await c.send('t1',binding,message,{requestId})).delivery_stage,'unknown');
  await appendFile(path,lines([claude('user','only-once',message)]));
  for(const id of ['one','two']){
    const result=await c.sendWait('t1',binding,id);
    assert.equal(result.observed_stage,'accepted');assert.equal(result.state,'unproven');
  }
  assert.equal(sends,2);
});

test('recoverable send settles a lost response only with its own wire correlation',async t=>{
  const {dir,path,ref}=await fixture(t);
  await writeFile(path,lines([claude('user','before','prior message')]));
  let wire,sends=0,release,started;
  const held=new Promise(r=>{release=r;}), ready=new Promise(r=>{started=r;});
  const options={resolve:async()=>ref,sendClaimsDir:join(dir,'claims'),hc:async args=>{
    if(args[0]==='server')return {core:{id:'c'}};
    if(args[0]==='get')return {state:'live',reported:true,created_ms:1,pid:11,foreground:{pid:12},status:{app:'claude-code',state:'idle'}};
    if(args[0]==='send'){wire=args.at(-1);sends++;started();await held;throw Error('lost response');}
    throw Error('unexpected call');
  }};
  const first=new HerdrClient(options),binding=(await first.inspect('t1')).native.binding;
  await assert.rejects(first.send('t1',binding,'/help',{requestId:'slash',recoverable:true}),isCode('invalid'));
  const pending=first.send('t1',binding,'ordinary text',{requestId:'opaque',recoverable:true});
  try {
    await ready;
    assert.match(wire,/^ordinary text\n\n\[Herdr delivery: [0-9a-f-]+\]$/);
    await appendFile(path,lines([claude('user','wrong','ordinary text')]));
    const fresh=new HerdrClient(options);
    assert.equal((await fresh.sendWait('t1',binding,'opaque')).state,'unproven');
    await appendFile(path,lines([claude('user','right',wire)]));
    assert.equal((await fresh.sendWait('t1',binding,'opaque')).state,'accepted');
    assert.equal((await fresh.sendReceipt('t1',binding,'opaque')).delivery_stage,'accepted');
    assert.equal(sends,1);
  }finally{release();await pending;}
  assert.equal((await first.send('t1',binding,'ordinary text',{requestId:'opaque',recoverable:true})).duplicate,true);
  assert.equal(sends,1);
});

for(const mode of ['settles','incomplete','rebound']){
  test('recoverable send fences partial native tail: '+mode,async t=>{
    const {dir,path,ref}=await fixture(t);
    const prior=lines([claude('user','before','prior')]);
    const partial=lines([claude('user','previous','in flight')]).trimEnd();
    await writeFile(path,prior);
    let gets=0,armed=false,sends=0;
    const c=new HerdrClient({resolve:async()=>ref,sendClaimsDir:join(dir,'claims'),hc:async args=>{
      if(args[0]==='server')return {core:{id:'core'}};
      if(args[0]==='get'){
        if(armed&&++gets===3&&mode==='settles')await appendFile(path,'\n');
        return {state:'live',reported:true,created_ms:armed&&gets>=3&&mode==='rebound'?2:1,pid:11,foreground:{pid:12},status:{app:'claude-code',state:'idle'}};
      }
      if(args[0]==='send'){
        sends++;await appendFile(path,lines([claude('user','sent',args.at(-1))]));return {};
      }
      throw Error('unexpected call');
    }});
    const binding=(await c.inspect('t1')).native.binding;
    await appendFile(path,partial);
    armed=true;
    const opts={requestId:'partial-tail',recoverable:true};
    if(mode!=='settles'){
      await assert.rejects(c.send('t1',binding,'ordinary text',opts),isCode(mode==='rebound'?'changed':'not_dispatched'));
      assert.equal(sends,0);
      assert.equal(await c.sendReceipt('t1',binding,opts.requestId),null);
      if(mode==='rebound')return;
      await appendFile(path,'\n');
    }
    const result=await c.send('t1',binding,'ordinary text',opts);
    assert.equal(result.delivery_stage,'accepted');
    assert.equal((await c.send('t1',binding,'ordinary text',opts)).duplicate,true);
    assert.equal(sends,1);
  });
}
