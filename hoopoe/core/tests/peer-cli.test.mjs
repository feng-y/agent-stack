import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

const run = (...args) => spawnSync(process.execPath, [fileURLToPath(new URL('../dist/peer-cli.js', import.meta.url)), ...args], { encoding: 'utf8', env: { ...process.env, HOOPOE_PEERS: '/nonexistent/peers.json' } });

test('a person sees everyday commands, not the ones programs use', () => {
  const { stdout, status } = run('--help');
  assert.equal(status, 0); assert.match(stdout, /hoopoe-core open +打开网页/); assert.doesNotMatch(stdout, /probe|ssh-hosts|call/);
  assert.match(run('help', '--full').stdout, /hoopoe-core open[\s\S]*hoopoe-core probe/);
  const wrong = run('nonsense'); assert.equal(wrong.status, 1); assert.match(wrong.stderr, /没有这个命令.*nonsense[\s\S]*hoopoe-core status/); assert.equal(wrong.stdout, '');
});
