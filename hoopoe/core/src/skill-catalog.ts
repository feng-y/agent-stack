import { constants } from 'node:fs';
import { open, opendir, realpath, stat } from 'node:fs/promises';
import { homedir } from 'node:os';
import { basename, dirname, isAbsolute, join, relative, sep } from 'node:path';

type Skill = { name: string; description: string };
const namePattern = /^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,99}$/;
const credentialShape = /\b(?:(?:gh[pousr]_|github_pat_|glpat-|sk-|xox[abprs]-|xapp-|tvly-|AIza|npm_|hf_|rk_live_)[\w-]{8,}|(?:AKIA|ASIA)[A-Z0-9]{16}\b|eyJ[\w-]{5,}\.[\w-]{8,}\.[\w-]{8,})/g;
const credentialLabel = /(?:\b(?:(?:api|access|private)[ _-]?key|(?:id|access|refresh|auth)[ _-]?token|password|passwd|passcode|secret|token|credentials?|cookie|auth(?:orization)?|signature|sig)|密码|口令|令牌|密钥|私钥|凭证)/i;
const credentialAssignment = new RegExp(
  /["'`]?/.source + credentialLabel.source + /["'`]?\s*[:=：＝]\s*(?:"[^"]+"|'[^']+'|`[^`]+`|[^\s,;]+)/.source,
  'gi',
);
const inside = (root: string, path: string) => {
  const child = relative(root, path);
  return child !== '..' && !child.startsWith('..' + sep) && !isAbsolute(child);
};
const canonical = (path: string) => isAbsolute(path) ? realpath(path).catch(() => '') : Promise.resolve('');

function redactCredentials(text: string) {
  if (/-----BEGIN (?:[A-Z0-9]+ ){0,4}PRIVATE KEY-----/.test(text)) return '…';
  return text
    .replace(/\b(?:bearer|basic)\s+[\w.+/~=-]+/gi, '…')
    .replace(/\b[a-z][a-z\d+.-]*:\/\/[^\s<>"'`]+/gi, value => {
      const url = URL.parse(value);
      return url && (url.username || url.password || [...url.searchParams.keys()].some(key =>
        /^(?:key|apikey)$/i.test(key) || credentialLabel.test(key.replace(/[_.-]/g, ' ')),
      )) ? '…' : value;
    })
    .replace(credentialAssignment, '…')
    .replace(credentialShape, '…');
}

async function projectDirs(cwd: string) {
  const dirs: string[] = [];
  for (let dir = await canonical(cwd); dir && dirname(dir) !== dir && dirs.length < 24; dir = dirname(dir)) {
    dirs.push(dir);
    if (await stat(join(dir, '.git')).then(() => true, () => false)) return dirs;
  }
  return dirs.slice(0, 1);
}

async function readSkill(path: string, fallback: string): Promise<Skill | undefined> {
  try {
    const file = await open(path, constants.O_RDONLY | constants.O_NONBLOCK | constants.O_NOFOLLOW);
    try {
      if (!(await file.stat()).isFile()) return;
      const buffer = Buffer.alloc(8192);
      const { bytesRead } = await file.read(buffer);
      const frontmatter = /^---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|$)/.exec(buffer.toString('utf8', 0, bytesRead))?.[1];
      if (frontmatter === undefined) return;
      // shortcut: metadata scalars and folded/literal descriptions only, use a YAML parser if the native format expands.
      const field = (key: string) => new RegExp('^' + key + ':[ \\t]*(.*)$', 'm').exec(frontmatter)?.[1]?.trim();
      const unquote = (value: string) => value.replace(/^(["'])(.*)\1$/, '$2');
      const name = unquote(field('name') || fallback);
      if (!namePattern.test(name) || redactCredentials(name) !== name ||
          /^(?:false|no|off|0)(?:\s+#.*)?$/i.test(field('user-invocable') ?? '')) return;
      const raw = field('description') ?? '';
      const block = /^description:[ \t]*[>|][+-]?[ \t]*\r?\n((?:[ \t]+[^\r\n]*(?:\r?\n|$))+)/m;
      const description = redactCredentials((block.exec(frontmatter)?.[1] ?? unquote(raw)).replace(/[\p{Cc}\p{Cf}]/gu, ' '))
        .replace(/(^|[\s`"'(])(?:~\/|\/|[A-Za-z]:[\\/])\S+/g, '$1…')
        .replace(/\s+/g, ' ').trim().slice(0, 240);
      return { name, description };
    } finally { await file.close(); }
  } catch {
    return;
  }
}

/** A read-only listing of installed skills in the owning Runtime's scope. */
export async function skillCatalog(kind: string, cwd: string, project: string, isolatedHome: string): Promise<{ skills: Skill[] }> {
  const home = isolatedHome || homedir();
  const agents = join(home, '.agents/skills');
  const claude = join(process.env.CLAUDE_CONFIG_DIR || join(home, '.claude'), 'skills');
  const codex = join(process.env.CODEX_HOME || join(home, '.codex'), 'skills');
  const pi = join(process.env.PI_CODING_AGENT_DIR || join(home, '.pi/agent'), 'skills');
  const names = kind === 'claude-code' ? ['.claude/skills'] : kind === 'pi' ? ['.pi/skills', '.agents/skills'] : ['.agents/skills'];
  const userRoots = isolatedHome ? [join(home, 'skills'), ...(kind === 'codex' ? [agents] : [])]
    : kind === 'claude-code' ? [claude] : kind === 'pi' ? [pi, agents] : [codex, agents];
  const userBounds = (await Promise.all((isolatedHome ? [isolatedHome] : [...userRoots, agents]).map(canonical))).filter(Boolean);
  const roots = [...new Set([...(await projectDirs(cwd)), ...(await projectDirs(project))])];
  const hostHome = isolatedHome ? await canonical(homedir()) : '';
  const skills = new Map<string, Skill>();
  const seen = new Set<string>();
  let entries = 0;
  async function walk(path: string, bounds: string[], depth: number) {
    if (entries >= 2000 || skills.size >= 500) return;
    const dir = await canonical(path);
    if (!dir || seen.has(dir) || !bounds.some(root => inside(root, dir))) return;
    seen.add(dir);
    if (depth < 3) {
      const skill = await readSkill(join(dir, 'SKILL.md'), basename(path));
      if (skill) {
        if (!skills.has(skill.name)) skills.set(skill.name, skill);
        return;
      }
    }
    if (depth === 0) return;
    const folder = await opendir(dir).catch(() => null);
    if (!folder) return;
    for await (const entry of folder) {
      if (++entries >= 2000 || skills.size >= 500) break;
      if ((entry.isDirectory() || entry.isSymbolicLink()) && !entry.name.startsWith('.')) {
        await walk(join(dir, entry.name), bounds, depth - 1);
      }
    }
  }
  for (const dir of roots) {
    if (dir === hostHome) continue;
    for (const name of names) await walk(join(dir, name), [dir], 3);
  }
  for (const dir of userRoots) await walk(dir, userBounds, 3);
  return { skills: [...skills.values()].sort((a, b) => a.name.localeCompare(b.name)) };
}
