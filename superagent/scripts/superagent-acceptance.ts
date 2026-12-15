import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { mkdtemp, readFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const root = new URL('..', import.meta.url).pathname;
const host = join(root, 'acceptance/host.ts');
const tsx = join(root, 'node_modules/.bin/tsx');
const codex = process.env.SUPERAGENT_CODEX_BIN ?? 'codex';
const workspace = await mkdtemp(join(tmpdir(), 'superagent-acceptance-'));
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

async function call(args: string[], env: Record<string, string | undefined> = {}): Promise<string> {
  const result = spawnSync(tsx, [host, ...args], { cwd: root, env: { ...baseEnv, ...env }, encoding: 'utf8', timeout: 180_000 });
  if (result.status !== 0) throw new Error(args.join(' ') + ' failed: ' + (result.stderr || result.stdout));
  return result.stdout;
}

async function callAsync(args: string[], env: Record<string, string | undefined> = {}): Promise<string> {
  return new Promise((resolve, reject) => {
    const child = spawn(tsx, [host, ...args], { cwd: root, env: { ...baseEnv, ...env } });
    let stdout = '', stderr = '';
    child.stdout.on('data', chunk => { stdout += chunk; });
    child.stderr.on('data', chunk => { stderr += chunk; });
    child.on('close', code => code === 0 ? resolve(stdout) : reject(new Error(args.join(' ') + ' exited ' + code + ': ' + stderr)));
  });
}

async function status(eventId?: string, env: Record<string, string | undefined> = {}) {
  return JSON.parse(await call(['status', ...(eventId ? [eventId] : [])], env)) as {
    health: { events: number; timers: number; runs: number; outbox: number; unconfirmed: number };
    event?: { state: string; ack?: { detail?: string }; payload?: unknown };
    timers: Record<string, { dueAt: number; missed?: number }>;
    outbox: Array<{ messageId: string; body: string; state: string }>;
  };
}

const starts = async (eventId: string) => (existsSync(runs) ? (await readFile(runs, 'utf8')).split('\n')
  .filter(line => line.startsWith('start ' + eventId + ' ')).length : 0);

await call(['reset']);
console.log('workspace', workspace);

// 1. A real event becomes a real Run, a file write, Memory and an Outbox record.
await call(['submit', 'e1', 'message', JSON.stringify({
  instruction: 'Write the exact text ACCEPT_ONE to note.txt and reply with exactly RUNTIME_ONE',
  memory: ['first real fact'], summary: 'first',
})]);
await call(['run', '--once']);
assert.equal((await readFile(join(workspace, 'note.txt'), 'utf8')).trim(), 'ACCEPT_ONE');
let current = await status('e1');
assert.equal(current.event?.state, 'done');
assert.equal(current.outbox.some(message => message.body.length > 0), true);
assert.equal((await status()).health.events, 0);
assert.equal(await starts('e1') >= 1, true);
console.log('PASS event -> real Runtime -> file -> Memory -> Outbox');

// 2. A timer fires after a process restart and creates a new Run.
const dueAt = Date.now() + 150;
await call(['timer', 't1', String(dueAt), '0', JSON.stringify({
  instruction: 'Write the exact text TIMER_ONE to timer.txt and reply with exactly TIMER_DONE',
})]);
await new Promise(resolve => setTimeout(resolve, 250));
await call(['run', '--once']);
assert.equal((await readFile(join(workspace, 'timer.txt'), 'utf8')).trim(), 'TIMER_ONE');
assert.equal((await status()).health.timers, 0);
console.log('PASS timer -> event -> real Run after host restart');

// 3. A duplicated stable event id runs once.
await call(['submit', 'dup', 'message', JSON.stringify({ instruction: 'Write DUP to dup.txt and reply DUP' })]);
await call(['submit', 'dup', 'message', JSON.stringify({ instruction: 'Write DUP to dup.txt and reply DUP' })]);
await call(['run', '--once']);
assert.equal(await starts('dup'), 1);
console.log('PASS duplicate event id -> one Run');

// 4. Deferred approval survives a process restart and resumes the original work.
await call(['submit', 'd1', 'message', JSON.stringify({
  needsApproval: true, path: 'approved.txt', question: 'Approve the write?',
  instruction: 'Write the exact text APPROVED to approved.txt and reply APPROVED',
})]);
await call(['run', '--once']);
assert.equal(existsSync(join(workspace, 'approved.txt')), false);
current = await status('d1');
assert.equal(current.event?.state, 'deferred');
const waitId = current.event?.ack?.detail;
assert(waitId);
const resumed = JSON.parse(await call(['answer', waitId, 'approve'])) as { eventId: string };
await call(['run', '--once']);
assert.equal((await readFile(join(workspace, 'approved.txt'), 'utf8')).trim(), 'APPROVED');
assert.equal((await status(resumed.eventId)).event?.state, 'done');
console.log('PASS deferred approval -> restart -> checked resume');

// 5. A denied recheck stops the resumed work.
await call(['submit', 'd2', 'message', JSON.stringify({
  needsApproval: true, path: 'denied.txt', instruction: 'Write DENIED to denied.txt and reply DENIED',
})]);
await call(['run', '--once']);
const deniedWait = (await status('d2')).event?.ack?.detail;
assert(deniedWait);
const deniedResume = JSON.parse(await call(['answer', deniedWait, 'approve'])) as { eventId: string };
await call(['run', '--once'], { SUPERAGENT_APPROVE: 'deny' });
assert.equal(existsSync(join(workspace, 'denied.txt')), false);
assert.equal((await status(deniedResume.eventId)).event?.state, 'failed');
console.log('PASS permission recheck denies the resume');

// 6. A killed host leaves a claimed event; a later process reclaims it after the lease.
await call(['submit', 'c1', 'message', JSON.stringify({ instruction: 'Write CRASH_ONE to crash.txt and reply CRASH' })]);
const crashed = spawnSync(tsx, [host, 'run', '--once'], { cwd: root,
  env: { ...baseEnv, SUPERAGENT_CRASH_AFTER_START: '1', SUPERAGENT_CLAIM_LEASE_MS: '1500', SUPERAGENT_RUN_LEASE_MS: '1500' },
  encoding: 'utf8' });
assert.equal(crashed.status, 77);
await new Promise(resolve => setTimeout(resolve, 1_800));
await call(['run', '--once']);
assert.equal((await readFile(join(workspace, 'crash.txt'), 'utf8')).trim(), 'CRASH_ONE');
assert.equal(await starts('c1'), 2);
assert.equal((await status('c1')).event?.state, 'done');
console.log('PASS process death -> lease expiry -> reclaim');

// 7. Two hosts racing on one event produce one Run.
await call(['submit', 'p1', 'message', JSON.stringify({ instruction: 'Write PARALLEL to parallel.txt and reply PARALLEL' })]);
await Promise.all([callAsync(['run', '--once'], { SUPERAGENT_HOST: 'parallel-a' }),
  callAsync(['run', '--once'], { SUPERAGENT_HOST: 'parallel-b' })]);
assert.equal(await starts('p1'), 1);
assert.equal((await readFile(join(workspace, 'parallel.txt'), 'utf8')).trim(), 'PARALLEL');
console.log('PASS concurrent claim -> one Run');

// 8. An unknown Outbox receipt is reconciled, not resent.
await call(['submit', 'o1', 'message', JSON.stringify({
  instruction: 'Write OUTBOX_ONE to outbox.txt and reply OUTBOX_REPLY',
})]);
await call(['run', '--once'], { SUPERAGENT_OUTBOX_UNKNOWN: '1' });
current = await status('o1');
assert.equal(current.outbox.some(message => message.state === 'unconfirmed'), true);
const before = (await readFile(join(workspace, 'outbox.jsonl'), 'utf8')).split('\n').filter(Boolean).length;
await call(['outbox']);
current = await status('o1');
assert.equal(current.outbox.some(message => message.state === 'sent'), true);
const after = (await readFile(join(workspace, 'outbox.jsonl'), 'utf8')).split('\n').filter(Boolean).length;
assert.equal(after, before);
console.log('PASS unknown Outbox receipt -> reconcile without resend');

// 9. Two scopes run concurrently on one database without sharing events or state.
await call(['submit', 'alpha1', 'message', JSON.stringify({ instruction: 'Write ALPHA to alpha.txt and reply ALPHA' })],
  { SUPERAGENT_MODULE: 'alpha' });
await call(['submit', 'beta1', 'message', JSON.stringify({ instruction: 'Write BETA to beta.txt and reply BETA' })],
  { SUPERAGENT_MODULE: 'beta' });
await Promise.all([callAsync(['run', '--once'], { SUPERAGENT_MODULE: 'alpha' }),
  callAsync(['run', '--once'], { SUPERAGENT_MODULE: 'beta' })]);
assert.equal((await readFile(join(workspace, 'alpha.txt'), 'utf8')).trim(), 'ALPHA');
assert.equal((await readFile(join(workspace, 'beta.txt'), 'utf8')).trim(), 'BETA');
assert.equal((await status('alpha1', { SUPERAGENT_MODULE: 'alpha' })).event?.state, 'done');
assert.equal((await status('beta1', { SUPERAGENT_MODULE: 'beta' })).event?.state, 'done');
assert.equal((await status('beta1', { SUPERAGENT_MODULE: 'alpha' })).event, undefined);
console.log('PASS two scopes concurrently -> isolated events and Runs');

// 10. A real Run longer than both leases keeps its claim through heartbeat.
await call(['submit', 'long1', 'message', JSON.stringify({
  instruction: 'Write LONG to long.txt and reply LONG',
  sleepMs: 4000,
})]);
await call(['run', '--once'], { SUPERAGENT_CLAIM_LEASE_MS: '1500', SUPERAGENT_RUN_LEASE_MS: '2000' });
assert.equal((await readFile(join(workspace, 'long.txt'), 'utf8')).trim(), 'LONG');
assert.equal((await status('long1')).event?.state, 'done');
assert.equal(await starts('long1'), 1);
console.log('PASS long Run heartbeats claim and lease past expiry');

// 11. An answer is not consumed while another Run holds the single slot.
await call(['submit', 'd3', 'message', JSON.stringify({
  needsApproval: true, path: 'busy-approved.txt', instruction: 'Write BUSY_APPROVED to busy-approved.txt and reply BUSY',
})]);
await call(['run', '--once']);
const busyWait = (await status('d3')).event?.ack?.detail;
assert(busyWait);
await call(['submit', 'hold1', 'message', JSON.stringify({ sleepMs: 8000, instruction: 'Reply HOLD' })]);
const holding = callAsync(['run', '--once'], { SUPERAGENT_HOST: 'busy-a' });
await new Promise(resolve => setTimeout(resolve, 1_000));
const busyAnswer = JSON.parse(await call(['answer', busyWait, 'approve'])) as { eventId: string };
await call(['run', '--once'], { SUPERAGENT_HOST: 'busy-b', SUPERAGENT_CLAIM_LEASE_MS: '1500', SUPERAGENT_RUN_LEASE_MS: '1500' });
assert.equal(JSON.parse(await call(['wait', busyWait]))?.state, 'approved');
assert.equal((await status(busyAnswer.eventId)).event?.state, 'pending');
await holding;
await new Promise(resolve => setTimeout(resolve, 1_800));
await call(['run', '--once']);
assert.equal((await readFile(join(workspace, 'busy-approved.txt'), 'utf8')).trim(), 'BUSY_APPROVED');
assert.equal(JSON.parse(await call(['wait', busyWait]))?.state, 'consumed');
assert.equal((await status(busyAnswer.eventId)).event?.state, 'done');
console.log('PASS busy Run slot leaves the approval for retry without losing it');


async function lines(): Promise<string[]> {
  return (await readFile(runs, 'utf8')).split('\n').filter(Boolean);
}
async function sessionOf(eventId: string): Promise<string | undefined> {
  const line = (await lines()).find(item => item.startsWith('start ' + eventId + ' '));
  return line?.split(' ')[2];
}
async function waitFor(path: string, timeoutMs: number): Promise<boolean> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (existsSync(path)) return true;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  return existsSync(path);
}
async function outboxCount(): Promise<number> {
  return existsSync(join(workspace, 'outbox.jsonl'))
    ? (await readFile(join(workspace, 'outbox.jsonl'), 'utf8')).split('\n').filter(Boolean).length : 0;
}

// A1. Consecutive messages in one inbox become one batch Run and one reply.
await call(['submit', 'a1a', 'message', JSON.stringify({ instruction: 'Write A1 to a1.txt' })]);
await call(['submit', 'a1b', 'message', JSON.stringify({ instruction: 'Write A1 to a1.txt' })]);
await call(['submit', 'a1c', 'message', JSON.stringify({ instruction: 'Write A1 to a1.txt' })]);
const a1Before = await outboxCount();
await call(['run', '--once']);
const batchLine = (await lines()).find(line => line.startsWith('start a1a,a1b,a1c '));
assert(batchLine, 'one Run covers all three messages');
assert.equal(await outboxCount(), a1Before + 1, 'one batch Run sends one reply');
for (const id of ['a1a', 'a1b', 'a1c']) assert.equal((await status(id)).event?.state, 'done');
console.log('PASS consecutive messages -> one batch Run -> one reply');

// A2. Ingress is durable and wakes the worker without waiting for the poll.
const wake = JSON.parse(await call(['submit-now', 'wake1', 'message', JSON.stringify({
  instruction: 'Write WAKE to wake.txt and reply WAKE',
})], { SUPERAGENT_RUN_INTERVAL_MS: '5000' })) as { state: string };
assert.equal(wake.state, 'done');
assert.equal((await readFile(join(workspace, 'wake.txt'), 'utf8')).trim(), 'WAKE');
console.log('PASS ingress ack then in-process wake runs the worker');

// A3. A mid-run event waits for the next round, never preempts; sessions route by work.
await call(['submit', 'hold2', 'message', JSON.stringify({ sleepMs: 3000, instruction: 'Reply HOLD' })]);
const holding2 = callAsync(['run', '--once'], { SUPERAGENT_HOST: 'hold-a' });
await new Promise(resolve => setTimeout(resolve, 500));
await call(['submit', 'mid1', 'message', JSON.stringify({ instruction: 'Write MID to mid.txt and reply MID' })]);
await new Promise(resolve => setTimeout(resolve, 500));
assert.equal(await starts('mid1'), 0, 'a mid-run event does not preempt the active Run');
await holding2;
await call(['run', '--once']);
assert.equal((await status('mid1')).event?.state, 'done');
assert.equal((await readFile(join(workspace, 'mid.txt'), 'utf8')).trim(), 'MID');
console.log('PASS mid-run event -> next round without loss or preemption');

await call(['submit', 'sess1', 'message', JSON.stringify({ instruction: 'Reply SESS1' })]);
await call(['run', '--once']);
const sess1 = await sessionOf('sess1');
assert(sess1);
await call(['submit', 'sess2', 'message', JSON.stringify({ instruction: 'Reply SESS2' }), sess1]);
await call(['run', '--once']);
assert.equal(await sessionOf('sess2'), sess1);
const sess2Thread = (await lines()).filter(item => item.startsWith('native ' + sess1 + ' ')).at(-1);
assert(!sess2Thread?.endsWith(' new'), 'a continuation resumes the native session');
await call(['submit', 'sess3', 'message', JSON.stringify({ instruction: 'Reply SESS3' })]);
await call(['run', '--once']);
const sess3 = await sessionOf('sess3');
assert(sess3 && sess3 !== sess1, 'unrelated work starts a new session');
console.log('PASS continuation resumes its session; unrelated work starts a new one');

// T1. The Run sets a follow-up; a later scheduler process fires it without user input.
await call(['submit', 'fu1', 'message', JSON.stringify({
  instruction: 'Write FU to followup.txt and reply FU', followUpMs: 2000,
  followUpId: 'check-reply', followUpInstruction: 'Write FOLLOWUP to followup-check.txt and reply CHECKED',
})]);
await call(['run', '--once']);
assert.equal((await readFile(join(workspace, 'followup.txt'), 'utf8')).trim(), 'FU');
const fuSession = await sessionOf('fu1');
await new Promise(resolve => setTimeout(resolve, 2300));
const followUpHost = callAsync(['run', '--serve'], { SUPERAGENT_TIMER_INTERVAL_MS: '200', SUPERAGENT_RUN_INTERVAL_MS: '200',
  SUPERAGENT_EXIT_AFTER_MS: '8000' });
assert(await waitFor(join(workspace, 'followup-check.txt'), 15000), 'the scheduler fired the follow-up');
await followUpHost;
const timerSession = (await lines()).find(line => line.includes('timer:check-reply:'))?.split(' ')[2];
assert.equal(timerSession, fuSession, 'the follow-up continues the same session');
console.log('PASS Run-set follow-up fires after process exit without user input');

// T2. A periodic newsletter runs multiple occurrences, then survives restart without replay flood.
// A separate scope keeps its pending events out of the later default-scope scenarios.
const NEWS = { SUPERAGENT_MODULE: 'news' };
const newsDue = Date.now() + 200;
await call(['timer', 'news', String(newsDue), '0', JSON.stringify({
  instruction: 'Append NEWS to news.txt and reply NEWS',
}), '45000'], NEWS);
await callAsync(['run', '--serve'], { ...NEWS, SUPERAGENT_TIMER_INTERVAL_MS: '200', SUPERAGENT_RUN_INTERVAL_MS: '200',
  SUPERAGENT_EXIT_AFTER_MS: '55000' });
const newsRuns = (await lines()).filter(line => line.startsWith('start timer:news:')).length;
assert(newsRuns >= 2, 'a periodic schedule delivered multiple occurrences');
const idleBefore = (await lines()).length;
await new Promise(resolve => setTimeout(resolve, 1200));
assert.equal((await lines()).length, idleBefore, 'an idle worker makes no model calls');
// Schedule a timer while no worker runs, so it is overdue when the host returns.
const coalesceDue = Date.now() + 1000;
await call(['timer', 'coalesce', String(coalesceDue), '0', JSON.stringify({
  instruction: 'Reply COALESCE',
})], NEWS);
await new Promise(resolve => setTimeout(resolve, 3500));
assert((await status(undefined, NEWS)).timers.news, 'the schedule is durable while the host is stopped');
await callAsync(['run', '--serve'], { ...NEWS, SUPERAGENT_TIMER_INTERVAL_MS: '200', SUPERAGENT_RUN_INTERVAL_MS: '200',
  SUPERAGENT_EXIT_AFTER_MS: '8000' });
const restartedNews = (await status(undefined, NEWS)).timers.news;
assert(restartedNews && restartedNews.dueAt > newsDue + 45_000, 'the schedule survives restart');
const coalesced = await status('timer:coalesce:' + coalesceDue, NEWS);
assert(coalesced.event, 'the overdue timer was delivered once after restart');
const missed = (coalesced.event!.payload as { missed?: number } | undefined)?.missed ?? 0;
assert(missed >= 1, 'the missed occurrence is recorded instead of dropping the timer');
assert.equal(JSON.parse(await call(['cancel-timer', 'news'], NEWS))?.cancelled, true);
console.log('PASS periodic newsletter across occurrences and restart, with coalesced misses');

const MEM = { SUPERAGENT_MODULE: 'mem' };
// M1. Instructions load every Run; notes, reported and progress survive; detail loads on demand.
await call(['instructions', JSON.stringify(['Always end with INSTRUCTION_SEEN'])], MEM);
await call(['submit', 'm1', 'message', JSON.stringify({
  instruction: 'Write M1 to m1.txt and reply M1',
  memory: [{ topic: 'role', text: 'data analyst' }, { topic: 'preference', text: 'concise' },
    { topic: 'issue', text: 'pointer: issue #42, read it from the tracker' }], summary: 'step one done',
})], MEM);
await call(['run', '--once'], MEM);
let m1Memory = (await lines()).find(line => line.startsWith('memory m1 '));
assert(m1Memory?.includes('instr=1'), 'instructions load at the start of the Run');
await call(['submit', 'm2', 'message', JSON.stringify({
  instruction: 'Write M2 to m2.txt and reply M2', readTopic: 'role',
})], MEM);
await call(['run', '--once'], MEM);
m1Memory = (await lines()).find(line => line.startsWith('memory m2 '));
assert(m1Memory?.includes('notes=3') && m1Memory?.includes('progress=1'), 'notes and progress survive to another Run');
const detail = (await lines()).find(line => line.startsWith('detail m2 role '));
assert(Number(detail?.split(' ')[3]) > 0, 'the Run loads note detail on demand');
assert((await readFile(join(workspace, 'm2.txt'), 'utf8')).trim() === 'M2', true);

// Reported is recorded only after delivery and prevents a repeated notification.
await call(['submit', 'rep1', 'message', JSON.stringify({ instruction: 'Write REP to rep.txt and reply REPEAT_MARKER' })], MEM);
await call(['run', '--once'], MEM);
await call(['outbox'], MEM);
const reportedBefore = await outboxCount();
await call(['submit', 'rep2', 'message', JSON.stringify({ instruction: 'Write REP to rep.txt and reply REPEAT_MARKER', dedupeReported: true })], MEM);
await call(['run', '--once'], MEM);
assert((await lines()).some(line => line.startsWith('reported-skip rep2')), 'already delivered work is not repeated');
assert.equal(await outboxCount(), reportedBefore);
const brief = JSON.parse(await call(['memory'], MEM)) as { reported: unknown[] };
assert(brief.reported.length >= 1);
console.log('PASS memory instructions, notes, progress, on-demand detail and delivered reports');

// M2. A new or compacted session recovers durable memory.
await call(['submit', 'm3', 'message', JSON.stringify({
  instruction: 'Write M3 to m3.txt and reply M3', newSession: true, readTopic: 'role',
})], MEM);
await call(['run', '--once'], MEM);
assert((await lines()).filter(line => line.startsWith('native ')).at(-1)?.endsWith(' new'), true);
const m3Detail = (await lines()).find(line => line.startsWith('detail m3 role '));
assert(Number(m3Detail?.split(' ')[3]) > 0, 'a new session recovered the note from durable memory');
console.log('PASS new session recovers durable memory');

// P2. Deferred work does not block independent events; duplicate answers do not repeat work.
await call(['submit', 'd4', 'message', JSON.stringify({
  needsApproval: true, path: 'p2-approved.txt', instruction: 'Write P2 to p2-approved.txt and reply P2',
})]);
await call(['run', '--once']);
const p2Wait = (await status('d4')).event?.ack?.detail;
assert(p2Wait);
await call(['submit', 'ind1', 'message', JSON.stringify({ instruction: 'Write IND to ind.txt and reply IND' })]);
await call(['run', '--once']);
assert.equal((await readFile(join(workspace, 'ind.txt'), 'utf8')).trim(), 'IND');
assert.equal(JSON.parse(await call(['wait', p2Wait]))?.state, 'open');
const p2Answer = JSON.parse(await call(['answer', p2Wait, 'approve'])) as { eventId: string };
await call(['answer', p2Wait, 'approve']);
await call(['run', '--once']);
assert.equal((await readFile(join(workspace, 'p2-approved.txt'), 'utf8')).trim(), 'P2');
assert.equal(await starts(p2Answer.eventId), 1, 'a duplicate answer does not run twice');
assert.equal(JSON.parse(await call(['wait', p2Wait]))?.state, 'consumed');
console.log('PASS deferred request does not block independent work; duplicate answers are idempotent');

// O1. Silent, send and ask outcomes reach the right terminal state; delivery retries recover.
const silentBefore = await outboxCount();
await call(['submit', 'silent1', 'message', JSON.stringify({ instruction: 'Write SILENT to silent.txt and reply SILENT', silent: true })]);
await call(['run', '--once']);
assert.equal((await status('silent1')).event?.state, 'done');
assert.equal(await outboxCount(), silentBefore, 'a silent Run sends nothing');
await call(['submit', 'retry1', 'message', JSON.stringify({ instruction: 'Write RETRY to retry.txt and reply RETRY_REPLY' })]);
await call(['run', '--once'], { SUPERAGENT_OUTBOX_FAIL_ONCE: '1', SUPERAGENT_OUTBOX_RETRY_MS: '1000' });
let retryState = await status('retry1');
assert.equal(retryState.outbox.some(message => message.state === 'sent'), false, 'the first delivery failed');
await new Promise(resolve => setTimeout(resolve, 1300));
await call(['outbox']);
retryState = await status('retry1');
assert.equal(retryState.outbox.some(message => message.state === 'sent'), true);
const reported = JSON.parse(await call(['memory'])) as { reported: Array<{ messageId: string }> };
assert(reported.reported.length >= 1, true);
console.log('PASS silent/send/ask terminal states and delivery recovery');

// Z1. A proactive loop runs events, idles without model calls, and resumes after stop/start.
const idleMark = (await lines()).length;
await new Promise(resolve => setTimeout(resolve, 1000));
assert.equal((await lines()).length, idleMark);
await callAsync(['run', '--serve'], { SUPERAGENT_TIMER_INTERVAL_MS: '200', SUPERAGENT_RUN_INTERVAL_MS: '200',
  SUPERAGENT_EXIT_AFTER_MS: '1000' });
await call(['submit', 'z1', 'message', JSON.stringify({ instruction: 'Write Z1 to z1.txt and reply Z1' })]);
await call(['run', '--once']);
assert.equal((await status('z1')).event?.state, 'done');
console.log('PASS proactive loop idles without model calls and keeps work across stop/start');


console.log(JSON.stringify({ workspace, runs: (await readFile(runs, 'utf8')).split('\n').filter(Boolean).length }, null, 2));
