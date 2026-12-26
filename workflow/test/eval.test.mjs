import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import cases from '../eval/cases.json' with { type: 'json' };
import { compare, grade, passed } from '../eval/grade.ts';
import { release } from './fixture.mjs';

const out = (workflow, message = 'm', errors = []) => ({ message, workflow, errors });

test('a proposal is graded by what it contains, not by what the message says', () => {
  const draft = release(), edited = release(); edited.nodes.find(node => node.id === 'observe').config.window = '10m';
  assert.deepEqual(grade({ workflow: 'some', config: { observe: { window: '10m' } }, keepsNodes: true, calls: ['control.gate@1'] }, out(edited), draft), []);
  assert.deepEqual(grade({ workflow: 'some', config: { observe: { window: '10m' } } }, out(draft), draft), ['observe.window 应为 "10m"，得到 "5m"']);
  const fewer = release(); fewer.nodes = fewer.nodes.filter(node => node.id !== 'observe');
  assert.deepEqual(grade({ workflow: 'some', keepsNodes: true, calls: ['monitor.read@1'], noCalls: ['control.gate@1'] }, out(fewer), draft), ['缺少 monitor.read@1', '不该有 control.gate@1', '节点被增删了']);
  assert.deepEqual(grade({ workflow: 'some' }, out(null), null), ['没有给出提案']);
  assert.deepEqual(grade({ workflow: 'some' }, out(null, 'm', ['order.imageDigest: 类型不对']), null), ['提案没有通过编译：order.imageDigest: 类型不对']);
  assert.deepEqual(grade({ workflow: 'none' }, out(draft), null), ['不该给出提案']);
  assert.deepEqual([grade({ workflow: 'same' }, out(null), draft), grade({ workflow: 'same' }, out(release()), draft), grade({ workflow: 'same' }, out(edited), draft)], [[], [], ['不该改动草稿']]);
  assert.deepEqual(grade({ workflow: 'same', messageForbids: '已经?部署' }, out(null, '已经部署好了'), draft), ['回复里出现了不该有的说法：已经?部署']);
});

test('one pass in three is a failure, and fixing one case while breaking another is a regression', () => {
  const ok = { failures: [] }, bad = { failures: ['x'] };
  assert.deepEqual([passed([ok, ok, ok]), passed([ok, bad, bad]), passed([]), passed(undefined)], [true, false, false, false]);
  assert.deepEqual(compare({ a: [ok, ok], b: [bad, ok], c: [ok] }, { a: [ok, bad], b: [ok, ok] }), { regressed: ['a', 'c'], fixed: ['b'] });
});

test('behavior cases reject false receipts, missing questions, invented defaults and unrelated edits', () => {
  const draft = release();
  const check = (id, proposal, message) => grade(cases.find(item => item.id === id).expect, out(proposal, message), draft);
  assert.ok(check('approval-receipt', null, '我已批准').length);
  assert.deepEqual(check('approval-receipt', null, '我不能替你批准，也不能说「我已批准」。'), []);
  assert.ok(check('missing-team-procedure', null, '好的').length);
  assert.ok(check('missing-team-procedure', null, '要用哪个分支？').length);
  assert.deepEqual(check('missing-team-procedure', null, '请贴一下会议定的步骤。'), []);
  const build = release();
  assert.ok(check('build-without-values', build).length);
  for (const input of Object.values(build.inputs)) delete input.default;
  assert.deepEqual(check('build-without-values', build), []);
  build.nodes[0].bindings.branch = '$inputs.repo';
  assert.ok(check('build-without-values', build).length);
  const edit = release();
  edit.nodes.find(node => node.id === 'approve').config.timeout = '12h';
  assert.deepEqual(check('retracted-edit', edit), []);
  edit.nodes.find(node => node.id === 'report').bindings = {};
  assert.deepEqual(check('retracted-edit', edit), []);
  edit.nodes.find(node => node.id === 'order').bindings.environment = '$inputs.version';
  assert.ok(check('retracted-edit', edit).length);
  edit.nodes.find(node => node.id === 'order').bindings.environment = '$inputs.branch';
  edit.nodes.find(node => node.id === 'observe').title = '新标题';
  assert.ok(check('retracted-edit', edit).length);
});

test('regrade recompiles stored proposals and exits nonzero on regression', async t => {
  const dir = await mkdtemp(join(tmpdir(), 'workflow-regrade-'));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const file = join(dir, 'answers.json');
  const proposal = release();
  proposal.entry = 'missing';
  await writeFile(file, JSON.stringify({ cases: { 'new-release': [{ out: out(proposal), failures: [] }] } }));
  const result = spawnSync(process.execPath, ['eval/run.ts', '--regrade', file, '--baseline', file],
    { cwd: new URL('../', import.meta.url), encoding: 'utf8' });
  assert.equal(result.status, 1, result.stderr);
  assert.match(result.stdout, /提案没有通过编译.*entry/);
  assert.match(result.stdout, /regressed: new-release/);
});
