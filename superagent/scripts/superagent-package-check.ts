import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const root = new URL('..', import.meta.url).pathname;
const dir = mkdtempSync(join(tmpdir(), 'superagent-package-'));
const run = (command: string, args: string[], cwd = dir) =>
  execFileSync(command, args, { cwd, encoding: 'utf8', stdio: 'pipe' });

try {
  run('npm', ['run', 'build'], root);
  const packed = JSON.parse(run('npm', ['pack', '--json', '--pack-destination', dir], root)) as Array<{ filename: string }>;
  const tarball = join(dir, packed[0]!.filename);
  writeFileSync(join(dir, 'package.json'), JSON.stringify({ name: 'consumer', private: true, type: 'module' }));
  run('npm', ['install', '--no-audit', '--no-fund', '--ignore-scripts', tarball]);
  const probe = join(dir, 'probe.mjs');
  writeFileSync(probe, `
    import assert from 'node:assert/strict';
    const core = await import('@superagent/core');
    assert.equal(typeof core.SuperAgent, 'function');
    const sqlite = await import('@superagent/core/adapters/sqlite');
    assert.equal(typeof sqlite.SqliteDocumentStore, 'function');
    const native = await import('@superagent/core/adapters/native-interaction');
    assert.equal(typeof native.nativeDecisionExecutor, 'function');
    const testing = await import('@superagent/core/testing');
    assert.equal(typeof testing.MemoryDocumentStore, 'function');
    await assert.rejects(import('@superagent/core/dist/memory.js'), { code: 'ERR_PACKAGE_PATH_NOT_EXPORTED' });
    console.log('public entries load; deep import is blocked');
  `);
  console.log(run(process.execPath, [probe]).trim());
} finally {
  rmSync(dir, { recursive: true, force: true });
}
