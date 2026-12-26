import assert from 'node:assert/strict';
import test from 'node:test';
import type { AgentDto, StateDto, TodoDto } from '../src/api/types.ts';
import { railModel } from '../src/host/model/rail.ts';
import { executionOf, recordsOf } from '../src/host/model/source.ts';
import { sidebarModel, sortTasks } from '../src/host/model/sidebar.ts';

const agent = (id: string, other: Partial<AgentDto> = {}) => ({ id, handle: 'w' + id, address: 't' + id, runtime: 'codex', group: 'active',
  todoId: 'todo-a', routeState: 'bound', nativeStatus: 'working', lastReceipt: null, currentWorkItem: null, ...other }) as AgentDto;
const state = (thread: object, other: object = {}) => ({ served: { servedAt: 1000 }, messages: [], todos: [{ id: 'todo-a', goal: '修复消息', status: 'active' }], ...other,
  thread: { phases: [], artifacts: [], agents: [], asks: [], managementFacts: [], pipeline: null, supervision: null, ...thread } }) as unknown as StateDto;
const rail = (s: StateDto, stale = false) => railModel(recordsOf(s), executionOf(s, stale), 2000);
const pipeline = (over: object = {}) => ({ id: 'p', name: 'P', currentId: 'review', stages: [
  { id: 'development', title: '开发', status: 'completed', created: 1, updated: 500, acceptance: '提交', evidence: [] },
  { id: 'review', title: 'Review', status: 'active', created: 800, updated: 800, acceptance: '独立核对', evidence: [] },
  { id: 'merge', title: '合入', status: 'pending', created: 1, updated: 1, acceptance: '', evidence: [] }], ...over });

test('what is running never changes what is recorded', () => {
  const quiet = state({ pipeline: pipeline() });
  const busy = state({ pipeline: pipeline({ workerObservation: { stage: 'review', runtime: 'codex', dispatch: 'd', updatedAt: 900, state: 'candidate_reported' }, observed: { blockedReason: '检查未通过' } }),
    agents: [agent('1', { nativeStatus: 'done' })] });
  assert.deepEqual(recordsOf(busy), recordsOf(quiet));
  assert.deepEqual([rail(busy).done, rail(busy).steps.map(p => p.mark)], [1, ['ok', 'run', 'todo']], 'a finished turn is not a finished stage');
  assert.equal(rail(busy).steps[1]!.blocked, '检查未通过');
});

test('a lost connection makes execution unknown and leaves records readable', () => {
  const s = state({ pipeline: pipeline(), agents: [agent('1')] });
  assert.deepEqual([rail(s).crew, rail(s).agents[0]!.label, rail(s).steps[1]!.label], ['1 个 Agent 在做', '工作中', '进行中 · 20 分钟']);
  const lost = rail(s, true);
  assert.deepEqual([lost.crew, lost.agents[0]!.label, lost.steps[1]!.label, lost.done], ['Agent 状态未知', '状态未知', '进行中', 1]);
  assert.match(lost.reading, /最后读到$/);
});

test('an Agent shows its own turn, or why there is none', () => {
  const label = (other: Partial<AgentDto>) => { const a = rail(state({ agents: [agent('1', other)] })).agents[0]!; return [a.turn, a.label]; };
  assert.deepEqual(label({ nativeStatus: 'idle' }), ['idle', '空闲']);
  assert.deepEqual(label({ nativeStatus: 'missing' }), ['unobserved', '不可达']);
  assert.deepEqual(label({ nativeStatus: 'finished' }), ['unobserved', '已退出']);
  assert.deepEqual(label({ nativeStatus: 'identity_changed' }), ['unobserved', '身份已变更']);
  assert.deepEqual(label({ routeState: 'detached' }), ['unobserved', '未绑定']);
  assert.deepEqual(label({ nativeStatus: 'surprise' }), ['unobserved', '状态未知']);
  assert.equal(rail(state({ agents: [agent('1', { group: 'ended' })] })).crew, '');
});

test('the note is the latest word on the Agent: its own report, else a conclusion no older than its receipt', () => {
  const facts = [{ agentId: '1', at: 15, result: '验证通过\n详情' }, { agentId: '2', at: 17, result: '之前的结果' }];
  const receipt = (updated: number) => ({ lastReceipt: { id: 'r', kind: 'x', state: 'ok', updated } });
  const s = state({ managementFacts: facts, agents: [agent('1', receipt(12)), agent('2', receipt(20))] });
  assert.deepEqual(rail(s).agents.map(a => a.note), ['验证通过', '']);
  const said = state({ managementFacts: facts, agents: [agent('1', receipt(12))] }, { messages: [{ id: 'm', kind: 'worker_post', speaker: 't1', body: '**完成** 5 项\n细节', created: 9 }] });
  assert.equal(rail(said).agents[0]!.note, '完成 5 项，细节');
});

test('an independent reviewer is named by the current review it holds', () => {
  const todos = [{ id: 'todo-a', goal: '修复消息', status: 'active', latestReview: { current: true, reviewerHandle: 'w2' } }] as TodoDto[];
  assert.deepEqual(rail(state({ agents: [agent('1'), agent('2')] }, { todos })).agents.map(a => a.task), ['', '独立验收 · 修复消息']);
});

test('without a bound Agent the Worker receipt of the current stage is shown, never one from another stage', () => {
  const seen = (stage: string) => rail(state({ pipeline: pipeline({ workerObservation: { stage, runtime: 'claude', dispatch: 'd', updatedAt: 900, state: 'received' } }) })).agents.map(a => [a.name, a.turn, a.note]);
  assert.deepEqual(seen('review'), [['Claude Code', 'working', 'Worker 已接手']]);
  assert.deepEqual(seen('development'), []);
});

test('the counts beside each other add up to every open Thread', () => {
  const task = (thread: string, workStatus: string, other = {}) => ({ thread: 'id of ' + thread, title: thread, goal: '', channel: 'rook', updated: 1, counts: { asks: 0 }, inbox: [], stalled: [], stage: null, progress: { done: 0, total: 1 }, workStatus, ...other });
  const tasks = [task('任务甲', 'active'), task('任务乙', 'active', { inbox: [{ kind: 'answer', id: 'a', title: 'q', since: 1 }] }), task('任务丙', 'blocked'), task('任务丁', 'waiting'), task('任务戊', 'not_started'), task('任务己', 'completed')] as unknown as Parameters<typeof sortTasks>[0];
  const model = sidebarModel({ tasks, unreadable: 0, channels: [{ name: 'rook', repo: '/r', worktreeRoot: '/w' }], preferences: {}, goal: null, project: 'rook', query: '' });
  const { all: _, ...sorted } = sortTasks(tasks);
  assert.deepEqual(Object.fromEntries(Object.entries(sorted).map(([k, v]) => [k, v.length])), { attention: 1, active: 1, follow: 1, rest: 2, history: 1 });
  assert.equal(model.attention, 1);
  assert.deepEqual(model.projects.map(p => [p.name, p.waiting, p.threads.map(t => t.name)]), [['rook', 1, ['任务乙', '任务丙', '任务甲', '任务丁', '任务戊']]]);
  const found = sidebarModel({ tasks, unreadable: 0, channels: [{ name: 'rook', repo: '/r', worktreeRoot: '/w' }], preferences: {}, goal: null, project: null, query: '己' });
  assert.deepEqual(found.projects[0]!.threads.map(t => t.name), ['任务己'], 'search also reaches finished work');
});

test('a long project shows five Threads and the open one until it is unfolded', () => {
  const tasks = Array.from({ length: 8 }, (_, i) => ({ thread: 't' + i, title: '任务' + i, goal: '', channel: 'rook', updated: 9 - i, counts: { asks: 0 }, inbox: [], stalled: [], stage: null, progress: { done: 0, total: 1 }, workStatus: 'active' })) as unknown as Parameters<typeof sortTasks>[0];
  const rook = (goal: string | null, full?: boolean) => sidebarModel({ tasks, unreadable: 0, channels: [{ name: 'rook', repo: '/r', worktreeRoot: '/w' }], preferences: { rook: { full } }, goal, project: 'rook', query: '' }).projects[0]!;
  assert.deepEqual([rook(null).threads.map(t => t.name), rook(null).hidden], [['任务0', '任务1', '任务2', '任务3', '任务4'], 3]);
  assert.deepEqual([rook('t7').threads.at(-1)!.name, rook('t7').hidden], ['任务7', 2]);
  assert.deepEqual([rook(null, true).threads.length, rook(null, true).hidden], [8, 0]);
});

test('the Worker shows the launch model alongside the bound Runtime', () => {
  const s = state({ agents: [agent('1', { launch: { entryPoint: 'codex', model: 'applied' } })] });
  assert.equal(rail(s).agents[0]!.name, 'Codex · applied');
});
