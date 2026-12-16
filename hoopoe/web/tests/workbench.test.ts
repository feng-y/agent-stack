import test from 'node:test';
import assert from 'node:assert/strict';
import { agentAssignments, agentRuntimeName, agentUpdate, decisionText, taskName, workbenchChat } from '../src/host/workbench.ts';
import type { AgentDto, MessageDto, StateDto, TodoDto } from '../src/api/types.ts';
const m = (id: string, kind: MessageDto['kind'], other: Partial<MessageDto> = {}) =>
  ({id, kind, speaker:'Chief', body:id, deliveryTodoIds:[], relation:null, ...other} as MessageDto);
const state = (messages: MessageDto[]) => ({
  messages, todos:[{id:'todo-a'}], thread:{asks:[],managementFacts:[]}
} as unknown as StateDto);

test('use recorded reader-facing target, never a technical identifier or multiline brief', () => {
  assert.equal(taskName('rook-bot','rook-bot','rook/bot','让告警 Bot 接管诊断\n内部说明'), '让告警 Bot 接管诊断');
  assert.equal(taskName('rook-bot', 'Oncall Popup', '替代目标'), 'Oncall Popup');
  assert.equal(taskName('rook-bot','feature/foo','',''), '未命名任务');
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
  assert.deepEqual(res.featured.map(r=>r.m.id), ['input:ask','native:same','outbox:decision:d','outbox:answer:d']);
  assert.deepEqual(res.history.map(r=>r.m.id),records.slice(0,-1).map(r=>r.id));
  assert.equal(res.hidden,3);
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
  s.todos=[{id:'todo-a',latestReview:{current:true,reviewerHandle:'wb'}} as TodoDto];
  s.thread.managementFacts=[{agentId:'a',at:15,result:'验证通过\n详情'},{agentId:'b',at:17,result:'之前的结果'}] as StateDto['thread']['managementFacts'];
  assert.deepEqual(agentAssignments(s,[a,b]).map(g=>g.name),['任务执行','独立验收']);
  assert.deepEqual(agentUpdate(s,a),{text:'验证通过',at:15});
  assert.deepEqual(agentUpdate(s,b),{text:'',at:20});
});

test('one execution group across several Todos, with recognizable runtime names and clean decision copy',()=>{
  const s=state([]);
  s.todos=[{id:'todo-a'},{id:'todo-b'}] as TodoDto[];
  const a={id:'a',handle:'wa',todoId:'todo-a'} as AgentDto;
  const b={id:'b',handle:'wb',todoId:'todo-b'} as AgentDto;
  assert.equal(agentAssignments(s,[a,b])[0]?.agents.length,2);
  assert.equal(agentRuntimeName('claude-code'),'Claude Code');
  assert.equal(decisionText('可以合入吗？\n<!-- chief:decision=merge -->\n证据'), '可以合入吗？\n\n证据');
});
