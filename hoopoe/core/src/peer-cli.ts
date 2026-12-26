#!/usr/bin/env node
import { execFile, spawn } from 'node:child_process';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { probe, sshHosts } from './discover.js';
import { callPeer, parsePeer, PeerCatalog, REQUEST_LIMIT, sshArgs } from './peers.js';
import type { PeerOperation } from './peers.js';

// For programs and SSH: list | ssh-hosts | probe SSH [init] | add KEY LABEL SSH NODE CLI | rename KEY LABEL | remove KEY | update-peer KEY VERSION | call KEY OP < JSON
const catalog = new PeerCatalog(process.env.HOOPOE_PEERS ?? join(process.env.XDG_CONFIG_HOME || join(homedir(), '.config'), 'hoopoe', 'peers.json'));
const [cmd, key, ...rest] = process.argv.slice(2);

async function input(): Promise<Record<string, string>> {
  const chunks: Buffer[] = [];
  let total = 0;
  for await (const chunk of process.stdin) {
    total += (chunk as Buffer).length;
    if (total > REQUEST_LIMIT) throw Error('input exceeds size limit');
    chunks.push(chunk as Buffer);
  }
  const value = JSON.parse(Buffer.concat(chunks).toString()) as Record<string, string>;
  if (!value || typeof value !== 'object' || Array.isArray(value) || !Object.values(value).every(v => typeof v === 'string')) throw Error('invalid input');
  return value;
}

const HELP = `常用命令：
  hoopoe-core open       打开网页
  hoopoe-core status     看现在怎么样
  hoopoe-core update     升级到最新版（退回：update --rollback）
  hoopoe-core start      启动
  hoopoe-core stop       停止
  hoopoe-core restart    重新启动
  hoopoe-core logs       出问题时看日志
  hoopoe-core enable     开机自动启动（取消：disable）

任务、Bots 和 Workflow 都在网页里，先用 open。
全部命令：hoopoe-core help --full
`;
const FULL = `
更多用法：
  hoopoe-core update --check              只看有没有新版
  hoopoe-core update --version v0.2.0     换到指定版本
  hoopoe-core update --yes                不询问，直接更新
  hoopoe-core status --json               给程序读的状态
  hoopoe-core start --port 8765           指定端口
  hoopoe-core discover                    找出可以添加的机器
  hoopoe-core discover --add SSH主机      添加一台机器

连接其他机器（一般由网页代劳）：
  hoopoe-core list                        已添加的机器
  hoopoe-core ssh-hosts                   SSH 配置里的主机
  hoopoe-core probe SSH主机               检查那台机器能不能连
  hoopoe-core rename 编号 新名字
  hoopoe-core remove 编号
  hoopoe-core add 编号 名字 SSH主机 NODE路径 CLI路径

给程序用：
  hoopoe-core call 编号 操作              从标准输入读 JSON
  hoopoe-core native-host 数据库 配置 [socket]

任务的命令在 hoopoe-cli help --full。
`;

function write(value: unknown) { process.stdout.write(JSON.stringify(value) + '\n'); }

async function main() {
  if (!cmd || ['help', '--help', '-h', '--full'].includes(cmd)) { process.stdout.write(process.argv.includes('--full') ? HELP.replace(/全部命令：.*\n/, '') + FULL : HELP); return; }
  if (cmd === 'native-host') {
    if (!key || rest.length<1 || rest.length>2 || !rest[0]) throw new Error('usage: hoopoe-core native-host <database> <local-program-config> [private-socket]');
    const [{readFile,stat},{NativeRuntimeHost},{serveNativeRuntime,serveNativeSocket},{openClaude},{openCodex}] = await Promise.all([
      import('node:fs/promises'),import('./native/host.js'),import('./native/stdio.js'),
      import('./native/claude.js'),import('./native/codex.js'),
    ]);
    const info=await stat(rest[0]);
    if (!info.isFile() || info.uid!==process.getuid?.() || (info.mode & 0o077) || info.size>16384) throw Error('invalid local native runtime config');
    const raw=JSON.parse(await readFile(rest[0],'utf8')) as Record<string,unknown>;
    const load=(name:string)=>{
      const r=raw[name] as {executable?:unknown;args?:unknown};
      if (!r || typeof r.executable!=='string' || !r.executable.startsWith('/') ||
          (r.args!==undefined && (!Array.isArray(r.args)||!r.args.every(x=>typeof x==='string')))) throw Error('invalid configured native runtime');
      return {executable:r.executable,args:r.args as string[]|undefined};
    };
    const host=new NativeRuntimeHost(key,{claude:load('claude'),codex:load('codex')},{claude:openClaude,codex:openCodex},true);
    if (rest[1]) await serveNativeSocket(host,rest[1]);
    else await serveNativeRuntime(host,process.stdin,process.stdout).catch(e=>{
      process.stderr.write((e as Error).message+'\n');
      process.exit(1); // A Worker that did not stop would hold this process open.
    });
    return;
  }
  if (cmd === 'peer' && !key) {
    // Same Core binary on both machines. The owner-side adapter alone opens its existing catalog.
    const child = spawn(process.env.HOOPOE_LOCAL_CLI || 'hoopoe-cli', ['core-peer'], { stdio: 'inherit' });
    const code = await new Promise<number>((resolve, reject) => {
      child.once('error', reject);
      child.once('exit', value => resolve(value ?? 1));
    });
    process.exitCode = code;
    return;
  }
  if (cmd === 'list' && !key) {
    write((await catalog.list()).map(({ key, label, ssh, node }) => ({ key, label, ssh, node })));
    return;
  }
  if (cmd === 'ssh-hosts' && !key) {
    write(sshHosts());
    return;
  }
  if (cmd === 'update-peer' && key && rest.length === 1 && /^v\d+\.\d+\.\d+$/.test(rest[0]!)) {
    const version = rest[0]!, peer = (await catalog.list()).find(p => p.key === key);
    if (!peer) { write({ ok: false, text: '没有这个工作区' }); return; }
    // A login shell, so a service that has to be started again finds the programs its owner does. Both words are checked patterns.
    const command = `exec "\${SHELL:-sh}" -lc 'exec ${peer.cli} update --yes --version ${version}'`, target = await sshArgs(peer.ssh);
    const { code, text } = await new Promise<{ code: number; text: string }>(done => {
      execFile('ssh', [...target, command], { timeout: 330000, maxBuffer: 1024 * 1024 }, (error, stdout, stderr) =>
        done({ code: error ? typeof error.code === 'number' ? error.code : 255 : 0, text: (stdout + stderr).trim().slice(-1500) })).stdin?.end();
    });
    const now = (await callPeer(peer, 'status', {})).data as { version?: string } | undefined;
    // What the machine runs now decides, not what the command said.
    write(now?.version === version ? { ok: true, text } : { ok: false, text: code === 255 ? '连接断了，不知道更新完没有。稍后看这里显示的版本' : text || '没有更新，那台机器没有说明原因' });
    return;
  }
  if (cmd === 'probe' && key && (!rest.length || rest.join() === 'init')) {
    write(await probe(key, rest.length === 1));
    return;
  }
  if (cmd === 'add' && key && rest.length === 4) {
    const [label, ssh, node, cli] = rest;
    const peer = parsePeer({ key, label, ssh, node, cli });
    const same = (p: typeof peer) => p.key === peer.key && p.node === peer.node &&
      p.label === peer.label && p.ssh === peer.ssh && p.cli === peer.cli;
    const existing = (await catalog.list()).find(p => p.key === key);
    if (existing) {
      if (!same(existing)) throw Error('workspace key already registered');
      write({ key, label: peer.label });
      return;
    }
    const status = await callPeer(peer, 'status', {});
    if (status.status !== 200) throw Error(status.error);
    await catalog.update(peers => peers.some(same) ? peers : [...peers, peer]);
    write({ key, label: peer.label });
    return;
  }
  if ((cmd === 'rename' || cmd === 'remove') && key && rest.length === Number(cmd === 'rename')) {
    await catalog.update(peers => {
      if (!peers.some(p => p.key === key)) throw Error('unknown peer');
      return cmd === 'remove' ? peers.filter(p => p.key !== key)
        : peers.map(p => p.key === key ? { ...p, label: rest[0]! } : p);
    });
    write({ key });
    return;
  }
  const op = rest[0] as PeerOperation;
  if (cmd === 'call' && key && rest.length === 1 && ['app', 'status', 'goals', 'channels', 'channel-link', 'channel-unlink', 'runtime-add', 'runtime-remove', 'state', 'agent', 'artifact', 'message', 'decision', 'goal', 'runtimes', 'discover', 'runtime-choices', 'task-options', 'pipeline-default', 'pipeline-templates', 'pipeline-template-write', 'bot-templates', 'bot-template-write', 'bot-settings', 'bot-save', 'runtime-select', 'runtime-default', 'magpie-connect', 'task-create', 'task-start', 'native-runtime-state', 'native-runtime-select', 'native-runtime-submit','native-runtime-answer','native-runtime-interrupt','native-runtime-queue'].includes(op)) {
    const p = (await catalog.list()).find(p => p.key === key);
    write(p ? await callPeer(p, op, await input()) : { status: 404, error: 'unknown peer' });
    return;
  }
  throw Error(`没有这个命令，或者参数不对：${cmd}\n\n${HELP}`);
}

main().catch(e => { process.stderr.write((e instanceof Error ? e.message : 'operation failed') + '\n'); process.exitCode = 1; });
