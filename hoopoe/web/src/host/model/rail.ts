import type { AgentDto } from '../../api/types.ts';
import type { MarkKind } from '../../components/Mark.tsx';
import { agentRuntimeName, excerpt, headline, tidy } from '../workbench.ts';
import type { ExecutionReading, TaskRecords } from './source.ts';
import { date, dayTime, elapsed } from './time.ts';

export const STAGE_LABEL: Record<string, string> = { unverified: '待核验', pending: '未开始', active: '进行中', reviewing: '评审中', completed: '已完成', blocked: '阻塞' };
/** The Agent's own turn, never a delivery claim. */
const TURN_LABEL: Record<string, string> = { working: '工作中', done: '本轮结束', idle: '空闲', waiting: '等待输入', error: '出错', unobserved: '状态未知' };
export const WORKER_STATE = { dispatched: '已派发，等待接手回执', received: 'Worker 已接手', finished: 'Worker 已结束，待阶段验收',
  failed: 'Worker 执行失败', unconfirmed: '原派发结果未确认', candidate_reported: '候选已回报，待阶段验收' };

export interface RailStep { id: string; title: string; state: string; mark: MarkKind; label: string; at: string; acceptance: string; blocked: string; now: boolean; next: boolean }
export interface RailAgent { id: string | null; name: string; address: string; turn: string; label: string; task: string; note: string; at: string }
export interface RailGoal { id: string; title: string; revision: number; criteria: { id: string; text: string; state: 'ok' | 'no' | 'todo'; why: string }[] }
export interface RailModel { steps: RailStep[]; done: number; crew: string; agents: RailAgent[]; reading: string; stale: boolean; goals: RailGoal[] }

/** Why there is no turn to show, when the runtime said why. */
const SILENT: Record<string, string> = { identity_changed: '身份已变更', finished: '已退出', ended: '已退出', unavailable: '不可达', missing: '不可达' };
function turnLabel(agent: AgentDto, turn: string, stale: boolean) {
  return turn !== 'unobserved' || stale ? TURN_LABEL[turn]! : agent.routeState !== 'bound' ? '未绑定' : SILENT[agent.nativeStatus] ?? TURN_LABEL.unobserved!;
}
function turnOf(agent: AgentDto, stale: boolean) {
  return !stale && agent.routeState === 'bound' && ['working', 'done', 'idle', 'waiting', 'error'].includes(agent.nativeStatus) ? agent.nativeStatus : 'unobserved';
}

/** What an Agent last said for itself, else the last conclusion Hoopoe recorded about it, else its current item. */
function noteOf(records: TaskRecords, agent: AgentDto) {
  const posts = records.messages.filter(m => m.kind === 'worker_post' && (m.speaker === agent.address || m.speaker === agent.handle));
  const post = posts.sort((a, b) => b.created - a.created)[0];
  if (post) return { text: headline(post.body), at: post.created };
  const fact = records.facts.filter(f => f.agentId === agent.id && f.result.trim()).sort((a, b) => b.at - a.at)[0];
  if (fact && (!agent.lastReceipt || fact.at >= agent.lastReceipt.updated)) return { text: tidy(excerpt(fact.result, 160)), at: fact.at };
  return { text: tidy(agent.currentWorkItem?.title ?? ''), at: null };
}

/** The right column: how far the delivery is (records), and who is working on it now (execution). */
export function railModel(records: TaskRecords, execution: ExecutionReading, now: number): RailModel {
  const { stages, currentStage, goals } = records;
  const { stale } = execution;
  const nextId = currentStage ? null : stages.find(p => p.status === 'pending')?.id;
  const steps = stages.map((p): RailStep => {
    const current = p.id === currentStage, next = p.id === nextId, moving = ['active', 'reviewing'].includes(p.status);
    const running = current && moving && !stale && p.startedAt ? elapsed(p.startedAt, now) : '';
    const seen = execution.seenStages[p.id] ?? p.recordedAt;
    return { id: p.id, title: p.title, state: p.status, now: current, next,
      mark: p.status === 'completed' ? 'ok' : p.status === 'blocked' ? 'stop' : p.status === 'unverified' ? 'check' : moving ? 'run' : 'todo',
      label: [next ? '下一步' : STAGE_LABEL[p.status] ?? p.status, running].filter(Boolean).join(' · '),
      at: !current && p.status !== 'pending' ? date(seen) : '',
      acceptance: current ? excerpt(p.acceptance, 90) : '', blocked: current ? execution.blockedReason ?? '' : '' };
  });
  const live = execution.agents.filter(a => a.group === 'pending' || a.group === 'active');
  const agents = live.map((a): RailAgent => {
    const turn = turnOf(a, stale), note = noteOf(records, a);
    // The reviewer is named by the review it is bound to, never by the Goal it happens to share.
    const review = goals.find(t => t.latestReview?.current && (t.latestReview.reviewer === a.id || t.latestReview.reviewerHandle === a.handle));
    const goal = review ? `独立验收 · ${review.goal}` : goals.length > 1 ? goals.find(t => t.id === a.todoId)?.goal ?? '未记录具体分工' : '';
    return { id: a.id, name: [agentRuntimeName(a.runtime), a.launch?.model].filter(Boolean).join(' · '), address: a.address, turn, label: turnLabel(a, turn, stale), task: excerpt(tidy(goal), 48), note: note.text, at: note.at ? dayTime(note.at) : '' };
  });
  // A native Pipeline runs its Worker without a bound Agent; its receipt is all there is to show.
  const seen = execution.worker;
  if (!agents.length && seen && seen.stage === currentStage) {
    const turn = stale ? 'unobserved' : seen.state === 'received' ? 'working' : seen.state === 'failed' ? 'error' : 'unobserved';
    agents.push({ id: null, name: agentRuntimeName(seen.runtime === 'claude' ? 'claude-code' : seen.runtime), address: '', turn, label: TURN_LABEL[turn]!,
      task: stages.find(p => p.id === currentStage)?.title ?? '', note: WORKER_STATE[seen.state], at: dayTime(seen.updatedAt) });
  }
  const working = agents.filter(a => a.turn === 'working').length;
  const crew = !agents.length ? '' : stale ? 'Agent 状态未知' : working ? `${working} 个 Agent 在做`
    : agents.some(a => a.turn === 'waiting') ? 'Agent 在等输入' : agents.some(a => a.turn === 'error') ? 'Agent 出错' : 'Agent 没有在做';
  return { steps, done: steps.filter(p => p.mark === 'ok').length, agents, crew, stale, reading: `${dayTime(execution.readAt)} ${stale ? '最后读到' : '读取'}`,
    goals: goals.filter(t => t.status !== 'cancelled' && t.criteria?.length).map(t => ({ id: t.id, title: headline(t.goal, 60), revision: t.revision,
      criteria: t.criteria!.map(c => ({ id: c.id, text: c.text, state: c.result === 'passed' || c.result === 'waived' ? 'ok' as const : c.result === 'failed' ? 'no' as const : 'todo' as const,
        why: [c.result === 'waived' ? '你已接受未满足' : c.result === 'failed' ? '未通过' : c.result ? '' : '未验证', tidy(c.why ?? '')].filter(Boolean).join('，') })) })) };
}
