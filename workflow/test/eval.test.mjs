import assert from 'node:assert/strict';
import { test } from 'node:test';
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
