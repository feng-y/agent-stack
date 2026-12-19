import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { test } from 'node:test';
import { callPeer, parsePeer, PeerCatalog } from '../dist/peers.js';
const peer = { key: 'pod', label: 'Pod', ssh: 'pod', node: 'a'.repeat(32), cli: '/home/test/bin/hoopoe-core' };
const respond = (request, change = {}) => JSON.stringify({ ...JSON.parse(request), status: 200, data: { ok: true }, ...change });

test('SSH aliases and paths do not accept shell syntax or option-looking aliases', () => {
  for (const patch of [{ ssh: '-oProxyCommand=x' }, { cli: '/tmp/x;id/hoopoe-core' }, { key: 'local' }])
    assert.throws(() => parsePeer({ ...peer, ...patch }));
  assert.deepEqual(parsePeer(peer), peer);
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
