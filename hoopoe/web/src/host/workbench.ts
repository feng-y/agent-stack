import type { AgentDto, StateDto } from '../api/types.ts';
import { rows } from '../features/chat/provenance.ts';

const line = (value?: string | null) => value?.split(/\r?\n/).map(s => s.trim()).find(Boolean) ?? '';
const identifier = /^(?:[a-z]+([-_][a-z0-9]+)+|[a-z0-9_]+\/[a-z0-9_./-]+|[\da-f]{7,}|t[\da-z]{3,})$/i;

export function taskName(key: string, title?: string | null, goal?: string | null, currentGoal?: string | null) {
  const useful = [title, goal, currentGoal].map(line).find(value =>
    value && value.toLowerCase() !== key.toLowerCase() && !identifier.test(value));
  if (!useful) return '未命名任务';
  const chars = Array.from(useful);
  return chars.length > 54 ? chars.slice(0, 53).join('') + '…' : useful;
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
  const latestPending = history.filter(r => r.kind === 'user' && r.m.kind === 'human_input' && r.m.state === 'queued').at(-1);
  if (latestPending) kept.add(latestPending.m.id);
  const featured = history.filter(r => {
    if (kept.has(r.m.id) || (r.kind === 'ask' && openDecisions.has(r.decisionId))) return true;
    const wake = wakeKey(r.m);
    return Boolean(wake && pairs.has(wake) && (r.kind === 'chief' || r.m.kind === 'human_input'));
  });
  return { featured, history, hidden: history.length - featured.length };
}

export function agentAssignments(state: StateDto, agents: AgentDto[]) {
  const table = new Map<string, { key: string; name: string; agents: AgentDto[] }>();
  for (const agent of agents) {
    const todo = state.todos.find(t => t.id === agent.todoId);
    const review = state.todos.some(t => t.latestReview?.current &&
      (t.latestReview.reviewer === agent.id || t.latestReview.reviewerHandle === agent.handle));
    const key = review ? 'review' : todo ? 'delivery' : 'unassigned';
    const name = review ? '独立验收' : todo ? '任务执行' : '协作';
    const group = table.get(key) ?? { key, name, agents: [] };
    group.agents.push(agent);
    table.set(key, group);
  }
  return [...table.values()];
}

export function agentUpdate(state: StateDto, agent: AgentDto) {
  const fact = state.thread.managementFacts.filter(f => f.agentId === agent.id && f.result.trim())
    .sort((a,b)=>b.at-a.at)[0];
  const receipt = agent.lastReceipt;
  if (fact && (!receipt || fact.at >= receipt.updated)) return { text: line(fact.result), at: fact.at };
  return { text: line(agent.currentWorkItem?.title), at: receipt?.updated ?? fact?.at ?? null };
}

// The decision envelope belongs to the core, not to the authored message.
export function decisionText(body: string) {
  return body.replace(/^[ \t]*<!-- chief:decision=[a-z][a-z0-9_-]* -->[ \t]*$/gm,'').trim();
}

export function agentRuntimeName(runtime: string) {
  return ({ 'claude-code': 'Claude Code', codex: 'Codex', pi: 'Pi' } as Record<string,string>)[runtime] || runtime || 'Agent';
}
