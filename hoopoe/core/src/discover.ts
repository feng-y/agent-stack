import { execFile } from 'node:child_process';
import { globSync, readFileSync, realpathSync, statSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, resolve } from 'node:path';
import { cliPath, hex, PEER_PROTOCOL, slug, sshArgs, sshTarget } from './peers.js';

export interface SshHost { ssh: string; host: string; user?: string }
export type Probe = { state: 'found'; node: string; cli: string } | { state: 'uninitialized' | 'missing' | 'hostkey' | 'auth' | 'unreachable' | 'unreadable' };

// OpenSSH arguments: double quotes group, an unquoted # starts a comment.
const words = (text: string) => [...text.replace(/^((?:"[^"]*"|[^"#])*)#.*$/, '$1').matchAll(/"([^"]*)"|[^\s"]+/g)].map(m => m[1] ?? m[0]);

function lines(path: string, root: string, seen: string[] = []): string[] {
  let text: string;
  try {
    path = realpathSync(path);
    const info = statSync(path);
    if (seen.includes(path) || !info.isFile() || info.size > 1024 * 1024) return [];
    text = readFileSync(path, 'utf8');
  } catch { return []; }
  return text.split(/\r?\n/).flatMap(line => {
    const include = /^\s*include(?:\s*=\s*|\s+)(.*)$/i.exec(line);
    if (!include) return [line];
    return words(include[1]!).flatMap(arg => {
      const target = resolve(root, arg.replace(/^~(?=\/|$)/, homedir()));
      const files = /[*?[]/.test(target) ? globSync(target).sort() : [target];
      return files.flatMap(file => lines(file, root, [...seen, path]));
    });
  });
}

/** Concrete aliases from the user's SSH config. Reading it contacts no machine. */
export function sshHosts(path = resolve(homedir(), '.ssh/config')): SshHost[] {
  const found = new Map<string, { host?: string; user?: string }>();
  let current: string[] = [];
  for (const line of lines(path, dirname(path))) {
    const directive = /^\s*([^#=\s]+)(?:\s*=\s*|\s+)(.*)$/.exec(line);
    if (!directive) continue;
    const key = directive[1]!.toLowerCase();
    const values = words(directive[2]!);
    if (key === 'host') {
      current = values.filter(value => slug.test(value)); // also drops wildcards and negations
      for (const alias of current) if (!found.has(alias)) found.set(alias, {});
    } else if (key === 'match') current = [];
    else if (key === 'hostname' || key === 'user') {
      for (const alias of current) found.get(alias)![key === 'user' ? 'user' : 'host'] ??= values[0];
    }
  }
  // A git-only account can never run Hoopoe.
  return [...found].filter(([alias, entry]) => entry.user !== 'git' && alias !== 'github.com')
    .map(([ssh, entry]) => ({ ssh, host: entry.host ?? ssh, ...(entry.user ? { user: entry.user } : {}) }));
}

// Fixed program text; the alias is the only variable argument. `exec` hands the request on stdin to the remote Core.
const script = (init: boolean) => `sh -c 'for c in "$(command -v hoopoe-core)" "$HOME/.local/bin/hoopoe-core"; do if [ -x "$c" ]; then `
  + (init ? '"${c%/*}/hoopoe-cli" core-peer-id </dev/null >/dev/null || exit 45; ' : '')
  + `echo "$c"; exec "$c" peer; fi; done; exit 44'`;

type Run = (alias: string, command: string, request: string) => Promise<{ code: number; stdout: string; stderr: string }>;
const overSsh: Run = async (alias, command, request) => {
  const target = await sshArgs(alias);
  return new Promise(done => {
    const child = execFile('ssh', [...target, command], { timeout: 12000, maxBuffer: 65536 },
      (error, stdout, stderr) => done({ code: error ? typeof error.code === 'number' ? error.code : 255 : 0, stdout, stderr }));
    child.stdin?.on('error', () => {});
    child.stdin?.end(request);
  });
};

/** Ask one host for its Core. A Core refuses an unpinned request with its own identity, so finding it runs nothing. */
export async function probe(alias: string, init = false, run: Run = overSsh): Promise<Probe> {
  if (!sshTarget.test(alias)) throw Error('invalid SSH alias');
  const id = '0'.repeat(32);
  const { code, stdout, stderr } = await run(alias, script(init), JSON.stringify({ v: PEER_PROTOCOL, id, node: id, op: 'status', args: {} }));
  if (code === 44) return { state: 'missing' };
  if (code === 255) return { state: /host key|REMOTE HOST IDENTIFICATION/i.test(stderr) ? 'hostkey' : /permission denied/i.test(stderr) ? 'auth' : 'unreachable' };
  const [cli, raw] = stdout.trim().split('\n').slice(-2);
  try {
    const reply = JSON.parse(raw!) as { v?: unknown; id?: unknown; node?: unknown; status?: unknown };
    if (code !== 0 || !cliPath.test(cli!) || reply.v !== PEER_PROTOCOL || reply.id !== id) throw Error();
    if (typeof reply.node === 'string' && hex.test(reply.node)) return { state: 'found', node: reply.node, cli: cli! };
    if (reply.status === 503) return { state: 'uninitialized' };
  } catch { /* something answered, but not a Core this version understands */ }
  return { state: 'unreadable' };
}
