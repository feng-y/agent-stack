import { execFile } from 'node:child_process';
import { probe as probeHost } from './discover.js';
import { callPeer, sshArgs, type Peer, type PeerCatalog } from './peers.js';

/** `other`: the machine now runs a different Hoopoe, with Tasks of its own. The person decides whether this workspace becomes that one. */
export type Updated = { ok: boolean; text: string; other?: true };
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

/** Bring the Hoopoe of one saved machine to a version, over SSH. What the machine runs afterwards decides, not what the command said. */
export async function updatePeer(catalog: PeerCatalog, key: string, version: string, on: Machine = real): Promise<Updated> {
  const peer = (await catalog.list()).find(p => p.key === key);
  if (!peer) return { ok: false, text: '没有这个工作区' };
  const its = await on.version(peer);
  const install = its !== undefined && cannotUpdate(its);
  if (install) {
    // The installer writes the usual place. Where that already holds another Hoopoe, it is not the one shown here.
    const there = await on.probe(peer.ssh);
    if (there.state === 'uninitialized' || (there.state === 'found' && there.node !== peer.node)) return { ok: false, other: true, text: '' };
    if (there.state !== 'found' && there.state !== 'missing') return { ok: false, text: PROBLEM[there.state] ?? '那台机器上的 Hoopoe 没有正常应答' };
  }
  // A login shell, so a service that has to be started again finds the programs its owner does. Every word is a checked pattern.
  const from = RELEASES + version;
  const { code, text } = await on.run(peer.ssh, `exec "\${SHELL:-sh}" -lc '` + (install
    ? `curl -fsSL --connect-timeout 20 ${from}/install.sh | HOOPOE_RELEASE_URL=${from} sh'` : `exec ${peer.cli} update --yes --version ${version}'`));
  if (install) {
    const there = await on.probe(peer.ssh);
    if (there.state === 'found' && there.node === peer.node) {
      if (there.cli !== peer.cli) { peer.cli = there.cli; await catalog.update(all => all.map(p => p.key === key ? { ...p, cli: there.cli } : p)); }
    } else if (there.state === 'found' || there.state === 'uninitialized') return { ok: false, other: true, text };
  }
  return await on.version(peer) === version ? { ok: true, text }
    : { ok: false, text: code === 255 ? '连接断了，不知道更新完没有。稍后看这里显示的版本' : text || '没有更新，那台机器没有说明原因' };
}

/** Let a saved workspace be the Hoopoe its machine runs now. Nothing on that machine is changed or removed. */
export async function switchPeer(catalog: PeerCatalog, key: string, on: Machine = real): Promise<Updated> {
  const peers = await catalog.list(), peer = peers.find(p => p.key === key);
  if (!peer) return { ok: false, text: '没有这个工作区' };
  const there = await on.probe(peer.ssh, true);
  if (there.state !== 'found') return { ok: false, text: PROBLEM[there.state] ?? '在那台机器上没有找到另一个 Hoopoe' };
  const saved = peers.find(p => p.node === there.node && p.key !== key);
  if (saved) return { ok: false, text: `它已经在列表里，叫「${saved.label}」。这一个可以移除` };
  const next = { ...peer, node: there.node, cli: there.cli };
  if (await on.version(next) === undefined) return { ok: false, text: '那台机器上的 Hoopoe 没有正常应答，没有改动' };
  await catalog.update(all => all.map(p => p.key === key ? { ...p, node: next.node, cli: next.cli } : p));
  return { ok: true, text: '' };
}
