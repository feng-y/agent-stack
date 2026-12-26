import { execFile } from 'node:child_process';
import { probe as probeHost } from './discover.js';
import { callPeer, sshArgs, type Peer, type PeerCatalog } from './peers.js';

/** `moved`: the workspace now shows the Hoopoe its machine runs, not the one it was saved with. */
export type Updated = { ok: boolean; text: string; moved?: true };
type Ran = { code: number; text: string };

const RELEASES = 'https://github.com/feng-y/agent-stack/releases/download/';
const PROBLEM: Partial<Record<string, string>> = {
  auth: '不能免密登录那台机器。先配好 SSH 密钥', hostkey: '还没有确认过那台机器的主机密钥。先在终端里 ssh 一次', unreachable: '连接不上那台机器' };

const overSsh = async (ssh: string, command: string): Promise<Ran> => {
  const target = await sshArgs(ssh);
  return new Promise(done => {
    execFile('ssh', [...target, command], { timeout: 300000, maxBuffer: 1024 * 1024 }, (error, stdout, stderr) =>
      done({ code: error ? typeof error.code === 'number' ? error.code : 255 : 0, text: (stdout + stderr).trim().slice(-1500) })).stdin?.end();
  });
};
const statusOf = async (peer: Peer) => ((await callPeer(peer, 'status', {})).data as { version?: string } | undefined)?.version;
const real = { run: overSsh, probe: probeHost, version: statusOf };
type Machine = typeof real;

/** `update` came with v0.2.0; before it only the installer can bring a newer one. */
const cannotUpdate = (version: string) => /^v?0\.[01]\./.test(version);

/**
 * A machine has one Hoopoe: the one its `hoopoe-core` command starts. Point the workspace at it, and change nothing on that machine.
 * Answers the workspace to go on with, or why there is none.
 */
async function follow(catalog: PeerCatalog, peer: Peer, on: Machine): Promise<Peer | string | undefined> {
  const there = await on.probe(peer.ssh, true);
  if (there.state === 'missing') return undefined;
  if (there.state !== 'found') return PROBLEM[there.state] ?? '那台机器上的 Hoopoe 没有正常应答';
  if (there.node === peer.node && there.cli === peer.cli) return peer;
  const peers = await catalog.list(), saved = peers.find(p => p.node === there.node && p.key !== peer.key);
  if (saved) return `那台机器已经在列表里，叫「${saved.label}」。这一个可以移除`;
  const next = { ...peer, node: there.node, cli: there.cli };
  if (await on.version(next) === undefined) return '那台机器上的 Hoopoe 没有正常应答，没有改动';
  await catalog.update(all => all.map(p => p.key === peer.key ? { ...p, node: next.node, cli: next.cli } : p));
  return next;
}

const NONE = { ok: false, text: '没有这个工作区' };

export async function reconnectPeer(catalog: PeerCatalog, key: string, on: Machine = real): Promise<Updated> {
  const peer = (await catalog.list()).find(p => p.key === key);
  if (!peer) return NONE;
  const now = await follow(catalog, peer, on) ?? '那台机器上没有找到 Hoopoe';
  if (typeof now === 'string') return { ok: false, text: now };
  return await on.version(now) === undefined ? { ok: false, text: '那台机器上的 Hoopoe 没有正常应答' } : { ok: true, text: '', ...(now.node !== peer.node && { moved: true as const }) };
}

const older = (its: string, wanted: string) => { // both are published versions here
  const [a, b] = [its, wanted].map(v => v.slice(1).split('.').map(Number)), i = a!.findIndex((n, at) => n !== b![at]);
  return i >= 0 && a![i]! < b![i]!;
};

/** Bring one saved machine to at least a version, over SSH. What it runs afterwards decides, not what the command said. */
export async function updatePeer(catalog: PeerCatalog, key: string, version: string, on: Machine = real): Promise<Updated> {
  const peer = (await catalog.list()).find(p => p.key === key);
  if (!peer) return NONE;
  let now = await follow(catalog, peer, on) ?? peer; // without the command, the saved path may still be one
  if (typeof now === 'string') return { ok: false, text: now };
  const moved = now.node !== peer.node ? { moved: true as const } : {}, its = await on.version(now);
  if (its === undefined) return { ok: false, text: '那台机器上的 Hoopoe 没有正常应答', ...moved };
  if (/^v\d+\.\d+\.\d+$/.test(its) && !older(its, version)) return { ok: true, text: '', ...moved };
  // A login shell, so a service that has to be started again finds the programs its owner does. Every word is a checked pattern.
  const from = RELEASES + version;
  const { code, text } = await on.run(now.ssh, `exec "\${SHELL:-sh}" -lc '` + (cannotUpdate(its)
    ? `curl -fsSL --connect-timeout 20 ${from}/install.sh | HOOPOE_RELEASE_URL=${from} sh'` : `exec ${now.cli} update --yes --version ${version}'`));
  if (cannotUpdate(its)) { // the installer writes the usual place, which may not be where the old one was
    const after = await follow(catalog, now, on) ?? now;
    if (typeof after === 'string') return { ok: false, text: text || after, ...moved };
    now = after;
  }
  return await on.version(now) === version ? { ok: true, text, ...(now.node !== peer.node && { moved: true as const }) }
    : { ok: false, text: code === 255 ? '连接断了，不知道更新完没有。稍后看这里显示的版本' : text || '没有更新，那台机器没有说明原因', ...moved };
}
