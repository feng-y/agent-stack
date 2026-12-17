#!/usr/bin/env node
import { spawn } from 'node:child_process';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { callPeer, parsePeer, PeerCatalog } from './peers.js';
import type { PeerOperation } from './peers.js';

const catalog = new PeerCatalog(process.env.HOOPOE_PEERS ?? join(process.env.XDG_CONFIG_HOME || join(homedir(), '.config'), 'hoopoe', 'peers.json'));
const [cmd, key, ...rest] = process.argv.slice(2);

async function input(): Promise<Record<string, string>> {
  const chunks: Buffer[] = [];
  let total = 0;
  for await (const chunk of process.stdin) {
    total += (chunk as Buffer).length;
    if (total > 32768) throw Error('input exceeds size limit');
    chunks.push(chunk as Buffer);
  }
  const value = JSON.parse(Buffer.concat(chunks).toString()) as Record<string, string>;
  if (!value || typeof value !== 'object' || Array.isArray(value) || !Object.values(value).every(v => typeof v === 'string')) throw Error('invalid input');
  return value;
}

function write(value: unknown) { process.stdout.write(JSON.stringify(value) + '\n'); }

async function main() {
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
    write((await catalog.list()).map(({ key, label }) => ({ key, label })));
    return;
  }
  if (cmd === 'add' && key && rest.length === 4) {
    const [label, ssh, node, cli] = rest;
    const peer = parsePeer({ key, label, ssh, node, cli });
    const status = await callPeer(peer, 'status', {});
    if (status.status !== 200) throw Error(status.error);
    await catalog.update(peers => [...peers, peer]);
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
  if (cmd === 'call' && key && rest.length === 1 && ['status', 'goals', 'state', 'agent', 'message', 'runtimes', 'runtime-choices', 'runtime-select', 'runtime-default', 'pipeline-approval-policy', 'magpie-connect', 'task-create', 'task-start'].includes(op)) {
    const p = (await catalog.list()).find(p => p.key === key);
    write(p ? await callPeer(p, op, await input()) : { status: 404, error: 'unknown peer' });
    return;
  }
  throw Error('usage: hoopoe-core list | add KEY LABEL SSH NODE ABSOLUTE_CLI | rename KEY LABEL | remove KEY | call KEY OP < JSON');
}

main().catch(e => { process.stderr.write((e instanceof Error ? e.message : 'operation failed') + '\n'); process.exitCode = 1; });
