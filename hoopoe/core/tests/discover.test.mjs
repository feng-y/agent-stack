import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { chmod, mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { test } from 'node:test';
import { probe, sshHosts } from '../dist/discover.js';

async function folder(run) {
  const dir = await mkdtemp(join(tmpdir(), 'hoopoe-discover-'));
  try { await run(dir); } finally { await rm(dir, { recursive: true, force: true }); }
}

test('hosts are the concrete aliases of the SSH config and its includes', () => folder(async dir => {
  await mkdir(join(dir, 'conf.d'));
  await writeFile(join(dir, 'config'), [
    'Include conf.d/*.conf config', '# Host commented', 'Host dev "quoted" *.corp !no -oProxyCommand=x # trailing',
    '  HostName 10.0.0.1 # office', '  hostname 10.0.0.2', 'Host *', '  HostName 9.9.9.9', 'Host=equals', 'Host code', '  User git', 'Host dev',
    'Match host dev', '  HostName 8.8.8.8',
  ].join('\n'));
  await writeFile(join(dir, 'conf.d/a.conf'), 'Host included\n  User me\n');
  assert.deepEqual(sshHosts(join(dir, 'config')), [
    { ssh: 'included', host: 'included', user: 'me' }, { ssh: 'dev', host: '10.0.0.1' }, { ssh: 'quoted', host: '10.0.0.1' }, { ssh: 'equals', host: 'equals' }]);
  assert.deepEqual(sshHosts(join(dir, 'absent')), []);
}));

const answer = (over = {}) => async (_alias, _command, raw) => ({ code: 0, stderr: '',
  stdout: 'Welcome\n/home/me/.local/bin/hoopoe-core\n' + JSON.stringify({ v: 'hoopoe-core.v1', id: JSON.parse(raw).id, node: 'a'.repeat(32), status: 409, ...over }) + '\n' });
const failed = (code, stderr = '') => async () => ({ code, stdout: '', stderr });

test('a probe reports the identity the host returned, or why there is none', async () => {
  assert.deepEqual(await probe('dev', false, answer()), { state: 'found', node: 'a'.repeat(32), cli: '/home/me/.local/bin/hoopoe-core' });
  const states = async run => (await probe('dev', false, run)).state;
  assert.equal(await states(answer({ node: undefined, status: 503 })), 'uninitialized');
  assert.equal(await states(answer({ id: 'f'.repeat(32) })), 'unreadable');
  assert.equal(await states(answer({ v: 'other' })), 'unreadable');
  assert.equal(await states(failed(1)), 'unreadable');
  assert.equal(await states(failed(44)), 'missing');
  assert.equal(await states(failed(255, 'Host key verification failed.')), 'hostkey');
  assert.equal(await states(failed(255, 'me@dev: Permission denied (publickey).')), 'auth');
  assert.equal(await states(failed(255, 'Connection timed out')), 'unreachable');
  await assert.rejects(probe('-oProxyCommand=x', false, answer()));
});

test('the remote command finds the installed Core, and initializes it only when asked', () => folder(async dir => {
  await mkdir(join(dir, '.local/bin'), { recursive: true });
  const bin = name => join(dir, '.local/bin', name);
  const remote = (_alias, command, request) => new Promise(done => {
    const child = execFile('/bin/sh', ['-c', command], { env: { PATH: '/usr/bin:/bin', HOME: dir } },
      (error, stdout, stderr) => done({ code: error ? error.code : 0, stdout, stderr }));
    child.stdin.on('error', () => {});
    child.stdin.end(request);
  });
  assert.equal((await probe('dev', false, remote)).state, 'missing');
  await writeFile(bin('hoopoe-core'), `#!/bin/sh
[ "$1" = peer ] || exit 9
read -r line
if [ -f "$HOME/id" ]; then echo '{"v":"hoopoe-core.v1","id":"${'0'.repeat(32)}","node":"${'b'.repeat(32)}","status":409}'
else echo '{"v":"hoopoe-core.v1","id":"${'0'.repeat(32)}","status":503}'; fi
`);
  await writeFile(bin('hoopoe-cli'), '#!/bin/sh\n[ "$1" = core-peer-id ] && touch "$HOME/id" && echo id\n');
  await chmod(bin('hoopoe-core'), 0o700); await chmod(bin('hoopoe-cli'), 0o700);
  assert.equal((await probe('dev', false, remote)).state, 'uninitialized');
  assert.equal((await probe('dev', false, remote)).state, 'uninitialized');
  assert.deepEqual(await probe('dev', true, remote), { state: 'found', node: 'b'.repeat(32), cli: bin('hoopoe-core') });
}));
