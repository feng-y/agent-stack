import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdir, mkdtemp, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

test('the skill catalog reads bounded Runtime-specific metadata in the owning task scope', async t => {
  const root = await mkdtemp(join(tmpdir(), 'hoopoe-skill-catalog-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const home = join(root, 'home');
  const project = join(root, 'project');
  const cwd = join(project, 'subdir');
  const claudeConfig = join(home, 'claude-config');
  const isolatedHome = join(root, 'isolated');
  await mkdir(cwd, { recursive: true });
  await mkdir(join(project, '.git'));
  async function skill(prefix, folder, description, extra = '') {
    const path = join(prefix, folder, 'SKILL.md');
    await mkdir(dirname(path), { recursive: true });
    await writeFile(path, `---\nname: ${folder}\ndescription: ${description}\n${extra}---\nTOKEN_FROM_BODY\n`);
  }
  await skill(join(project, '.agents/skills'), 'review', '>\n  Review a change.\n  Check its tests.');
  await skill(join(home, '.agents/skills'), 'review', 'Duplicate');
  await skill(join(home, '.codex/skills'), 'personal', '"Private /absolute/path ghp_abcdefghijklmnopqrstuv"');
  await skill(join(home, '.agents/skills'), 'shared', 'Shared via symlink');
  await skill(join(claudeConfig, 'skills'), 'claude-only', 'Claude project');
  await skill(join(claudeConfig, 'skills'), 'hidden', 'Hidden', 'user-invocable: false # not a command\n');
  await skill(join(claudeConfig, 'skills'), 'ghp_abcdefghijklmnopqrstuv', 'Credential as name');
  await skill(join(claudeConfig, 'skills'), 'credential-description',
    'Bearer opaque-auth https://user:private@example.test/path https://example.test/?session_token=signed "password": "quoted secret"');
  await skill(join(isolatedHome, 'skills'), 'isolated-only', 'Magpie Skill');
  await symlink(join(home, '.agents/skills/shared'), join(isolatedHome, 'skills/shared'));
  await symlink(join(home, '.agents/skills/shared'), join(claudeConfig, 'skills/shared'));
  await skill(join(root, 'unrelated'), 'escape', 'Unrelated symlink destination');
  await symlink(join(root, 'unrelated/escape'), join(project, '.agents/skills/escape'));
  const fileLink = join(project, '.agents/skills/file-link');
  await mkdir(fileLink);
  await symlink(join(root, 'unrelated/escape/SKILL.md'), join(fileLink, 'SKILL.md'));
  const run = (kind, isolated = '') => {
    const child = spawnSync(process.execPath, [fileURLToPath(new URL('../dist/peer-cli.js', import.meta.url)), 'skill-catalog', kind], {
      encoding: 'utf8', input: JSON.stringify({ cwd, project, isolatedHome: isolated }),
      env: { ...process.env, HOME: home, CODEX_HOME: join(home, '.codex'), CLAUDE_CONFIG_DIR: claudeConfig },
    });
    assert.equal(child.status, 0, child.stderr);
    assert.doesNotMatch(child.stdout, /TOKEN_FROM_BODY|\/absolute\/path|ghp_|Unrelated|opaque-auth|private@|signed|quoted secret/);
    return JSON.parse(child.stdout);
  };
  assert.deepEqual(run('codex'), { skills: [
    { name: 'personal', description: 'Private … …' },
    { name: 'review', description: 'Review a change. Check its tests.' },
    { name: 'shared', description: 'Shared via symlink' },
  ] });
  assert.deepEqual(run('claude-code'), { skills: [
    { name: 'claude-only', description: 'Claude project' },
    { name: 'credential-description', description: '… … … …' },
    { name: 'shared', description: 'Shared via symlink' },
  ] });
  assert.deepEqual(run('codex', isolatedHome), { skills: [
    { name: 'isolated-only', description: 'Magpie Skill' },
    { name: 'review', description: 'Review a change. Check its tests.' },
  ] });
  assert.deepEqual(run('claude-code', isolatedHome), { skills: [
    { name: 'isolated-only', description: 'Magpie Skill' },
  ] });
});
