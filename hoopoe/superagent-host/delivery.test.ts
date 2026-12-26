import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { delimiter, join } from 'node:path';
import { test, type TestContext } from 'node:test';
import { fileURLToPath } from 'node:url';
import { SuperAgent } from '@superagent/core';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { bridgeFor, type Poll } from './host.ts';
import { supervise } from './supervision.ts';

const createGoal = `
from contextlib import closing
from pathlib import Path
import json, sys
from chief_time import core_peer, delivery, handoff, pipeline
from chief_time.store import Store
catalog = Path(sys.argv[1])
result = core_peer.local_call(catalog, 'task-create', {
    'requestId':'1'*32, 'project':'sample/app', 'title':'Timer readback', 'goal':'Deliver candidate',
    'acceptance':'Required CI passes', 'scope':'develop', 'pipeline':pipeline.DEFAULT})
assert result['status'] == 200, result
root = catalog / result['data']['thread']
handoff.atomic_json(root/'engine.json', {'engine':'superagent'})
with closing(Store(root)) as store:
    store.engage_superagent()
    delivery.register_target(store, 'work', 'gitlab.example.test', 'sample/app', 7, ['test'])
print(json.dumps(str(root)))
`;

const readProjection = `
from pathlib import Path
import json, sys
from chief_time import core_peer
from chief_time.followup import KIND
from chief_time.web_api import open_store
from chief_time.store import decode
root = Path(sys.argv[1])
result = core_peer.local_call(root.parent, 'state', {'goal':root.name})
assert result['status'] == 200, result
state = result['data']
todo = next(item for item in state['todos'] if item['id'] == 'work')
with open_store(root).db as db:
    check = db.execute("SELECT payload FROM inbox WHERE kind=? ORDER BY created DESC LIMIT 1", (KIND,)).fetchone()
print(json.dumps({'pipeline':state['thread']['pipeline'], 'revision':todo['revision'],
                  'latestReview':todo['latestReview'], 'check':decode(check[0]) if check else None,
                  'supervision':state['thread']['supervision']}))
`;

const forge = String.raw`#!/usr/bin/env python3
from pathlib import Path
import json, sys
root = Path(sys.argv[0]).parent
request = sys.argv[1:]
with (root/'requests').open('a') as out:
    out.write(json.dumps(request) + '\n')
assert request[:3] == ['api', '--hostname', 'gitlab.example.test'], request
fixture = json.loads((root/'forge.json').read_text())
if request[3] == 'projects/sample%2Fapp/merge_requests/7':
    if fixture['mr'] is None:
        sys.exit('HTTP 502: MR unavailable')
    print(json.dumps(fixture['mr']))
else:
    assert request[3] == 'projects/sample%2Fapp/pipelines/50/jobs?per_page=100' and request[4:] == ['--paginate'], request
    print(json.dumps(fixture['jobs']))
`;

async function goal(t: TestContext) {
  const dir = mkdtempSync(join(tmpdir(), 'hoopoe-delivery-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const env = { ...process.env };
  const pythonPath = fileURLToPath(new URL('../src', import.meta.url));
  process.env.PYTHONPATH = pythonPath;
  process.env.PATH = [dir, env.PATH].join(delimiter);
  process.env.CHIEF_PYTHON = 'python3';
  delete process.env.HOOPOE_NATIVE_WORKER; // The test acts as a person, also when a native Worker runs it.
  t.after(() => {
    for (const key of ['PYTHONPATH', 'PATH', 'CHIEF_PYTHON', 'HOOPOE_NATIVE_WORKER']) {
      if (env[key] === undefined) delete process.env[key];
      else process.env[key] = env[key];
    }
  });
  const python = (script: string, arg: string) => JSON.parse(execFileSync('python3', ['-c', script, arg], { encoding: 'utf8' }));
  const root = python(createGoal, join(dir, 'goals')) as string;
  const projection = () => python(readProjection, root);
  const bridge = bridgeFor(root);
  const reply = await bridge({ op: 'poll' });
  assert.equal(reply.code, 0, JSON.stringify(reply.reply));
  const poll = reply.reply as Poll;
  assert.deepEqual(poll.deliveryTodos, ['work']);
  assert.deepEqual(poll.followupTasks, [{ todo: 'work', intervalMs: 60_000 }]);
  const scope = { module: 'hoopoe-followup', owner: poll.profile, workRef: 'work' };
  const profile = { root, profile: poll.profile, tasks: poll.followupTasks! };
  writeFileSync(join(dir, 'glab'), forge, { mode: 0o700 });
  const candidate = 'a'.repeat(40);
  const updateForge = (status: string | null) => writeFileSync(join(dir, 'forge.json'), JSON.stringify({
    mr: status === null ? null : { iid: 7, sha: candidate, target_branch: 'main', state: 'opened',
      web_url: 'https://gitlab.example.test/sample/app/-/merge_requests/7', diff_refs: { base_sha: 'b'.repeat(40) },
      head_pipeline: { id: 50, sha: candidate } },
    jobs: [{ name: 'test', id: 91, status, pipeline: { id: 50 }, commit: { id: candidate } }],
  }));
  return { dir, root, projection, bridge, poll, scope, profile, candidate, updateForge };
}

test('the periodic timer catches a missed CI notification once and recovers a failed read', async t => {
  const { dir, root, projection, bridge, poll, scope, profile, candidate, updateForge } = await goal(t);
  updateForge('running');
  await supervise(profile);
  const store = new SqliteDocumentStore(join(root, 'superagent', 'superagent.db'));
  t.after(() => store.close());
  const agent = new SuperAgent({ store, instanceId: 'timer-test', scopes: [scope], definition: {
    instructions: () => '', runtime: () => { throw new Error('unexpected Chief Run'); },
  } });
  const timer = async () => (await agent.timers.list(scope))['hoopoe.followup']!;
  const tick = async () => {
    const { dueAt } = await timer();
    await supervise(profile, dueAt);
    assert.equal((await agent.events.get(scope, 'timer:hoopoe.followup:' + dueAt))?.state, 'done');
    return projection();
  };
  const running = projection();
  assert.equal(running.pipeline.currentId, 'verification');
  assert.equal(running.pipeline.observed.ci.checks.test.status, 'running');
  assert.deepEqual(running.check.advanced, ['implementation', 'verification']);

  // Core commits the result, then the supervisor dies before acknowledging the claim.
  updateForge('success');
  const { dueAt } = await timer();
  await agent.timers.deliverDue(scope, agent.events, dueAt);
  const [claimed] = await agent.events.claim(scope, { instance: 'before-restart', leaseMs: 1 });
  const passed = await bridge({ op: 'pipeline_followup', profile: poll.profile, todo: 'work',
    event: claimed!.eventId, nextDue: (await timer()).dueAt });
  assert.equal(passed.code, 0, JSON.stringify(passed.reply));
  assert.deepEqual(passed.reply.advanced, ['verification', 'delivery']);
  assert.equal(passed.reply.candidate, candidate);
  assert.equal((await agent.events.get(scope, claimed!.eventId))?.state, 'claimed');
  const ui = projection();
  await supervise(profile, dueAt);
  assert.equal((await agent.events.get(scope, claimed!.eventId))?.state, 'done');
  const { supervision: replayedSupervision, ...replayed } = projection();
  const { supervision: priorSupervision, ...prior } = ui;
  assert.deepEqual(replayed, prior);
  assert.equal(replayedSupervision.lastCheckedAt, priorSupervision.lastCheckedAt);
  assert.deepEqual((await tick()).check.advanced, []);

  updateForge(null);
  const unavailable = await tick();
  assert.equal(unavailable.pipeline.observed.confirmed, false);
  assert.equal(unavailable.pipeline.observed.ci.confirmed, false);
  assert.deepEqual(unavailable.check.advanced, []);
  assert.equal(unavailable.revision, ui.revision);
  updateForge('success');
  const restored = await tick();
  assert.equal(restored.pipeline.observed.confirmed, true);
  assert.deepEqual(restored.check.advanced, []);
  assert.equal(restored.revision, ui.revision);
  const requests = readFileSync(join(dir, 'requests'), 'utf8').trim().split('\n').map(line => JSON.parse(line));
  assert.equal(requests.length, 9);
  assert.ok(requests.every(args => !args.includes('-X')));
  assert.deepEqual(await agent.runs.list(scope), []);
  assert.deepEqual(await agent.effects.list(scope), []);
  assert.equal(restored.supervision.nextCheckAt, (await timer()).dueAt / 1000);
  assert.equal(await agent.timers.pause(scope, 'hoopoe.followup'), true);
  assert.deepEqual(projection().supervision, { state: 'paused', lastCheckedAt: restored.check.lastCheckedAt });
  assert.equal(await agent.cancelTimer(scope, 'hoopoe.followup'), true);
  assert.equal(projection().supervision.nextCheckAt, undefined);
  t.diagnostic('WALKTHROUGH_CORE=' + JSON.stringify({ running, passed, unavailable, restored }));
  t.diagnostic('WALKTHROUGH_UI=' + JSON.stringify(ui));
});

test('a settled native turn runs the follow-up check at once, not at the next timer tick, and only once', async t => {
  const { root, projection, scope, profile, updateForge } = await goal(t);
  updateForge('running');
  const start = Date.now();
  await supervise(profile, start);
  const store = new SqliteDocumentStore(join(root, 'superagent', 'superagent.db'));
  t.after(() => store.close());
  const agent = new SuperAgent({ store, instanceId: 'receipt-test', scopes: [scope], definition: {
    instructions: () => '', runtime: () => { throw new Error('unexpected Chief Run'); },
  } });
  const { dueAt } = (await agent.timers.list(scope))['hoopoe.followup']!;
  assert.ok(dueAt >= start + 59_000, 'the fallback timer is a minute away');
  const receipt = { todo: 'work', eventId: 'native-turn:dev-task:turn-1:settled' };
  await supervise({ ...profile, receipts: [receipt] }, start + 1000);
  assert.equal((await agent.events.get(scope, receipt.eventId))?.state, 'done', JSON.stringify((await agent.events.get(scope, receipt.eventId))?.ack));
  assert.equal(projection().check.event, receipt.eventId, 'the receipt, not the timer, ran this check');
  assert.equal(await agent.events.get(scope, 'timer:hoopoe.followup:' + dueAt), undefined, 'the timer has not fired');
  const checked = projection().check.lastCheckedAt;
  await supervise({ ...profile, receipts: [receipt, { todo: 'other', eventId: 'native-turn:x:y:settled' }] }, start + 2000);
  assert.equal(projection().check.lastCheckedAt, checked, 'a replayed receipt runs no second check');
  assert.deepEqual(await agent.runs.list(scope), []);
});

test('a receipt and the fallback timer claimed in one batch both settle with no Chief Run and one forge read each', async t => {
  const { dir, root, projection, scope, profile, updateForge } = await goal(t);
  updateForge('running');
  const start = Date.now();
  await supervise(profile, start);
  const store = new SqliteDocumentStore(join(root, 'superagent', 'superagent.db'));
  t.after(() => store.close());
  const agent = new SuperAgent({ store, instanceId: 'batch-test', scopes: [scope], definition: {
    instructions: () => '', runtime: () => { throw new Error('unexpected Chief Run'); },
  } });
  const { dueAt } = (await agent.timers.list(scope))['hoopoe.followup']!;
  const reads = () => readFileSync(join(dir, 'requests'), 'utf8').trim().split('\n').length;
  const before = reads();
  const receipt = { todo: 'work', eventId: 'native-turn:dev-task:turn-2:settled' };
  await supervise({ ...profile, receipts: [receipt] }, dueAt);
  assert.equal((await agent.events.get(scope, receipt.eventId))?.state, 'done');
  assert.equal((await agent.events.get(scope, 'timer:hoopoe.followup:' + dueAt))?.state, 'done');
  assert.equal(reads() - before, 4, 'each check reads the MR and its jobs once');
  assert.deepEqual(projection().check.advanced, []);
  assert.deepEqual(await agent.runs.list(scope), []);
  assert.deepEqual(await agent.effects.list(scope), []);
});
