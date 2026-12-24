import { chmod, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { WorkflowService } from '../dist/index.js';

export const D1 = 'sha256:' + '1'.repeat(64), D2 = 'sha256:' + '2'.repeat(64), SHA = 'a'.repeat(40);
/** A platform kept in one file. `behave[op]` is ok | fail | lost (done, but no answer) | running | noise | bad. */
const PLATFORM = `#!${process.execPath}
import { readFileSync, writeFileSync } from 'node:fs';
const file = process.argv[2], verb = process.argv[3], db = JSON.parse(readFileSync(file, 'utf8')), { operationId, op, args } = JSON.parse(readFileSync(0, 'utf8'));
const out = { 'git.checkout@1': { candidateSha: '${SHA}' }, 'container.build@1': { imageDigest: db.digest, receipt: { ok: true } }, 'git.tag@1': { tag: args.version, receipt: { ok: true } },
  'release.order@1': { orderId: 'O-1', orderRevision: 'r1' }, 'release.deploy@1': { observedRevision: args.target + '/' + args.batch, deploymentReceipt: { ok: true } }, 'monitor.read@1': { measurements: db.measurements }, 'my.op@1': { word: db.words?.[db.done.filter(d => d.op === op).findIndex(d => d.operationId === operationId) >= 0 ? db.done.filter(d => d.op === op).findIndex(d => d.operationId === operationId) : db.done.filter(d => d.op === op).length] ?? 'hi' } }[op];
const say = v => console.log(JSON.stringify(v)), save = () => writeFileSync(file, JSON.stringify(db)), behave = db.behave[op] ?? 'ok';
if (verb === 'status') { db.asked.push(operationId); save(); const done = db.done.find(d => d.operationId === operationId);
  say(behave === 'running' ? { status: 'running' } : behave === 'mute' ? {} : behave === 'fail' ? { status: 'failed', error: 'platform said no' } : done ? { status: 'confirmed', outputs: out } : { status: 'absent' }); }
else if (behave === 'fail') say({ status: 'failed', error: 'platform said no' });
else if (behave === 'noise') console.log('oops');
else { db.done.push({ operationId, op, args }); save(); if (behave === 'lost' || behave === 'mute') process.exit(9); say(behave === 'running' ? { status: 'running' } : { status: 'confirmed', outputs: behave === 'bad' ? { ...out, imageDigest: 'v1.2.0' } : out }); }
`;
export async function world(t, options = {}) {
  const root = await mkdtemp(join(tmpdir(), 'workflow-check-')), file = join(root, 'platform.json'), program = join(root, 'platform.mjs');
  await writeFile(program, PLATFORM); await chmod(program, 0o700);
  const w = { root, now: 1_800_000_000_000,
    async platform(change) { const db = JSON.parse(await readFile(file, 'utf8').catch(() => 'null')) ?? { digest: D1, measurements: { value: 0.0003, samples: 5000 }, behave: {}, done: [], asked: [] }; change?.(db); await writeFile(file, JSON.stringify(db)); return db; },
    async done(op) { return (await w.platform()).done.filter(d => d.op === op); },
    adapters: ops => writeFile(join(root, 'ops.json'), JSON.stringify({ ops })),
    open() { w.store = new SqliteDocumentStore(join(root, 'w.db')); w.service = new WorkflowService(w.store, root, { clock: () => w.now, pollMs: 1000, ...options }); return w.service; },
    async crash() { await w.service.stop(); w.store.close(); return w.open(); },
    /** Run until nothing moves. */
    async go(id) { for (let i = 0, last = ''; i < 40; i++) { await w.service.tick(); const run = await w.service.run(id), now = JSON.stringify(run); if (now === last && i > 2) return run; last = now; } throw Error('did not come to rest'); } };
  await w.platform();
  w.command = [program, file];
  await w.adapters(Object.fromEntries(['git.checkout@1', 'container.build@1', 'git.tag@1', 'release.order@1', 'release.deploy@1', 'monitor.read@1'].map(op => [op, { command: w.command }])));
  w.open();
  t.after(async () => { await w.service.stop(); w.store.close(); await rm(root, { recursive: true, force: true }); });
  return w;
}
const node = (id, call, bindings, config = {}) => ({ id, call, title: id, config, ...(bindings ? { bindings } : {}) });
const deploy = (id, batch) => node(id, 'release.deploy@1', { orderId: '$step.order.orderId', imageDigest: '$step.build.imageDigest', approvalReceipt: '$step.approve.approvalReceipt' }, { target: 'X', batch });
export const release = (build = 'workflow.build@1') => ({ id: 'release', title: '发布', description: '构建到全量', entry: 'build',
  inputs: { repo: { type: 'string', default: 'r' }, branch: { type: 'string', default: 'main' }, version: { type: 'string', default: 'v1' } },
  outputs: { imageDigest: { type: 'ImageDigest', from: 'build.imageDigest' } },
  nodes: [node('build', build, { repo: '$inputs.repo', branch: '$inputs.branch', version: '$inputs.version' }),
    node('order', 'release.order@1', { imageDigest: '$step.build.imageDigest', environment: '$inputs.branch' }),
    node('approve', 'control.approval@1', { orderId: '$step.order.orderId', orderRevision: '$step.order.orderRevision', imageDigest: '$step.build.imageDigest' }, { timeout: '24h' }),
    deploy('single', '1'), node('observe', 'monitor.read@1', { revision: '$step.single.observedRevision' }, { metric: 'error_rate', window: '5m' }),
    node('gate', 'control.gate@1', { measurements: '$step.observe.measurements' }, { threshold: 'error_rate ≤ 0.1%', minSamples: 1000 }),
    deploy('all', '100%'), node('report', 'tool.report@1'), node('stop', 'control.stop@1')],
  edges: [['build', 'order'], ['order', 'approve'], ['approve', 'single'], ['single', 'observe'], ['observe', 'gate'], ['gate', 'all', 'pass'], ['gate', 'stop', 'fail'], ['gate', 'stop', 'unknown'], ['all', 'report']].map(([from, to, when = 'next']) => ({ from, to, when })) });
export async function publish(service, definition) { const old = await service.definition(definition.id).catch(() => null); const saved = await service.save(definition, old?.revision ?? 0); return (await service.publish(definition.id, saved.revision, 'yan')).versions.at(-1).n; }
let keys = 0;
export const start = (service, over = {}) => service.startRun({ workflow: 'release@v1', mode: 'real', key: 'test-key-' + ++keys, ...over }, 'yan');
