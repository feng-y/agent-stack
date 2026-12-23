import { goalForUser } from '../features/progress/goal.ts';
import { nextActionText } from "../components/coreText.ts";
import type { AgentDto, PipelineDto, StateDto, ThreadSummary } from '../api/types.ts';
import { decisionText, rows } from '../features/chat/provenance.ts';

const line = (value?: string | null) => value?.split(/\r?\n/).map(s => s.trim()).find(Boolean) ?? '';
const identifier = /^(?:[a-z]+([-_][a-z0-9]+)+|[a-z0-9_]+\/[a-z0-9_./-]+|[\da-f]{7,}|t[\da-z]{3,})$/i;

export function taskName(key: string, title?: string | null, goal?: string | null, currentGoal?: string | null) {
  const useful = [title, goal, currentGoal].map(line).find(value =>
    value && value.toLowerCase() !== key.toLowerCase() && !identifier.test(value));
  if (!useful) return '未命名任务';
  const chars = Array.from(useful);
  return chars.length > 54 ? chars.slice(0, 53).join('') + '…' : useful;
}

type ListedTask = Exclude<ThreadSummary, {unavailable: true}>;

export function taskBuckets(tasks: ListedTask[]) {
  const history = tasks.filter(t => t.ended || t.workStatus === 'completed');
  const open = tasks.filter(t => !history.includes(t));
  const attention = open.filter(t => t.counts.asks > 0 || Boolean(t.goalsForUser));
  const follow = open.filter(t => !attention.includes(t) && (t.workStatus === 'blocked' ||
    t.workStatus === 'paused' || t.stage?.status === 'blocked' || t.stage?.status === 'unverified'));
  const active = open.filter(t => t.workStatus === 'active' && !attention.includes(t) && !follow.includes(t));
  return { all: tasks, attention, active, follow, history };
}

/** A pending stage is a next step, never an in-flight receipt. */
export function pipelineFocus(pipeline?: PipelineDto | null) {
  const current = pipeline?.stages.find(p => p.id === pipeline.currentId);
  return { current, next: current ? undefined : pipeline?.stages.find(p => p.status === 'pending') };
}

function wakeKey(m: { relation: string | null; id: string }) {
  return m.relation?.startsWith('chief-wake:') ? m.relation.slice(11)
    : m.id.startsWith('outbox:wake:') ? m.id.slice(12) : null;
}

export function workbenchChat(state: StateDto, sent: ReadonlySet<string>) {
  const history = rows(state);
  const todoIds = new Set(state.todos.map(t => t.id));
  const keyProgress = history.filter(r => r.kind === 'chief' && wakeKey(r.m)
    && (r.m.deliveryTodoIds?.some(id => todoIds.has(id)) || (r.m.todoId && todoIds.has(r.m.todoId))))
    .slice(-3);
  const recentDecision = history.filter(r => r.kind === 'ask' || (r.kind === 'user' && r.m.id.startsWith('outbox:answer:'))).slice(-4);
  const openDecisions = new Set(state.thread.asks.map(a => a.id));
  const kept = new Set([...keyProgress, ...recentDecision].map(r => r.m.id));
  const pairs = new Set(keyProgress.map(r => wakeKey(r.m)));
  // Keep a newly sent message and its reply only when the core binds them to the same wake.
  for (const r of history) {
    if (r.kind === 'user' && sent.has(r.m.id)) {
      kept.add(r.m.id);
      const wake = wakeKey(r.m);
      if (wake) pairs.add(wake);
    }
  }
  // Supervisory input lives in the task inbox and survives reload. Operational
  // messages and raw terminal output are still not promoted to this view.
  const recentInput = history.filter(r => r.kind === 'user' && r.m.kind === 'human_input').slice(-6);
  for (const row of recentInput) kept.add(row.m.id);
  const featured = history.filter(r => {
    if (kept.has(r.m.id) || (r.kind === 'ask' && openDecisions.has(r.decisionId))) return true;
    const wake = wakeKey(r.m);
    return Boolean(wake && pairs.has(wake) && (r.kind === 'chief' || r.m.kind === 'human_input'));
  });
  return { featured, history, hidden: history.length - featured.length };
}

export function agentUpdate(state: StateDto, agent: AgentDto) {
  const fact = state.thread.managementFacts.filter(f => f.agentId === agent.id && f.result.trim())
    .sort((a,b)=>b.at-a.at)[0];
  const receipt = agent.lastReceipt;
  const latest = fact && (!receipt || fact.at >= receipt.updated) ? fact : undefined;
  const native = agent.nativeStatus;
  const hc = agent.routeState !== 'bound' ? '未绑定'
    : native === 'identity_changed' ? '身份已变更'
    : ['finished','ended'].includes(native) ? '已退出'
    : ['unavailable','missing'].includes(native) ? '不可达'
    : ['working','done','idle','waiting'].includes(native) ? '上次可达' : '连通性未确认';
  const turn = agent.routeState === 'bound' && ['working','done','idle','waiting','error'].includes(native) ? native : 'unobserved';
  return { hc, turn, receipt, text: line(latest ? latest.result : agent.currentWorkItem?.title), at: latest?.at ?? null };
}

export function agentRuntimeName(runtime: string) {
  return ({ 'claude-code': 'Claude Code', codex: 'Codex', pi: 'Pi' } as Record<string,string>)[runtime] || runtime || 'Agent';
}

/** A Goal can contain several Todos; don't rename the Goal when its next Todo changes. */
export function goalName(key: string, title?: string | null, recordedGoal?: string | null) {
  const stable = taskName(key, title, recordedGoal);
  if (stable !== '未命名任务') return stable;
  const words = key.split(/[-_]+/);
  if (words.length < 2 || !words.every(w => /^[a-z][a-z0-9]{0,15}$/i.test(w))) return stable;
  const names: Record<string,string> = {rdr:'RDR',rdc:'RDC',chatgpt:'ChatGPT',ui:'UI',api:'API',cli:'CLI'};
  return words.map(w => names[w.toLowerCase()] || w.charAt(0).toUpperCase() + w.slice(1)).join(' ');
}

export function excerpt(value: string, max: number) {
  const clean = line(value).replace(/^\s*(?:#{1,6}\s+|[-*]\s+)/,'');
  const chars = Array.from(clean);
  return chars.length > max ? chars.slice(0,max-1).join('')+'…' : clean;
}

function decisionSummary(question: string) {
  const first = line(decisionText(question));
  const questionEnd = first.search(/[？?](?![a-z0-9=])/i);
  if (questionEnd > 0 && questionEnd < 100) {
    const rest = first.slice(questionEnd+1).trim();
    const end = rest.search(/[。！？]/);
    const after = end >= 0 ? rest.slice(0,end+1) : rest;
    const firstTwo = first.slice(0,questionEnd+1) + (after ? ' '+after : '');
    // A scope sentence such as "只合入，不发布" must travel with the question
    // when it fits. This is still a link to the unabridged, non-actionable record.
    return firstTwo.length <= 108 ? firstTwo : first.slice(0,questionEnd+1);
  }
  return excerpt(first.split(/。\s*/)[0] || first, 84);
}

export function taskBrief(state: StateDto) {
  const { thread } = state;
  const decision = [...thread.asks].sort((a,b) => b.created-a.created)[0];
  const { current: delivery, next } = pipelineFocus(thread.pipeline);
  const phase = thread.pipeline ? delivery ?? next : [...thread.phases].sort((a,b)=>a.ordinal-b.ordinal)
    .find(p => ['active','reviewing','blocked'].includes(p.status));
  const open = state.todos.filter(t=>t.status !== 'completed' && t.status !== 'cancelled' && t.mode !== 'paused');
  const liveContour = open.find(t=>t.goal === thread.progress?.currentGoal && t.status === thread.progress.currentStatus);
  const waiting = decision ? undefined : open.find(goalForUser);
  const current = (decision && state.todos.find(t=>t.id === decision.todoId)) || waiting ||
    open.find(t=>t.id === (delivery ?? next)?.todoId) || liveContour || open.find(t=>t.status==='blocked') || open.find(t=>t.status==='active') ||
    open.find(t=>t.status==='reviewing') || open.find(t=>t.status==='pending');
  const review = current?.latestReview?.current ? current.latestReview : null;
  const assigned = state.thread.agents.filter(a=>a.todoId === current?.id && ['active','pending'].includes(a.group));
  const reviewer = review && assigned.find(a=>review.reviewer === a.id || review.reviewerHandle === a.handle);
  const onPoint = assigned.filter(a=>a.currentWorkItem?.status === 'active' &&
    a.currentWorkItem.nextStep.trim() && a.currentWorkItem.nextStep === current?.nextAction);
  const owner = decision || waiting ? '你' : reviewer?.address || (onPoint.length === 1 ? onPoint[0]!.address : '');
  const workers = state.thread.agents.filter(a => a.todoId === current?.id && a.routeState === 'bound');
  const awaitingDevelopmentReview = delivery?.id === 'development' && delivery.status === 'active'
    && delivery.todoId === current?.id && !delivery.receipt && workers.length > 0
    && workers.every(a => a.nativeStatus === 'done');
  const action = decision ? decisionSummary(decision.question)
    : waiting ? (goalForUser(waiting) === 'confirm' ? '确认 Chief 提出的目标' : '验收目标')
    : state.profile?.health === 'chief approval pending' ? 'Hoopoe 主控被 Runtime 审批阻塞，任务和消息仍保留。'
    : awaitingDevelopmentReview ? '开发 Agent 已完成本轮，待主控核对候选和测试证据。'
    : (current?.nextAction && nextActionText(current.nextAction)) || (thread.workStatus === 'completed' ? '没有待推进事项' : '未记录下一步');
  const focus = decision ? current?.goal || '待决定事项'
    : thread.workStatus === 'completed' ? '任务已标完成' : current?.goal || phase?.title || '未记录当前阶段';
  const evidence = decision
    ? thread.artifacts.find(a=>decision.reportRef && decision.reportVersionId &&
      a.id === decision.reportRef && a.versionId === decision.reportVersionId && a.state !== 'invalid')
    : thread.artifacts.find(a=>current && a.taskId === current.id && a.state !== 'invalid');
  const progress = (thread.managementFacts || []).filter(f=>f.kind==='milestone').sort((a,b)=>b.at-a.at)[0];
  return { decision, goalTodoId: waiting?.id, focus, action, owner, progress, evidence, currentTodoId: current?.id,
    review: review ? { state: review.state, sha: review.headSha, result: review.result } : null };
}

export function assignmentSections(state: StateDto, agents: AgentDto[]) {
  const table = new Map<string, { key: string; name: string; agents: AgentDto[] }>();
  for (const agent of agents) {
    const todo = state.todos.find(t => t.id === agent.todoId);
    const review = state.todos.find(t => t.latestReview?.current &&
      (t.latestReview.reviewer === agent.id || t.latestReview.reviewerHandle === agent.handle));
    const key = review ? 'review:'+review.id : todo?.id || 'unassigned';
    const name = review ? '独立验收 · '+excerpt(review.goal,48)
      : todo?.goal || '未记录具体分工';
    const section = table.get(key) ?? { key, name, agents: [] };
    section.agents.push(agent);
    table.set(key, section);
  }
  return [...table.values()];
}

/** A late callback from one Workspace's view acts only while that Workspace is still shown. */
export function forWorkspace<A extends unknown[]>(machine: string, shown: () => string | null, act: (...args: A) => void) {
  return (...args: A) => { if (shown() === machine) act(...args); };
}

export const UNOWNED = '_unowned';

/** Channel membership is the Core's recorded Channel only; never a guess from project or title text. */
export function channelTasks(tasks: ListedTask[], channel: string | null) {
  return channel === null ? tasks : tasks.filter(t => (t.channel ?? UNOWNED) === channel);
}

type Stage = PipelineDto['stages'][number];

/** A phase row can be created pending, reopened, or updated to replace evidence. */
export function stageTimes(stage: Stage) {
  return {
    recordedAt: stage.status === 'pending' ? null : stage.updated,
    observedAt: stage.observed?.updated ?? null,
  };
}
