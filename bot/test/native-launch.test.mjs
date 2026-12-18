import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { readFile, stat } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';
import { promisify } from 'node:util';
import { fixture } from './fixture.mjs';
import { editLaunch, nativeLaunch } from '../dist/index.js';

const exec = promisify(execFile);
const cli = fileURLToPath(new URL('../dist/cli.js', import.meta.url));
const sha = text => createHash('sha256').update(text).digest('hex');
const launch = async (state, ...args) => JSON.parse((await exec(process.execPath, [cli, state, 'launch', ...args])).stdout);

test('Claude Code loads every Bot file from a private file, and its argv carries only the path', async t => {
  const { home, record, state } = await fixture(t);
  const installed = JSON.parse((await exec(process.execPath, [cli, state, 'install', record, home])).stdout);
  const dir = join(state, 'instructions');
  const out = await launch(state, 'orca-id-stable', 'claude', dir);
  assert.equal(out.version, installed.version);
  assert.deepEqual([out.runtime, out.preference, out.instructions.omitted], ['claude', { runtime: 'codex', model: null, effort: null }, []]);
  const [flag, path] = out.instructionFlags;
  assert.deepEqual([flag, path], ['--append-system-prompt-file', join(dir, out.instructions.sha256 + '.md')]);
  assert.equal((await stat(path)).mode & 0o777, 0o600);
  const text = await readFile(path, 'utf8');
  assert.equal(sha(text), out.instructions.sha256);
  for (const name of ['SOUL.md', 'MEMORY.md', 'memory/extra.md']) {
    const body = await readFile(join(home, name), 'utf8');
    assert.equal(out.instructions.files[name], sha(body));
    assert.ok(text.includes(`<bot-file path="${name}">\n${body}\n</bot-file>`));
    assert.ok(!out.instructionFlags.join(' ').includes(body));
  }
  assert.ok(text.indexOf('path="SOUL.md"') < text.indexOf('path="MEMORY.md"'));
  await assert.rejects(exec(process.execPath, [cli, state, 'launch', 'missing-bot', 'claude', dir]), /bot_not_installed/);
  await assert.rejects(exec(process.execPath, [cli, state, 'launch', 'orca-id-stable', 'pi', dir]), /bot_runtime_unsupported:pi/);
  await assert.rejects(exec(process.execPath, [cli, state, 'launch', 'orca-id-stable']), /usage/);
});

test('Codex gets only the role on its command line and reports the notes it did not load', async t => {
  const { home, record, state } = await fixture(t);
  await exec(process.execPath, [cli, state, 'install', record, home]);
  const out = await launch(state, 'orca-id-stable', 'codex', join(state, 'unused'));
  const [flag, value] = out.instructionFlags;
  assert.equal(flag, '-c');
  const text = JSON.parse(value.slice('developer_instructions='.length));
  assert.equal(sha(text), out.instructions.sha256);
  assert.deepEqual(Object.keys(out.instructions.files), ['SOUL.md']);
  assert.deepEqual(out.instructions.omitted, ['MEMORY.md', 'memory/extra.md']);
  assert.ok(!text.includes(await readFile(join(home, 'MEMORY.md'), 'utf8')));
});

test('a paused Bot, or one that declares Skills or MCP, is refused, not loaded without them', async () => {
  const bundle = { bot: { id: 'b', name: 'B', folder: 'b', avatar: null, paused: false, agent: 'claude' }, files: { 'SOUL.md': 'role\n' }, review: [] };
  await assert.rejects(nativeLaunch({ version: 'v1', bundle: { ...bundle, bot: { ...bundle.bot, paused: true } } }, 'claude', '/nonexistent'), /bot_paused/);
  await assert.rejects(nativeLaunch({ version: 'v1', bundle: { ...bundle, skillSnapshot: { names: ['x'] } } }, 'claude', '/nonexistent'), /bot_native_dependencies_unsupported/);
  await assert.rejects(nativeLaunch({ version: 'v1', bundle: { ...bundle, dependencies: { required: [{ kind: 'mcp' }], inactiveAutomations: [] } } }, 'claude', '/nonexistent'), /bot_native_dependencies_unsupported/);
});

test('switching Runtime drops the launch that belonged to the old one', () => {
  const bot = { id: 'b', name: 'B', folder: 'b', avatar: null, paused: false, agent: 'claude', launch: { model: 'm', options: { effort: 'high' } } };
  assert.deepEqual(editLaunch(bot, { agent: 'codex' }).launch, undefined);
  assert.deepEqual(editLaunch(bot, { effort: 'low' }).launch, { model: 'm', options: { effort: 'low' } });
});
