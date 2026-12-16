import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { test } from 'node:test';
import { promisify } from 'node:util';
import { fixture } from './fixture.mjs';

const exec = promisify(execFile);

test('paired Orca Home and full record: only explicit launch choices cross the subprocess boundary', async t => {
  const { root, state, home, record, value } = await fixture(t);
  const model = 'fixture-model-explicit';
  const effort = 'high';
  const receipt = join(root, 'launches.jsonl');
  const shim = join(root, 'codex-shim');
  await writeFile(shim, '#!' + process.execPath + '\n' +
    "const fs = require('node:fs');\n" +
    "if (process.argv[2] === 'mcp') { console.log('[]'); process.exit(0); }\n" +
    "fs.appendFileSync(process.env.BOT_TEST_LAUNCH_RECEIPT, JSON.stringify(process.argv.slice(2))+'\\n');\n" +
    "process.stdin.resume();process.stdin.on('end',()=>{\n" +
    "console.log(JSON.stringify({type:'thread.started',thread_id:'12345678-1234-1234-1234-123456789abc'}));\n" +
    "console.log(JSON.stringify({type:'item.completed',item:{type:'agent_message',text:JSON.stringify({kind:'reply',text:'shim result'})}}));\n" +
    "console.log(JSON.stringify({type:'turn.completed'}));});\n", { mode: 0o700 });
  const cli = async (...args) => JSON.parse((await exec(process.execPath,
    [new URL('../dist/cli.js', import.meta.url).pathname, state, ...args],
    { env: { ...process.env, BOT_CODEX_BIN: shim, BOT_TEST_LAUNCH_RECEIPT: receipt } })).stdout);

  const { id, name, agent, avatar, members } = value;
  const projected = join(home, 'bot.json');
  await writeFile(projected, JSON.stringify({ id, name, agent, avatar, members }));
  const fromHome = await cli('inspect', projected, home);
  assert.equal(fromHome.launchSelection, null);
  await cli('install', projected, home);
  const activated = await cli('enable', id);
  await cli('send', id, 'home-work', 'e1', 'show result');
  await cli('drain', id, 'home-work');
  assert.equal((await cli('status', id, 'home-work', 'e1')).reply.text, 'shim result');

  const full = { ...value, launch: { model, options: { effort } } };
  await writeFile(record, JSON.stringify(full));
  assert.deepEqual((await cli('inspect', record, home)).launchSelection, full.launch);
  const upgraded = await cli('install', record, home, activated.version);
  await cli('send', id, 'full-work', 'e1', 'show result');
  await cli('drain', id, 'full-work');
  assert.equal((await cli('status', id, 'full-work', 'e1')).reply.text, 'shim result');

  full.launch.options.fastMode = 'true';
  await writeFile(record, JSON.stringify(full));
  await cli('install', record, home, upgraded.version);
  await assert.rejects(cli('send', id, 'unsupported-work', 'e1', 'do not launch'), /bot_launch_option_unsupported:fastMode/);

  const argv = (await readFile(receipt, 'utf8')).trim().split('\n').map(line => JSON.parse(line));
  assert.equal(argv.length, 2);
  assert.ok(!argv[0].includes('--model'));
  assert.ok(!argv[0].some(arg => arg.startsWith('model_reasoning_effort=')));
  assert.deepEqual(argv[1].slice(argv[1].indexOf('--model'), argv[1].indexOf('--model') + 2), ['--model', model]);
  assert.ok(argv[1].includes('model_reasoning_effort=' + JSON.stringify(effort)));
});
