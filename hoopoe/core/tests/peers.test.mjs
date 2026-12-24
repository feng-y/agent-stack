import assert from 'node:assert/strict';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { test } from 'node:test';
import { callPeer, parsePeer, PeerCatalog, sshArgs } from '../dist/peers.js';
const peer = { key: 'pod', label: 'Pod', ssh: 'pod', node: 'a'.repeat(32), cli: '/home/test/bin/hoopoe-core' };
const respond = (request, change = {}) => JSON.stringify({ ...JSON.parse(request), status: 200, data: { ok: true }, ...change });

test('SSH aliases and paths do not accept shell syntax or option-looking aliases', () => {
  for (const patch of [{ ssh: '-oProxyCommand=x' }, { ssh: '-x@pod' }, { ssh: 'me@-pod' }, { ssh: 'a@b@c' }, { key: 'me@pod' }, { cli: '/tmp/x;id/hoopoe-core' }, { key: 'local' }])
    assert.throws(() => parsePeer({ ...peer, ...patch }));
  assert.deepEqual(parsePeer(peer), peer);
  assert.equal(parsePeer({ ...peer, ssh: 'me@10.0.0.1' }).ssh, 'me@10.0.0.1');
});

test('request identity is pinned and bodies never turn into SSH arguments', async () => {
  const args = { body: 'body $(not code)', profile: 'profile', goal: 'main', messageId: '9'.repeat(32) };
  assert.deepEqual(await callPeer(peer, 'message', args, async (target, raw) => {
    assert.deepEqual(target, peer);
    assert.deepEqual(JSON.parse(raw).args, args);
    return respond(raw);
  }), { status: 200, data: { ok: true } });
  assert.equal((await callPeer(peer, 'goals', {}, async (_, raw) => respond(raw, { id: 'old' }))).status, 503);
  assert.equal((await callPeer(peer, 'message', args, async (_, raw) => respond(raw, { node: 'b'.repeat(32), status: 409 }))).status, 409);
  let calls = 0;
  assert.equal((await callPeer(peer, 'message', args, async () => { calls++; throw Error('ACK lost'); })).status, 502);
  assert.equal(calls, 1);
});

test('catalog changes do not change the stable routing key on rename', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'hoopoe-peer-test-'));
  try {
    const cat = new PeerCatalog(join(dir, 'peers.json'));
    assert.deepEqual(await cat.list(), []);
    await cat.update(() => [peer]);
    await assert.rejects(cat.update(rows => [...rows, { ...peer, key: 'duplicate' }]));
    await cat.update(rows => rows.map(p => ({ ...p, label: 'Renamed' })));
    assert.deepEqual(await cat.list(), [{ ...peer, label: 'Renamed' }]);
    await cat.update(() => []);
    assert.deepEqual(await cat.list(), []);
  } finally { await rm(dir, { recursive: true, force: true }); }
});

test('requests to one host share a connection, unless the user already set that up', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'hoopoe-ssh-'));
  const path = process.env.PATH;
  try {
    const ssh = answer => writeFile(join(dir, 'ssh'), `#!/bin/sh\n${answer}\n`, { mode: 0o700 });
    process.env.PATH = dir + ':' + path;
    await ssh("echo 'controlpath none'");
    const args = await sshArgs('pod', '/Users/me');
    assert.ok(args.includes('-oControlPath=/Users/me/.ssh/hoopoe-%C') && args.includes('-oControlMaster=auto'));
    assert.deepEqual(args.slice(-2), ['--', 'pod']);
    const shares = async home => (await sshArgs('pod', home)).some(a => a.startsWith('-oControl'));
    assert.equal(await shares('/home/' + 'x'.repeat(40)), false); // too long for a socket: ssh would refuse to connect at all
    await ssh("echo 'controlpath /home/me/.ssh/own'");
    assert.equal(await shares('/Users/me'), false);
    await ssh('exit 1');
    assert.equal(await shares('/Users/me'), false);
  } finally { process.env.PATH = path; await rm(dir, { recursive: true, force: true }); }
});
