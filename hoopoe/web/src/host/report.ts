
import type { AgentDto, StateDto, TodoDto } from '../api/types.ts';
import { rows } from '../features/chat/provenance.ts';

export function evidenceLink(address: string): string | null {
  try {
    const parsed = new URL(address);
    if ((parsed.protocol === 'http:' || parsed.protocol === 'https:') && !parsed.username && !parsed.password) return parsed.href;
  } catch { /* a commit, receipt or remote path is not a link */ }
  return null;
}

export function agentGroups(agents: AgentDto[]) {
  const live = agents.filter(a => a.group === 'pending' || a.group === 'active');
  const history = agents.filter(a => a.group !== 'pending' && a.group !== 'active').sort((a,b)=>b.updated-a.updated);
  return { live, history };
}

export function deliveryReport(state: StateDto) {
  const { thread, todos } = state;
  const recent = [...todos].sort((a,b) => b.updated - a.updated);
  const completion = recent.filter(t => t.status === 'completed');
  const current = recent.find(t => t.status === 'blocked') || recent.find(t => t.status === 'active' || t.status === 'reviewing');
  const asks = thread.asks;
  const tests = recent.flatMap(t => t.latestReview?.current ? [{ task: t, result: t.latestReview }] : []);
  const found = new Set<string>();
  const evidence: { key: string; title: string; value: string; href: string | null; context?: string }[] = [];
  function add(key: string, title: string, value: string, context?: string) {
    if (!value.trim() || found.has(value)) return;
    found.add(value);
    evidence.push({ key, title, value, href: evidenceLink(value), context });
  }
  for (const [i, a] of thread.artifacts.entries()) {
    add(a.versionId || a.id || `artifact-${i}`, a.title || '证据材料', 'url' in a ? a.url : a.path, a.category);
  }
  function taskEvidence(t: TodoDto) {
    for (const [i, value] of t.evidence.entries()) {
      add(t.id + ':' + i, evidenceLink(value) ? '打开证据' : '记录引用', value, t.goal);
    }
  }
  for (const t of recent) taskEvidence(t);
  // A recent chat answer is not a task report. Promote only a wake settlement bound to a Todo
  // in this task; unmatched conversation remains readable in the history.
  const taskIds = new Set(todos.map(t => t.id));
  const lastChief = rows(state).filter(r => r.kind === 'chief' && !!r.m.body.trim()
    && (r.m.relation?.startsWith('chief-wake:') || r.m.id.startsWith('outbox:wake:'))
    && (r.m.deliveryTodoIds?.some(id => taskIds.has(id)) || (r.m.todoId && taskIds.has(r.m.todoId))))
    .at(-1)?.m;
  const nextTodo = current || recent.find(t => t.status === 'pending');
  const times = [thread.createdAt, thread.deliveryDueAt, thread.deliveredAt];
  const status = asks.length ? '待你决定' : thread.workStatus === 'completed' ? '已完成' :
    current?.status === 'blocked' ? '受阻' : thread.workStatus === 'paused' ? '已暂停' :
    thread.workStatus === 'active' ? '正在推进' : thread.workStatus === 'waiting' ? '等待进展' : '未开始';
  return { completion, current, asks, tests, evidence, lastChief, nextTodo, times, status };
}

