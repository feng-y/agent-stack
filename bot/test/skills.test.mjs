import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdir, readFile, realpath, symlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { promisify } from 'node:util';
import { test } from 'node:test';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { BotHost, readSkillSnapshot, stageCodexSkills, loadOrcaBundle } from '../dist/index.js';
import { fixture } from './fixture.mjs';

const exec = promisify(execFile);

test('explicit pinned Skill binding preserves relative docs and is consumed by only a native-capable Runtime', async t => {
  const { root, home } = await fixture(t);
  const record = join(home, 'template.json');
  await writeFile(record, JSON.stringify({ name: 'Skill Bot', purpose: 'Read a file',
    source: { url: 'https://example.com/bots/fixture' }, includePstack: false, skills: ['runner'], automations: [] }));
  const repo = join(root, 'source');
  await mkdir(join(repo, 'skills', 'runner'), { recursive: true });
  await mkdir(join(repo, 'docs', 'harness'), { recursive: true });
  await mkdir(join(repo, 'vendor', 'independent-package', 'guide'), { recursive: true });
  const vendored = join(repo, 'vendor','independent-package','guide','portable.md');
  await writeFile(vendored, 'pinned cross-package guide\n');
  await mkdir(join(repo, 'vendor', 'unsafe'));
  await writeFile(join(repo, 'vendor', 'unsafe', 'tool.sh'), 'not loaded');
  await symlink('/etc/passwd', join(repo, 'vendor', 'unsafe', 'link.md'));
  const markdown = '---\nname: runner\ndescription: Test Skill\n---\nRead [reference](../../docs/harness/runtime.md).\nRead [vendored guide](../../vendor/independent-package/guide/portable.md).\n';
  await writeFile(join(repo, 'skills', 'runner', 'SKILL.md'), markdown);
  const reference = join(repo, 'docs', 'harness', 'runtime.md');
  await writeFile(reference, 'pinned text\n');
  const git = async (...args) => (await exec('git', ['-C', repo, '-c', 'user.name=Fixture', '-c',
    'user.email=fixture@example.com', ...args])).stdout.trim();
  await git('init', '-q');
  await git('add', 'skills', 'docs', 'vendor');
  await git('commit', '-qm', 'fixture');
  const sha = await git('rev-parse', 'HEAD');
  await writeFile(reference, 'uncommitted edit\n');
  await assert.rejects(readSkillSnapshot(repo, 'HEAD', ['runner']), /invalid_skill_binding/);
  await assert.rejects(readSkillSnapshot(repo, sha, ['runner']), /skill_reference_missing/);
  await assert.rejects(readSkillSnapshot(repo, sha, ['runner'], ['docs/harness']), /skill_reference_missing:.*vendor/);
  await assert.rejects(readSkillSnapshot(repo, sha, ['runner'], ['vendor/no-such-package']), /skill_reference_selection_empty/);
  await assert.rejects(readSkillSnapshot(repo, sha, ['runner'], ['vendor/../docs/harness']), /invalid_skill_binding/);

  await assert.rejects(readSkillSnapshot(repo, sha, ['runner'], ['vendor/unsafe/tool.sh']), /unsupported_skill_asset/);
  await assert.rejects(readSkillSnapshot(repo, sha, ['runner'], ['vendor/unsafe/link.md']), /unsupported_skill_asset/);

  const store = new SqliteDocumentStore(join(root, 'skills.sqlite'));
  t.after(() => store.close());
  let called = 0;
  const runtime = { supportsNativeSkills: true, check() {}, async turn(input) {
    called++;
    assert.deepEqual(input.skillSnapshot.names, ['runner']);
    assert.equal(input.skillSnapshot.files['docs/harness/runtime.md'], 'pinned text\n');
    return { thread: 'thread-a', kind: 'reply', text: 'pinned text', discoveredSkills: ['runner'] };
  } };
  const host = new BotHost(store, runtime);
  const bundle = await loadOrcaBundle(record, home);
  const id = bundle.bot.id;
  await host.install(bundle);
  await assert.rejects(host.setPaused(id, false), /bot_dependencies_missing/);
  await host.bindSkills(id, repo, sha, ['docs/harness/runtime.md', 'vendor/independent-package/guide']);
  const snapshot = (await host.installed(id)).bundle.skillSnapshot;
  assert.equal(snapshot.files['vendor/independent-package/guide/portable.md'], 'pinned cross-package guide\n');
  const workspace = join(root, 'work');
  await mkdir(workspace);
  await stageCodexSkills(workspace, snapshot);
  await stageCodexSkills(workspace, snapshot);
  assert.equal(await realpath(join(workspace, '.agents/skills/runner/SKILL.md')),
    await realpath(join(workspace, 'skills/runner/SKILL.md')));
  assert.equal(await readFile(join(workspace,'.agents/skills/runner') + '/../../vendor/independent-package/guide/portable.md', 'utf8'),
    'pinned cross-package guide\n');
  const relativeThroughNativeRoot = join(workspace, '.agents/skills/runner') + '/../../docs/harness/runtime.md';
  assert.equal(await readFile(relativeThroughNativeRoot, 'utf8'), 'pinned text\n');

  const sourceBefore = await host.installed(id);
  const profile = await host.deriveReadOnly(id, 'read-only-derived', ['runner']);
  assert.equal(profile.profile.sourceVersion, sourceBefore.version);
  assert.equal((await host.readiness(profile.botId)).paused, true);
  assert.equal((await host.readiness(profile.botId)).canEnable, true);
  assert.deepEqual(await host.installed(id), sourceBefore);
  await assert.rejects(host.bindSkills(profile.botId, repo, sha), /bot_readonly_source_pinned/);
  await assert.rejects(host.deriveReadOnly(id, id, ['runner']), /invalid_bot_readonly_id/);
  await assert.rejects(host.deriveReadOnly(id, 'read-only-derived', ['not-bound']), /bot_readonly_skill_not_bound/);

  const incapable = new BotHost(store, { check() {}, async turn() { throw new Error('unexpected turn'); } });
  await assert.rejects(incapable.setPaused(id, false), /bot_dependencies_missing/);
  await host.setPaused(id, false);
  await host.submit(id, 'work', 'event', 'read the pinned reference');
  await host.drain(id, 'work');
  assert.deepEqual((await host.status(id, 'work', 'event')).discoveredSkills, ['runner']);
  assert.equal(called, 1);
});
