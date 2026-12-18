import assert from 'node:assert/strict';
import { execFile, spawn } from 'node:child_process';
import { mkdir, readFile, realpath, symlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { test } from 'node:test';
import { promisify } from 'node:util';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { BotHost, BotRuntimeRegistry, ClaudeBotRuntime, CodexBotRuntime, PiBotRuntime } from '../dist/index.js';
import { fixture } from './fixture.mjs';

const exec = promisify(execFile);
const cliPath = new URL('../dist/cli.js', import.meta.url).pathname;
const thread = '12345678-1234-1234-1234-123456789abc';

async function repo(root) {
  const main = join(root, 'repo');
  await mkdir(main);
  const git = (...a) => exec('git', ['-C', main, '-c', 'user.email=t@t', '-c', 'user.name=t', ...a]);
  await git('init', '-q');
  await writeFile(join(main, 'a.txt'), 'a\n');
  await git('add', '.');
  await git('commit', '-qm', 'init');
  const linked = join(root, 'linked');
  await git('worktree', 'add', '-q', '-b', 'w', linked);
  await symlink(linked, join(root, 'alias'));
  return { main: await realpath(main), linked: await realpath(linked), alias: join(root, 'alias') };
}

// Records argv, cwd and prompt; `hang` blocks after the native session starts.
const codexShim = `#!${process.execPath}
const fs = require('node:fs');
if (process.argv[2] === 'mcp') { console.log('[]'); process.exit(0); }
const input = fs.readFileSync(0, 'utf8');
fs.appendFileSync(process.env.BOT_TEST_LOG, JSON.stringify({ argv: process.argv.slice(2), cwd: process.cwd(), input }) + '\\n');
console.log(JSON.stringify({ type: 'thread.started', thread_id: '${thread}' }));
if (input.includes('hang')) { fs.writeFileSync(process.env.BOT_TEST_LOG + '.started', ''); setInterval(() => {}, 1000); }
else {
  console.log(JSON.stringify({ type: 'item.completed', item: { type: 'agent_message', text: JSON.stringify({ kind: 'reply', text: 'worker done' }) } }));
  console.log(JSON.stringify({ type: 'turn.completed' }));
}
`;

const claudeShim = `#!${process.execPath}
const fs = require('node:fs');
const args = process.argv.slice(2);
if (args[0] === '--help') { console.log('--restricted --safe-mode --strict-mcp-config --session-id --resume --tools --json-schema --setting-sources --output-format'); process.exit(0); }
const arg = k => args[args.indexOf(k) + 1];
const id = args.includes('--resume') ? arg('--resume') : arg('--session-id');
fs.readFileSync(0, 'utf8');
fs.appendFileSync(process.env.BOT_TEST_LOG, JSON.stringify({ argv: args, cwd: process.cwd() }) + '\\n');
const tools = arg('--tools') ? arg('--tools').split(',') : [];
const emit = row => console.log(JSON.stringify({ session_id: id, ...row }));
emit({ type: 'system', subtype: 'init', tools: [...tools, 'StructuredOutput'], mcp_servers: [] });
emit({ type: 'assistant', message: { content: [{ type: 'tool_use', name: tools[0] ?? 'StructuredOutput' }] } });
emit({ type: 'result', subtype: 'success', is_error: false, permission_denials: [], structured_output: { kind: 'reply', text: 'claude worker done' } });
`;

test('writable Worker turns pin a checked worktree and the Bot version; read-only stays the default', async t => {
  const { root } = await fixture(t);
  const { main, linked, alias } = await repo(root);
  const log = join(root, 'native.jsonl');
  process.env.BOT_TEST_LOG = log;
  const codex = join(root, 'codex'), claude = join(root, 'claude');
  await writeFile(codex, codexShim, { mode: 0o700 });
  await writeFile(claude, claudeShim, { mode: 0o700 });
  const store = new SqliteDocumentStore(join(root, 'bot.sqlite'));
  t.after(() => store.close());
  const work = join(root, 'work');
  const host = new BotHost(store, new BotRuntimeRegistry({ codex: new CodexBotRuntime(work, codex),
    claude: new ClaudeBotRuntime(work, claude), pi: new PiBotRuntime(work, '/nonexistent/pi') }));
  const bot = { id: 'w-bot', name: 'W', folder: 'w-bot', agent: 'codex', avatar: null, paused: false,
    launch: { model: 'codex-model', options: { effort: 'high' } } };
  await host.install({ bot, files: { 'SOUL.md': 'Fix things.' }, review: [] });
  await host.install({ bot: { ...bot, id: 'pi-bot', folder: 'pi-bot', agent: 'pi', launch: undefined }, files: { 'SOUL.md': 'x' }, review: [] });

  await host.submit(bot.id, 'ro', 'e1', 'read only');
  await host.drain(bot.id, 'ro');
  for (const cwd of [main, alias, 'linked', join(linked, 'missing')]) {
    await assert.rejects(host.submit(bot.id, 'bad-' + cwd.length, 'e1', 'x', { cwd }), /bot_worktree_invalid/);
  }
  await assert.rejects(host.submit('pi-bot', 'pi', 'e1', 'x', { cwd: linked }), /bot_worker_runtime_unsupported:pi/);
  await host.submit(bot.id, 'cx', 'e1', 'fix it', { cwd: linked, model: 'ignored-workspace-model' });
  await assert.rejects(host.submit(bot.id, 'cx', 'e2', 'x', { cwd: linked }), /bot_worker_changed_for_work/);
  await host.drain(bot.id, 'cx');

  await assert.rejects(host.setLaunch(bot.id, { effort: 'enormous' }), /bot_launch_option_unsupported:effort/);
  await assert.rejects(host.setLaunch(bot.id, { agent: 'gemini' }), /bot_runtime_unsupported:gemini/);
  assert.equal((await host.setLaunch(bot.id, { agent: 'claude' })).launch, null, 'a launch belongs to its Runtime');
  assert.deepEqual((await host.setLaunch(bot.id, { effort: 'max' })).launch, { options: { effort: 'max' } });
  await host.submit(bot.id, 'cx', 'e3', 'again', { cwd: linked, model: 'ignored-workspace-model' });
  await host.drain(bot.id, 'cx');
  await host.submit(bot.id, 'cl', 'e1', 'fix it', { cwd: linked, model: 'workspace-model' });
  await host.drain(bot.id, 'cl');

  const [ro, cx, cx3, cl] = (await readFile(log, 'utf8')).trim().split('\n').map(line => JSON.parse(line));
  assert.deepEqual(ro.argv.slice(0, 5), ['-a', 'never', '-s', 'read-only', '-C']);
  assert.match(ro.input, /Do not run shell commands/);
  assert.notEqual(ro.cwd, linked);
  assert.deepEqual(cx.argv.slice(0, 6), ['-a', 'never', '-s', 'workspace-write', '-C', linked]);
  assert.equal(cx.cwd, linked);
  assert.match(cx.input, new RegExp('Worker in the Git worktree ' + linked));
  const after = (argv, flag) => argv[argv.indexOf(flag) + 1];
  assert.equal(after(cx.argv, '--model'), 'codex-model', "the Bot's own model wins over the Workspace model");
  assert.ok(cx.argv.includes('model_reasoning_effort="high"'));
  assert.equal(after(cx3.argv, '--model'), 'codex-model', 'work admitted before the switch keeps its Bot version');
  assert.equal(cl.cwd, linked);
  for (const [flag, value] of [['--tools', 'Read,Edit,Write,Bash,Glob,Grep'], ['--allowedTools', 'Read,Edit,Write,Bash,Glob,Grep'],
    ['--permission-mode', 'acceptEdits'], ['--model', 'workspace-model'], ['--effort', 'max']]) {
    assert.equal(after(cl.argv, flag), value, flag);
  }
  assert.ok(cl.argv.includes('--restricted'));
  const status = await host.status(bot.id, 'cl', 'e1');
  assert.equal(status.reply.text, 'claude worker done');
  assert.deepEqual([status.runtime, status.model, status.effort, status.worker.cwd], ['claude', 'workspace-model', 'max', linked]);
  assert.equal((await host.status(bot.id, 'cx', 'e3')).runtime, 'codex');
  assert.equal((await host.status(bot.id, 'ro', 'e1')).runtime, undefined);
});

test('a host killed mid-turn shows unknown, never resends, and resume continues the same native session', async t => {
  const { root } = await fixture(t);
  const { linked } = await repo(root);
  const log = join(root, 'native.jsonl');
  const codex = join(root, 'codex');
  await writeFile(codex, codexShim, { mode: 0o700 });
  const state = join(root, 'state');
  const env = { ...process.env, BOT_CODEX_BIN: codex, BOT_TEST_LOG: log };
  const cli = async (...args) => JSON.parse((await exec(process.execPath, [cliPath, state, ...args], { env })).stdout);
  const home = join(root, 'home');
  await writeFile(join(root, 'bot.json'), JSON.stringify({ id: 'crash-bot', name: 'C', folder: 'crash-bot',
    agent: 'codex', avatar: null, paused: false }));
  await cli('install', join(root, 'bot.json'), home);
  await cli('send', 'crash-bot', 'w', 'e1', 'please hang', '--cwd', linked);
  const host = spawn(process.execPath, [cliPath, state, 'drain', 'crash-bot', 'w'], { env, detached: true, stdio: 'ignore' });
  while (!(await readFile(log + '.started').then(() => true, () => false))) await new Promise(r => setTimeout(r, 50));
  process.kill(-host.pid, 'SIGKILL');
  await new Promise(r => host.once('exit', r));

  const unknown = await cli('status', 'crash-bot', 'w', 'e1');
  assert.equal(unknown.blocked, 'native_outcome_unknown');
  assert.equal(unknown.thread, thread);
  await cli('drain', 'crash-bot', 'w');
  assert.equal((await readFile(log, 'utf8')).trim().split('\n').length, 1, 'no blind resend');
  await assert.rejects(cli('resume', 'crash-bot', 'other', 'r1', 'x'), /bot_work_not_found|bot_resume_requires/);
  await cli('resume', 'crash-bot', 'w', 'r1', 'continue');
  assert.equal((await cli('resume', 'crash-bot', 'w', 'r1', 'continue')).duplicate, true);
  await cli('drain', 'crash-bot', 'w');
  assert.equal((await readFile(log, 'utf8')).trim().split('\n').length, 1, 'the dead host still holds its SuperAgent Run lease');
  // Run the next host after the dead host's 120 s SuperAgent lease, without waiting for it.
  const later = join(root, 'later.mjs');
  await writeFile(later, 'const now = Date.now; Date.now = () => now() + 180_000;\n');
  await exec(process.execPath, ['--import', later, cliPath, state, 'drain', 'crash-bot', 'w'], { env });
  const calls = (await readFile(log, 'utf8')).trim().split('\n').map(line => JSON.parse(line));
  assert.equal(calls.length, 2);
  assert.deepEqual(calls[1].argv.slice(calls[1].argv.indexOf('resume'), calls[1].argv.indexOf('resume') + 1), ['resume']);
  assert.equal(calls[1].argv.at(-2), thread);
  const done = await cli('status', 'crash-bot', 'w', 'r1');
  assert.equal(done.reply.text, 'worker done');
  assert.equal(done.thread, thread);
  assert.equal(done.blocked, undefined);
});
