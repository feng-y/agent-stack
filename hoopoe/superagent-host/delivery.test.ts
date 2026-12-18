import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { delimiter, join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { SuperAgent } from '@superagent/core';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { bridgeFor, deliveryControl, ensureDeliveryTimers, scopeOf, scopesFor, type Poll } from './host.ts';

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
root = Path(sys.argv[1])
result = core_peer.local_call(root.parent, 'state', {'goal':root.name})
assert result['status'] == 200, result
state = result['data']
todo = next(item for item in state['todos'] if item['id'] == 'work')
print(json.dumps({'pipeline':state['thread']['pipeline'], 'revision':todo['revision'], 'latestReview':todo['latestReview']}))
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

test('the periodic timer catches a missed CI notification once and recovers a failed read', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'hoopoe-delivery-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const env = { ...process.env };
  const pythonPath = fileURLToPath(new URL('../src', import.meta.url));
  process.env.PYTHONPATH = pythonPath;
  process.env.PATH = [dir, env.PATH].join(delimiter);
  process.env.CHIEF_PYTHON = 'python3';
  t.after(() => {
    for (const key of ['PYTHONPATH', 'PATH', 'CHIEF_PYTHON']) {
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
  const scope = scopeOf(poll.profile, 'work');
  const store = new SqliteDocumentStore(join(dir, 'events.db'));
  t.after(() => store.close());
  const responses: Record<string, any>[] = [];
  const agent = new SuperAgent({ store, instanceId: 'timer-test', scopes: scopesFor(poll), definition: {
    instructions: () => '', runtime: () => { throw new Error('unexpected Chief Run'); },
    control: deliveryControl(async request => {
      const result = await bridge(request);
      assert.equal(result.code, 0, JSON.stringify(result.reply));
      responses.push(result.reply);
      return result;
    }),
  } });
  writeFileSync(join(dir, 'glab'), forge, { mode: 0o700 });
  const candidate = 'a'.repeat(40);
  const updateForge = (status: string | null) => writeFileSync(join(dir, 'forge.json'), JSON.stringify({
    mr: status === null ? null : { iid: 7, sha: candidate, target_branch: 'main', state: 'opened',
      web_url: 'https://gitlab.example.test/sample/app/-/merge_requests/7', diff_refs: { base_sha: 'b'.repeat(40) },
      head_pipeline: { id: 50, sha: candidate } },
    jobs: [{ name: 'test', id: 91, status, pipeline: { id: 50 }, commit: { id: candidate } }],
  }));
  const tick = async () => {
    const timer = (await agent.timers.list(scope))['hoopoe.delivery']!;
    await agent.tick(timer.dueAt);
    assert.equal((await agent.events.get(scope, 'timer:hoopoe.delivery:' + timer.dueAt))?.state, 'done');
    return responses.at(-1)!;
  };

  updateForge('running');
  await ensureDeliveryTimers(agent, poll);
  await ensureDeliveryTimers(agent, poll);
  assert.equal(Object.keys(await agent.timers.list(scope)).length, 1);
  const running = await tick();
  assert.equal(running.pipeline.currentId, 'verification');
  assert.equal(running.ci.checks.test.status, 'running');
  updateForge('success');
  const passed = await tick();
  const ui = projection();
  assert.deepEqual(passed.advanced, ['verification', 'delivery']);
  assert.equal(passed.ci.candidate, candidate);
  assert.deepEqual(ui.pipeline, passed.pipeline);
  assert.deepEqual((await tick()).advanced, []);
  assert.deepEqual(projection(), ui);

  updateForge(null);
  const unavailable = await tick();
  assert.equal(unavailable.forge.confirmed, false);
  assert.equal(unavailable.ci.confirmed, false);
  assert.deepEqual(unavailable.advanced, []);
  assert.equal(projection().revision, ui.revision);
  updateForge('success');
  const restored = await tick();
  assert.equal(restored.forge.confirmed, true);
  assert.deepEqual(restored.advanced, []);
  const restoredUi = projection();
  assert.deepEqual(restoredUi.pipeline, restored.pipeline);
  assert.equal(restoredUi.revision, ui.revision);
  assert.equal(responses.length, 5);
  const requests = readFileSync(join(dir, 'requests'), 'utf8').trim().split('\n').map(line => JSON.parse(line));
  assert.equal(requests.length, 9);
  assert.ok(requests.every(args => !args.includes('-X')));
  assert.deepEqual(await agent.runs.list(scope), []);
  assert.deepEqual(await agent.effects.list(scope), []);
  t.diagnostic('WALKTHROUGH_CORE=' + JSON.stringify({ running, passed, unavailable, restored }));
  t.diagnostic('WALKTHROUGH_UI=' + JSON.stringify(ui));
});
