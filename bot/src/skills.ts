import { execFile } from 'node:child_process';
import { lstat, mkdir, readFile, readlink, realpath, symlink, writeFile } from 'node:fs/promises';
import { dirname, isAbsolute, join, relative, resolve } from 'node:path';
import { promisify } from 'node:util';

export type SkillSnapshot = { revision: string; names: string[]; files: Record<string, string> };
const exec = promisify(execFile);
const slug = /^[a-z0-9][a-z0-9-]{0,99}$/;
const safeRel = (path: string) => path.split('/').every(part =>
  /^[a-zA-Z0-9][a-zA-Z0-9._-]*$/.test(part) && part.length <= 128);
const within = (root: string, path: string) => {
  const rel = relative(root, path);
  return rel !== '..' && !rel.startsWith('../') && !isAbsolute(rel);
};
// Portable references keep their repository-relative layout. Only explicitly
// selected plain Markdown under these roots is materialized.
const referencePath = (path: string) => /^(docs|vendor)\//.test(path) && safeRel(path);
const maxBytes = 256 * 1024;
const utf8 = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true });

/** Explicit local checkout plus exact commit. Read Git blobs only, never checkout,
 *  run an installer, or load unrelated host/project configuration. */
export async function readSkillSnapshot(repo: string, revision: string, names: string[],
  referenceRoots: string[] = []): Promise<SkillSnapshot> {
  if (!/^(?:[0-9a-f]{40}|[0-9a-f]{64})$/.test(revision) || !names.length ||
      !names.every(name => slug.test(name)) ||
      referenceRoots.length > 32 || referenceRoots.some(path => !referencePath(path))) {
    throw new Error('invalid_skill_binding');
  }
  const request = [...new Set(names)].sort();
  const roots = [...new Set([...request.map(name => 'skills/' + name), ...referenceRoots])].sort();
  const covered = (root: string, path: string) => root === path || path.startsWith(root + '/');
  const git = async (...args: string[]) =>
    (await exec('git', ['--no-replace-objects', '--literal-pathspecs', '-C', resolve(repo), ...args], { encoding: 'buffer',
      timeout: 15_000, maxBuffer: maxBytes })).stdout;
  if ((await git('rev-parse', '--verify', revision + '^{commit}')).toString().trim() !== revision) {
    throw new Error('skill_commit_not_found');
  }
  const rows = (await git('ls-tree', '-r', '-z', revision, '--', ...roots)).toString().split('\0').filter(Boolean);
  if (rows.length > 256) throw new Error('too_many_skill_files');
  const files: Record<string, string> = {};
  let total = 0;
  for (const row of rows) {
    const columns = /^100644 blob ([0-9a-f]+)\t(.+)$/.exec(row);
    if (!columns || !safeRel(columns[2]) || !/\.md$/i.test(columns[2]) ||
        !roots.some(root => covered(root, columns[2]))) {
      throw new Error('unsupported_skill_asset');
    }
    const body = await git('cat-file', 'blob', columns[1]);
    total += body.length;
    if (total > maxBytes) throw new Error('skill_snapshot_too_large');
    files[columns[2]] = utf8.decode(body);
  }
  for (const path of referenceRoots) {
    if (!Object.keys(files).some(file => covered(path, file))) throw new Error('skill_reference_selection_empty:' + path);
  }
  for (const name of request) {
    const body = files['skills/' + name + '/SKILL.md'];
    const frontmatter = /^---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|$)/.exec(body ?? '')?.[1];
    if (!frontmatter || !frontmatter.split(/\r?\n/).some(line => line.trim() === 'name: ' + name)) {
      throw new Error('skill_not_found_or_name_mismatch:' + name);
    }
  }
  checkDirectReferences(files);
  return { revision, names: request, files };
}

function checkDirectReferences(files: Record<string, string>) {
  // Detect literal relative Markdown links whose target is not present. Nothing fetched
  // implicitly. Runtime-dependent references outside those links still need acceptance.
  for (const [file, body] of Object.entries(files)) {
    if (!file.startsWith('skills/')) continue;
    for (const match of body.matchAll(/\]\((\.\.?\/[^()\s#]+\.md)(?:#[^()\s]*)?\)/giu)) {
      const target = resolve('/snapshot', dirname(file), match[1]);
      if (!within('/snapshot', target) || !Object.hasOwn(files, relative('/snapshot', target))) {
        throw new Error('skill_reference_missing:' + file + ':' + match[1]);
      }
    }
  }
}

export function selectBoundSkills(snapshot: SkillSnapshot, selected: string[]): SkillSnapshot {
  const names = [...new Set(selected)].sort();
  if (!names.length || names.length !== selected.length || names.some(name =>
      !slug.test(name) || !snapshot.names.includes(name) || !snapshot.files['skills/' + name + '/SKILL.md'])) {
    throw new Error('bot_readonly_skill_not_bound');
  }
  const files = Object.fromEntries(Object.entries(snapshot.files).filter(([path]) =>
    referencePath(path) || names.some(name => path.startsWith('skills/' + name + '/'))));
  checkDirectReferences(files);
  return { revision: snapshot.revision, names, files };
}

/** Mirror only the selected package into this work's cwd, then expose its
 *  canonical skills tree to Codex. Never write a global user Skill directory. */
export async function stageCodexSkills(workspace: string, snapshot: SkillSnapshot): Promise<void> {
  const root = await realpath(workspace);
  for (const [path, text] of Object.entries(snapshot.files)) {
    if (!safeRel(path) || !/\.md$/i.test(path) || (!path.startsWith('skills/') && !referencePath(path))) throw new Error('invalid_skill_snapshot_path');
    const dest = join(root, path);
    await mkdir(dirname(dest), { recursive: true, mode: 0o700 });
    if (await realpath(dirname(dest)) !== dirname(dest)) throw new Error('skill_workspace_conflict');
    try { await writeFile(dest, text, { flag: 'wx', mode: 0o600 }); }
    catch (e) {
      if ((e as NodeJS.ErrnoException).code !== 'EEXIST' || !(await lstat(dest)).isFile() ||
          (await readFile(dest, 'utf8')) !== text) throw new Error('skill_workspace_conflict');
    }
  }
  const agents = join(root, '.agents');
  await mkdir(agents, { mode: 0o700, recursive: true });
  if (await realpath(agents) !== agents) throw new Error('skill_workspace_conflict');
  const link = join(agents, 'skills');
  try { await symlink('../skills', link, 'dir'); }
  catch (e) {
    if ((e as NodeJS.ErrnoException).code !== 'EEXIST' || await readlink(link).catch(() => '') !== '../skills') {
      throw new Error('skill_workspace_conflict');
    }
  }
}
