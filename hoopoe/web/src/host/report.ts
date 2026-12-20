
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
  const evidence: { key: string; title: string; value: string; href: string | null; context?: string; pin?: { id: string; version: string } }[] = [];
  function add(key: string, title: string, value: string, context?: string, pin?: { id: string; version: string }) {
    const identity = pin ? 'version:' + pin.version : value;
    if (!value.trim() || found.has(identity)) return;
    found.add(identity);
    if (pin) found.add(value); // omit an untyped duplicate, never another pinned version
    evidence.push({ key, title, value, href: evidenceLink(value), context, pin });
  }
  for (const [i, a] of thread.artifacts.entries()) {
    add(a.versionId || a.id || `artifact-${i}`, a.title || '证据材料', 'url' in a ? a.url : a.path, a.category, a.id && a.versionId ? { id: a.id, version: a.versionId } : undefined);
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

// Stages are separate claims. A Development artifact is not Review evidence.
export function candidateEvidence(state: StateDto) {
  const pipeline = state.thread.pipeline;
  const identity = pipeline?.candidateIdentity;
  const current = pipeline?.stages.find(stage => stage.id === pipeline.currentId);
  const resolve = (stage: NonNullable<typeof pipeline>['stages'][number]) => {
    const receipt = stage.receipt;
    if (!receipt?.candidate || !stage.todoId) return [];
    return stage.evidence.flatMap(ref => {
      if (!ref.startsWith('artifact:')) return [];
      const artifact = state.thread.artifacts.find(a => !!a.id && a.versionId === ref.slice(9) && a.taskId === stage.todoId);
      return artifact?.id && artifact.versionId ? [{
        stageId: stage.id, title: stage.title, candidate: receipt.candidate,
        receipt: receipt.ref, id: artifact.id, version: artifact.versionId, artifactTitle: artifact.title,
      }] : [];
    });
  };
  const history = (pipeline?.stages ?? []).flatMap(resolve);
  const proofs = identity?.sealed && identity.candidate ? history.filter(proof => {
    const stage = pipeline?.stages.find(item => item.id === proof.stageId);
    return stage?.status === 'completed' && stage.todoId === identity.todoId && proof.candidate === identity.candidate;
  }) : [];
  const verifiedStages = (pipeline?.stages ?? []).filter(stage => identity?.sealed &&
    stage.status === 'completed' && stage.todoId === identity.todoId && stage.receipt?.candidate === identity.candidate);
  const stageStatus = (stage: NonNullable<typeof pipeline>['stages'][number]) =>
    identity && stage.receipt && stage.status === 'completed' && !verifiedStages.includes(stage) ? 'unverified' : stage.status;
  const currentVersions = new Set(proofs.map(proof => proof.receipt + ':' + proof.version));
  return { identity, current, proofs, verifiedStages, stageStatus, history: history.filter(proof => !currentVersions.has(proof.receipt + ':' + proof.version)) };
}
