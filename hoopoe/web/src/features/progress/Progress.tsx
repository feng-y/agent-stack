import type { ArtifactDto, PhaseDto, TodoDto } from '../../api/types.ts';
import { formatTime, stalledText } from '../../components/ui.tsx';
import { useChief } from '../../module/context.ts';
import { checkingText, nextActionText, workStatusText } from '../../components/coreText.ts';
import { Criteria, GoalCard } from './GoalCard.tsx';
import { goalStateText } from './goal.ts';

const CONTRIBUTION_STATE: Record<string, string> = { passed: '通过', failed: '未通过', invalidated: '已失效', open: '待处理' };

const RANK: Record<TodoDto['status'], number> = { completed: 0, cancelled: 0, reviewing: 1, active: 1, blocked: 1, pending: 2 };
const STATUS: Record<TodoDto['status'], [string, string]> = {
  completed: ['●', '完成'], cancelled: ['×', '已取消'], reviewing: ['◉', '验收中'], active: ['◉', '进行中'],
  blocked: ['◉', '等待决定'], pending: ['○', '待执行'],
};
const PHASE_STATUS: Record<string, [string, string]> = {
  completed: ['●', '完成'], reviewing: ['◉', '待验收'], active: ['◉', '推进中'],
  blocked: ['◉', '受阻'], pending: ['○', '待开始'],
};

// Steps are the Thread's own Todos: done first, then by dependency depth, so parallel work shares a level. No percentage.
export function order(todos: TodoDto[]): TodoDto[] {
  const byId = new Map(todos.map(t => [t.id, t]));
  const depth = new Map<string, number>();
  const level = (t: TodoDto, seen = new Set<string>()): number => {
    if (RANK[t.status] === 0) return 0;
    if (depth.has(t.id)) return depth.get(t.id)!;
    seen.add(t.id);
    const deps = t.unmetDependencies.map(id => byId.get(id)).filter((d): d is TodoDto => !!d && !seen.has(d.id));
    const d = 1 + Math.max(0, ...deps.map(x => level(x, seen)));
    depth.set(t.id, d);
    return d;
  };
  return [...todos].sort((a, b) => level(a) - level(b) || (level(a) === 0 ? a.updated - b.updated : b.priority - a.priority));
}

// The recorded phases, in plan order; an empty list means no plan was recorded (never invented).
export function orderedPhases(phases: PhaseDto[]): PhaseDto[] {
  return [...phases].sort((a, b) => a.ordinal - b.ordinal);
}
export function planSummary(phases: PhaseDto[]): { done: number; total: number; blocked: number; current: PhaseDto | null } {
  const list = orderedPhases(phases);
  return {
    done: list.filter(p => p.status === 'completed').length,
    total: list.length,
    blocked: list.filter(p => p.status === 'blocked').length,
    current: list.find(p => p.status === 'active' || p.status === 'reviewing' || p.status === 'blocked') ?? null,
  };
}

export function Progress() {
  const { api, state, go, refresh } = useChief();
  const steps = order(state.todos);
  const phases = orderedPhases(state.thread.phases);
  const pipeline = state.thread.pipeline;
  const currentPipelineStage = pipeline?.stages.find(stage => stage.id === pipeline.currentId) ?? null;
  const current = steps.filter(t => t.status === 'active' || t.status === 'reviewing');
  const blocked = steps.filter(t => t.status === 'blocked');
  const pending = steps.filter(t => t.status === 'pending');
  const completed = steps.filter(t => t.status === 'completed');
  const cancelled = steps.filter(t => t.status === 'cancelled');
  const handle = (id: string) => state.thread.agents.find(a => a.id === id)?.handle ?? id;
  const askFor = (t: TodoDto) => state.thread.asks.find(a => a.todoId === t.id);
  const all = state.thread.artifacts;
  const planFor = (t: TodoDto): { artifact: ArtifactDto; index: number } | null =>
    all.map((artifact, index) => ({ artifact, index }))
      .find(x => x.artifact.taskId === t.id && x.artifact.category === 'design') ?? null;
  const openArtifact = (artifact: ArtifactDto, index: number) => go({
    tab: 'artifacts', artifactFrom: null, artifactReturnAsk: null,
    artifact: { id: artifact.id ?? artifact.threadRef ?? String(index), versionId: artifact.versionId ?? '' },
  });
  const row = (t: TodoDto) => {
    const ask = askFor(t);
    const plan = planFor(t);
    return (
      <div key={t.id} className="ct-step" data-status={t.status}>
        <span className="ct-step-dot" aria-hidden>{STATUS[t.status][0]}</span>
        <div>
          <b>{t.goal || '目标未记录'}</b>
          {t.criteria?.length ? <Criteria todo={t}/> : <p className="ct-meta">验收：{t.acceptance || '未记录验收'}</p>}
          <GoalCard todo={t} disabled={state.profile.frozen} act={input => api.actOnGoal(input)} refresh={refresh}/>
          <p className="ct-meta">
            方案：{t.specRef ? <code>{t.specRef}</code> : '方案未记录'}
            {plan ? <> · <button type="button" className="ct-link" onClick={() => openArtifact(plan.artifact, plan.index)}>打开方案 Artifact：{plan.artifact.title}</button></> : null}
          </p>
          <p className="ct-meta">已有成果：{t.evidence.length ? t.evidence.join('；') : '未记录成果'}</p>
          <p className="ct-meta">
            {[t.workers.map(handle).join('、'), t.status === 'completed' ? '' : nextActionText(t.nextAction),
              t.unmetDependencies.length ? '等待 ' + t.unmetDependencies.join('、') : ''].filter(Boolean).join(' · ')}
          </p>
          {t.status === 'completed' ? (
            <p className="ct-meta">
              结案归属：{t.contributions.length
                ? t.contributions.map(c => `${c.actor} ${c.action}${c.count > 1 ? ' ×' + c.count : ''}（${CONTRIBUTION_STATE[c.state] ?? c.state}）`).join('；')
                : '未记录'}
            </p>
          ) : null}
          {ask ? (
            <button type="button" className="ct-link" onClick={() => go({ tab: 'chat', focus: ask.id })}>
              打开待决策：{ask.question}
            </button>
          ) : null}
          <p className="ct-meta">{t.id} · 更新于 {formatTime(t.updated)}</p>
        </div>
        <span className="ct-meta">{goalStateText(t) || STATUS[t.status][1]}</span>
      </div>
    );
  };
  const section = (title: string, list: TodoDto[], empty?: string) => list.length || empty ? (
    <>
      <h2 className="ct-h2">{title}</h2>
      {list.length ? list.map(row) : <p className="ct-meta">{empty}</p>}
    </>
  ) : null;
  return (
    <section className="ct-scroll ct-progress" aria-label="进度时间轴">
      <div className="ct-goal">
        <span>目标</span>
        <b>{state.thread.goal || '未记录目标'}</b>
        <small>{state.thread.goal ? '来源：Thread 交接摘要' : '没有目标时不推断计划'}</small>
      </div>
      <p className="ct-meta">工作状态：<b>{workStatusText(state.thread.workStatus)}</b> · 依据 Todo、实际 Agent 观察、待决策与等待记录</p>
      {state.thread.stalled.length ? (
        <p className="ct-warn-text">
          长时间未推进：{state.thread.stalled.map(x => `${x.todoId}（${stalledText(x)}）`).join('；')}
        </p>
      ) : null}
      <h2 className="ct-h2">整体规划</h2>
      {phases.length ? (
        <div className="ct-phases">
          {phases.map(p => (
            <div key={p.id} className="ct-phase" data-status={p.status}>
              <span className="ct-step-dot" aria-hidden>{PHASE_STATUS[p.status]?.[0] ?? '○'}</span>
              <div>
                <b>{p.title}</b>
                <p className="ct-meta">验收：{p.acceptance || '未记录'}</p>
                {p.evidence.length ? <p className="ct-meta">证据：{p.evidence.join('；')}</p> : null}
              </div>
              <span className="ct-meta">{PHASE_STATUS[p.status]?.[1] ?? p.status}</span>
            </div>
          ))}
        </div>
      ) : <p className="ct-meta">尚未记录计划。Chief 记录阶段后才会显示；没有虚构阶段。</p>}
      {pipeline ? (
        <section className="ct-pipeline-observation" data-pipeline={pipeline.id} aria-label="Pipeline 当前证据">
          <h2 className="ct-h2">Pipeline 当前证据</h2>
          <p className="ct-meta">当前阶段：<b>{currentPipelineStage?.title ?? '未开始'}</b> · {currentPipelineStage?.status ?? 'pending'}</p>
          {pipeline.checking ? <p className="ct-meta" role="status">{checkingText(pipeline.checking)}：<code>{pipeline.checking.command}</code></p> : null}
          {pipeline.observed?.blockedReason ? <p className="ct-warn-text">阻塞原因：{pipeline.observed.blockedReason}</p> : null}
          {pipeline.candidateIdentity ? (
            <p className="ct-meta">候选：<code>{pipeline.candidateIdentity.candidate ?? '未封存'}</code> · {pipeline.candidateIdentity.sealed ? '已封存' : '未封存'}</p>
          ) : null}
          {pipeline.workerObservation ? (
            <p className="ct-meta">Worker：{pipeline.workerObservation.runtime} · {pipeline.workerObservation.state} · {pipeline.workerObservation.dispatch}</p>
          ) : null}
          {pipeline.localReview ? (
            <p className="ct-meta">本地 Review：<code>{pipeline.localReview.candidate}</code> · 证据 {pipeline.localReview.artifact}</p>
          ) : null}
          {currentPipelineStage?.receipt ? (
            <p className="ct-meta">阶段回执：{currentPipelineStage.receipt.source} · <code>{currentPipelineStage.receipt.ref}</code></p>
          ) : null}
        </section>
      ) : null}
      <h2 className="ct-h2">工作项（Todo）</h2>
      {steps.length ? (
        <>
          {section('当前里程碑', current, '没有进行中的步骤')}
          {section('阻塞与待决策', blocked)}
          {section('后续里程碑', pending)}
          {section('已完成', completed)}
          {section('已取消', cancelled)}
        </>
      ) : <p className="ct-meta">还没有步骤。Chief 交办 Todo 后会出现在这里。</p>}
    </section>
  );
}
