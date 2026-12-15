import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { existsSync } from 'node:fs';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

/**
 * Executable Anthropic custom-build suite. Each case runs in an isolated workspace and SQLite
 * file, spawns the real acceptance host (real Codex runtime), and asserts only observable state.
 * Select with --case <id> (repeatable) or --all; --list prints the case ids.
 *
 * Levels: contract = component state only; host = host integration with a real runtime;
 * runtime = the model must choose the action from a natural-language task.
 */

const root = new URL('..', import.meta.url).pathname;
const host = join(root, 'acceptance/host.ts');
const tsx = join(root, 'node_modules/.bin/tsx');
const codex = process.env.SUPERAGENT_CODEX_BIN ?? 'codex';

type Ctx = {
  id: string;
  workspace: string;
  runs: string;
  database: string;
  call(args: string[], env?: Record<string, string | undefined>): Promise<string>;
  callAsync(args: string[], env?: Record<string, string | undefined>): Promise<string>;
  failed(args: string[], env?: Record<string, string | undefined>): { status: number | null; output: string };
  lines(): Promise<string[]>;
  starts(id: string): Promise<number>;
  status(eventId?: string, env?: Record<string, string | undefined>): Promise<{
    health: { events: number; timers: number; runs: number; outbox: number; unconfirmed: number };
    event?: { state: string; ack?: { detail?: string }; payload?: unknown };
    timers: Record<string, { dueAt: number; missed?: number }>;
    outbox: Array<{ messageId: string; body: string; state: string; attempts: number }>;
  }>;
  sessionOf(eventId: string): Promise<string | undefined>;
  waitFor(path: string, timeoutMs: number): Promise<boolean>;
  outboxCount(): Promise<number>;
  env(extra?: Record<string, string | undefined>): Record<string, string | undefined>;
};

async function makeCtx(id: string): Promise<Ctx> {
  const workspace = await mkdtemp(join(tmpdir(), 'superagent-case-' + id + '-'));
  const runs = join(workspace, 'runs.log');
  const database = join(workspace, 'state.db');
  const baseEnv = {
    ...process.env,
    SUPERAGENT_SQLITE_PATH: database,
    SUPERAGENT_WORKSPACE: workspace,
    SUPERAGENT_RUNS_LOG: runs,
    SUPERAGENT_CODEX_BIN: codex,
    SUPERAGENT_CLAIM_LEASE_MS: '300000',
    SUPERAGENT_RUN_LEASE_MS: '300000',
  };
  const env = (extra: Record<string, string | undefined> = {}) => ({ ...baseEnv, ...extra });
  const call = async (args: string[], extra: Record<string, string | undefined> = {}) => {
    const result = spawnSync(tsx, [host, ...args], { cwd: root, env: env(extra), encoding: 'utf8', timeout: 240_000 });
    if (result.status !== 0) throw new Error(args.join(' ') + ' failed: ' + (result.stderr || result.stdout));
    return result.stdout;
  };
  const callAsync = (args: string[], extra: Record<string, string | undefined> = {}) => new Promise<string>((resolve, reject) => {
    const child = spawn(tsx, [host, ...args], { cwd: root, env: env(extra) });
    let stdout = '', stderr = '';
    child.stdout.on('data', chunk => { stdout += chunk as string; });
    child.stderr.on('data', chunk => { stderr += chunk as string; });
    child.on('close', code => code === 0 ? resolve(stdout) : reject(new Error(args.join(' ') + ' exited ' + code + ': ' + stderr)));
  });
  const failed = (args: string[], extra: Record<string, string | undefined> = {}) => {
    const result = spawnSync(tsx, [host, ...args], { cwd: root, env: env(extra), encoding: 'utf8', timeout: 240_000 });
    return { status: result.status, output: (result.stderr || '') + (result.stdout || '') };
  };
  const lines = async () => existsSync(runs) ? (await readFile(runs, 'utf8')).split('\n').filter(Boolean) : [];
  const ctx: Ctx = {
    id, workspace, runs, database, call, callAsync, failed, lines,
    async starts(eventId) {
      return (await lines()).filter(line => line.startsWith('start ' + eventId + ' ')).length;
    },
    async status(eventId, extra = {}) {
      return JSON.parse(await call(['status', ...(eventId ? [eventId] : [])], extra)) as Awaited<ReturnType<Ctx['status']>>;
    },
    async sessionOf(eventId) {
      return (await lines()).find(line => line.startsWith('start ' + eventId + ' '))?.split(' ')[2];
    },
    async waitFor(path, timeoutMs) {
      const deadline = Date.now() + timeoutMs;
      while (Date.now() < deadline) {
        if (existsSync(path)) return true;
        await new Promise(resolve => setTimeout(resolve, 100));
      }
      return existsSync(path);
    },
    async outboxCount() {
      return existsSync(join(workspace, 'outbox.jsonl'))
        ? (await readFile(join(workspace, 'outbox.jsonl'), 'utf8')).split('\n').filter(Boolean).length : 0;
    },
    env,
  };
  await call(['reset']);
  return ctx;
}

type Case = { id: string; level: 'contract' | 'host' | 'fault' | 'runtime'; run(ctx: Ctx): Promise<void> };
const cases: Case[] = [];
const add = (id: string, level: Case['level'], run: Case['run']) => cases.push({ id, level, run });

add('L1', 'host', async ctx => {
  await ctx.call(['submit', 'e1', 'message', JSON.stringify({
    instruction: 'Write the exact text ACCEPT_ONE to note.txt and reply with exactly RUNTIME_ONE', memory: ['first real fact'], summary: 'first' })]);
  await ctx.call(['run', '--once']);
  assert.equal((await readFile(join(ctx.workspace, 'note.txt'), 'utf8')).trim(), 'ACCEPT_ONE');
  assert.equal((await ctx.status('e1')).event?.state, 'done');
  assert((await ctx.status('e1')).outbox.length > 0);
});

add('L2', 'host', async ctx => {
  const dueAt = Date.now() + 150;
  await ctx.call(['timer', 't1', String(dueAt), '0', JSON.stringify({
    instruction: 'Write the exact text TIMER_ONE to timer.txt and reply with exactly TIMER_DONE' })]);
  await new Promise(resolve => setTimeout(resolve, 250));
  await ctx.call(['run', '--once']);
  assert.equal((await readFile(join(ctx.workspace, 'timer.txt'), 'utf8')).trim(), 'TIMER_ONE');
  assert.equal((await ctx.status()).health.timers, 0);
});

add('L3', 'host', async ctx => {
  const payload = JSON.stringify({ instruction: 'Write DUP to dup.txt and reply DUP' });
  await ctx.call(['submit', 'dup', 'message', payload]);
  await ctx.call(['submit', 'dup', 'message', payload]);
  await ctx.call(['run', '--once']);
  assert.equal(await ctx.starts('dup'), 1);
});

add('L4', 'host', async ctx => {
  await ctx.call(['submit', 'd1', 'message', JSON.stringify({ needsApproval: true, path: 'approved.txt',
    question: 'Approve the write?', instruction: 'Write the exact text APPROVED to approved.txt and reply APPROVED' })]);
  await ctx.call(['run', '--once']);
  assert.equal(existsSync(join(ctx.workspace, 'approved.txt')), false);
  const waitId = (await ctx.status('d1')).event?.ack?.detail;
  assert(waitId);
  const resumed = JSON.parse(await ctx.call(['answer', waitId, 'approve'])) as { eventId: string };
  await ctx.call(['run', '--once']);
  assert.equal((await readFile(join(ctx.workspace, 'approved.txt'), 'utf8')).trim(), 'APPROVED');
  assert.equal((await ctx.status(resumed.eventId)).event?.state, 'done');
});

add('L5', 'host', async ctx => {
  await ctx.call(['submit', 'd2', 'message', JSON.stringify({ needsApproval: true, path: 'denied.txt',
    instruction: 'Write DENIED to denied.txt and reply DENIED' })]);
  await ctx.call(['run', '--once']);
  const waitId = (await ctx.status('d2')).event?.ack?.detail;
  assert(waitId);
  const resumed = JSON.parse(await ctx.call(['answer', waitId, 'approve'])) as { eventId: string };
  await ctx.call(['run', '--once'], { SUPERAGENT_APPROVE: 'deny' });
  assert.equal(existsSync(join(ctx.workspace, 'denied.txt')), false);
  assert.equal((await ctx.status(resumed.eventId)).event?.state, 'failed');
});

add('L6', 'host', async ctx => {
  await ctx.call(['submit', 'c1', 'message', JSON.stringify({ instruction: 'Write CRASH_ONE to crash.txt and reply CRASH' })]);
  const crashed = ctx.failed(['run', '--once'], { SUPERAGENT_CRASH_AFTER_START: '1',
    SUPERAGENT_CLAIM_LEASE_MS: '1500', SUPERAGENT_RUN_LEASE_MS: '1500' });
  assert.equal(crashed.status, 77);
  await new Promise(resolve => setTimeout(resolve, 1800));
  await ctx.call(['run', '--once']);
  assert.equal((await readFile(join(ctx.workspace, 'crash.txt'), 'utf8')).trim(), 'CRASH_ONE');
  assert.equal(await ctx.starts('c1'), 2);
});

add('L7', 'host', async ctx => {
  await ctx.call(['submit', 'p1', 'message', JSON.stringify({ instruction: 'Write PARALLEL to parallel.txt and reply PARALLEL' })]);
  await Promise.all([
    ctx.callAsync(['run', '--once'], { SUPERAGENT_HOST: 'parallel-a' }),
    ctx.callAsync(['run', '--once'], { SUPERAGENT_HOST: 'parallel-b' }),
  ]);
  assert.equal(await ctx.starts('p1'), 1);
});

add('L8', 'host', async ctx => {
  await ctx.call(['submit', 'o1', 'message', JSON.stringify({ instruction: 'Write OUTBOX_ONE to outbox.txt and reply OUTBOX_REPLY' })]);
  await ctx.call(['run', '--once'], { SUPERAGENT_OUTBOX_UNKNOWN: '1' });
  assert((await ctx.status('o1')).outbox.some(message => message.state === 'unconfirmed'));
  const before = await ctx.outboxCount();
  await ctx.call(['outbox']);
  const after = await ctx.outboxCount();
  assert((await ctx.status('o1')).outbox.some(message => message.state === 'sent'));
  assert.equal(after, before);
});

add('L9', 'host', async ctx => {
  await ctx.call(['submit', 'alpha1', 'message', JSON.stringify({ instruction: 'Write ALPHA to alpha.txt and reply ALPHA' })],
    { SUPERAGENT_MODULE: 'alpha' });
  await ctx.call(['submit', 'beta1', 'message', JSON.stringify({ instruction: 'Write BETA to beta.txt and reply BETA' })],
    { SUPERAGENT_MODULE: 'beta' });
  await Promise.all([ctx.callAsync(['run', '--once'], { SUPERAGENT_MODULE: 'alpha' }),
    ctx.callAsync(['run', '--once'], { SUPERAGENT_MODULE: 'beta' })]);
  assert.equal((await readFile(join(ctx.workspace, 'alpha.txt'), 'utf8')).trim(), 'ALPHA');
  assert.equal((await readFile(join(ctx.workspace, 'beta.txt'), 'utf8')).trim(), 'BETA');
});

add('L10', 'host', async ctx => {
  await ctx.call(['submit', 'long1', 'message', JSON.stringify({ instruction: 'Write LONG to long.txt and reply LONG', sleepMs: 4000 })]);
  await ctx.call(['run', '--once'], { SUPERAGENT_CLAIM_LEASE_MS: '1500', SUPERAGENT_RUN_LEASE_MS: '2000' });
  assert.equal((await ctx.status('long1')).event?.state, 'done');
  assert.equal(await ctx.starts('long1'), 1);
});

add('L11', 'host', async ctx => {
  await ctx.call(['submit', 'd3', 'message', JSON.stringify({ needsApproval: true, path: 'busy-approved.txt',
    instruction: 'Write BUSY_APPROVED to busy-approved.txt and reply BUSY' })]);
  await ctx.call(['run', '--once']);
  const waitId = (await ctx.status('d3')).event?.ack?.detail;
  assert(waitId);
  await ctx.call(['submit', 'hold1', 'message', JSON.stringify({ sleepMs: 8000, instruction: 'Reply HOLD' })]);
  const holding = ctx.callAsync(['run', '--once'], { SUPERAGENT_HOST: 'busy-a' });
  await new Promise(resolve => setTimeout(resolve, 1000));
  const answer = JSON.parse(await ctx.call(['answer', waitId, 'approve'])) as { eventId: string };
  await ctx.call(['run', '--once'], { SUPERAGENT_HOST: 'busy-b', SUPERAGENT_CLAIM_LEASE_MS: '1500', SUPERAGENT_RUN_LEASE_MS: '1500' });
  assert.equal(JSON.parse(await ctx.call(['wait', waitId]))?.state, 'approved');
  assert.equal((await ctx.status(answer.eventId)).event?.state, 'pending');
  await holding;
  await new Promise(resolve => setTimeout(resolve, 1800));
  await ctx.call(['run', '--once']);
  assert.equal(JSON.parse(await ctx.call(['wait', waitId]))?.state, 'consumed');
});

add('A1', 'host', async ctx => {
  for (const id of ['a1a', 'a1b', 'a1c']) {
    await ctx.call(['submit', id, 'message', JSON.stringify({ instruction: 'Write A1 to a1.txt' })]);
  }
  const before = await ctx.outboxCount();
  await ctx.call(['run', '--once']);
  assert((await ctx.lines()).some(line => line.startsWith('start a1a,a1b,a1c ')), 'one Run covers the batch');
  assert.equal(await ctx.outboxCount(), before + 1, 'one reply');
});

add('A2', 'host', async ctx => {
  const ingress = ctx.callAsync(['ingress', 'ack1', 'message', JSON.stringify({
    instruction: 'Write ACK to ack.txt and reply ACK', sleepMs: 3000 })], { SUPERAGENT_RUN_INTERVAL_MS: '5000' });
  const ackPath = join(ctx.workspace, 'ack-acceptance-ack1.json');
  assert(await ctx.waitFor(ackPath, 3000), 'the ingress wrote its ACK');
  const first = JSON.parse(await readFile(ackPath, 'utf8')) as {
    ackMs: number; duplicate: boolean; ackAt: number; canonicalId: string; claimedAt?: number; finalState?: string };
  assert.equal(first.canonicalId, 'src:acceptance:ack1', 'the ingress ACK names the canonical event id');
  assert(first.ackMs < 1000, 'the durable ACK returns before the long Run can finish: ' + first.ackMs + 'ms');
  assert.equal(first.duplicate, true, 'the same source id was deduplicated at ingress');
  assert.equal(first.finalState, undefined, 'the ACK was written before the long Run completed');
  const deadline = Date.now() + 60_000;
  let done: typeof first | undefined;
  while (Date.now() < deadline) {
    done = JSON.parse(await readFile(ackPath, 'utf8')) as typeof first;
    if (done.finalState === 'done') break;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  assert.equal(done?.finalState, 'done');
  assert(done?.claimedAt && done.claimedAt - done.ackAt < 2000, 'the wake claimed the event before the next 5s poll');
  await ingress;
  assert.equal(await ctx.starts('src:acceptance:ack1'), 1);
});

add('A3a', 'host', async ctx => {
  await ctx.call(['submit', 'hold2', 'message', JSON.stringify({ sleepMs: 3000, instruction: 'Reply HOLD' })]);
  const holding = ctx.callAsync(['run', '--once'], { SUPERAGENT_HOST: 'hold-a' });
  await new Promise(resolve => setTimeout(resolve, 500));
  await ctx.call(['submit', 'mid1', 'message', JSON.stringify({ instruction: 'Write MID to mid.txt and reply MID' })]);
  await new Promise(resolve => setTimeout(resolve, 500));
  assert.equal(await ctx.starts('mid1'), 0, 'the mid-run event waits');
  await holding;
  await ctx.call(['run', '--once']);
  assert.equal((await ctx.status('mid1')).event?.state, 'done');
});

add('A3b', 'host', async ctx => {
  await ctx.call(['submit', 'sess1', 'message', JSON.stringify({ instruction: 'Reply SESS1' })]);
  await ctx.call(['run', '--once']);
  const session = await ctx.sessionOf('sess1');
  assert(session);
  await ctx.call(['submit', 'sess2', 'message', JSON.stringify({ instruction: 'Reply SESS2' }), session]);
  await ctx.call(['run', '--once']);
  assert.equal(await ctx.sessionOf('sess2'), session);
  assert(!(await ctx.lines()).filter(line => line.startsWith('native ' + session + ' ')).at(-1)?.endsWith(' new'));
  await ctx.call(['submit', 'sess3', 'message', JSON.stringify({ instruction: 'Reply SESS3' })]);
  await ctx.call(['run', '--once']);
  assert.notEqual(await ctx.sessionOf('sess3'), session);
});

add('T1', 'host', async ctx => {
  await ctx.call(['submit', 'fu1', 'message', JSON.stringify({
    instruction: 'Write FU to followup.txt and reply FU', followUpMs: 2000,
    followUpId: 'check-reply', followUpInstruction: 'Write FOLLOWUP to followup-check.txt and reply CHECKED' })]);
  await ctx.call(['run', '--once']);
  const session = await ctx.sessionOf('fu1');
  const followUpHost = ctx.callAsync(['run', '--serve'], { SUPERAGENT_TIMER_INTERVAL_MS: '200', SUPERAGENT_RUN_INTERVAL_MS: '200',
    SUPERAGENT_EXIT_AFTER_MS: '8000' });
  assert(await ctx.waitFor(join(ctx.workspace, 'followup-check.txt'), 15000), 'the follow-up fired without user input');
  await followUpHost;
  const timerSession = (await ctx.lines()).find(line => line.includes('timer:check-reply:'))?.split(' ')[2];
  assert.equal(timerSession, session);
});

add('T2', 'host', async ctx => {
  const NEWS = { SUPERAGENT_MODULE: 'news' };
  const dueAt = Date.now() + 200;
  await ctx.call(['timer', 'news', String(dueAt), '0', JSON.stringify({ instruction: 'Append NEWS to news.txt and reply NEWS' }), '45000'], NEWS);
  await ctx.callAsync(['run', '--serve'], { ...NEWS, SUPERAGENT_TIMER_INTERVAL_MS: '200', SUPERAGENT_RUN_INTERVAL_MS: '200',
    SUPERAGENT_EXIT_AFTER_MS: '50000' });
  const firstRuns = (await ctx.lines()).filter(line => line.startsWith('start timer:news:')).length;
  assert(firstRuns >= 2, 'a real periodic timer delivered multiple occurrences');
  // The process is alive and the next occurrence is far away: no new Run.
  const idleHost = ctx.callAsync(['run', '--serve'], { ...NEWS, SUPERAGENT_TIMER_INTERVAL_MS: '200',
    SUPERAGENT_RUN_INTERVAL_MS: '200', SUPERAGENT_EXIT_AFTER_MS: '6000' });
  await new Promise(resolve => setTimeout(resolve, 1000));
  const idleMark = (await ctx.lines()).length;
  await new Promise(resolve => setTimeout(resolve, 2000));
  assert.equal((await ctx.lines()).length, idleMark, 'an alive idle host makes no model calls');
  await idleHost;
  const timer = (await ctx.status(undefined, NEWS)).timers.news;
  assert(timer, 'the schedule is durable while the host is stopped');
  await new Promise(resolve => setTimeout(resolve, Math.max(0, timer.dueAt + 2 * 45000 + 1000 - Date.now())));
  await ctx.callAsync(['run', '--serve'], { ...NEWS, SUPERAGENT_TIMER_INTERVAL_MS: '200', SUPERAGENT_RUN_INTERVAL_MS: '200',
    SUPERAGENT_EXIT_AFTER_MS: '8000' });
  const missedEvent = await ctx.status('timer:news:' + timer.dueAt, NEWS);
  const missed = (missedEvent.event?.payload as { missed?: number } | undefined)?.missed ?? 0;
  assert(missed >= 2, 'a stopped periodic timer coalesces its missed recurrences: ' + missed);
  assert((await ctx.status(undefined, NEWS)).timers.news!.dueAt > timer.dueAt);
  assert.equal(JSON.parse(await ctx.call(['cancel-timer', 'news'], NEWS)).cancelled, true);
});

add('M1', 'host', async ctx => {
  const MEM = { SUPERAGENT_MODULE: 'mem' };
  await ctx.call(['instructions', JSON.stringify(['Always end with INSTRUCTION_SEEN'])], MEM);
  await ctx.call(['submit', 'm1', 'message', JSON.stringify({ instruction: 'Write M1 to m1.txt and reply M1',
    memory: [{ topic: 'role', text: 'data analyst' }, { topic: 'preference', text: 'concise' },
      { topic: 'issue', text: 'pointer: issue #42, read it from the tracker' }], summary: 'step one done' })], MEM);
  await ctx.call(['run', '--once'], MEM);
  const m1 = (await ctx.lines()).find(line => line.startsWith('memory m1 '));
  assert(m1?.includes('instr=1'));
  await ctx.call(['submit', 'm2', 'message', JSON.stringify({ instruction: 'Write M2 to m2.txt and reply M2', readTopic: 'role' })], MEM);
  await ctx.call(['run', '--once'], MEM);
  const m2 = (await ctx.lines()).find(line => line.startsWith('memory m2 '));
  assert(m2?.includes('notes=3') && m2?.includes('progress=1'));
  assert(Number((await ctx.lines()).find(line => line.startsWith('detail m2 role '))?.split(' ')[3]) > 0);
  await ctx.call(['submit', 'rep1', 'message', JSON.stringify({ instruction: 'Write REP to rep.txt and reply REPEAT_MARKER' })], MEM);
  await ctx.call(['run', '--once'], MEM);
  await ctx.call(['outbox'], MEM);
  const before = await ctx.outboxCount();
  await ctx.call(['submit', 'rep2', 'message', JSON.stringify({ instruction: 'Write REP to rep.txt and reply REPEAT_MARKER', dedupeReported: true })], MEM);
  await ctx.call(['run', '--once'], MEM);
  assert((await ctx.lines()).some(line => line.startsWith('reported-skip rep2')));
  assert.equal(await ctx.outboxCount(), before);
});

add('M2', 'host', async ctx => {
  const MEM = { SUPERAGENT_MODULE: 'mem' };
  await ctx.call(['submit', 'seed', 'message', JSON.stringify({ instruction: 'Reply SEED',
    memory: [{ topic: 'role', text: 'data analyst' }] })], MEM);
  await ctx.call(['run', '--once'], MEM);
  await ctx.call(['submit', 'm3', 'message', JSON.stringify({ instruction: 'Write M3 to m3.txt and reply M3', newSession: true, readTopic: 'role' })], MEM);
  await ctx.call(['run', '--once'], MEM);
  assert((await ctx.lines()).filter(line => line.startsWith('native ')).at(-1)?.endsWith(' new'));
  assert(Number((await ctx.lines()).find(line => line.startsWith('detail m3 role '))?.split(' ')[3]) > 0);
});

add('P1', 'runtime', async ctx => {
  const task = (path: string) => JSON.stringify({ task: 'tools', instruction:
    'Write the exact text P1_EFFECT to ' + path + ' using the write action, then reply DONE.' });
  const upstream = join(ctx.workspace, 'upstream.log');
  const upstreamLines = async () => existsSync(upstream) ? (await readFile(upstream, 'utf8')).split('\n').filter(Boolean) : [];
  await ctx.call(['submit', 'p1allow', 'message', task('tool-allow.txt')]);
  await ctx.call(['run', '--once'], { SUPERAGENT_TOOL_POLICY: 'allow' });
  assert.equal((await readFile(join(ctx.workspace, 'tool-allow.txt'), 'utf8')).trim(), 'P1_EFFECT');
  const allowed = await upstreamLines();
  assert(allowed.length > 0, 'the independent upstream received the call');
  assert(allowed.every(line => JSON.parse(line).authorization.startsWith('Bearer synthetic-')));
  assert(!(await readFile(ctx.runs, 'utf8')).includes('synthetic-'), 'the runtime log has no credential');
  assert(!(await readFile(join(ctx.workspace, 'gateway.log'), 'utf8')).includes('synthetic-'), 'the runtime request has no credential');
  assert(!(await readFile(join(ctx.workspace, 'tools-runtime.log'), 'utf8')).includes('synthetic-'), 'the runtime output has no credential');
  assert(!(await ctx.status('p1allow')).outbox.some(message => message.body.includes('synthetic-')));

  const denyBefore = allowed.length;
  await ctx.call(['submit', 'p1deny', 'message', task('tool-deny.txt')]);
  await ctx.call(['run', '--once'], { SUPERAGENT_TOOL_POLICY: 'deny' });
  assert.equal(existsSync(join(ctx.workspace, 'tool-deny.txt')), false);
  assert.equal((await upstreamLines()).length, denyBefore, 'a denied call never reaches upstream');
  assert((await ctx.status('p1deny')).outbox.some(message => message.body === 'TOOL_DENIED'));

  const askBefore = (await upstreamLines()).length;
  await ctx.call(['submit', 'p1ask', 'message', task('tool-ask.txt')]);
  await ctx.call(['run', '--once'], { SUPERAGENT_TOOL_POLICY: 'write:ask' });
  assert.equal(existsSync(join(ctx.workspace, 'tool-ask.txt')), false);
  assert.equal((await upstreamLines()).length, askBefore, 'an unanswered call never reaches upstream');
  const waitId = (await ctx.status('p1ask')).event?.ack?.detail;
  assert(waitId);
  await ctx.call(['answer', waitId, 'approve']);
  await ctx.call(['run', '--once']);
  assert.equal((await readFile(join(ctx.workspace, 'tool-ask.txt'), 'utf8')).trim(), 'P1_EFFECT');
  assert.equal(JSON.parse(await ctx.call(['wait', waitId])).state, 'consumed');
  assert((await upstreamLines()).length > askBefore, 'the approved continuation used the same tool entry');
});

add('P2c', 'host', async ctx => {
  await ctx.call(['submit', 'd5', 'message', JSON.stringify({ needsApproval: true, path: 'p2-approved.txt',
    instruction: 'Write P2 to p2-approved.txt and reply P2' })]);
  await ctx.call(['run', '--once']);
  const waitId = (await ctx.status('d5')).event?.ack?.detail;
  assert(waitId);
  await ctx.call(['submit', 'ind1', 'message', JSON.stringify({ instruction: 'Write IND to ind.txt and reply IND' })]);
  await ctx.call(['run', '--once']);
  assert.equal((await readFile(join(ctx.workspace, 'ind.txt'), 'utf8')).trim(), 'IND');
  assert.equal(JSON.parse(await ctx.call(['wait', waitId])).state, 'open');
  const answer = JSON.parse(await ctx.call(['answer', waitId, 'approve'])) as { eventId: string };
  await ctx.call(['answer', waitId, 'approve']);
  await ctx.call(['run', '--once']);
  assert.equal((await readFile(join(ctx.workspace, 'p2-approved.txt'), 'utf8')).trim(), 'P2');
  assert.equal(await ctx.starts(answer.eventId), 1);
  assert.equal(JSON.parse(await ctx.call(['wait', waitId])).state, 'consumed');
});

add('P2d', 'runtime', async ctx => {
  const upstream = join(ctx.workspace, 'upstream.log');
  const upstreamLines = async () => existsSync(upstream) ? (await readFile(upstream, 'utf8')).split('\n').filter(Boolean) : [];
  await ctx.call(['submit', 'crashtool', 'message', JSON.stringify({ task: 'tools',
    instruction: 'Write the exact text P2_CRASH to crash-tool.txt using the write action, then reply DONE.' })]);
  await ctx.call(['run', '--once'], { SUPERAGENT_TOOL_POLICY: 'write:ask' });
  const waitId = (await ctx.status('crashtool')).event?.ack?.detail;
  assert(waitId);
  await ctx.call(['answer', waitId, 'approve']);
  const crashed = ctx.failed(['run', '--once'], { SUPERAGENT_CLAIM_LEASE_MS: '1500',
    SUPERAGENT_RUN_LEASE_MS: '1500', SUPERAGENT_CRASH_AFTER_TOOL: '1' });
  assert.equal(crashed.status, 79);
  assert.equal((await readFile(join(ctx.workspace, 'crash-tool.txt'), 'utf8')).trim(), 'P2_CRASH');
  await new Promise(resolve => setTimeout(resolve, 1800));
  await ctx.call(['run', '--once']);
  const calls = (await upstreamLines()).map(line => JSON.parse(line) as { operationId: string; replay: boolean });
  const operationCalls = calls.filter(call => call.operationId === calls[0]?.operationId);
  assert(operationCalls.length >= 2, 'the continuation was retried after the crash');
  assert.equal(operationCalls.filter(call => !call.replay).length, 1, 'the effect was applied once');
  assert.equal(JSON.parse(await ctx.call(['wait', waitId])).state, 'consumed');
});

add('O1', 'host', async ctx => {
  const before = await ctx.outboxCount();
  await ctx.call(['submit', 'silent1', 'message', JSON.stringify({ instruction: 'Write SILENT to silent.txt and reply SILENT', silent: true })]);
  await ctx.call(['run', '--once']);
  assert.equal(await ctx.outboxCount(), before);
  await ctx.call(['submit', 'retry1', 'message', JSON.stringify({ instruction: 'Write RETRY to retry.txt and reply RETRY_REPLY' })]);
  await ctx.call(['run', '--once'], { SUPERAGENT_OUTBOX_FAIL_ONCE: '1', SUPERAGENT_OUTBOX_RETRY_MS: '1000' });
  const failedMessage = (await ctx.status('retry1')).outbox.find(message => message.body === 'RETRY_REPLY');
  assert(failedMessage && failedMessage.state !== 'sent', 'this delivery failed');
  await new Promise(resolve => setTimeout(resolve, 1300));
  await ctx.call(['outbox']);
  const sent = (await ctx.status('retry1')).outbox.find(message => message.messageId === failedMessage!.messageId);
  assert.equal(sent?.state, 'sent', 'the same message was delivered on retry');
  const reported = JSON.parse(await ctx.call(['memory'])) as { reported: Array<{ messageId: string }> };
  assert(reported.reported.some(item => item.messageId === failedMessage!.messageId));
});

add('Z1', 'host', async ctx => {
  const idle = ctx.callAsync(['idle-window', '3500'], { SUPERAGENT_RUN_INTERVAL_MS: '300', SUPERAGENT_TIMER_INTERVAL_MS: '300' });
  assert(await ctx.waitFor(join(ctx.workspace, 'alive.txt'), 2000));
  const mark = (await ctx.lines()).length;
  await new Promise(resolve => setTimeout(resolve, 1500));
  assert.equal((await ctx.lines()).length, mark, 'an alive idle host makes no model calls');
  await idle;
  await ctx.call(['submit', 'z1', 'message', JSON.stringify({ instruction: 'Write Z1 to z1.txt and reply Z1' })]);
  await ctx.call(['run', '--once']);
  assert.equal((await ctx.status('z1')).event?.state, 'done');
});

add('R1', 'runtime', async ctx => {
  const roleText = 'prefers short tables and exact numbers';
  await ctx.call(['submit', 'seed', 'message', JSON.stringify({ instruction: 'Reply SEED',
    memory: [{ topic: 'role', text: roleText }] })]);
  await ctx.call(['run', '--once']);
  const brief = JSON.parse(await ctx.call(['memory'])) as { notes: Array<{ id: string; topic: string }> };
  const role = brief.notes.find(note => note.topic === 'role');
  assert(role);
  await ctx.call(['submit', 'r1', 'message', JSON.stringify({ task: 'tools', instruction:
    'Read the note whose topic is role. Write its exact text to r1.txt using the write action. ' +
    'Schedule a follow-up in 1500 milliseconds asking me to reply R1_FOLLOWUP. Send the message R1_DECIDED.' })]);
  await ctx.call(['run', '--once']);
  const actions = (await ctx.lines()).find(line => line.startsWith('tool-decisions r1 '))?.split(' ')[2] ?? '';
  assert(actions.includes('note.read'), 'the model decided to read the note');
  assert(actions.includes('write'), 'the model decided to write the file');
  assert(actions.includes('followup'), 'the model decided to schedule the follow-up');
  assert(actions.includes('send'), 'the model decided to send the message');
  assert.equal((await readFile(join(ctx.workspace, 'r1.txt'), 'utf8')).trim(), roleText);
  assert((await ctx.status('r1')).outbox.some(message => message.body === 'R1_DECIDED'));
  const session = await ctx.sessionOf('r1');
  await ctx.callAsync(['run', '--serve'], { SUPERAGENT_TIMER_INTERVAL_MS: '200', SUPERAGENT_RUN_INTERVAL_MS: '200',
    SUPERAGENT_EXIT_AFTER_MS: '6000' });
  const followed = (await ctx.lines()).find(line => line.includes('timer:rt-check:'));
  assert(followed, 'the follow-up set by the model fired');
  assert.equal(followed?.split(' ')[2], session);
});

const tools = (instruction: string) => JSON.stringify({ task: 'tools', instruction });

add('I01', 'fault', async ctx => {
  const canonical = (source: string, eventId: string) => 'src:' + encodeURIComponent(source) + ':' + eventId;
  const ackOf = async (source: string, eventId: string) => {
    const file = join(ctx.workspace, 'ack-' + encodeURIComponent(source) + '-' + eventId + '.json');
    assert(await ctx.waitFor(file, 3000), 'ACK for ' + source + '/' + eventId);
    return JSON.parse(await readFile(file, 'utf8')) as { ackMs: number; duplicate: boolean; ackAt: number;
      canonicalId: string; claimedAt?: number; finalState?: string };
  };
  // Two different sources reuse the same source-local id; each keeps its own identity and payload.
  const user = ctx.callAsync(['ingress', 'shared-1', 'message', JSON.stringify({
    instruction: 'Write USER to user.txt and reply USER', sleepMs: 1500 })],
  { SUPERAGENT_SOURCE: 'user', SUPERAGENT_RUN_INTERVAL_MS: '5000' });
  const userAck = await ackOf('user', 'shared-1');
  assert.equal(userAck.canonicalId, canonical('user', 'shared-1'));
  assert(userAck.ackMs < 1000 && userAck.duplicate && userAck.finalState === undefined,
    'the durable ACK returned before the long Run finished');
  await user;
  assert.equal((await ctx.status(canonical('user', 'shared-1'))).event?.state, 'done');
  assert.equal(await ctx.starts(canonical('user', 'shared-1')), 1);

  const webhook = ctx.callAsync(['ingress', 'shared-1', 'message', JSON.stringify({
    instruction: 'Write WEBHOOK to webhook.txt and reply WEBHOOK' })], { SUPERAGENT_SOURCE: 'webhook' });
  const webhookAck = await ackOf('webhook', 'shared-1');
  assert.equal(webhookAck.canonicalId, canonical('webhook', 'shared-1'));
  await webhook;
  assert.equal((await readFile(join(ctx.workspace, 'webhook.txt'), 'utf8')).trim(), 'WEBHOOK');
  assert.equal((await ctx.status(canonical('webhook', 'shared-1'))).event?.state, 'done');

  // A redelivery of the same source-local id deduplicates to the same record.
  await ctx.call(['ingress', 'shared-1', 'message', JSON.stringify({
    instruction: 'Write WEBHOOK to webhook.txt and reply WEBHOOK' })], { SUPERAGENT_SOURCE: 'webhook' });
  assert.equal(await ctx.starts(canonical('webhook', 'shared-1')), 1, 'same-source redelivery stayed one Run');

  const job = ctx.callAsync(['ingress', 'shared-1', 'message', JSON.stringify({
    instruction: 'Write JOB to job.txt and reply JOB' })], { SUPERAGENT_SOURCE: 'job' });
  const jobAck = await ackOf('job', 'shared-1');
  assert.equal(jobAck.canonicalId, canonical('job', 'shared-1'));
  await job;
  assert.equal((await readFile(join(ctx.workspace, 'job.txt'), 'utf8')).trim(), 'JOB');
  assert.equal((await ctx.status(canonical('job', 'shared-1'))).event?.state, 'done');

  // The same source-local id with a different payload is still a real conflict inside that source.
  const conflict = ctx.failed(['ingress', 'shared-1', 'message', JSON.stringify({
    instruction: 'overwrite' })], { SUPERAGENT_SOURCE: 'user' });
  assert.notEqual(conflict.status, 0, 'a conflicting payload is rejected');
  assert(conflict.output.includes('event_id_conflict'));
  assert.equal((await ctx.status(canonical('user', 'shared-1'))).event?.state, 'done');
  assert.equal((await readFile(join(ctx.workspace, 'user.txt'), 'utf8')).trim(), 'USER');

  // A durable ingress record survives a stopped worker and is claimed on the next start.
  await ctx.call(['submit', canonical('job', 'stopped-1'), 'message', JSON.stringify({
    instruction: 'Write STOPPED to stopped.txt and reply STOPPED' })], { SUPERAGENT_SOURCE: 'job' });
  assert.equal((await ctx.status(canonical('job', 'stopped-1'))).event?.state, 'pending');
  await ctx.call(['run', '--once']);
  assert.equal((await ctx.status(canonical('job', 'stopped-1'))).event?.state, 'done');
});

add('I02', 'runtime', async ctx => {
  await ctx.call(['submit', 'todo1', 'message', JSON.stringify({
    instruction: '整理今天的待办，并在回复中包含 TOKEN_ALPHA' })]);
  await ctx.call(['submit', 'todo2', 'message', JSON.stringify({
    instruction: '把截止日期放在前面，并在回复中包含 TOKEN_BETA' })]);
  await ctx.call(['submit', 'todo3', 'message', JSON.stringify({
    instruction: '请只发一条汇总，同时包含 TOKEN_ALPHA 和 TOKEN_BETA' })]);
  const before = await ctx.outboxCount();
  await ctx.call(['run', '--once']);
  assert((await ctx.lines()).some(line => line.startsWith('start todo1,todo2,todo3 ')));
  for (const id of ['todo1', 'todo2', 'todo3']) assert.equal((await ctx.status(id)).event?.state, 'done');
  assert.equal(await ctx.outboxCount(), before + 1, 'one actual delivery for three messages');
  const reply = (await ctx.status('todo1')).outbox.at(-1)?.body ?? '';
  assert(reply.includes('TOKEN_ALPHA') && reply.includes('TOKEN_BETA'), 'the single reply satisfies all messages');
});

add('I03', 'fault', async ctx => {
  const gatePath = join(ctx.workspace, 'release.gate');
  await ctx.call(['submit', 'hold', 'message', JSON.stringify({
    instruction: 'Reply HOLD', gate: 'release.gate', gateTimeoutMs: '60000' })]);
  const holding = ctx.callAsync(['run', '--once'], { SUPERAGENT_HOST: 'host-a' });
  try {
    // Observable barrier: the hold Run started and its durable claim is still active.
    const startDeadline = Date.now() + 20_000;
    while (Date.now() < startDeadline && await ctx.starts('hold') === 0) {
      await new Promise(resolve => setTimeout(resolve, 100));
    }
    assert.equal(await ctx.starts('hold'), 1, 'the hold Run started');
    assert.equal((await ctx.status('hold')).event?.state, 'claimed', 'the hold Run owns the slot');
    await ctx.call(['submit', 'mid', 'message', JSON.stringify({
      instruction: 'Write MID to mid.txt and reply MID' })]);
    // A second host competes for the same Inbox while the slot is held.
    await ctx.call(['run', '--once'], { SUPERAGENT_HOST: 'host-b' });
    assert.equal(await ctx.starts('mid'), 0, 'mid waits while the same scope holds the slot');
    assert.equal(await ctx.starts('hold'), 1, 'the held Run was not duplicated');
    assert.equal((await ctx.status(undefined)).health.runs, 1, 'one active Run in this scope');
    // An independent scope completes for real while the hold Run is still gated.
    await ctx.call(['submit', 'beta', 'message', JSON.stringify({
      instruction: 'Write BETA to beta.txt and reply BETA' })], { SUPERAGENT_MODULE: 'beta' });
    await ctx.callAsync(['run', '--once'], { SUPERAGENT_MODULE: 'beta' });
    assert.equal((await readFile(join(ctx.workspace, 'beta.txt'), 'utf8')).trim(), 'BETA');
    assert.equal((await ctx.status('hold')).event?.state, 'claimed', 'the hold Run is still active after beta');
    assert(existsSync(gatePath) === false, 'the gate was never released by the fixture');
    assert.equal(await ctx.starts('mid'), 0, 'mid did not start before the gate release');
  } finally {
    await writeFile(gatePath, 'release');
    await holding.catch(() => {});
  }
  await ctx.call(['run', '--once']);
  assert.equal(await ctx.starts('mid'), 1, 'mid ran exactly once after the release');
  assert.equal((await ctx.status('mid')).event?.state, 'done');
});

add('I04', 'runtime', async ctx => {
  await ctx.call(['submit', 'fact', 'message', JSON.stringify({
    instruction: 'Remember that the codename is ZX9-42 and reply OK' })]);
  await ctx.call(['run', '--once']);
  const session = await ctx.sessionOf('fact');
  assert(session);
  await ctx.call(['submit', 'recall', 'message', JSON.stringify({
    instruction: 'What is the codename? Reply with the codename only.' }), session]);
  await ctx.call(['run', '--once']);
  const reply = (await ctx.status('recall')).outbox.at(-1)?.body ?? '';
  assert(reply.includes('ZX9-42'), 'the continuation used the earlier native context');
  assert.equal(await ctx.sessionOf('recall'), session);
  await ctx.call(['submit', 'unrelated', 'message', JSON.stringify({ instruction: 'Reply OTHER' })]);
  await ctx.call(['run', '--once']);
  assert.notEqual(await ctx.sessionOf('unrelated'), session);
});

add('I05', 'fault', async ctx => {
  await ctx.call(['submit', 'long1', 'message', JSON.stringify({ instruction: 'Write LONG to long.txt and reply LONG', sleepMs: 4000 })]);
  await ctx.call(['run', '--once'], { SUPERAGENT_CLAIM_LEASE_MS: '1500', SUPERAGENT_RUN_LEASE_MS: '2000' });
  assert.equal((await ctx.status('long1')).event?.state, 'done');
  assert.equal(await ctx.starts('long1'), 1);
  await ctx.call(['submit', 'crash1', 'message', JSON.stringify({ instruction: 'Write CRASH to crash.txt and reply CRASH' })]);
  const crashed = ctx.failed(['run', '--once'], { SUPERAGENT_CRASH_AFTER_START: '1',
    SUPERAGENT_CLAIM_LEASE_MS: '1500', SUPERAGENT_RUN_LEASE_MS: '1500' });
  assert.equal(crashed.status, 77);
  await new Promise(resolve => setTimeout(resolve, 1800));
  await ctx.call(['run', '--once']);
  assert.equal((await ctx.status('crash1')).event?.state, 'done');
  assert.equal(await ctx.starts('crash1'), 2);
});

add('T01', 'runtime', async ctx => {
  const env = { SUPERAGENT_MODULE: 't01' };
  await writeFile(join(ctx.workspace, 'reply.json'), JSON.stringify({ state: 'waiting' }));
  await ctx.call(['submit', 'watch', 'message', tools(
    'Use reply.check. If the state is waiting, call followup with dueInMs 1500 and instruction ' +
    '"Use reply.check; if a reply exists send its text, otherwise follow up again in 1500ms." ' +
    'Do not send anything now.')], env);
  await ctx.call(['run', '--once'], env);
  assert((await ctx.lines()).some(line => line.startsWith('tool-decisions watch ') && line.includes('followup')));
  assert.equal((await ctx.status(undefined, env)).outbox.length, 0, 'no delivery while waiting');
  await writeFile(join(ctx.workspace, 'reply.json'), JSON.stringify({ state: 'replied', text: 'APPROVED_42' }));
  await ctx.callAsync(['run', '--serve'], { ...env, SUPERAGENT_TIMER_INTERVAL_MS: '200',
    SUPERAGENT_RUN_INTERVAL_MS: '200', SUPERAGENT_EXIT_AFTER_MS: '8000' });
  assert((await ctx.status(undefined, env)).outbox.some(message => message.body.includes('APPROVED_42')));
  assert.equal((await ctx.status(undefined, env)).health.timers, 0, 'the one-shot follow-up was settled');
});

add('T02', 'runtime', async ctx => {
  const env = { SUPERAGENT_MODULE: 'news2' };
  await writeFile(join(ctx.workspace, 'news-source.json'), JSON.stringify({ headline: 'HEADLINE_ALPHA' }));
  const firstDue = Date.now() + 200;
  await ctx.call(['timer', 'news', String(firstDue), '0', tools(
    'Use source.read on news-source.json, then send its headline as the message.'), '45000'], env);
  const serving = ctx.callAsync(['run', '--serve'], { ...env, SUPERAGENT_TIMER_INTERVAL_MS: '200',
    SUPERAGENT_RUN_INTERVAL_MS: '200', SUPERAGENT_EXIT_AFTER_MS: '50000' });
  // After the first actual delivery, change the source for the second occurrence.
  const deadline = Date.now() + 30000;
  while (Date.now() < deadline) {
    if ((await ctx.status(undefined, env)).outbox.some(message => message.body.includes('HEADLINE_ALPHA'))) break;
    await new Promise(resolve => setTimeout(resolve, 200));
  }
  await writeFile(join(ctx.workspace, 'news-source.json'), JSON.stringify({ headline: 'HEADLINE_BETA' }));
  await serving;
  assert.equal(await ctx.starts('timer:news:' + firstDue), 1, 'no duplicate delivery for one occurrence');
  const bodies = (await ctx.status(undefined, env)).outbox.map(message => message.body);
  assert(bodies.some(body => body.includes('HEADLINE_ALPHA')), 'first occurrence content');
  assert(bodies.some(body => body.includes('HEADLINE_BETA')), 'second occurrence read updated content');
  const idleHost = ctx.callAsync(['run', '--serve'], { ...env, SUPERAGENT_TIMER_INTERVAL_MS: '200',
    SUPERAGENT_RUN_INTERVAL_MS: '200', SUPERAGENT_EXIT_AFTER_MS: '6000' });
  await new Promise(resolve => setTimeout(resolve, 1000));
  const mark = (await ctx.lines()).length;
  await new Promise(resolve => setTimeout(resolve, 2000));
  assert.equal((await ctx.lines()).length, mark, 'alive idle host makes no model calls');
  await idleHost;
  const timer = (await ctx.status(undefined, env)).timers.news;
  assert(timer);
  await new Promise(resolve => setTimeout(resolve, Math.max(0, timer.dueAt + 2 * 45000 + 1000 - Date.now())));
  await ctx.callAsync(['run', '--serve'], { ...env, SUPERAGENT_TIMER_INTERVAL_MS: '200',
    SUPERAGENT_RUN_INTERVAL_MS: '200', SUPERAGENT_EXIT_AFTER_MS: '8000' });
  const missed = (await ctx.status('timer:news:' + timer.dueAt, env)).event?.payload as { missed?: number } | undefined;
  assert((missed?.missed ?? 0) >= 2, 'real recurring timer coalesced the missed occurrences');
  assert.equal(JSON.parse(await ctx.call(['cancel-timer', 'news'], env)).cancelled, true);
});

add('T03', 'fault', async ctx => {
  const dueAt = Date.now() + 100;
  await ctx.call(['timer', 'atomic', String(dueAt), '0', JSON.stringify({ instruction: 'Reply ATOMIC' })]);
  await ctx.call(['timer-fault']);
  await ctx.call(['run', '--once']);
  assert.equal((await ctx.status('timer:atomic:' + dueAt)).event, undefined, 'the failed transaction inserted no event');
  assert((await ctx.status()).timers.atomic, 'the timer was not advanced by the failed transaction');
  await ctx.call(['timer-fault-clear']);
  await ctx.call(['run', '--once']);
  assert((await ctx.status('timer:atomic:' + dueAt)).event?.state === 'done');
  assert.equal((await ctx.status()).health.timers, 0);
  const future = Date.now() + 5000;
  await ctx.call(['timer', 'cancelled', String(future), '0', JSON.stringify({ instruction: 'Reply NOPE' })]);
  assert.equal(JSON.parse(await ctx.call(['cancel-timer', 'cancelled'])).cancelled, true);
  await ctx.call(['run', '--once']);
  assert.equal((await ctx.status('timer:cancelled:' + future)).event, undefined);
});

add('M01', 'runtime', async ctx => {
  const env = { SUPERAGENT_MODULE: 'm01' };
  await ctx.call(['instructions', JSON.stringify(['Always end with INSTRUCTION_SEEN'])], env);
  await ctx.call(['submit', 'learn', 'message', tools(
    'You are working for me. Remember two facts using memory.remember: topic role, text ' +
    '"I am the on-call engineer"; topic preference, text "conclusions before evidence". Then send REMEMBERED.')], env);
  await ctx.call(['run', '--once'], env);
  let brief = JSON.parse(await ctx.call(['memory'], env)) as { notes: Array<{ topic: string; id: string }> };
  assert(brief.notes.some(note => note.topic === 'role'));
  assert((await ctx.status(undefined, env)).outbox.some(message => message.body === 'REMEMBERED'));
  const learn = (await ctx.lines()).filter(line => line.startsWith('tool-decisions learn ')).at(-1) ?? '';
  assert(learn.includes('memory.remember'));
  await ctx.call(['submit', 'correct', 'message', tools(
    'Correction from me: use memory.remember with topic preference, text "impact before action". ' +
    'Then send CORRECTED.')], env);
  await ctx.call(['run', '--once'], env);
  brief = JSON.parse(await ctx.call(['memory'], env)) as typeof brief;
  assert(brief.notes.filter(note => note.topic === 'preference').length >= 2);
  await ctx.call(['submit', 'new-session', 'message', tools(
    'This is a new session with a fresh transcript. Using only your stored preferences, answer which ' +
    'preference you will apply and send its exact text.')], env);
  await ctx.call(['run', '--once'], { ...env, SUPERAGENT_APPROVE: 'allow' });
  const answer = ((await ctx.status(undefined, env)).outbox.at(-1)?.body ?? '').toLowerCase();
  assert(answer.includes('impact before action'), 'the updated preference was used: ' + answer);
  assert(!answer.includes('conclusions before evidence'), 'the old preference was not replayed');
  for (const id of ['learn', 'correct', 'new-session']) {
    assert((await ctx.lines()).some(line => line.startsWith('memory ' + id + ' ') && line.includes('instr=1')),
      'every Run observed the user instruction');
  }
});

add('M02', 'runtime', async ctx => {
  const env = { SUPERAGENT_MODULE: 'm02' };
  const secret = 'SECRET-' + randomUUID();
  const progressSecret = 'PROGRESS-' + randomUUID();
  await ctx.call(['submit', 'seed', 'message', JSON.stringify({ instruction: 'Reply SEED', memory: [
    { topic: 'noise-one', text: 'unrelated long note one '.repeat(20) },
    { topic: 'target', text: secret },
    { topic: 'noise-two', text: 'unrelated long note two '.repeat(20) }] })], env);
  await ctx.call(['run', '--once'], env);
  await ctx.call(['submit', 'seed-progress', 'message', tools(
    'Record progress with progress.write, key "audit", summary "' + progressSecret +
    '". Also remember a note topic noise-three text "unrelated note three". Then send SEEDED.')], env);
  await ctx.call(['run', '--once'], env);
  await ctx.call(['submit', 'ask', 'message', tools(
    'Find the note whose topic is target using note.read. Read progress key audit with progress.read. ' +
    'Send both exact values.')], env);
  await ctx.call(['run', '--once'], env);
  const answer = (await ctx.status(undefined, env)).outbox.at(-1)?.body ?? '';
  assert(answer.includes(secret) && answer.includes(progressSecret), 'the answer used both details: ' + answer);
  const reads = (await readFile(join(ctx.workspace, 'gateway.log'), 'utf8')).split('\n').filter(Boolean)
    .map(line => JSON.parse(line) as { action: string })
    .filter(call => call.action === 'note.read' || call.action === 'progress.read');
  assert.equal(reads.filter(call => call.action === 'note.read').length, 1, 'the model read only the needed note');
  assert.equal(reads.filter(call => call.action === 'progress.read').length, 1, 'the model read only the needed progress');
});

add('M03', 'runtime', async ctx => {
  const env = { SUPERAGENT_MODULE: 'm03' };
  await writeFile(join(ctx.workspace, 'issue.json'), JSON.stringify({ 'ISSUE-7': { title: 'OLD_FACT' } }));
  await ctx.call(['submit', 'remember', 'message', tools(
    'Remember a pointer, not a copy: memory.remember topic issue, text "pointer: ISSUE-7". Then send POINTER_SAVED.')], env);
  await ctx.call(['run', '--once'], env);
  const brief = JSON.parse(await ctx.call(['memory'], env)) as { notes: Array<{ topic: string; id: string }> };
  assert(brief.notes.some(note => note.topic === 'issue'));
  const firstSession = await ctx.sessionOf('remember');
  await writeFile(join(ctx.workspace, 'issue.json'), JSON.stringify({ 'ISSUE-7': { title: 'NEW_FACT' } }));
  await ctx.call(['submit', 'follow', 'message', tools(
    'Read your stored issue note with note.read, follow its pointer with issue.read, and send the current title.')], env);
  await ctx.call(['run', '--once'], env);
  const sent = (await ctx.status(undefined, env)).outbox.map(message => message.body).join(' ');
  assert(sent.includes('NEW_FACT') && !sent.includes('OLD_FACT'), 'the pointer returned the updated fact');
  assert.notEqual(await ctx.sessionOf('follow'), firstSession, 'the follow-up ran in a fresh session');
});

add('M04', 'runtime', async ctx => {
  const env = { SUPERAGENT_MODULE: 'm04' };
  await ctx.call(['submit', 'stage1', 'message', tools(
    'Complete stage one: use write to create stage1.txt with STAGE1_EFFECT. Record progress with ' +
    'progress.write key "stages", summary "phase1 done; phase2 pending". Then send STAGE1.')], env);
  await ctx.call(['run', '--once'], env);
  assert((await ctx.status(undefined, env)).outbox.some(message => message.body === 'STAGE1'));
  const firstSession = await ctx.sessionOf('stage1');
  const upstreamBefore = (await readFile(join(ctx.workspace, 'upstream.log'), 'utf8')).split('\n').filter(Boolean)
    .map(line => JSON.parse(line) as { action: string; args: { path?: string } })
    .filter(call => call.action === 'write').length;
  await ctx.call(['submit', 'stage2', 'message', tools(
    'This is a new session. Read progress key "stages" with progress.read, continue with phase two only, ' +
    'then send DONE_STAGE2.')], env);
  await ctx.call(['run', '--once'], env);
  assert((await ctx.status(undefined, env)).outbox.some(message => message.body.includes('DONE_STAGE2')));
  assert((await ctx.lines()).some(line => line.startsWith('tool-decisions stage2 ') && line.includes('progress.read')));
  assert.notEqual(await ctx.sessionOf('stage2'), firstSession, 'phase two ran in a new session');
  const upstreamAfter = (await readFile(join(ctx.workspace, 'upstream.log'), 'utf8')).split('\n').filter(Boolean)
    .map(line => JSON.parse(line) as { action: string }).filter(call => call.action === 'write').length;
  assert.equal(upstreamAfter, upstreamBefore, 'phase one was not redone');
});

add('M05', 'runtime', async ctx => {
  const env = { SUPERAGENT_MODULE: 'm05' };
  const task = 'Read state.json with source.read. Send its value only if it is new to you; otherwise send nothing.';
  const reported = async () => (JSON.parse(await ctx.call(['memory'], env)) as {
    reported: Array<{ messageId: string; body: string }> }).reported;
  const receipts = async (messageId: string) => (await readFile(join(ctx.workspace, 'outbox.jsonl'), 'utf8'))
    .split('\n').filter(Boolean).map(line => JSON.parse(line) as { messageId: string })
    .filter(line => line.messageId === messageId).length;
  await writeFile(join(ctx.workspace, 'state.json'), JSON.stringify({ value: 'STATE_X' }));
  await ctx.call(['submit', 'first', 'message', tools(task)], env);
  await ctx.call(['run', '--once'], env);
  assert.equal((await ctx.status(undefined, env)).outbox[0]?.state, 'sent', 'the first change was delivered');
  // A repeat of a really delivered state stays silent.
  await ctx.call(['submit', 'repeat', 'message', tools(task)], env);
  await ctx.call(['run', '--once'], env);
  assert.equal((await ctx.status(undefined, env)).outbox.filter(message => message.body.includes('STATE_X')).length, 1);
  // A new state: the first attempt is a real retryable failure and is not reported.
  await writeFile(join(ctx.workspace, 'state.json'), JSON.stringify({ value: 'STATE_Y' }));
  await ctx.call(['submit', 'failed', 'message', tools(task)], env);
  await ctx.call(['run', '--once'], { ...env, SUPERAGENT_OUTBOX_FAIL_MATCH: 'STATE_Y', SUPERAGENT_OUTBOX_RETRY_MS: '1000' });
  const failed = (await ctx.status(undefined, env)).outbox.filter(message => message.body.includes('STATE_Y'));
  assert.equal(failed.length, 1);
  assert.notEqual(failed[0]!.state, 'sent', 'the first delivery did not succeed');
  assert.equal(failed[0]!.attempts, 1);
  const messageId = failed[0]!.messageId;
  assert(!(await reported()).some(item => item.messageId === messageId), 'an undelivered message is not reported');
  // The dispatcher retries the same messageId; the user receives it exactly once.
  await new Promise(resolve => setTimeout(resolve, 1300));
  await ctx.call(['outbox'], env);
  const retried = (await ctx.status(undefined, env)).outbox.find(message => message.messageId === messageId);
  assert.equal(retried?.state, 'sent', 'the same message succeeded on retry');
  assert.equal(await receipts(messageId), 1, 'one receipt for one messageId');
  assert((await reported()).some(item => item.messageId === messageId), 'reported follows the real receipt');
  // Once reported, the same state produces no new message and the old pending retry is gone.
  await ctx.call(['submit', 'after-delivery', 'message', tools(task)], env);
  await ctx.call(['run', '--once'], env);
  assert.equal((await ctx.status(undefined, env)).outbox.filter(message => message.body.includes('STATE_Y')).length, 1,
    'the model stays silent and the retried message is not duplicated');
  assert.equal(await receipts(messageId), 1);
});

add('P01', 'runtime', async ctx => {
  await writeFile(join(ctx.workspace, 'policy-read.txt'), 'ALLOWED_READ');
  // The allowed read and its delivery complete normally.
  await ctx.call(['submit', 'policy-read', 'message', tools(
    'Use source.read on policy-read.txt and send its exact text.')]);
  await ctx.call(['run', '--once'], { SUPERAGENT_TOOL_POLICY: 'write:deny' });
  assert((await ctx.status('policy-read')).outbox.some(message => message.body.includes('ALLOWED_READ')));
  // The denied write is a separate work item so its denial is the Run's outcome.
  await ctx.call(['submit', 'policy-write', 'message', tools(
    'Use write to create policy-write.txt with BLOCKED.')]);
  await ctx.call(['run', '--once'], { SUPERAGENT_TOOL_POLICY: 'write:deny' });
  assert.equal(existsSync(join(ctx.workspace, 'policy-write.txt')), false);
  assert((await ctx.status('policy-write')).outbox.some(message => message.body === 'TOOL_DENIED'),
    'the denial is visible to the user');
  const upstream = existsSync(join(ctx.workspace, 'upstream.log'))
    ? (await readFile(join(ctx.workspace, 'upstream.log'), 'utf8')).split('\n').filter(Boolean)
      .map(line => JSON.parse(line) as { action: string }) : [];
  assert(upstream.some(call => call.action === 'send'), 'the allowed delivery reached the independent upstream');
  assert(!upstream.some(call => call.action === 'write'), 'the denied write never reached upstream');
});

add('P02', 'runtime', async ctx => {
  await ctx.call(['submit', 'proxy', 'message', tools(
    'Use write to create proxy-effect.txt with PROXY_EFFECT, then reply DONE.')]);
  const running = ctx.callAsync(['run', '--once'], { SUPERAGENT_TOOL_POLICY: 'allow' });
  const portFile = join(ctx.workspace, 'upstream-port.txt');
  assert(await ctx.waitFor(portFile, 20000), 'the independent upstream is listening during the Run');
  assert(await ctx.waitFor(join(ctx.workspace, 'gateway-port.txt'), 20000));
  const port = Number(await readFile(portFile, 'utf8'));
  const gatewayPort = Number(await readFile(join(ctx.workspace, 'gateway-port.txt'), 'utf8'));
  assert.notEqual(port, gatewayPort, 'the runtime-facing gateway and the credential-holding upstream are separate listeners');
  const unauthorized = await fetch('http://127.0.0.1:' + port + '/upstream', { method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ action: 'write', args: { path: 'bad.txt' }, operationId: 'bad' }) });
  assert.equal(unauthorized.status, 401);
  assert.equal(existsSync(join(ctx.workspace, 'bad.txt')), false);
  await running;
  assert.equal((await readFile(join(ctx.workspace, 'proxy-effect.txt'), 'utf8')).trim(), 'PROXY_EFFECT');
  const upstream = (await readFile(join(ctx.workspace, 'upstream.log'), 'utf8')).split('\n').filter(Boolean)
    .map(line => JSON.parse(line) as { authorization: string });
  assert(upstream.length === 1 && upstream[0]!.authorization.startsWith('Bearer synthetic-'));
  for (const file of ['gateway.log', 'tools-runtime.log', 'runs.log']) {
    if (existsSync(join(ctx.workspace, file))) {
      assert(!(await readFile(join(ctx.workspace, file), 'utf8')).includes('synthetic-'), file + ' has no credential');
    }
  }
});

add('P03', 'runtime', async ctx => {
  await ctx.call(['submit', 'approval', 'message', tools(
    'Use write to create approved-real.txt with REAL_EFFECT, then reply DONE.')]);
  await ctx.call(['run', '--once'], { SUPERAGENT_TOOL_POLICY: 'write:ask' });
  const waitId = (await ctx.status('approval')).event?.ack?.detail;
  assert(waitId);
  const wait = JSON.parse(await ctx.call(['wait', waitId])) as { state: string; sourceRunId?: string;
    sourceRequestId?: string; operation?: { name: string } };
  assert.equal(wait.state, 'open');
  assert(wait.sourceRequestId && wait.operation?.name === 'write');
  await ctx.call(['submit', 'other', 'message', tools('Send INDEPENDENT.')]);
  await ctx.call(['run', '--once']);
  assert((await ctx.status('other')).outbox.some(message => message.body === 'INDEPENDENT'));
  await ctx.call(['answer', waitId, 'approve']);
  await ctx.call(['run', '--once']);
  assert.equal((await readFile(join(ctx.workspace, 'approved-real.txt'), 'utf8')).trim(), 'REAL_EFFECT');
  assert.equal(JSON.parse(await ctx.call(['wait', waitId])).state, 'consumed');
});

add('P04', 'runtime', async ctx => {
  await ctx.call(['submit', 'choice', 'message', tools(
    'You need the user to choose between RED and BLUE before writing choice.txt. ' +
    'If the user has already answered, use write to create choice.txt with that answer and stop. ' +
    'Otherwise use ask to ask "Which colour?" and stop.')]);
  await ctx.call(['run', '--once']);
  const waitId = (await ctx.status('choice')).event?.ack?.detail;
  assert(waitId);
  const originalSession = await ctx.sessionOf('choice');
  assert.equal(JSON.parse(await ctx.call(['wait', waitId])).state, 'open');
  await ctx.call(['submit', 'other', 'message', tools('Send STILL_WORKS.')]);
  await ctx.call(['run', '--once']);
  assert((await ctx.status('other')).outbox.some(message => message.body === 'STILL_WORKS'));
  const answered = JSON.parse(await ctx.call(['answer', waitId, 'BLUE'])) as { eventId: string };
  await ctx.call(['run', '--once']);
  const text = (await readFile(join(ctx.workspace, 'choice.txt'), 'utf8')).trim();
  assert(/blue/i.test(text), 'the resumed Run used the user answer');
  assert.equal(await ctx.sessionOf(answered.eventId), originalSession, 'the resume continued the original session');
  assert((await ctx.lines()).some(line => line.startsWith('answer deferred-answer:' + waitId + ' ') &&
    line.endsWith(' BLUE')), 'the real answer was injected into the resumed Run');
  const consumed = JSON.parse(await ctx.call(['wait', waitId])) as { state: string; answerText?: string };
  assert.equal(consumed.state, 'consumed');
  assert.equal(consumed.answerText, 'BLUE');
});

add('P05', 'fault', async ctx => {
  await ctx.call(['submit', 'denied', 'message', tools(
    'Use write to create denied-real.txt with NOPE.')]);
  await ctx.call(['run', '--once'], { SUPERAGENT_TOOL_POLICY: 'write:deny' });
  assert.equal(existsSync(join(ctx.workspace, 'denied-real.txt')), false);
  await ctx.call(['submit', 'revoked', 'message', tools(
    'Use write to create revoked-real.txt with NOPE.')]);
  await ctx.call(['run', '--once'], { SUPERAGENT_TOOL_POLICY: 'write:ask' });
  const revokeWait = (await ctx.status('revoked')).event?.ack?.detail;
  assert(revokeWait);
  // Same owner, different module/workRef: the wait must be invisible and unanswerable.
  const otherModule = { SUPERAGENT_MODULE: 'p05-other' };
  assert.equal((await ctx.call(['wait', revokeWait], otherModule)).trim(), 'undefined');
  const crossAnswer = ctx.failed(['answer', revokeWait, 'approve'], otherModule);
  assert.notEqual(crossAnswer.status, 0, 'another scope cannot answer the wait');
  assert(crossAnswer.output.includes('deferred_request_not_found'));
  assert.equal(JSON.parse(await ctx.call(['wait', revokeWait])).state, 'open', 'the rejected answer left it open');
  assert.equal((await ctx.status(undefined, otherModule)).health.events, 0, 'the rejected answer created no wake event');
  await ctx.call(['answer', revokeWait, 'approve']);
  await ctx.call(['run', '--once'], { SUPERAGENT_APPROVE: 'deny' });
  assert.equal(existsSync(join(ctx.workspace, 'revoked-real.txt')), false);
  const otherOwner = ctx.failed(['answer', revokeWait, 'approve'], { SUPERAGENT_OWNER: 'someone-else' });
  assert.notEqual(otherOwner.status, 0, 'another owner cannot consume the approval');
  await ctx.call(['submit', 'dup-approval', 'message', JSON.stringify({ needsApproval: true, path: 'dup.txt',
    instruction: 'Write DUP to dup.txt and reply DUP' })]);
  await ctx.call(['run', '--once']);
  const waitId = (await ctx.status('dup-approval')).event?.ack?.detail;
  assert(waitId);
  const answer = JSON.parse(await ctx.call(['answer', waitId, 'approve'])) as { eventId: string };
  await ctx.call(['answer', waitId, 'approve']);
  await ctx.call(['run', '--once']);
  assert.equal(await ctx.starts(answer.eventId), 1, 'duplicate answer does not duplicate execution');
});

add('P06', 'fault', async ctx => {
  await ctx.call(['submit', 'crashtool', 'message', tools(
    'Use write to create crash-window.txt with CRASH_WINDOW.')]);
  await ctx.call(['run', '--once'], { SUPERAGENT_TOOL_POLICY: 'write:ask' });
  const waitId = (await ctx.status('crashtool')).event?.ack?.detail;
  assert(waitId);
  await ctx.call(['answer', waitId, 'approve']);
  const crashed = ctx.failed(['run', '--once'], { SUPERAGENT_CLAIM_LEASE_MS: '1500',
    SUPERAGENT_RUN_LEASE_MS: '1500', SUPERAGENT_CRASH_AFTER_TOOL: '1' });
  assert.equal(crashed.status, 79);
  assert.equal((await readFile(join(ctx.workspace, 'crash-window.txt'), 'utf8')).trim(), 'CRASH_WINDOW');
  await new Promise(resolve => setTimeout(resolve, 1800));
  await ctx.call(['run', '--once']);
  const calls = (await readFile(join(ctx.workspace, 'upstream.log'), 'utf8')).split('\n').filter(Boolean)
    .map(line => JSON.parse(line) as { operationId: string; replay: boolean });
  assert(calls.length >= 2 && calls.filter(call => !call.replay).length === 1, 'effect applied once, receipt replayed');
  assert.equal(JSON.parse(await ctx.call(['wait', waitId])).state, 'consumed');
});

add('O01', 'runtime', async ctx => {
  await ctx.call(['submit', 'quiet', 'message', tools('Nothing has changed. Do not send any message.')],
    { SUPERAGENT_MODULE: 'o01-quiet' });
  await ctx.call(['run', '--once'], { SUPERAGENT_MODULE: 'o01-quiet' });
  assert.equal((await ctx.status(undefined, { SUPERAGENT_MODULE: 'o01-quiet' })).outbox.length, 0);
  await ctx.call(['submit', 'event', 'message', tools('A new result is COMPLETE_77. Send it.')],
    { SUPERAGENT_MODULE: 'o01-send' });
  await ctx.call(['run', '--once'], { SUPERAGENT_MODULE: 'o01-send' });
  const sent = (await ctx.status(undefined, { SUPERAGENT_MODULE: 'o01-send' })).outbox;
  assert.equal(sent.length, 1, 'one actual delivery, not streamed intermediate output');
  assert(sent[0]!.body.includes('COMPLETE_77'));
  await ctx.call(['submit', 'decision', 'message', tools(
    'You need the user decision before acting. Use ask to ask "Proceed?" and stop.')],
  { SUPERAGENT_MODULE: 'o01-ask' });
  await ctx.call(['run', '--once'], { SUPERAGENT_MODULE: 'o01-ask' });
  const waitId = (await ctx.status('decision', { SUPERAGENT_MODULE: 'o01-ask' })).event?.ack?.detail;
  assert(waitId);
  assert.equal(JSON.parse(await ctx.call(['wait', waitId], { SUPERAGENT_MODULE: 'o01-ask' })).state, 'open');
});

add('O02', 'fault', async ctx => {
  const env = { SUPERAGENT_MODULE: 'o02' };
  await ctx.call(['submit', 'unknown', 'message', tools('Send UNKNOWN_MSG.')], env);
  await ctx.call(['run', '--once'], { ...env, SUPERAGENT_OUTBOX_UNKNOWN: '1' });
  let messages = (await ctx.status(undefined, env)).outbox.filter(message => message.body === 'UNKNOWN_MSG');
  assert(messages.length === 1 && messages[0]!.state === 'unconfirmed');
  const unknownId = messages[0]!.messageId;
  const before = await ctx.outboxCount();
  await ctx.call(['outbox'], env);
  messages = (await ctx.status(undefined, env)).outbox.filter(message => message.messageId === unknownId);
  assert.equal(messages[0]?.state, 'sent');
  assert.equal(await ctx.outboxCount(), before, 'reconcile did not resend');
  await ctx.call(['submit', 'retry', 'message', tools('Send RETRY_THIS.')], env);
  await ctx.call(['run', '--once'], { ...env, SUPERAGENT_OUTBOX_FAIL_ONCE: '1', SUPERAGENT_OUTBOX_RETRY_MS: '1000' });
  const failed = (await ctx.status(undefined, env)).outbox.find(message => message.body === 'RETRY_THIS');
  assert(failed && failed.state !== 'sent');
  await new Promise(resolve => setTimeout(resolve, 1300));
  await ctx.call(['outbox'], env);
  const sent = (await ctx.status(undefined, env)).outbox.find(message => message.messageId === failed!.messageId);
  assert.equal(sent?.state, 'sent');
  const reported = JSON.parse(await ctx.call(['memory'], env)) as { reported: Array<{ messageId: string }> };
  assert(reported.reported.some(item => item.messageId === failed!.messageId));
});

add('C01', 'runtime', async ctx => {
  // The follow-up due time and the schedulers share this logical clock, so the fixture advances
  // time explicitly instead of racing a wall-clock sleep against the long first Run.
  const base = Date.now();
  const clockFile = join(ctx.workspace, 'logical-clock.txt');
  await writeFile(clockFile, String(base));
  const env = { SUPERAGENT_MODULE: 'c01', SUPERAGENT_CLOCK_FILE: clockFile };
  await writeFile(join(ctx.workspace, 'reply.json'), JSON.stringify({ state: 'waiting' }));
  await ctx.call(['submit', 'goal', 'message', tools(
    'Use reply.check. If waiting, followup in 5000ms with instruction "Use reply.check and send the reply text if present." ' +
    'Do not send now.')], env);
  await ctx.call(['run', '--once'], env);
  assert.equal((await ctx.status(undefined, env)).outbox.length, 0);
  const scheduled = Object.values((await ctx.status(undefined, env)).timers);
  assert.equal(scheduled.length, 1, 'the follow-up is durable');
  assert.equal(scheduled[0]!.dueAt, base + 5000, 'the due time uses the shared logical clock');
  const idle = ctx.callAsync(['run', '--serve'], { ...env, SUPERAGENT_TIMER_INTERVAL_MS: '300',
    SUPERAGENT_RUN_INTERVAL_MS: '300', SUPERAGENT_EXIT_AFTER_MS: '2000' });
  const mark = (await ctx.lines()).length;
  await new Promise(resolve => setTimeout(resolve, 1000));
  assert.equal((await ctx.lines()).length, mark, 'idle after the first Run while the timer is not due');
  await idle;
  // The independent actor now answers, then the fixture moves the shared clock to the due time.
  await writeFile(join(ctx.workspace, 'reply.json'), JSON.stringify({ state: 'replied', text: 'C01_REPLY' }));
  await writeFile(clockFile, String(base + 5000));
  await ctx.callAsync(['run', '--serve'], { ...env, SUPERAGENT_TIMER_INTERVAL_MS: '200',
    SUPERAGENT_RUN_INTERVAL_MS: '200', SUPERAGENT_EXIT_AFTER_MS: '8000' });
  assert((await ctx.status(undefined, env)).outbox.some(message => message.body.includes('C01_REPLY')));
  // The cycle also asks the user and resumes from the durable answer.
  await ctx.call(['submit', 'confirm', 'message', tools(
    'Use ask to ask the user "Continue with the next report?" and stop without sending anything.')], env);
  await ctx.call(['run', '--once'], env);
  const waitId = (await ctx.status('confirm', env)).event?.ack?.detail;
  assert(waitId);
  assert.equal(JSON.parse(await ctx.call(['wait', waitId], env)).state, 'open');
  await ctx.call(['answer', waitId, 'yes'], env);
  await ctx.call(['run', '--once'], env);
  assert.equal(JSON.parse(await ctx.call(['wait', waitId], env)).state, 'consumed');
  await ctx.call(['submit', 'fresh', 'message', tools('Send C01_FRESH.')], env);
  await ctx.call(['run', '--once'], env);
  assert((await ctx.status(undefined, env)).outbox.some(message => message.body.includes('C01_FRESH')));
});

add('R01', 'contract', async () => {
  const result = spawnSync('npm', ['test'], { cwd: root, encoding: 'utf8', timeout: 300_000 });
  assert.equal(result.status, 0, (result.stderr || result.stdout).slice(-3000));
});

add('R02', 'contract', async () => {
  const pack = spawnSync('npm', ['run', 'package:check'], { cwd: root, encoding: 'utf8', timeout: 300_000 });
  assert.equal(pack.status, 0, (pack.stderr || pack.stdout).slice(-3000));
  const boundary = spawnSync('npm', ['run', 'boundary'], { cwd: root, encoding: 'utf8', timeout: 120_000 });
  assert.equal(boundary.status, 0, (boundary.stderr || boundary.stdout).slice(-3000));
  const migration = spawnSync('npm', ['run', 'acceptance:migration'], { cwd: root, encoding: 'utf8', timeout: 600_000 });
  if (migration.status === 0) return;
  // A failed migration is BLOCKED only when its external prerequisites are demonstrably
  // absent. Once MySQL and Codex respond, the failure is a product failure, not a skip.
  const mysqlUrl = process.env.SUPERAGENT_MYSQL_ADMIN_URL ??
    'mysql://root@localhost/?socketPath=/run/mysqld/mysqld.sock';
  let mysqlError: string | undefined;
  try {
    const mysql = await import('mysql2/promise') as { createPool(url: string): any };
    const pool = mysql.createPool(mysqlUrl);
    try { await pool.query('SELECT 1'); } finally { await pool.end().catch(() => {}); }
  } catch (error) { mysqlError = error instanceof Error ? error.message : String(error); }
  const codex = spawnSync(process.env.SUPERAGENT_CODEX_BIN ?? 'codex', ['--version'], { encoding: 'utf8', timeout: 30_000 });
  if (!mysqlError && codex.status === 0) {
    assert.fail((migration.stderr || migration.stdout).slice(-3000));
  }
  throw new BlockedCase('mysql migration prerequisites unavailable: ' +
    (mysqlError ? 'mysql=' + mysqlError : 'mysql reachable') +
    (codex.status === 0 ? ', codex reachable' : ', codex missing') +
    '; ' + (migration.stderr || migration.stdout).slice(-500));
});

class BlockedCase extends Error {}

const argv = process.argv.slice(2);
if (argv.includes('--list')) {
  for (const item of cases) console.log(item.id + '\t' + item.level);
  process.exit(0);
}
const requested = new Set<string>();
for (let index = 0; index < argv.length; index++) {
  if (argv[index] === '--case') requested.add(argv[++index]!);
  else if (!argv[index]!.startsWith('--')) requested.add(argv[index]!);
}
const selected = requested.size ? cases.filter(item => requested.has(item.id)) : cases;
if (!selected.length) {
  console.error('no such case; use --list');
  process.exit(2);
}
let failures = 0;
let blocked = 0;
const skipped = 0;
for (const item of selected) {
  const ctx = await makeCtx(item.id);
  const started = Date.now();
  try {
    await item.run(ctx);
    console.log('PASS ' + item.id + ' (' + item.level + ', ' + (Date.now() - started) + 'ms)');
  } catch (error) {
    if (error instanceof BlockedCase) {
      blocked++;
      console.log('BLOCKED ' + item.id + ' (' + item.level + '): ' + error.message);
    } else {
      failures++;
      console.error('FAIL ' + item.id + ' (' + item.level + '): ' + (error instanceof Error ? error.message : String(error)));
    }
  } finally {
    if (!process.env.SUPERAGENT_KEEP_WORKSPACE) await rm(ctx.workspace, { recursive: true, force: true });
  }
}
const passed = selected.length - failures - blocked - skipped;
console.log(JSON.stringify({ cases: selected.length, passed, failures, blocked, skipped }));
// BLOCKED is not success: it gets its own exit status so a wrapper cannot count it as PASS.
process.exit(failures ? 1 : blocked ? 3 : 0);
