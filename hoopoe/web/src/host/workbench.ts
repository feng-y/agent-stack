import { goalForUser } from '../features/progress/goal.ts';
import { nextActionText } from "../components/coreText.ts";
import type { AgentDto, InboxItemDto, PipelineDto, StateDto, ThreadSummary } from '../api/types.ts';
import { candidateEvidence } from './report.ts';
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
  const attention = open.filter(t => t.counts.asks > 0 || Boolean(t.goalsForUser) || Boolean(t.inbox?.length));
  const follow = open.filter(t => !attention.includes(t) && (t.workStatus === 'blocked' ||
    t.workStatus === 'paused' || t.stage?.status === 'blocked' || t.stage?.status === 'unverified'));
  const active = open.filter(t => t.workStatus === 'active' && !attention.includes(t) && !follow.includes(t));
  return { all: tasks, attention, active, follow, history };
}

export const INBOX_LABEL: Record<InboxItemDto['kind'], string> = {
  answer: '回答', align: '对齐', decide: '决定', fix: '修复', resume: '恢复', accept: '验收',
};
const INBOX_TITLE: Record<string, string> = {
  'chief native dialog pending': 'Hoopoe 停在一个需要你处理的弹窗', 'chief approval pending': 'Hoopoe 等你批准一个操作',
  'chief runtime rate limited': '模型限额用完', 'chief runtime error': '运行环境报错', 'chief terminal ended': 'Hoopoe 的主控已经退出', 'chief runtime retrying': '模型没有回应，主控在重试',
  hooks_review: '确认 Hook', update: '处理更新提示', directory_trust: '确认是否信任目录',
};

/** Everything in the Workspace that waits on the user, the longest wait first. */
export function workspaceInbox(tasks: ListedTask[]) {
  return tasks.filter(t => !t.ended).flatMap(task => (task.inbox ?? []).map(item => ({ ...item, task,
    text: excerpt(INBOX_TITLE[item.title] ?? decisionText(item.title), 90) })))
    .sort((a, b) => (a.since ?? 0) - (b.since ?? 0));
}

/** The Thread to open first: the one waiting longest on the user, else the latest one still in progress. */
export function firstThread(tasks: ListedTask[]) {
  const { active, follow, all } = taskBuckets([...tasks].sort((a, b) => b.updated - a.updated));
  return workspaceInbox(tasks)[0]?.task ?? active[0] ?? follow[0] ?? all[0];
}

/** A pending stage is a next step, never an in-flight receipt. */
export function pipelineFocus(pipeline?: PipelineDto | null) {
  const current = pipeline?.stages.find(p => p.id === pipeline.currentId);
  return { current, next: current ? undefined : pipeline?.stages.find(p => p.status === 'pending') };
}

function wakeKey(m: { relation: string | null; id: string }) {
  if (m.relation?.startsWith('chief-run:')) return m.relation;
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
  for (const row of recentInput) {
    kept.add(row.m.id);
    // A question without its answer is not a conversation.
    const wake = wakeKey(row.m);
    if (wake) pairs.add(wake);
  }
  const featured = history.filter(r => {
    if (kept.has(r.m.id) || (r.kind === 'ask' && openDecisions.has(r.decisionId))) return true;
    const wake = wakeKey(r.m);
    return Boolean(wake && pairs.has(wake) && (r.kind === 'chief' || r.m.kind === 'human_input'));
  });
  return { featured, history, hidden: history.length - featured.length };
}

/** A 40 or 64 digit hash as the 8 digits people compare; code blocks keep the original. */
export const shortHashes = (text: string) => text.split(/(```[\s\S]*?```)/).map((part, i) => i % 2 ? part : part.replace(/\b([0-9a-f]{8})[0-9a-f]{12,56}\b/g, '$1')).join('');

/** Recorded text as a reader needs it: no Markdown marks, full hashes or absolute paths. The record itself is unchanged. */
export function tidy(text: string) {
  return decisionText(text).replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').replace(/[*`]+/g, '').replace(/^\s*(?:#{1,6}|[-*]|\d+\.)\s+/gm, '')
    .replace(/\b([0-9a-f]{8})[0-9a-f]{12,56}\b/g, '$1').replace(/(^|[\s（(：:])\/(?:[^\s/]+\/)+([^\s/]+)/g, '$1$2').trim();
}

/** The first sentence that says something. */
export function headline(text: string, max = 90) {
  const parts = tidy(text).split(/[。！？\n]|；(?=.{12})/).map(x => x.trim()).filter(Boolean);
  const first = parts[0] ?? '';
  return excerpt(first.length < 8 && parts[1] ? `${first}，${parts[1]}` : first, max);
}

export interface ChatEvent { id: string; at: number; kind: 'supervision' | 'worker' | 'pipeline'; who: string; text: string; detail: string[]; body?: string }

/** What the conversation shows beside the messages, kept to what tells the reader something: the last report of
 *  each dispatch in the Worker's own words, what Hoopoe concluded, and each Pipeline change. */
export function chatEvents(state: StateDto, shown: ReadonlySet<string> = new Set()): ChatEvent[] {
  const { managementFacts, agents, pipeline } = state.thread;
  const facts = managementFacts.flatMap((f): ChatEvent[] => {
    const text = headline(f.title || f.result || f.action);
    const agent = agents.find(a => a.id === f.agentId);
    return text ? [{ id: 'fact:' + f.id, at: f.at, kind: f.kind === 'milestone' && agent ? 'worker' : 'supervision', who: agent?.address ?? 'Hoopoe', text,
      detail: [f.title && f.result && `结果：${tidy(f.result)}`, f.reason && `原因：${tidy(f.reason)}`, f.nextStep && `下一步：${tidy(f.nextStep)}`].filter((x): x is string => Boolean(x)) }] : [];
  });
  const record = (m: StateDto['messages'][number], kind: ChatEvent['kind'], who: string): ChatEvent[] => {
    const text = headline(m.body);
    return text ? [{ id: m.id, at: m.created, kind, who, text, detail: tidy(m.body) === text ? [] : [tidy(m.body)] }] : [];
  };
  // Acknowledgements and interim notes of a dispatch give way to its latest report.
  const last = new Map<string, StateDto['messages'][number]>();
  for (const m of state.messages) if (m.kind === 'worker_post') {
    const key = m.speaker + (m.relation ?? m.id);
    if (m.created >= (last.get(key)?.created ?? 0)) last.set(key, m);
  }
  const posts = [...last.values()].flatMap(m => record(m, 'worker', m.speaker)
    .map(e => ({ ...e, who: agents.find(a => a.address === m.speaker || a.handle === m.speaker)?.runtime ?? '', body: shortHashes(m.body) })));
  // A Core without management facts still records what each supervision round concluded.
  const rounds = facts.some(f => f.kind === 'supervision') ? []
    : state.messages.filter(m => m.id.startsWith('outbox:wake:') && !shown.has(m.id.slice(12))).flatMap(m => record(m, 'supervision', 'Hoopoe'));
  const verified = candidateEvidence(state);
  const stages = (pipeline?.stages ?? []).flatMap((p): ChatEvent[] => {
    const event = (step: string, at: number | null | undefined, text: string, detail: string[] = []) =>
      at ? [{ id: `stage:${p.id}:${step}`, at, kind: 'pipeline' as const, who: 'Pipeline', text, detail }] : [];
    const status = verified.stageStatus(p);
    return [
      ...(status === 'pending' || status === 'completed' ? [] : event('start', p.created, `${p.title} 开始`, p.acceptance ? [`验收条件：${p.acceptance}`] : [])),
      ...(status === 'completed' ? event('done', p.updated, `${p.title} 完成`)
        : status === 'blocked' ? event('blocked', p.updated, `${p.title} 受阻`, pipeline?.observed?.blockedReason ? [pipeline.observed.blockedReason] : []) : []),
    ];
  });
  const all = [...facts, ...posts, ...rounds, ...stages].sort((a, b) => a.at - b.at);
  // A run of supervision rounds says only what the last one concluded.
  return all.filter((e, i) => e.kind !== 'supervision' || all[i + 1]?.kind !== 'supervision');
}

export type ReportState = 'done' | 'accept' | 'wait' | 'active' | 'blocked' | 'idle';
export const REPORT_LABEL: Record<ReportState, string> = { done: '已完成', accept: '待你验收', wait: '等你处理', active: '推进中', blocked: '受阻', idle: '未开始' };

/** The Thread's progress at one glance: how many of what are done, each with its state. Counted from Core records, never estimated. */
export function threadReport(state: StateDto) {
  const todos = state.todos.filter(t => t.status !== 'cancelled');
  const stages = state.thread.pipeline?.stages ?? [];
  const evidence = candidateEvidence(state);
  const met = (t: StateDto['todos'][number]) => t.criteria?.length ? `${t.criteria.filter(c => c.result === 'passed' || c.result === 'waived').length} / ${t.criteria.length} 条` : '';
  const todoState = (t: StateDto['todos'][number]): ReportState => t.status === 'completed' ? 'done' : t.goalState === 'acceptance' ? 'accept'
    : t.decision || t.goalDraft ? 'wait' : t.status === 'blocked' ? 'blocked' : t.mode === 'paused' || t.status === 'pending' ? 'idle' : 'active';
  const stageState = (p: typeof stages[number]): ReportState => ({ completed: 'done', active: 'active', reviewing: 'active', blocked: 'blocked' } as Record<string, ReportState>)[evidence.stageStatus(p)] ?? 'idle';
  const byTodo = todos.length > 1 || !stages.length;
  const rows = byTodo
    ? todos.map(t => ({ id: t.id, title: headline(t.goal, 60), note: met(t), state: todoState(t), text: t.mode === 'paused' && t.status !== 'completed' ? '已暂停' : undefined }))
    : stages.map(p => ({ id: p.id, title: p.title, note: tidy(evidence.proofs.find(x => x.stageId === p.id)?.artifactTitle ?? '').replace(/^[0-9a-f]{7,8}\s*[·:：-]\s*/, '') || excerpt(tidy(p.acceptance), 60), state: stageState(p), text: undefined }));
  const order: ReportState[] = ['done', 'accept', 'active', 'wait', 'blocked', 'idle'];
  const shownState = ['wait', 'accept', 'blocked', 'active', 'idle', 'done'];
  if (byTodo) rows.sort((a, b) => shownState.indexOf(a.state) - shownState.indexOf(b.state));
  // The acceptance card carries its own criteria, and a list where nothing has a result says nothing.
  const open = todos.filter(t => t.status !== 'completed' && !goalForUser(t));
  const criteria = (todos.some(t => t.status !== 'completed') ? open : todos).flatMap(t => (t.criteria ?? []).map(c => ({ ...c, key: t.id + c.id, goal: todos.length > 1 ? headline(t.goal, 40) : '' })));
  return { unit: byTodo ? '任务' : '阶段', rows, done: rows.filter(r => r.state === 'done').length,
    segments: order.map(state => ({ state, count: rows.filter(r => r.state === state).length })).filter(x => x.count),
    criteria: criteria.some(c => c.result) ? criteria : [] };
}

/** The report in one sentence, with its numbers. */
export function reportSentence(state: StateDto) {
  const { unit, rows, done, segments } = threadReport(state);
  const others = segments.filter(x => x.state !== 'done').map(x => `${x.count} 个${REPORT_LABEL[x.state]}`);
  const stage = state.thread.pipeline?.stages.find(p => p.id === state.thread.pipeline!.currentId);
  const ready = state.todos.some(t => goalForUser(t) === 'accept');
  return `${rows.length} 个${unit}完成了 **${done} 个**${others.length ? `，${others.join('，')}` : ''}。${stage ? `Pipeline 走到「${stage.title}」。` : ''}${ready ? '验收条件都有证据了，等你验收。' : ''}`;
}

/** One line under a Thread's name: what it is at now. */
export function threadLine(task: ListedTask) {
  const waits = (task.inbox?.length ?? 0) || task.counts.asks + (task.goalsForUser ?? 0);
  if (waits) return { state: 'wait', text: `${waits} 件事等你` };
  if (task.ended || task.workStatus === 'completed') return { state: 'done', text: '已完成' };
  if (task.workStatus === 'paused') return { state: 'idle', text: '已暂停' };
  const place = task.stage ? task.stage.title : task.progress.total > 1 ? `${task.progress.done} / ${task.progress.total} 个任务` : '';
  if (task.workStatus === 'blocked' || task.stage?.status === 'blocked') return { state: 'stop', text: ['受阻', place].filter(Boolean).join(' · ') };
  if (task.stalled.length) return { state: 'stop', text: ['没有进展', place].filter(Boolean).join(' · ') };
  if (task.workStatus === 'active') return { state: 'run', text: ['推进中', place].filter(Boolean).join(' · ') };
  return { state: 'idle', text: task.workStatus === 'not_started' ? '未开始' : ['等待推进', place].filter(Boolean).join(' · ') };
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
  const decision = [...thread.asks].sort((a,b) => a.created-b.created)[0]; // the longest wait first, as in the inbox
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
    : state.profile?.health === 'chief runtime rate limited' ? '模型被限流，主控会自己重试。任务和消息都保留。'
    : state.profile?.health === 'chief runtime retrying' ? '模型没有回应，主控会自己重试。任务和消息都保留。'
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
