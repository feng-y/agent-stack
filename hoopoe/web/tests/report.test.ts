import { test } from 'node:test';
import assert from 'node:assert/strict';
import { agentGroups, candidateEvidence, deliveryReport, evidenceLink } from '../src/host/report.ts';
import type { AgentDto, StateDto, TodoDto } from '../src/api/types.ts';

const base = () => ({
  thread: { workStatus: 'active', asks: [], artifacts: [], progress: {total: 0} },
  todos: [], messages: [],
}) as unknown as StateDto;
const todo = (patch: Partial<TodoDto>) => ({ id: 'todo', goal: '验证一次', status: 'pending', evidence: [], updated: 100, ...patch }) as TodoDto;
test('a user decision is reported before readiness even when the native worker is done', () => {
  const s = base();
  s.thread.asks = [{ id:'check', question:'是否合入？' }] as StateDto['thread']['asks'];
  s.todos = [todo({status:'completed'})];
  const r = deliveryReport(s);
  assert.equal(r.status,'待你决定');
  assert.equal(r.completion.length,1);
  assert.deepEqual(r.tests,[]);
  assert(r.times.every(t=>!t));
});
test('a stale review is not current test evidence; actual Todo references are deduplicated', () => {
  const s = base();
  s.thread.artifacts = [{title:'回测', url:'https://example.test/check', requests:[], version:'', current:null}];
  const old = { id:'old', current:false, state:'passed' } as TodoDto['latestReview'];
  const current = { id:'new', current:true, state:'failed' } as TodoDto['latestReview'];
  s.todos = [todo({ id:'first', evidence:['https://example.test/check','abc123'], latestReview:old }),
    todo({ id:'second', evidence:['abc123'], latestReview:current })];
  const r=deliveryReport(s);
  assert.equal(r.evidence.length,2);
  assert.equal(r.evidence[1]?.href,null);
  assert.deepEqual(r.tests.map(t=>t.result.id),['new']);
});
test('no URL is inferred for files, credentials or executable schemes', () => {
  for (const value of ['/tmp/report','file:///report','javascript:alert(1)','https://name:secret@example.test','missing']) assert.equal(evidenceLink(value),null);
  assert.equal(evidenceLink('https://example.test/run/3'),'https://example.test/run/3');
});
test('current work never counts retired sessions a second time', () => {
  const agents = [
    {group:'active',address:'t123',updated:1,id:'live'},
    {group:'ended',address:'t123',updated:2,id:'old'},
    {group:'retiring',address:'t124',updated:3,id:'retiring'},
  ] as AgentDto[];
  const r = agentGroups(agents);
  assert.deepEqual(r.live.map(a=>a.id),['live']);
  assert.deepEqual(r.history.map(a=>a.id),['retiring','old']);
});
test('an ordinary Chief reply is not this task’s progress report', () => {
  const s=base();
  s.todos=[todo({ id:'mine' })];
  const reply=(id:string, relation:string|null, deliveryTodoIds:string[])=>({
    id, kind:'native_reply', speaker:'Chief', body:'真实记录', relation, deliveryTodoIds
  }) as StateDto['messages'][number];
  const own=reply('native:own','chief-wake:1',['mine']);
  s.messages=[own,reply('native:other','chief-wake:2',['somewhere-else']),reply('native:chat',null,[])];
  assert.equal(deliveryReport(s).lastChief?.id,'native:own');
  s.messages=s.messages.slice(1);
  assert.equal(deliveryReport(s).lastChief,undefined);
});

test('A verified → B pending → B exact stage proof, despite a reused URL', () => {
  const s = base();
  const candidateA = 'a'.repeat(40), candidateB = 'b'.repeat(40);
  const makeStage = (id: string, status: 'completed' | 'active', candidate?: string, version?: string) => ({
    id, title: id, ordinal: id === 'development' ? 0 : 1, acceptance: '', todoId: 'todo', updated: 0,
    status, evidence: version ? ['artifact:' + version] : [],
    ...(candidate ? { receipt: { source: 'core-review' as const, candidate, ref: 'receipt:' + version } } : {}),
  });
  const add = (versionId: string, taskId = 'todo') => s.thread.artifacts.push({
    id:'material', versionId, taskId, title:versionId, url:'https://example.test/reused', requests:[], version:'',current:null,
  });
  add('va'); add('vb', 'other'); add('vb');
  const pipeline: NonNullable<StateDto['thread']['pipeline']> = s.thread.pipeline = {id:'p', name:'Pipeline', currentId:'review', stages:[
    makeStage('development','completed',candidateA,'va'), makeStage('review','active'),
  ], candidateIdentity: {todoId:'todo',attemptId:'a',candidate:candidateA,sealed:true}};
  assert.deepEqual(candidateEvidence(s).proofs.map(p=>[p.stageId,p.version]), [['development','va']]);
  pipeline.candidateIdentity = {todoId:'todo',attemptId:'b',candidate:candidateB,sealed:false};
  pipeline.currentId = 'development';
  assert.deepEqual(candidateEvidence(s).proofs, []);
  assert.deepEqual(candidateEvidence(s).history.map(p=>p.version), ['va']);
  assert.equal(candidateEvidence(s).stageStatus(pipeline.stages[0]!), 'unverified');
  assert.deepEqual(deliveryReport(s).evidence.map(e=>e.pin?.version), ['va','vb']);
  pipeline.currentId = 'review';
  pipeline.stages[0] = makeStage('development','completed',candidateB,'vb');
  add('review-b');
  pipeline.stages[1] = makeStage('review','completed',candidateA,'va');
  pipeline.candidateIdentity.sealed = true;
  assert.deepEqual(candidateEvidence(s).proofs.map(p=>[p.stageId,p.version]), [['development','vb']]);
  pipeline.stages[1] = makeStage('review','completed',candidateB,'review-b');
  assert.deepEqual(candidateEvidence(s).proofs.map(p=>[p.stageId,p.version]), [['development','vb'],['review','review-b']]);
});
