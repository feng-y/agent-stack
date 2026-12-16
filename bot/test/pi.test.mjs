import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { PiBotRuntime } from '../dist/pi.js';

test('Pi checks native session and accepted, settled result; resumes only in its own workspace', async t => {
  const root = await mkdtemp(join(tmpdir(), 'bot-pi-rpc-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const command = join(root, 'pi-fixture');
  await writeFile(command, '#!' + process.execPath + '\n' + String.raw`
const { join, basename } = require('node:path');
const fs = require('node:fs');
const rl = require('node:readline').createInterface({ input: process.stdin });
const args = process.argv.slice(2);
const get = key => args[args.indexOf(key) + 1];
if (['--no-tools','--no-extensions','--no-mcp','--no-skills','--no-context-files','--no-approve'].some(x => !args.includes(x))) process.exit(1);
const dir = get('--session-dir');
const resume = args.includes('--session');
const thread = resume ? basename(get('--session')).slice(-42,-6) : get('--session-id');
const file = resume ? get('--session') : join(dir, 'fixture_' + thread + '.jsonl');
const emit = x => console.log(JSON.stringify(x));
rl.on('line', line => {
  const row = JSON.parse(line);
  if (row.type === 'get_state') emit({ type:'response', id:row.id, command:row.type, success:true, data:{sessionId:thread,sessionFile:file,isStreaming:false} });
  if (row.type !== 'prompt') return;
  if (row.message.includes('QUEUED')) { emit({ type:'response', id:row.id, command:row.type, success:true, data:{disposition:'queued'} }); return; }
  if (resume && fs.readFileSync(file, 'utf8') !== 'first\n') process.exit(2);
  fs.appendFileSync(file, resume ? 'resumed\n' : 'first\n');
  emit({ type:'response', id:row.id, command:row.type, success:true, data:{disposition:'started'} });
  emit({ type:'agent_end', messages:[{ role:'assistant', stopReason:'stop', content:[{type:'text', text:JSON.stringify({kind:resume?'reply':'ask',text:resume?'same session':'question'})}] }] });
  emit({ type:'agent_settled' });
});
`, { mode: 0o700 });
  const turn = { bot: {agent:'pi'}, key:'a'.repeat(64), instructions:'role', data:'action', signal:new AbortController().signal };
  const first = await new PiBotRuntime(root, command).turn(turn);
  assert.equal(first.kind, 'ask');
  const resumed = await new PiBotRuntime(root, command).turn({...turn,thread:first.thread});
  assert.deepEqual(resumed, {kind:'reply',thread:first.thread,text:'same session'});
  await assert.rejects(new PiBotRuntime(root, command).turn({...turn,key:'b'.repeat(64),thread:first.thread}), /resume_session_missing/);
  await assert.rejects(new PiBotRuntime(root, command).turn({...turn,data:'QUEUED'}), /turn_unconfirmed/);
  await assert.rejects(new PiBotRuntime(root, command).turn({...turn,mcpBindings:[{}]}), /native_mcp_unavailable/);
  await assert.rejects(new PiBotRuntime(root, command).turn({...turn,skillSnapshot:{}}), /native_skills_unavailable/);
});
