import { execFile } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { readFile, rename, mkdir, open, unlink } from 'node:fs/promises';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';

export const PEER_PROTOCOL = 'hoopoe-core.v1';
export const slug = /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$/;
/** An alias from the SSH config, or user@host. It can never read as an option. */
export const sshTarget = /^(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,31}@)?[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$/;
export const hex = /^[0-9a-f]{32}$/;
export const cliPath = /^\/[a-zA-Z0-9_.\/-]+\/hoopoe-core$/;
// Keepalive drops a dead connection after about 30 s, so the next request opens a new one.
const SSH_OPTIONS = ['-T', '-oBatchMode=yes', '-oStrictHostKeyChecking=yes', '-oConnectTimeout=4', '-oServerAliveInterval=15', '-oServerAliveCountMax=2'];

/** Share one connection per host between requests and keep it for a minute after the last. A user's own sharing setup wins. */
export function sshArgs(alias: string, home = homedir()): Promise<string[]> {
  return new Promise(resolve => {
    execFile('ssh', ['-G', '--', alias], { timeout: 4000 }, (error, stdout) => {
      const own = /^controlpath (?!none$)/m.test(stdout);
      const path = join(home, '.ssh', 'hoopoe-%C');
      // ssh refuses a socket path over 104 bytes on macOS; it expands %C to 40 and adds 17 while connecting.
      const fits = Buffer.byteLength(path) - 2 + 40 + 17 < 104;
      resolve([...SSH_OPTIONS, ...(error || own || !fits ? [] : ['-oControlMaster=auto', '-oControlPath=' + path, '-oControlPersist=60']), '--', alias]);
    }).stdin?.end();
  });
}
export interface Peer { key: string; label: string; ssh: string; node: string; cli: string }
/** The most one request may hold: a Workflow draft with its conversation. */
export const REQUEST_LIMIT = 512 * 1024;
export type PeerOperation = 'app' | 'status' | 'goals' | 'channels' | 'channel-link' | 'channel-unlink' | 'provider-add' | 'runtime-add' | 'runtime-remove' | 'state' | 'skills' | 'agent' | 'artifact' | 'message' | 'decision' | 'goal' | 'runtimes' | 'discover' | 'runtime-choices' | 'task-options' | 'pipeline-default' | 'pipeline-templates' | 'pipeline-template-write' | 'bot-templates' | 'bot-template-write' | 'bot-settings' | 'bot-save' | 'runtime-select' | 'runtime-default' | 'magpie-connect' | 'task-create' | 'task-start' | 'native-runtime-state' | 'native-runtime-select' | 'native-runtime-submit' | 'native-runtime-answer' | 'native-runtime-interrupt' | 'native-runtime-queue';
type Args = Record<string, string>;
export interface PeerResponse { status: number; data?: unknown; error?: string }
type Invoke = (peer: Peer, request: string, timeout: number) => Promise<string>;

export function parsePeer(input: unknown): Peer {
  if (!input || typeof input !== 'object') throw Error('invalid peer');
  const p = input as Peer;
  if (Object.keys(p).sort().join() !== 'cli,key,label,node,ssh'
    || p.key === 'local' || typeof p.key !== 'string' || !slug.test(p.key) || typeof p.ssh !== 'string' || !sshTarget.test(p.ssh)
    || typeof p.node !== 'string' || !hex.test(p.node)
    || typeof p.cli !== 'string' || !cliPath.test(p.cli)
    || typeof p.label !== 'string' || !p.label.trim() || p.label.length > 80 || /[\u0000-\u001f\u007f]/.test(p.label)) {
    throw Error('invalid peer');
  }
  return { key: p.key, label: p.label.trim(), ssh: p.ssh, node: p.node, cli: p.cli };
}

export async function invokePeer(peer: Peer, request: string, timeout: number): Promise<string> {
  const target = await sshArgs(peer.ssh);
  return new Promise((resolve, reject) => {
    // The remote program is a locally configured fixed absolute path. Arguments and user text travel only on stdin.
    const child = execFile('ssh', [...target, peer.cli, "peer"], { timeout, maxBuffer: 4 * 1024 * 1024 + 8192 },
    (err, stdout) => err ? reject(Error('peer response unavailable')) : resolve(stdout));
    child.stdin?.on('error', () => {}); // execFile owns the outcome; a closed pipe is not proof of non-execution.
    child.stdin?.end(request);
  });
}

export async function callPeer(peer: Peer, op: PeerOperation, args: Args, invoke: Invoke = invokePeer): Promise<PeerResponse> {
  const id = randomUUID().replaceAll('-', '');
  try {
    const request = JSON.stringify({ v: PEER_PROTOCOL, id, node: peer.node, op, args });
    if (Buffer.byteLength(request) > REQUEST_LIMIT) return { status: 400, error: 'request exceeds size limit' };
    const reply = JSON.parse(await invoke(peer, request, op !== 'app' ? 12000 : args.path?.endsWith('/chat') ? 345000 : 40000)) as { v: unknown; id: unknown; node: unknown } & PeerResponse;
    if (!reply || reply.v !== PEER_PROTOCOL || reply.id !== id) throw Error();
    if (reply.node !== peer.node) {
      if (reply.node && reply.status === 409) return { status: 409, error: 'peer identity changed' };
      throw Error();
    }
    if (![200, 400, 403, 404, 409, 502, 503].includes(reply.status)) throw Error();
    if (reply.status === 200 && reply.data === undefined) throw Error();
    if (reply.status !== 200 && typeof reply.error !== 'string') throw Error();
    return reply.status === 200 ? { status: 200, data: reply.data } : { status: reply.status, error: reply.error };
  } catch {
    // Never reroute a write or mint a new message ID on a dropped connection.
    return ['channel-unlink','provider-add','runtime-add','runtime-remove','runtime-select','runtime-default','pipeline-default','pipeline-template-write','bot-template-write','bot-save','magpie-connect','channel-link','task-create','task-start','native-runtime-select','native-runtime-submit','native-runtime-answer','native-runtime-interrupt','native-runtime-queue'].includes(op) ? { status: 502, error: 'Configuration outcome unknown; reload before retrying' }
      : op === 'app' && args.method === 'POST' ? { status: 502, error: '那台机器没有回应，结果未知，请重新读取' }
      : op === 'app' ? { status: 503, error: '连接不上那台机器' }
      : op === 'goal' ? { status: 502, error: 'Goal outcome unknown; read back before acting again' }
      : op === 'decision' ? { status: 502, error: 'decision outcome unknown; read back before replying again' }
      : op === 'message' ? { status: 502, error: 'message outcome unknown; read back or retry with the same message ID' }
      : { status: 503, error: 'peer unavailable' };
  }
}

export class PeerCatalog {
  constructor(readonly path: string) {}
  async list(): Promise<Peer[]> {
    try {
      const list = JSON.parse(await readFile(this.path, 'utf8')) as unknown[];
      if (!Array.isArray(list) || list.length > 32) throw Error('invalid peer catalog');
      const peers = list.map(parsePeer);
      if (new Set(peers.map(p => p.key)).size !== peers.length || new Set(peers.map(p => p.node)).size !== peers.length) throw Error('duplicate peer');
      return peers;
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') return [];
      throw error;
    }
  }
  async update(change: (peers: Peer[]) => Peer[]): Promise<void> {
    await mkdir(dirname(this.path), { recursive: true, mode: 0o700 });
    const lock = this.path + '.lock';
    const tmp = this.path + '.' + randomUUID();
    const guard = await open(lock, 'wx', 0o600); // do not overwrite concurrent edits
    try {
      const peers = change(await this.list()).map(parsePeer);
      if (peers.length > 32 || new Set(peers.map(p => p.key)).size !== peers.length
        || new Set(peers.map(p => p.node)).size !== peers.length) throw Error('duplicate peer or catalog full');
      const file = await open(tmp, 'wx', 0o600);
      try {
        await file.writeFile(JSON.stringify(peers) + '\n');
        await file.sync();
      } finally {
        await file.close();
      }
      await rename(tmp, this.path);
    } finally {
      await guard.close();
      await unlink(tmp).catch(() => {});
      await unlink(lock);
    }
  }
}
