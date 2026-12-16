import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdir, readFile, realpath, writeFile } from 'node:fs/promises';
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
  const markdown = '---\nname: runner\ndescription: Test Skill\n---\nRead [reference](../../docs/harness/runtime.md).\n';
  await writeFile(join(repo, 'skills', 'runner', 'SKILL.md'), markdown);
  const reference = join(repo, 'docs', 'harness', 'runtime.md');
  await writeFile(reference, 'pinned text\n');
  const git = async (...args) => (await exec('git', ['-C', repo, '-c', 'user.name=Fixture', '-c',
    'user.email=fixture@example.com', ...args])).stdout.trim();
  await git('init', '-q');
  await git('add', 'skills', 'docs');
  await git('commit', '-qm', 'fixture');
  const sha = await git('rev-parse', 'HEAD');
  await writeFile(reference, 'uncommitted edit\n');
  await assert.rejects(readSkillSnapshot(repo, 'HEAD', ['runner']), /invalid_skill_binding/);
  await assert.rejects(readSkillSnapshot(repo, sha, ['runner']), /skill_reference_missing/);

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
  await host.bindSkills(id, repo, sha, ['docs/harness']);
  const snapshot = (await host.installed(id)).bundle.skillSnapshot;
  const workspace = join(root, 'work');
  await mkdir(workspace);
  await stageCodexSkills(workspace, snapshot);
  await stageCodexSkills(workspace, snapshot);
  assert.equal(await realpath(join(workspace, '.agents/skills/runner/SKILL.md')),
    await realpath(join(workspace, 'skills/runner/SKILL.md')));
  const relativeThroughNativeRoot = join(workspace, '.agents/skills/runner') + '/../../docs/harness/runtime.md';
  assert.equal(await readFile(relativeThroughNativeRoot, 'utf8'), 'pinned text\n');

  const incapable = new BotHost(store, { check() {}, async turn() { throw new Error('unexpected turn'); } });
  await assert.rejects(incapable.setPaused(id, false), /bot_dependencies_missing/);
  await host.setPaused(id, false);
  await host.submit(id, 'work', 'event', 'read the pinned reference');
  await host.drain(id, 'work');
  assert.deepEqual((await host.status(id, 'work', 'event')).discoveredSkills, ['runner']);
  assert.equal(called, 1);
});
