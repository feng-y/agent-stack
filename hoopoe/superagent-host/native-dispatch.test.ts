/**
 * The Chief's dispatch with real processes: this Host, the Core bridge, the native host and Git are the installed programs.
 * Only the Chief's model, the two Workers and GitLab are scripts. A proxy in front of the native host's socket stops a process at an exact request.
 */
import assert from 'node:assert/strict';
import { execFileSync, spawn, type ChildProcess } from 'node:child_process';
import { once } from 'node:events';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { connect, createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { describe, test, type TestContext } from 'node:test';
import { setTimeout as sleep } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import type { EffectRecord } from '@superagent/core';
import type { Action } from './chief.ts';

const at = (path: string) => fileURLToPath(new URL(path, import.meta.url));
const PYTHONPATH = [at('../src'), at('../tests')].join(':');

async function until<T>(found: () => T | Promise<T>, what: string, ms = 90_000): Promise<NonNullable<T>> {
  for (const end = Date.now() + ms; Date.now() < end; await sleep(25)) {
    const value = await found();
    if (value) return value as NonNullable<T>;
  }
  throw new Error('never happened: ' + what);
}

function signal() {
  let resolve!: () => void;
  const promise = new Promise<void>(done => { resolve = done; });
  return { promise, resolve };
}

/** Answers a batch with the first unused rule whose `on` is the kind of one of its events, and writes down each event. */
const CHIEF = `#!${process.execPath}
import { appendFileSync, existsSync, readFileSync, writeFileSync } from 'node:fs';
const dir = process.env.TEST_DIR, args = process.argv.slice(2);
const prompt = readFileSync(0, 'utf8');
const { events, brief, effects } = JSON.parse(prompt.split('# This turn\\n\\n').at(-1));
const session = args[(args.includes('--resume') ? args.indexOf('--resume') : args.indexOf('--session-id')) + 1];
const rules = JSON.parse(readFileSync(dir + '/rules.json', 'utf8'));
const index = rules.findIndex((rule, i) => (rule.on === '*' || events.some(event => event.kind === rule.on)) && (rule.always || !existsSync(dir + '/used-' + i)));
if (index >= 0) writeFileSync(dir + '/used-' + index, '');
for (const event of events) appendFileSync(dir + '/chief', JSON.stringify({ ...event, session, native: brief.native,
  dispatches: effects.filter(e => e.kind === 'hoopoe.dispatch').map(e => e.state) }) + '\\n');
const empty = { target: null, text: null, argv: null, status: null, nextAction: null, evidence: null, delivery: null, question: null,
  basis: null, options: null, seconds: null, operation: null, phaseKey: null };
const target = value => value === 'the open request' ? brief.native.requests.find(request => request.state === 'open').id : value ?? null;
process.stdout.write(JSON.stringify({ structured_output: { summary: 'decided', actions: (rules[index]?.actions ?? []).map(a => ({ ...empty, ...a, target: target(a.target) })) } }));
`;

/** What both Workers share. The Chief's text is the last paragraph of a turn and says what to do. */
const WORKER = `
import { appendFileSync, existsSync, readdirSync, writeFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { createInterface } from 'node:readline';
const [dir, ...args] = process.argv.slice(2);
const note = (name, value) => appendFileSync(dir + '/' + name, JSON.stringify(value) + '\\n');
const send = value => process.stdout.write(JSON.stringify(value) + '\\n');
process.stdout.on('error', () => {});
setInterval(() => { if (!existsSync(dir)) process.exit(); }, 100);
note('launches', process.pid);
const input = createInterface({ input: process.stdin });
input.on('close', () => process.exit());
const work = async (text, session) => {
  const [verb, ...rest] = text.split('\\n\\n').at(-1).split(' ');
  note('turns', { text, session, cwd: process.cwd(), files: readdirSync('.') });
  if (verb === 'write') writeFileSync(rest[0], 'mine');
  if (verb === 'commit') { writeFileSync(rest[0], 'mine'); spawnSync('git', ['add', '.']); spawnSync('git', ['commit', '-qm', 'work']); }
  if (verb === 'cli') for (const command of rest.join(' ').split(' ; '))
    note('cli', spawnSync('python3', ['-m', 'chief_time.cli', '--root', process.env.TEST_ROOT, ...command.split(' ')], { encoding: 'utf8' }));
  if (verb === 'hold') while (!existsSync(dir + '/release')) await new Promise(done => setTimeout(done, 20));
};
`;
const CLAUDE = WORKER + `
const session = args[(args.includes('--resume') ? args.indexOf('--resume') : args.indexOf('--session-id')) + 1];
const say = value => send({ session_id: session, ...value });
input.on('line', async line => {
  const p = JSON.parse(line);
  if (p.type === 'control_request') say({ type: 'control_response', response: { request_id: p.request_id, subtype: 'success', response: { current_permission_mode: 'auto' } } });
  if (p.type !== 'user') return;
  say({ type: 'system', subtype: 'init', permissionMode: 'auto' });
  say({ type: 'user', uuid: p.uuid });
  await work(p.message.content[0].text, session);
  say({ type: 'result', subtype: 'success', result: 'done' });
});
`;
const CODEX = WORKER + `
const thread = { id: 'thread-1' };
input.on('line', async line => {
  const { id, method, params, result } = JSON.parse(line);
  const settle = () => send({ method: 'turn/completed', params: { threadId: thread.id, turn: { id: 'native', status: 'completed' } } });
  if (method === 'initialize') send({ id, result: {} });
  if (method === 'thread/start' || method === 'thread/resume') send({ id, result: { thread } });
  if (id === 'approval') { note('decisions', result.decision); settle(); }
  if (method !== 'turn/start') return;
  send({ id, result: { turn: { id: 'native' } } });
  const text = params.input[0].text;
  await work(text, thread.id);
  if (text.endsWith('approve')) send({ id: 'approval', method: 'item/commandExecution/requestApproval', params: { threadId: thread.id, turnId: 'native', command: 'npm test' } });
  else settle();
});
`;

/** Stops the bridge that called it while \`git worktree add\` runs, once, when told to. */
const GIT = (real: string) => `#!/bin/sh
case "$*" in *"worktree add"*) if [ -e "$TEST_DIR/stop-bridge" ]; then rm "$TEST_DIR/stop-bridge"; echo $PPID > "$TEST_DIR/stopped"; kill -STOP $PPID; fi;; esac
exec ${real} "$@"
`;

const FIXTURE = `
import json, os, subprocess, sys
from pathlib import Path
from chief_time import core_peer, handoff, pipeline
from chief_time.store import Store
root, clone, kind, channel = sys.argv[1:]
root = Path(root)
machine = core_peer.identity(root.parent, create=True)
handoff.create(root.parent, root.name, "sample", "Title", pipeline_id=pipeline.DEFAULT, owner_todo_id="work",
  initial_todo={"goal": "Say hello", "acceptance": "A greeting exists", "authority": ["launch", "send", "worktree"]},
  metadata={"channel": {"repo": clone}} if channel == "yes" else {})
(root/".runtime-bindings.json").write_text(json.dumps({"development": {"ref": "worker@" + "a"*16, "machine": machine, "kind": kind, "source": "native"}}))
(root/"engine.json").write_text(json.dumps({"engine": "superagent"}))
s = Store(root); s.engage_superagent(); s.set_mode("auto"); s.close()
`;

type Request = Record<string, any> & { op: string };
/** Runs before a request is forwarded. \`forward\` gets the native host's answer; without a call to it, nothing is sent. */
type Intercept = (request: Request, forward: () => Promise<string>, reply: (line: string) => void) => Promise<void> | void;

async function world(t: TestContext, { kind = 'claude-code', channel = true } = {}) {
  const dir = realpathSync(mkdtempSync(join(tmpdir(), 'hoopoe-dispatch-')));
  const bin = join(dir, 'bin'), root = join(dir, 'goals', 'task'), origin = join(dir, 'origin'), clone = join(dir, 'clone'), sockets = join(dir, 's');
  for (const made of [bin, join(dir, 'home'), origin]) mkdirSync(made);
  mkdirSync(sockets, { mode: 0o700 });
  const realGit = execFileSync('sh', ['-c', 'command -v git'], { encoding: 'utf8' }).trim();
  const env: NodeJS.ProcessEnv = { PATH: bin + ':' + process.env.PATH, HOME: join(dir, 'home'), PYTHONPATH, TEST_DIR: dir, TEST_ROOT: root,
    GIT_AUTHOR_NAME: 't', GIT_AUTHOR_EMAIL: 't@example.invalid', GIT_COMMITTER_NAME: 't', GIT_COMMITTER_EMAIL: 't@example.invalid',
    HOOPOE_NATIVE_RUNTIME_SOCKET: join(sockets, 'proxy'), CHIEF_SUPERAGENT_RUNTIME: 'claude-code', CHIEF_CLAUDE_BIN: join(bin, 'chief.mjs'),
    CHIEF_SUPERAGENT_SKILL: at('./chief.md'), CHIEF_HC: join(bin, 'hc') };
  const script = (name: string, body: string) => { writeFileSync(join(bin, name), body); chmodSync(join(bin, name), 0o755); };
  script('chief.mjs', CHIEF);
  script('git', GIT(realGit));
  script('hc', '#!/bin/sh\necho "$@" >> "$TEST_DIR/hc"\nexit 1\n');
  writeFileSync(join(bin, 'claude-worker.mjs'), CLAUDE);
  writeFileSync(join(bin, 'codex-worker.mjs'), CODEX);
  const git = (cwd: string, ...args: string[]) => execFileSync(realGit, ['-C', cwd, ...args], { env, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
  // This process answers for the proxy, so a call that blocks it goes to the native host itself.
  const python = (code: string, ...args: string[]) => execFileSync('python3', ['-c', code, ...args],
    { env: { ...env, HOOPOE_NATIVE_RUNTIME_SOCKET: join(sockets, 'native') }, encoding: 'utf8' }).trim();
  const commit = (name: string, body: string) => {
    writeFileSync(join(origin, name), body);
    git(origin, 'add', '.');
    git(origin, 'commit', '-qm', name);
    return git(origin, 'rev-parse', 'HEAD');
  };
  git(origin, 'init', '-q', '-b', 'main');
  commit('a.txt', 'a');
  git(dir, 'clone', '-q', origin, clone);
  python(FIXTURE, root, clone, kind, channel ? 'yes' : 'no');

  const children = new Set<ChildProcess>();
  const run = (command: string, args: string[]) => {
    const child = spawn(command, args, { env, stdio: ['ignore', 'pipe', 'pipe'] });
    children.add(child);
    let out = '';
    child.stdout!.on('data', chunk => { out += chunk; });
    child.stderr!.on('data', chunk => { out += chunk; });
    return Object.assign(child, { log: () => out });
  };
  const kill = async (child: ChildProcess) => {
    if (child.exitCode === null && child.signalCode === null) { const gone = once(child, 'exit'); child.kill('SIGKILL'); await gone; }
  };

  const config = join(dir, 'config.json');
  writeFileSync(config, JSON.stringify(Object.fromEntries(['claude', 'codex'].map(name =>
    [name, { executable: process.execPath, args: [join(bin, name + '-worker.mjs'), dir] }]))), { mode: 0o600 });
  run(process.execPath, [at('../core/dist/peer-cli.js'), 'native-host', join(dir, 'native.db'), config, join(sockets, 'native')]);
  const raw = (line: string) => new Promise<string>((done, fail) => {
    const peer = connect(join(sockets, 'native'), () => peer.write(line + '\n'));
    let out = '';
    peer.on('error', fail).on('close', () => fail(new Error('native host closed the connection')))
      .on('data', chunk => { out += chunk; if (out.endsWith('\n')) { peer.destroy(); done(out); } });
  });
  let intercept: Intercept | undefined;
  const seen: Request[] = [];
  const proxy = createServer(peer => {
    let line = '';
    peer.on('error', () => {});
    peer.on('data', async chunk => {
      line += chunk;
      if (!line.endsWith('\n')) return;
      const request = JSON.parse(line) as Request;
      const sent = line.trim();
      seen.push(request);
      const reply = (answer: string) => { if (!peer.destroyed) peer.write(answer); };
      try {
        if (intercept) await intercept(request, () => raw(sent), reply); else reply(await raw(sent));
      } catch { peer.destroy(); }
    });
  });
  proxy.listen(join(sockets, 'proxy'));
  await once(proxy, 'listening');
  chmodSync(join(sockets, 'proxy'), 0o600);

  const profile = python('import sys; from chief_time.store import Store; print(Store(sys.argv[1]).profile()["id"])', root);
  const task = profile + ':work';
  const native = async (op: string, body: object = {}) => {
    const answer = JSON.parse(await raw(JSON.stringify({ id: '1', op, task, ...body })));
    if (!answer.ok) throw new Error(answer.error);
    return answer.data;
  };
  await until(() => native('instance').catch(() => undefined), 'native host started');
  const lines = <T = any>(name: string): T[] => existsSync(join(dir, name))
    ? readFileSync(join(dir, name), 'utf8').trim().split('\n').filter(Boolean).map(line => JSON.parse(line)) : [];
  const documents = <T>(read: (db: DatabaseSync) => T): T => {
    const db = new DatabaseSync(join(root, 'superagent', 'superagent.db'));
    db.exec('PRAGMA busy_timeout = 5000');
    try { return read(db); } finally { db.close(); }
  };
  const w = {
    dir, root, origin, clone, task, native, lines, git, commit, python, kill, seen,
    path: join(root, 'worktrees', 'work-' + profile.slice(0, 8)),
    intercept(next?: Intercept) { intercept = next; },
    rules(...rules: Array<{ on: string; always?: boolean; actions: Array<Partial<Action>> }>) { writeFileSync(join(dir, 'rules.json'), JSON.stringify(rules)); },
    host: () => run(process.execPath, [at('./host.ts'), '--root', root, '--interval', '0.3']),
    turns: () => lines<{ text: string; session: string; cwd: string; files: string[] }>('turns'),
    chief: (event: string) => lines<{ kind: string; eventId: string; payload: any; session: string; native: any; dispatches: string[] }>('chief').filter(call => call.kind === event),
    store: (code: string) => python('import sys; from chief_time.store import Store; s = Store(sys.argv[1]); t = s.todo("work")\n' + code, root),
    /** The Chief's dispatches, or its MR requests, in the order it recorded them. */
    dispatches: (kind = 'hoopoe.dispatch'): EffectRecord[] => {
      try {
        return documents(db => db.prepare("SELECT content FROM superagent_document_v1 WHERE document_scope='superagent-effect'").all()
          .map(row => JSON.parse(String(row.content)) as EffectRecord)).filter(effect => effect.kind === kind && effect.scope.module === 'hoopoe')
          .sort((a, b) => a.createdAt - b.createdAt);
      } catch { return []; }
    },
    /** Every lease of a killed Host and every pause of a deferred effect is over: the only waits too long for a test. */
    passTime: () => documents(db => {
      db.exec(`UPDATE superagent_document_v1 SET content=json_set(content,'$.claim.until',1) WHERE document_scope='superagent-effect' AND json_extract(content,'$.state')='claimed'`);
      db.exec(`UPDATE superagent_document_v1 SET content=json_set(content,'$.dueAt',1) WHERE document_scope='superagent-effect' AND json_extract(content,'$.state')='pending'`);
      db.exec(`UPDATE superagent_document_v1 SET content=json_set(content,'$.claim.until',1) WHERE document_scope IN ('superagent-event','superagent-run') AND json_extract(content,'$.claim.until')>1`);
      db.exec(`UPDATE superagent_document_v1 SET content=json_set(content,'$.leaseUntil',1) WHERE document_scope='superagent-session' AND json_extract(content,'$.leaseUntil')>1`);
    }),
    bridges: () => readdirSync('/proc').filter(pid => {
      try { return readFileSync(`/proc/${pid}/cmdline`, 'utf8').includes('superagent_bridge') && readFileSync(`/proc/${pid}/environ`, 'utf8').includes('TEST_DIR=' + dir + '\0'); }
      catch { return false; }
    }).map(Number),
    say: (id: string) => w.store(`with s.tx(): s._event("${id}", "work", "human.message", {"body": "go"})`),
    release: () => writeFileSync(join(dir, 'release'), ''),
    cli: (...args: string[]) => execFileSync('python3', ['-m', 'chief_time.cli', '--root', root, ...args], { env, encoding: 'utf8' }),
    /** GitLab as tests/fixtures/gitlab_forge.py plays it, a commit by the Worker and the person's grant. Returns GitLab's directory. */
    async forge() {
      const bare = join(dir, 'bare.git'), url = 'https://gitlab.example.test/team/repo.git';
      git(dir, 'clone', '-q', '--bare', origin, bare);
      git(clone, 'remote', 'set-url', '--push', 'origin', url);
      writeFileSync(join(bin, 'forge.json'), JSON.stringify({ real_git: realGit, bare, url }));
      for (const name of ['glab', 'git']) script(name, '#!/usr/bin/env python3\n' + readFileSync(at('../tests/fixtures/gitlab_forge.py'), 'utf8'));
      w.rules({ on: 'human.message', actions: [{ kind: 'dispatch', text: 'commit hello.txt' }] });
      w.say('m1');
      await until(() => w.chief('native.settled').length === 1, 'the commit');
      w.cli('grant-mr', 'work', 'gitlab.example.test', 'team/repo', '--check', 'build');
      return { bin, bare, calls: (what: string) => readFileSync(join(bin, 'forge.log'), 'utf8').split('\n').filter(line => line === what).length };
    },
    requests: () => w.dispatches('hoopoe.open_mr'),
    ledger: () => JSON.parse(w.store(`import json; print(json.dumps([r["state"] for r in s.rows("SELECT state FROM actions WHERE kind='push'")]))`)) as string[],
  };
  w.rules({ on: 'human.message', actions: [{ kind: 'dispatch', text: 'first' }] });
  t.after(async () => {
    for (const pid of w.bridges()) try { process.kill(pid, 'SIGKILL'); } catch { /* it ended */ }
    if (process.env.KEEP_LOGS) for (const child of children) console.error((child as ReturnType<typeof run>).log());
    for (const child of children) await kill(child);
    proxy.close();
    const workers = lines<number>('launches');
    rmSync(dir, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 });
    await until(() => workers.every(pid => { try { process.kill(pid, 0); return readFileSync(`/proc/${pid}/stat`, 'utf8').includes(') Z'); } catch { return true; } }), 'Workers ended');
  });
  return w;
}

const linux = { skip: process.platform !== 'linux' && 'finds a bridge in /proc' };
describe('native dispatch', { concurrency: 4, ...linux }, () => {
  test('the Chief dispatches, continues the session, follows a model the user chose and survives a cleanup, without hc', async t => {
    const w = await world(t);
    w.rules({ on: 'human.message', actions: [{ kind: 'dispatch', text: 'cli resolve-effect --todo work --operation x --outcome absent --evidence y ; '
      + 'grant-mr work gitlab.example.test team/repo --check build ; answer work question yes --revision 1' }] },
      { on: 'human.message', actions: [{ kind: 'dispatch', text: 'second' }] },
      { on: 'human.message', actions: [{ kind: 'dispatch', text: 'third' }] });
    w.host();
    w.say('m1');
    await until(() => w.chief('native.settled').length === 1, 'the first result');
    const [first] = w.turns();
    assert.equal(first!.cwd, w.path);
    assert.match(first!.text, /Say hello[\s\S]*Commit to the current branch\. Do not push\.[\s\S]*cli resolve-effect/);
    assert.equal(w.lines('cli').length, 3);
    for (const cli of w.lines('cli')) {
      assert.notEqual(cli.status, 0);
      assert.match(cli.stdout + cli.stderr, /this command belongs to a person, not a native Worker/);
    }
    const [settled] = w.chief('native.settled');
    assert.deepEqual([settled!.payload.outcome, settled!.payload.response, settled!.dispatches], ['succeeded', 'done', ['confirmed']]);
    assert.equal(settled!.session, w.chief('human.message')[0]!.session, 'the result returns to the conversation that asked for it');
    assert.deepEqual([settled!.native.runBy, settled!.native.turns.length], ['chief', 1]);

    await w.native('select', { runtime: 'claude', model: 'chosen-by-the-user', epoch: 1 });
    await until(async () => (await w.native('state')).selection === null, 'the selection');
    w.say('m2');
    await until(() => w.chief('native.settled').length === 2, 'the second result');
    assert.deepEqual(w.dispatches().map(effect => (effect.input as any).model), [null, 'chosen-by-the-user']);
    assert.deepEqual([w.turns()[1]!.text, w.turns()[1]!.session], ['second', first!.session]);

    assert.equal(existsSync(join(w.dir, 'hc')), false, 'hc was never run');
    w.python('import sys; from test_lifecycle import FakeHC; from chief_time import lifecycle; from chief_time.store import Store\n'
      + 'lifecycle.cleanup_worktree(Store(sys.argv[1]), FakeHC(), sys.argv[2], "origin/main", authorization="ok")', w.root, w.path);
    assert.equal(existsSync(w.path), false);
    const moved = w.commit('later.txt', 'later');
    w.say('m3');
    await until(() => w.chief('native.settled').length === 3, 'the third result');
    const third = w.turns()[2]!;
    assert.equal(third.text, `This worktree was removed and created again from commit ${moved}.\n\nthird`);
    assert.deepEqual([third.cwd, third.session, third.files.includes('later.txt')], [w.path, first!.session, true], 'the same session, in the new directory');
  });

  test('a Host killed after the submit: the turn is confirmed first, then its result is delivered and the next turn goes out', async t => {
    const w = await world(t);
    w.rules({ on: 'human.message', actions: [{ kind: 'dispatch', text: 'first' }] }, { on: 'native.settled', actions: [{ kind: 'dispatch', text: 'second' }] });
    const host = w.host();
    const submitted = signal();
    w.intercept(async (request, forward, reply) => {
      const answer = await forward();
      if (request.op === 'submit') { host.kill('SIGKILL'); w.intercept(); submitted.resolve(); }
      reply(answer);
    });
    w.say('m1');
    await submitted.promise;
    await until(async () => (await w.native('state')).turns[0]?.state === 'settled', 'the turn ends without a Host');
    await until(() => !w.bridges().length, 'the bridge ends');
    assert.deepEqual(w.dispatches().map(effect => effect.state), ['claimed']);
    w.host();
    await sleep(8_000);
    assert.deepEqual(w.chief('native.settled'), [], 'the result waits while its dispatch is open');
    w.passTime();
    await until(() => w.chief('native.settled').length === 2, 'both results');
    assert.deepEqual(w.chief('native.settled').map(call => call.dispatches), [['confirmed'], ['confirmed', 'confirmed']]);
    assert.equal(w.turns().length, 2);
    assert.equal(new Set(w.chief('native.settled').map(call => call.eventId)).size, 2);
  });

  test('a Host killed before the submit: the turn is withdrawn, the late submit is refused and the work runs once', async t => {
    const w = await world(t);
    w.rules({ on: 'human.message', actions: [{ kind: 'dispatch', text: 'first' }] }, { on: 'effect.failed', actions: [{ kind: 'dispatch', text: 'again' }] });
    const host = w.host();
    const suspended = signal();
    let registered = false, old = 0;
    w.intercept(async (request, forward, reply) => {
      const answer = await forward();
      if (request.op === 'register') registered = true;
      if (request.op === 'state' && registered && !old) {
        old = -1;
        await w.kill(host);
        [old] = await until(() => w.bridges().length === 1 && w.bridges(), 'only the dispatching bridge is left') as [number];
        process.kill(old, 'SIGSTOP');
        suspended.resolve();
      }
      reply(answer);
    });
    w.say('m1');
    await suspended.promise;
    w.passTime();
    w.host();
    await until(() => w.dispatches()[1]?.dueAt! > Date.now(), 'the repeated dispatch waits for the worktree the old bridge holds');
    assert.deepEqual(w.dispatches().map(effect => [effect.state, effect.settledBy]), [['failed', 'status'], ['pending', undefined]]);
    const late = (w.dispatches()[0]!.input as any).turn;
    const submits = () => w.seen.filter(request => request.op === 'submit').map(request => request.turn);
    assert.equal(submits().includes(late), false);
    process.kill(old, 'SIGCONT');
    await until(() => !w.bridges().includes(old), 'the old bridge ends');
    assert.equal(submits().includes(late), true);
    w.passTime();
    await until(() => w.chief('native.settled').length === 1, 'the repeated dispatch');
    assert.deepEqual(w.dispatches().map(effect => effect.state), ['failed', 'confirmed']);
    assert.equal(w.turns().length, 1);
    assert.match(w.turns()[0]!.text, /again$/);
    assert.deepEqual((await w.native('state')).turns.map((turn: any) => turn.id === late), [false]);
  });

  test('a Host frozen past its lease while the bridge submits: one turn, confirmed', async t => {
    const w = await world(t);
    const host = w.host();
    const submitted = signal();
    w.intercept(async (request, forward, reply) => {
      if (request.op !== 'submit') { reply(await forward()); return; }
      host.kill('SIGSTOP');
      reply(await forward());
      submitted.resolve();
    });
    w.say('m1');
    await submitted.promise;
    w.passTime();
    host.kill('SIGCONT');
    await until(() => w.chief('native.settled').length === 1, 'the result');
    assert.deepEqual(w.dispatches().map(effect => [effect.state, effect.settledBy]), [['confirmed', 'status']]);
    assert.equal(w.turns().length, 1);
  });

  test('a bridge suspended while it creates the worktree keeps the next dispatch waiting, and the Worker keeps its files', async t => {
    const w = await world(t);
    w.rules({ on: 'human.message', actions: [{ kind: 'dispatch', text: 'first' }] }, { on: 'effect.failed', actions: [{ kind: 'dispatch', text: 'write mine.txt' }] });
    writeFileSync(join(w.dir, 'stop-bridge'), '');
    const host = w.host();
    w.say('m1');
    const old = Number(await until(() => existsSync(join(w.dir, 'stopped')) && readFileSync(join(w.dir, 'stopped'), 'utf8').trim(), 'the bridge stops'));
    await w.kill(host);
    w.passTime();
    w.host();
    await until(() => w.dispatches()[1]?.dueAt! > Date.now(), 'the next dispatch is deferred');
    assert.deepEqual([w.dispatches()[1]!.state, w.dispatches()[1]!.attempts, w.turns()], ['pending', 0, []]);
    process.kill(old, 'SIGCONT');
    await until(() => !w.bridges().includes(old), 'the old bridge ends');
    w.passTime();
    await until(() => w.chief('native.settled').length === 1, 'the result');
    assert.deepEqual(w.dispatches().map(effect => effect.state), ['failed', 'confirmed']);
    assert.equal(w.turns().length, 1);
    assert.equal(readFileSync(join(w.path, 'mine.txt'), 'utf8'), 'mine');
    assert.deepEqual(readdirSync(join(w.root, 'worktrees')).length, 1);
  });

  test('a bridge killed while Git writes: the next dispatch waits for Git, and rebuilds what a killed Git left', async t => {
    const w = await world(t);
    w.rules({ on: 'human.message', actions: [{ kind: 'dispatch', text: 'first' }] }, { on: 'effect.failed', actions: [{ kind: 'dispatch', text: 'again' }] });
    w.commit('.gitattributes', 'z.txt filter=slow\n');
    w.commit('z.txt', 'z');
    writeFileSync(join(w.dir, 'slow.sh'), `echo $$ > "${w.dir}/entered"\nwhile [ -d "${w.dir}" ] && [ ! -e "${w.dir}/release" ]; do sleep 0.02; done\ncat\n`);
    w.git(w.clone, 'config', 'filter.slow.smudge', 'sh ' + join(w.dir, 'slow.sh'));
    w.host();
    w.say('m1');
    const filter = await until(() => existsSync(join(w.dir, 'entered')) && readFileSync(join(w.dir, 'entered'), 'utf8').trim(), 'half a checkout');
    const parent = (pid: string) => readFileSync(`/proc/${pid}/stat`, 'utf8').split(') ')[1]!.split(' ')[1]!;
    const group = Number(readFileSync(`/proc/${filter}/stat`, 'utf8').split(') ')[1]!.split(' ')[2]);
    process.kill(Number(parent(String(group))), 'SIGKILL');
    await until(() => w.dispatches()[1]?.dueAt! > Date.now(), 'the next dispatch is deferred');
    assert.equal(w.dispatches()[0]!.state, 'failed');
    process.kill(-group, 'SIGKILL');
    w.release();
    w.passTime();
    await until(() => w.chief('native.settled').length === 1, 'the result');
    assert.ok(w.turns()[0]!.files.includes('z.txt'), 'the Worker started in a complete checkout');
    assert.deepEqual([w.turns().length, readdirSync(join(w.root, 'worktrees')).length], [1, 1]);
  });

  for (const end of ['paused', 'cancelled']) test(`an unknown dispatch of a ${end} Todo still settles`, async t => {
    const w = await world(t);
    w.host();
    const lost = signal();
    let silent = true;
    w.intercept(async (request, forward, reply) => {
      if (request.op === 'submit') { await forward(); lost.resolve(); throw new Error('the answer is lost'); }
      if (request.op === 'withdraw' && silent) throw new Error('not yet');
      reply(await forward());
    });
    w.say('m1');
    await lost.promise;
    await until(() => w.dispatches()[0]?.state === 'unknown', 'the dispatch is unknown');
    w.store(end === 'paused' ? 's.set_mode("manual")' : 's.change_todo("work", t["revision"], status="cancelled")');
    await sleep(1_000);
    silent = false;
    await until(() => w.dispatches()[0]?.state === 'confirmed', 'it settles');
    assert.equal(w.turns().length, 1);
  });

  test('an approval reaches the Chief once; answered on the lane, its question is withdrawn and work goes on', async t => {
    const w = await world(t, { kind: 'codex' });
    w.rules({ on: 'human.message', actions: [{ kind: 'dispatch', text: 'approve' }] },
      { on: 'native.request', actions: [{ kind: 'ask', target: 'the open request', question: 'Answer it on the lane page', basis: 'Codex waits' }] },
      { on: 'native.settled', actions: [{ kind: 'dispatch', text: 'next' }] });
    const host = w.host();
    w.say('m1');
    const open = () => w.store('print(t["decision"] or "")');
    await until(() => open() === 'Answer it on the lane page', 'the question');
    assert.deepEqual(w.chief('native.request').map(call => [call.payload.requestKind, call.payload.detail]), [['approval', 'Codex requested approval to execute a command']]);
    await w.kill(host);
    w.host();
    await sleep(8_000);
    assert.equal(w.chief('native.request').length, 1, 'a restart asks nothing again');
    w.passTime();
    const { requests: [request] } = await w.native('state');
    await w.native('answer', { request: request.id, answer: { kind: 'allow' } });
    await until(() => w.chief('native.settled').length === 2, 'the next turn');
    assert.deepEqual([open(), w.lines('decisions'), w.turns().length], ['', ['accept'], 2]);
    assert.equal(w.store('print(s.rows("SELECT state FROM decisions")[0]["state"])'), 'superseded');
  });

  test('without a Channel, a Chief that always dispatches, updates and follows up records two dispatches', async t => {
    const w = await world(t, { channel: false });
    w.rules({ on: '*', always: true, actions: [{ kind: 'dispatch', text: 'go' }, { kind: 'update', nextAction: 'waiting' }, { kind: 'followup', seconds: 30 }] });
    w.host();
    w.say('m1');
    await until(() => w.lines('chief').length >= 7, 'the Chief is woken again and again');
    assert.deepEqual(w.dispatches().map(effect => [effect.state, effect.error]), Array(2).fill(['failed', '这个 Task 没有 worktree，也没有 Channel']));
    assert.equal(existsSync(join(w.root, 'worktrees')), false);
  });

  test('the bridge is killed before the push: the Host makes up for it, and one MR is opened and registered', async t => {
    const w = await world(t);
    w.host();
    const gitlab = await w.forge();
    writeFileSync(join(gitlab.bin, 'hold-push'), '');
    w.rules({ on: 'human.message', actions: [] }, { on: 'human.message', actions: [{ kind: 'open_mr' }] });
    w.say('m2');
    const git = await until(() => existsSync(join(gitlab.bin, 'holding')) && readFileSync(join(gitlab.bin, 'holding'), 'utf8'), 'the push');
    process.kill(Number(readFileSync(`/proc/${git}/stat`, 'utf8').split(') ')[1]!.split(' ')[1]), 'SIGKILL');
    process.kill(Number(git), 'SIGKILL');
    rmSync(join(gitlab.bin, 'hold-push'));
    await until(() => w.requests()[0]?.state === 'unknown', 'the request is unknown');
    await sleep(1_000);
    assert.deepEqual([w.ledger(), gitlab.calls('push')], [['unknown'], 1], 'an earlier bridge may still run');
    w.store('s.db.execute("UPDATE actions SET updated=updated-151")');
    await until(() => w.chief('effect.confirmed').length === 2, 'the Chief is told');
    assert.deepEqual(w.requests().map(effect => [effect.state, (effect.receipt as any).mr]), [['confirmed', 7]]);
    assert.deepEqual([w.ledger(), gitlab.calls('push'), gitlab.calls('create')], [['confirmed'], 2, 1]);
    assert.equal(w.store('print(s.rows("SELECT mr FROM delivery_targets")[0]["mr"])'), '7');
  });

  test('a remote that always refuses and a Chief that always asks: two pushes', async t => {
    const w = await world(t);
    w.host();
    const gitlab = await w.forge();
    writeFileSync(join(gitlab.bare, 'hooks', 'pre-receive'), '#!/bin/sh\necho "you may not push" >&2\nexit 1\n', { mode: 0o755 });
    w.rules({ on: '*', always: true, actions: [{ kind: 'open_mr' }, { kind: 'update', nextAction: 'waiting' }] });
    const before = w.lines('chief').length;
    w.say('m2');
    await until(() => w.lines('chief').length >= before + 7, 'the Chief is woken again and again');
    assert.deepEqual([w.requests().map(effect => effect.state), gitlab.calls('push')], [['failed', 'failed'], 2]);
    for (const effect of w.requests()) assert.match(effect.error!, /you may not push/);
  });

  test('a person settles an unknown request: its ledger row closes with it and the MR can be registered by hand', async t => {
    const w = await world(t);
    w.host();
    const gitlab = await w.forge();
    writeFileSync(join(gitlab.bin, 'create'), 'lost');
    w.rules({ on: 'human.message', actions: [] }, { on: 'human.message', actions: [{ kind: 'open_mr' }] });
    w.say('m2');
    await until(() => w.requests()[0]?.state === 'unknown', 'the request is unknown');
    assert.deepEqual(w.ledger(), ['unknown']);
    w.cli('resolve-effect', '--todo', 'work', '--operation', w.requests()[0]!.operationId, '--outcome', 'absent', '--evidence', 'I looked');
    await until(() => w.ledger()[0] === 'absent', 'the row is settled');
    assert.deepEqual(w.requests().map(effect => [effect.state, effect.settledBy]), [['failed', 'person']]);
    w.cli('delivery-target', 'work', 'gitlab.example.test', 'team/repo', '9', '--check', 'build');
  });
});
