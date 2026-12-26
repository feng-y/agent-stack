import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { test } from 'node:test';
import { PeerCatalog } from '../dist/peers.js';
import { reconnectPeer, updatePeer } from '../dist/update-peer.js';

const OLD = { key: 'dev', label: 'Dev', ssh: 'dev-ssh', node: 'a'.repeat(32), cli: '/old/bin/hoopoe-core' };
const NEW = { node: 'b'.repeat(32), cli: '/home/me/.local/bin/hoopoe-core' };
const same = { state: 'found', node: OLD.node, cli: OLD.cli }, other = { state: 'found', ...NEW };

/** A machine: what `command -v hoopoe-core` answers before and after a command, and the version of each installed Core. */
async function machine({ found, after = found, versions, code = 0, text = '', installs = {} }, use) {
  const dir = await mkdtemp(join(tmpdir(), 'hoopoe-update-'));
  try {
    const catalog = new PeerCatalog(join(dir, 'peers.json')), commands = [], own = { ...versions };
    await catalog.update(() => [OLD]);
    await use(catalog, { probe: async () => commands.length ? after : found, version: async p => own[p.cli],
      run: async (_ssh, command) => { commands.push(command); Object.assign(own, installs); return { code, text }; } }, commands);
  } finally { await rm(dir, { recursive: true, force: true }); }
}

test('a Core that can update itself is asked to', () => machine({ found: same, versions: { [OLD.cli]: 'v0.2.3' }, installs: { [OLD.cli]: 'v0.2.9' } }, async (catalog, on, commands) => {
  assert.equal((await updatePeer(catalog, 'dev', 'v0.2.9', on)).ok, true);
  assert.deepEqual(commands, [`exec "\${SHELL:-sh}" -lc 'exec /old/bin/hoopoe-core update --yes --version v0.2.9'`]);
}));

test('one from before `update` gets the installer of that version, and the workspace follows its new path', () => machine(
  { found: { state: 'missing' }, after: { ...same, cli: NEW.cli }, versions: { [OLD.cli]: '0.1.0rc8' }, installs: { [NEW.cli]: 'v0.2.9' } }, async (catalog, on, commands) => {
    assert.equal((await updatePeer(catalog, 'dev', 'v0.2.9', on)).ok, true);
    const from = 'https://github.com/feng-y/agent-stack/releases/download/v0.2.9';
    assert.deepEqual(commands, [`exec "\${SHELL:-sh}" -lc 'curl -fsSL --connect-timeout 20 ${from}/install.sh | HOOPOE_RELEASE_URL=${from} sh'`]);
    assert.deepEqual(await catalog.list(), [{ ...OLD, cli: NEW.cli }]);
  }));

test('a machine has one Hoopoe: the workspace goes to the one its command starts, and nothing is installed', () => machine(
  { found: other, versions: { [OLD.cli]: '0.1.0rc8', [NEW.cli]: 'v0.2.10' } }, async (catalog, on, commands) => {
    assert.deepEqual(await updatePeer(catalog, 'dev', 'v0.2.9', on), { ok: true, text: '', moved: true });
    assert.deepEqual(commands, []);
    assert.deepEqual(await catalog.list(), [{ ...OLD, ...NEW }]);
    assert.deepEqual(await reconnectPeer(catalog, 'dev', on), { ok: true, text: '' });
  }));

test('that one is updated too when it is behind', () => machine(
  { found: other, versions: { [NEW.cli]: 'v0.2.3' }, installs: { [NEW.cli]: 'v0.2.10' } }, async (catalog, on, commands) => {
    assert.equal((await updatePeer(catalog, 'dev', 'v0.2.10', on)).moved, true);
    assert.deepEqual(commands, [`exec "\${SHELL:-sh}" -lc 'exec ${NEW.cli} update --yes --version v0.2.10'`]);
  }));

test('a Hoopoe that is no longer at the saved place is found again', () => machine(
  { found: other, versions: { [NEW.cli]: 'v0.2.9' } }, async (catalog, on) => {
    assert.deepEqual(await reconnectPeer(catalog, 'dev', on), { ok: true, text: '', moved: true });
    assert.deepEqual(await catalog.list(), [{ ...OLD, ...NEW }]);
  }));

test('a failed install says why and leaves the workspace as it was', () => machine(
  { found: same, versions: { [OLD.cli]: '0.1.0rc8' }, code: 1, text: '需要 Python 3.10 以上' }, async (catalog, on) => {
    assert.deepEqual(await updatePeer(catalog, 'dev', 'v0.2.9', on), { ok: false, text: '需要 Python 3.10 以上' });
    assert.deepEqual(await catalog.list(), [OLD]);
  }));

test('a machine that cannot be reached, a Core that does not answer and one already listed change nothing', () => machine(
  { found: { state: 'unreachable' }, versions: { [OLD.cli]: '0.1.0rc8' } }, async (catalog, on, commands) => {
    assert.match((await updatePeer(catalog, 'dev', 'v0.2.9', on)).text, /连接不上/);
    assert.match((await reconnectPeer(catalog, 'dev', on)).text, /连接不上/);
    const there = { ...on, probe: async () => other };
    assert.match((await reconnectPeer(catalog, 'dev', there)).text, /没有正常应答/);
    await catalog.update(all => [...all, { ...OLD, ...NEW, key: 'new', label: 'New one' }]);
    assert.match((await reconnectPeer(catalog, 'dev', there)).text, /New one/);
    assert.deepEqual([commands, (await catalog.list())[0]], [[], OLD]);
  }));
