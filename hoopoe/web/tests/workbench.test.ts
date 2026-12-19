import test from 'node:test';
import assert from 'node:assert/strict';
import { assignmentSections, agentRuntimeName, agentUpdate, channelTasks, decisionText, duration, forWorkspace, goalName, pipelineFocus, stageTimes, taskBrief, taskBuckets, taskName, UNOWNED, workbenchChat } from '../src/host/workbench.ts';
import type { AgentDto, MessageDto, PipelineDto, StateDto, ThreadSummary, TodoDto } from '../src/api/types.ts';
const m = (id: string, kind: MessageDto['kind'], other: Partial<MessageDto> = {}) =>
  ({id, kind, speaker:'Chief', body:id, deliveryTodoIds:[], relation:null, ...other} as MessageDto);
const state = (messages: MessageDto[]) => ({
  messages, todos:[{id:'todo-a'}], thread:{asks:[],managementFacts:[], phases:[], artifacts:[], agents:[]}
} as unknown as StateDto);

test('use recorded reader-facing target, never a technical identifier or multiline brief', () => {
  assert.equal(taskName('sample-bot','sample-bot','sample/bot','让 Bot 检查示例文件\n补充说明'), '让 Bot 检查示例文件');
  assert.equal(taskName('sample-bot', 'Sample Task', '替代目标'), 'Sample Task');
  assert.equal(taskName('sample-bot','feature/foo','',''), '未命名任务');
});

test('show decisions and task-bound progress; preserve prior human and Chief chat separately', () => {
  const records = [
    m('native:initial','native_reply'),
    m('input:old','human_input',{state:'processed'}),
    m('input:ask','human_input',{state:'processed',relation:'chief-wake:w1'}),
    m('native:same','native_reply',{relation:'chief-wake:w1',deliveryTodoIds:['todo-a']}),
    m('native:other','native_reply',{relation:'chief-wake:w2',deliveryTodoIds:['other']}),
    m('outbox:decision:d','decision'),
    m('outbox:answer:d','management_record'),
    m('tool:partial','terminal_output'),
  ];
  const res=workbenchChat(state(records),new Set());
  assert.deepEqual(res.featured.map(r=>r.m.id), ['input:old','input:ask','native:same','outbox:decision:d','outbox:answer:d']);
  assert.deepEqual(res.history.map(r=>r.m.id),records.slice(0,-1).map(r=>r.id));
  assert.equal(res.hidden,2);
});

test('keep just-sent input and exact native reply even without Todo evidence; never guess by time',()=>{
  const s=state([
    m('input:new','human_input',{state:'processed',relation:'chief-wake:w'}),
    m('native:near','native_reply',{relation:'chief-wake:not-w'}),
    m('native:reply','native_reply',{relation:'chief-wake:w'}),
  ]);
  assert.deepEqual(workbenchChat(s,new Set(['input:new'])).featured.map(r=>r.m.id),['input:new','native:reply']);
});

test('use actual review binding and result; never promote outdated review or repeated Todo text',()=>{
  const s=state([]);
  const a={id:'a',handle:'wa',todoId:'todo-a',goal:'Long repeating Todo',lastReceipt:{updated:12}} as AgentDto;
  const b={id:'b',handle:'wb',todoId:'todo-a',lastReceipt:{updated:20}} as AgentDto;
  s.todos=[{id:'todo-a',goal:'修复消息',latestReview:{current:true,reviewerHandle:'wb'}} as TodoDto];
  s.thread.managementFacts=[{agentId:'a',at:15,result:'验证通过\n详情'},{agentId:'b',at:17,result:'之前的结果'}] as StateDto['thread']['managementFacts'];
  assert.deepEqual(assignmentSections(s,[a,b]).map(g=>g.name),['修复消息','独立验收 · 修复消息']);
  assert.deepEqual(agentUpdate(s,a),{text:'验证通过',at:15});
  assert.deepEqual(agentUpdate(s,b),{text:'',at:20});
});

test('each Todo groups its own agents, with recognizable runtime names and clean decision copy',()=>{
  const s=state([]);
  s.todos=[{id:'todo-a'},{id:'todo-b'}] as TodoDto[];
  const a={id:'a',handle:'wa',todoId:'todo-a'} as AgentDto;
  const b={id:'b',handle:'wb',todoId:'todo-b'} as AgentDto;
  assert.equal(assignmentSections(s,[a,b]).length,2);
  assert.equal(assignmentSections(s,[a,{...b,todoId:'todo-a'}])[0]?.agents.length,2);
  assert.equal(agentRuntimeName('claude-code'),'Claude Code');
  assert.equal(decisionText('可以合入吗？\n<!-- chief:decision=merge -->\n证据'), '可以合入吗？\n\n证据');
});

test('show what is blocked by the recorded decision, not a neighboring active Todo or unpinned report', () => {
  const s=state([]);
  s.todos=[{id:'todo-a',goal:'Bot 示例验收',status:'reviewing'},
    {id:'todo-b',goal:'Chat-first 交付',status:'blocked'}] as TodoDto[];
  s.thread.asks=[{id:'d',todoId:'todo-b',created:20,question:'是否允许合入？只合入，不发布。',reportRef:'ev',reportVersionId:'v1'}] as StateDto['thread']['asks'];
  s.thread.artifacts=[{id:'ev',versionId:'v2',title:'另一个候选'}] as StateDto['thread']['artifacts'];
  assert.equal(goalName('sample-bot','sample-bot',''),'Sample Bot');
  const b=taskBrief(s);
  assert.equal(b.focus,'Chat-first 交付');
  assert.equal(b.owner,'你');
  assert.equal(b.action,'是否允许合入？ 只合入，不发布。');
  assert.equal(b.evidence,undefined);
  s.thread.artifacts[0]!.versionId='v1';
  assert.equal(taskBrief(s).evidence?.id,'ev');
});

test('do not guess who leads a shared Todo; use the proven independent reviewer when recorded',()=>{
  const s=state([]);
  s.todos=[{id:'todo-a',goal:'Bot 定义',status:'reviewing',nextAction:'核对候选'}] as TodoDto[];
  s.thread.agents=[
    {id:'a',handle:'wa',address:'t1aa',todoId:'todo-a',group:'active'},
    {id:'b',handle:'wb',address:'t1bb',todoId:'todo-a',group:'active'},
  ] as AgentDto[];
  assert.equal(taskBrief(s).owner,'');
  s.todos[0]!.latestReview={current:true,reviewer:'b'} as TodoDto['latestReview'];
  assert.equal(taskBrief(s).owner,'t1bb');
});

test('a paused review and a remembered worker binding cannot displace the recorded active action',()=>{
  const s=state([]);
  s.todos=[{id:'old',goal:'旧复核',status:'reviewing',mode:'paused',nextAction:'历史'},
    {id:'now',goal:'当前验收',status:'active',mode:'manual',nextAction:'跑回测'}] as TodoDto[];
  s.thread.progress={currentGoal:'当前验收',currentStatus:'active',total:1,done:0,blocked:0};
  const a={id:'a',address:'t1aa',todoId:'now',group:'active',nativeStatus:'done'} as AgentDto;
  s.thread.agents=[a];
  assert.equal(taskBrief(s).action,'跑回测');
  assert.equal(taskBrief(s).owner,'');
  a.currentWorkItem={status:'active',nextStep:'跑回测'} as AgentDto['currentWorkItem'];
  assert.equal(taskBrief(s).owner,'t1aa');
});


test('only actual user decisions need attention; an unstarted task is not in progress',()=>{
  const idle={thread:'idle',counts:{asks:0,pending:1},workStatus:'waiting',ended:false};
  const active={thread:'working',counts:{asks:0,pending:0},workStatus:'active',ended:false};
  const pending={thread:'asked',counts:{asks:1,pending:0},workStatus:'waiting',ended:false};
  const ended={thread:'done',counts:{asks:0,pending:0},workStatus:'completed',ended:true};
  type Listed = Exclude<ThreadSummary,{unavailable:true}>;
  const r=taskBuckets([idle,active,pending,ended] as unknown as Listed[]);
  assert.deepEqual(r.all.map(t=>t.thread),['idle','working','asked','done']);
  assert.deepEqual(r.active.map(t=>t.thread),['working']);
  assert.deepEqual(r.attention.map(t=>t.thread),['asked']);
  assert.deepEqual(r.history.map(t=>t.thread),['done']);
});

test('a new Channel Thread remains in the total but counts as active only once started', () => {
  type Listed = Exclude<ThreadSummary,{unavailable:true}>;
  const newTask = { thread:'new', channel:'alpha', counts:{asks:0}, workStatus:'waiting', ended:false } as Listed;
  const other = { ...newTask, thread:'other', channel:'beta', workStatus:'active' } as Listed;
  const alpha = () => taskBuckets(channelTasks([newTask, other], 'alpha'));
  assert.deepEqual([alpha().all.length, alpha().active.length], [1, 0]);
  newTask.workStatus = 'active';
  assert.deepEqual([alpha().all.length, alpha().active.length], [1, 1]);
  newTask.counts.asks = 1;
  assert.deepEqual([alpha().all.length, alpha().active.length, alpha().attention.length], [1, 0, 1]);
});

test('distinguish next unstarted stage from a real current stage',()=>{
  const pipe={currentId:null, stages:[{id:'dev',status:'completed'},{id:'review',status:'pending'}]} as unknown as PipelineDto;
  assert.equal(pipelineFocus(pipe).next?.id,'review');
  assert.equal(pipelineFocus(pipe).current,undefined);
  assert.equal(pipelineFocus({...pipe,currentId:'review'}).next,undefined);
  assert.equal(pipelineFocus({...pipe,currentId:'review'}).current?.id,'review');
});


test('a finished development turn waits for a real candidate review, not the obsolete running note', () => {
  const s=state([]);
  s.todos=[{id:'work',goal:'Rook Provider',status:'active',nextAction:'Worker actively implementing'}] as TodoDto[];
  s.thread.pipeline={id:'rook-delivery@1',name:'Rook',currentId:'development',stages:[
    {id:'development',title:'开发',status:'active',todoId:'work',evidence:[],ordinal:0,updated:null,acceptance:'candidate'},
  ]} as StateDto['thread']['pipeline'];
  s.thread.agents=[{id:'a',todoId:'work',group:'active',routeState:'bound',nativeStatus:'done'}] as AgentDto[];
  assert.equal(taskBrief(s).action,'开发 Agent 已完成本轮，待主控核对候选和测试证据。');
  s.thread.agents[0]!.nativeStatus='working';
  assert.equal(taskBrief(s).action,'Worker actively implementing');
});

test('controller approval is the actual blocker even when development worker has finished', () => {
  const s=state([]);
  s.profile={...s.profile,health:'chief approval pending'};
  s.todos=[{id:'work',goal:'Rook Provider',status:'active',nextAction:'Worker actively implementing'}] as TodoDto[];
  s.thread.agents=[{id:'a',todoId:'work',group:'active',routeState:'bound',nativeStatus:'done'}] as AgentDto[];
  assert.equal(taskBrief(s).action,'Hoopoe 主控被 Runtime 审批阻塞，任务和消息仍保留。');
});

test('a late response from the previous Workspace does not navigate the new one', async () => {
  let shown = 'mac';
  const opened: string[] = [];
  let resolve!: (thread: string) => void;
  const late = new Promise<string>(r => { resolve = r; });
  const open = forWorkspace('mac', () => shown, (thread: string) => opened.push('mac:' + thread));
  void late.then(open);
  shown = 'linux';
  forWorkspace('linux', () => shown, (thread: string) => opened.push('linux:' + thread))('task-b');
  resolve('task-a');
  await late;
  assert.deepEqual(opened, ['linux:task-b']);
});

test('Channel lists use the recorded Channel only', () => {
  const task = (thread: string, channel: string | null | undefined, project: string) => ({ thread, channel, project }) as unknown as Parameters<typeof channelTasks>[0][number];
  const tasks = [task('a', 'rook', 'x'), task('b', null, 'rook'), task('c', undefined, '/code/rook'), task('d', 'davinci', 'rook')];
  assert.deepEqual(channelTasks(tasks, 'rook').map(t => t.thread), ['a']);
  assert.deepEqual(channelTasks(tasks, UNOWNED).map(t => t.thread), ['b', 'c']);
  assert.deepEqual(channelTasks(tasks, null).map(t => t.thread), ['a', 'b', 'c', 'd']);
});

test('stage times come from Core stage records and never invent a start', () => {
  const stage = (status: string, created: number | null, updated: number | null) =>
    ({ id: 's', title: 'S', status, ordinal: 0, acceptance: '', evidence: [], todoId: 'work', created, updated }) as PipelineDto['stages'][number];
  assert.deepEqual(stageTimes(stage('completed', 1000, 4600), false), { start: 1000, end: 4600, seconds: 3600 });
  assert.deepEqual(stageTimes(stage('completed', 4600, 4600), false), { start: null, end: 4600, seconds: null });
  assert.deepEqual(stageTimes(stage('active', 1000, 2000), true), { start: 1000, end: null, seconds: null });
  assert.deepEqual(stageTimes(stage('active', null, null), true), { start: null, end: null, seconds: null });
  assert.deepEqual(stageTimes(stage('pending', null, null), false), { start: null, end: null, seconds: null });
  assert.equal(duration(3600), '1 小时 0 分钟');
  assert.equal(duration(600), '10 分钟');
  assert.equal(duration(null), '');
});
