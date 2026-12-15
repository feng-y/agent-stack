import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { open, readFile, readdir, readlink, realpath, stat, glob } from 'node:fs/promises';
import { basename, dirname, extname, isAbsolute, join, relative } from 'node:path';
import { homedir } from 'node:os';
import { HerdrError, MAX_LINE, UUID, obj, str } from './types.js';
import type { Identity, RecordValue, Runtime, SessionRef } from './types.js';
import { extendedSession } from './extended-session.js';

const exec = promisify(execFile);
const APPS: Readonly<Record<string, Runtime>> = {'claude-code': 'claude', claude: 'claude', codex: 'codex', pi: 'pi'};
const ENV_KEYS = ['CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'PI_CODING_AGENT_DIR', 'CHIEF_PI_SESSION_REF','GROK_HOME','TMPDIR'] as const;
export type RuntimeEnv = Partial<Record<typeof ENV_KEYS[number], string>>;

export async function processEnv(pid: number): Promise<RuntimeEnv> {
  const env: RuntimeEnv = {};
  try {
    const data = await readFile('/proc/' + pid + '/environ');
    for (const line of data.toString('utf8').split('\0')) {
      for (const key of ENV_KEYS) if (line.startsWith(key + '=')) env[key] = line.slice(key.length + 1);
    }
  } catch { /* macOS or unavailable process evidence: use configured roots */ }
  return env;
}
function root(fmt: Runtime, env: RuntimeEnv): string {
  if (fmt === 'claude') return join(env.CLAUDE_CONFIG_DIR || process.env.CLAUDE_CONFIG_DIR || join(homedir(), '.claude'), 'projects');
  if (fmt === 'codex') return join(env.CODEX_HOME || process.env.CODEX_HOME || join(homedir(), '.codex'), 'sessions');
  return join(env.PI_CODING_AGENT_DIR || process.env.PI_CODING_AGENT_DIR || join(homedir(), '.pi/agent'), 'sessions');
}
async function first(path: string): Promise<RecordValue> {
  const f = await open(path, 'r');
  try {
    const data = Buffer.alloc(MAX_LINE + 1);
    const {bytesRead} = await f.read(data, 0, data.length, 0);
    const end = data.subarray(0, bytesRead).indexOf(10);
    if (end < 0 || end > MAX_LINE) throw new Error('native header incomplete');
    return obj(JSON.parse(data.subarray(0, end).toString('utf8')));
  } finally { await f.close(); }
}
async function sessionId(path: string, fmt: Runtime): Promise<string | undefined> {
  if (fmt === 'pi') {
    const h = await first(path);
    return h.type === 'session' ? str(h.id) : undefined;
  }
  const stem = basename(path, '.jsonl');
  if (fmt === 'claude') return UUID.test(stem) ? stem : undefined;
  const sid = stem.slice(-36);
  return UUID.test(sid) ? sid : undefined;
}
async function checkedPath(path: string, base: string, fmt: Runtime): Promise<string | undefined> {
  try {
    const [p, r] = await Promise.all([realpath(path), realpath(base)]);
    const rel = relative(r, p);
    if (!rel || rel === '..' || rel.startsWith('../') || isAbsolute(rel) || extname(p) !== '.jsonl' || !(await stat(p)).isFile()) return undefined;
    return await sessionId(p, fmt) ? p : undefined;
  } catch { return undefined; }
}
async function exact(fmt: Runtime, sid: string | undefined, base: string): Promise<string | undefined> {
  if (!sid || !UUID.test(sid)) return undefined;
  const pattern = fmt === 'claude' ? '*/' + sid + '.jsonl' :
    fmt === 'codex' ? '*/*/*/rollout-*-' + sid + '.jsonl' : '*/*' + sid + '*.jsonl';
  const found = new Set<string>();
  try {
    for await (const path of glob(pattern, {cwd: base})) {
      const p = await checkedPath(join(base, path), base, fmt);
      if (p && await sessionId(p, fmt) === sid) found.add(p);
      if (found.size > 1) throw new HerdrError('ambiguous', 'multiple native files for session');
    }
  } catch (e) { if (e instanceof HerdrError) throw e; }
  return found.values().next().value;
}
// Codex 0.173 keeps its rollout closed and reads it from state sqlite. Fall back
// to the rollout whose header cwd matches the pane and that started after the
// terminal; two candidates stay unresolved rather than guessing.
async function codexRollouts(base: string, cwd: string, created: number): Promise<string[]> {
  const out: string[] = [], lower = created - 2000, now = Date.now();
  const want = await realpath(cwd).catch(() => cwd);
  const day = new Date(lower);
  day.setHours(0, 0, 0, 0);
  for (let n = 0; day.getTime() <= now && n < 8; n++, day.setDate(day.getDate() + 1)) {
    const dir = join(base, String(day.getFullYear()), String(day.getMonth() + 1).padStart(2, '0'), String(day.getDate()).padStart(2, '0'));
    let names: string[];
    try { names = await readdir(dir); } catch { continue; }
    for (const name of names) {
      if (!name.startsWith('rollout-') || !name.endsWith('.jsonl')) continue;
      const path = join(dir, name);
      try {
        const st = await stat(path);
        if (!st.isFile() || st.mtimeMs < lower - 60_000) continue;
        const h = await first(path), p = obj(h.payload);
        const metaCwd = str(p.cwd);
        if (h.type !== 'session_meta' || !metaCwd || 'subagent' in obj(p.source)) continue;
        const started = Date.parse(str(p.timestamp) ?? str(h.timestamp) ?? '');
        if (!Number.isFinite(started) || started < lower ||
            await realpath(metaCwd).catch(() => metaCwd) !== want) continue;
        out.push(path);
      } catch { /* unreadable candidate */ }
    }
  }
  return out;
}
async function procStart(pid: number): Promise<string | undefined> {
  try {
    const raw = await readFile('/proc/' + pid + '/stat', 'utf8');
    return raw.slice(raw.lastIndexOf(')') + 1).trim().split(/\s+/)[19];
  } catch { return undefined; }
}
async function registry(pid: number, base: string): Promise<string | undefined> {
  try {
    const [start, raw] = await Promise.all([procStart(pid), readFile(join(dirname(base), 'sessions', pid + '.json'), 'utf8')]);
    const value = obj(JSON.parse(raw));
    if (start !== undefined && start === String(value.procStart) && value.pid === pid) return str(value.sessionId);
  } catch { /* no verified registry */ }
  return undefined;
}
async function processTree(pid: number): Promise<number[]> {
  const seen = new Set<number>(), todo = [pid];
  let pairs: number[][] | undefined;
  if (process.platform !== 'linux') {
    try {
      const {stdout} = await exec('ps', ['-axo', 'pid=,ppid='], {timeout: 3000});
      pairs = stdout.split('\n').map(s => s.trim().split(/\s+/).map(Number)).filter(p => p.length === 2);
    } catch { pairs = []; }
  }
  while (todo.length && seen.size < 64) {
    const current = todo.pop()!;
    if (seen.has(current) || !Number.isSafeInteger(current) || current <= 0) continue;
    seen.add(current);
    if (pairs) {
      for (const [child, parent] of pairs) if (parent === current && child !== undefined) todo.push(child);
    } else {
      try {
        const children = await readFile('/proc/' + current + '/task/' + current + '/children', 'utf8');
        todo.push(...children.trim().split(/\s+/).map(Number).filter(n => n > 0));
      } catch { /* process exited */ }
    }
  }
  return [...seen];
}
async function openNames(pids: number[]): Promise<string[]> {
  const result: string[] = [];
  if (process.platform === 'linux') {
    for (const pid of pids) {
      const dir = '/proc/' + pid + '/fd';
      try {
        for (const fd of await readdir(dir)) {
          try { result.push(await readlink(join(dir, fd))); } catch { /* fd closed */ }
        }
      } catch { /* process exited */ }
    }
  } else if (pids.length) {
    try {
      const {stdout} = await exec('lsof', ['-Fn', '-p', pids.join(',')], {timeout: 3000, maxBuffer: 4 * 1024 * 1024});
      result.push(...stdout.split('\n').filter(s => s.startsWith('n')).map(s => s.slice(1)));
    } catch { /* no usable open-file evidence */ }
  }
  return result;
}

export type SessionResolver = (t: RecordValue, ident: Identity) => Promise<SessionRef>;
export const resolveSession: SessionResolver = async (t, ident) => {
  const fmt = APPS[ident.app];
  const extended = ['omp','oh-my-pi','grok','grok-build','cursor','cursor-agent','agy','antigravity','antigravity-cli'].includes(ident.app);
  if (!fmt&&!extended) throw new HerdrError('unsupported', 'runtime has no native parser');
  const pids = await processTree(ident.foreground_pid);
  const envs = new Map(await Promise.all(pids.map(async pid => [pid, await processEnv(pid)] as const)));
  if(!fmt)return extendedSession(ident,t,pids,envs,await openNames(pids));
  const bases = [...new Set(pids.map(pid => root(fmt, envs.get(pid) ?? {})))];
  if (!bases.length) bases.push(root(fmt, {}));
  if (fmt === 'pi') {
    const refs = new Map<string, SessionRef>();
    for (const pid of pids) {
      const env = envs.get(pid) ?? {};
      const ref = env.CHIEF_PI_SESSION_REF;
      if (!ref || !isAbsolute(ref)) continue;
      try {
        const value = obj(JSON.parse(await readFile(ref, 'utf8')));
        const name = str(value.sessionFile);
        const path = name && await checkedPath(name, root(fmt, env), fmt);
        if (!path || value.pid !== pid) continue;
        const sid = await sessionId(path, fmt);
        if (sid && sid === value.id) refs.set(path, {format: fmt, session: sid, path, leaf: str(value.leafId) ?? null, source: 'pi_live_ref'});
      } catch { /* invalid or expired reference */ }
    }
    if (refs.size > 1) throw new HerdrError('ambiguous', 'multiple Pi references');
    const verified = refs.values().next().value;
    if (verified) return verified;
  }
  const found = new Map<string, SessionRef['source']>();
  if (fmt === 'claude') {
    for (const pid of pids) {
      const base = root(fmt, envs.get(pid) ?? {});
      const p = await exact(fmt, await registry(pid, base), base);
      if (p) found.set(p, 'claude_registry');
    }
  }
  for (const name of await openNames(pids)) {
    if (!isAbsolute(name) || !name.endsWith('.jsonl')) continue;
    for (const base of bases) {
      const p = await checkedPath(name, base, fmt);
      if (p && !found.has(p)) found.set(p, 'open_file');
    }
  }
  if (fmt === 'codex' && !found.size) {
    const cwd = str(obj(t.foreground).cwd) ?? str(t.cwd);
    const c = cwd ? (await Promise.all(bases.map(base => codexRollouts(base, cwd, ident.created_ms)))).flat() : [];
    if (c.length === 1) found.set(c[0]!, 'codex_rollout_start');
  }
  const labels = obj(t.labels), label = str(labels['alma.session']) ?? '';
  if (labels['alma.session.fg'] === String(ident.foreground_pid) && label.startsWith(fmt + ':id:')) {
    for (const base of bases) {
      const p = await exact(fmt, label.split(':')[2], base);
      if (p && !found.has(p)) found.set(p, 'pid_bound_label');
    }
  }
  if (found.size > 1) throw new HerdrError('ambiguous', 'native session evidence disagrees');
  const match = found.entries().next().value;
  if (!match) throw new HerdrError('unresolved', 'no authoritative live native session; title and cwd alone are insufficient');
  const [path, source] = match, session = await sessionId(path, fmt);
  if (!session) throw new HerdrError('unresolved', 'native session identity unavailable');
  return {format: fmt, session, path, source, leaf: null};
};
