import assert from 'node:assert/strict';
import test from 'node:test';
import type { StateDto, ThreadSummary, TodoDto } from '../src/api/types.ts';
import { commandText, criterionText, goalForUser } from '../src/features/progress/goal.ts';
import { taskBrief, taskBuckets } from '../src/host/workbench.ts';

const todo = (patch: Partial<TodoDto>) => ({ id: 'work', goal: '导出', status: 'active', mode: 'auto', nextAction: '', decision: null,
  goalDraft: null, goalState: 'running', ...patch }) as TodoDto;
const draft = { revision: 2, goal: '导出 Excel' } as TodoDto['goalDraft'];

test('the user acts on a draft or a proven Goal, never twice on one the Chief asked about', () => {
  assert.equal(goalForUser(todo({})), null);
  assert.equal(goalForUser(todo({ goalDraft: draft })), 'confirm');
  assert.equal(goalForUser(todo({ goalState: 'acceptance' })), null, 'only Core says when accepting completes the Goal');
  assert.equal(goalForUser(todo({ evidenceSeen: 'x' })), 'accept');
  assert.equal(goalForUser(todo({ goalState: 'acceptance', decision: { id: 'd' } as TodoDto['decision'] })), null);
  assert.equal(goalForUser(todo({ goalDraft: draft, mode: 'paused' })), null);
  assert.equal(goalForUser(todo({ goalDraft: draft, status: 'completed' })), null);
});

test('a waiting Goal is the next step and puts its task among those that need the user', () => {
  const state = { todos: [todo({ goalDraft: draft })], thread: { asks: [], phases: [], agents: [], artifacts: [], workStatus: 'active' } } as unknown as StateDto;
  const brief = taskBrief(state);
  assert.deepEqual([brief.owner, brief.action, brief.goalTodoId], ['你', '确认 Chief 提出的目标', 'work']);
  const task = (goalsForUser?: number) => ({ thread: 't', counts: { asks: 0 }, workStatus: 'active', goalsForUser }) as Exclude<ThreadSummary, { unavailable: true }>;
  assert.deepEqual([1, 0, undefined].map(n => taskBuckets([task(n)]).attention.length), [1, 0, 0]);
});

test('a command shows its argument boundaries', () => {
  assert.equal(commandText(['make', 'test']), 'make test');
  assert.equal(commandText(['sh', '-c', '# make test\ntrue']), 'sh -c "# make test\\ntrue"');
});

test('a criterion without evidence is never shown as passed', () => {
  const row = { id: 'c1', text: 'x', check: null, candidate: null, why: null, method: 'review' } as const;
  assert.equal(criterionText({ ...row, result: null }), '独立 Review · 当前提交还没有结果');
  assert.equal(criterionText({ ...row, result: 'failed', candidate: 'abcdef0123456789' }), '独立 Review · 未通过 @abcdef0123');
});
