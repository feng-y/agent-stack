import { useEffect, useState } from 'react';
import type { ManagementActionDto, ManagementFactDto, MessageDto } from '../../api/types.ts';
import { CopyButton, formatTime, label } from '../../components/ui.tsx';
import { useChief } from '../../module/context.ts';
import { managementRows } from '../chat/provenance.ts';

// Raw runtime evidence stays available, but never in the main Chat. Each record is expandable and copyable.
function heading(m: MessageDto): string {
  if (m.kind === 'native_input') return '原生输入';
  if (m.kind === 'terminal_output') return '终端输出';
  if (m.kind === 'dispatch') return `${m.speaker === 'Human' ? '你' : 'Chief'} → Agent`;
  if (m.kind === 'worker_post') return 'Agent 回报';
  if (m.kind === 'native_reply') return 'Chief 原生回复';
  if (m.id.startsWith('joined:')) return '绑定 Agent';
  if (m.id.startsWith('outbox:wake:')) return 'Chief 回执';
  return '管理记录';
}

const ACTION: Record<string, string> = {
  dispatch: '派发 / 跟进', ci_feedback: 'CI 失败反馈', launch: '启动 Agent', merge: '合入验收', retire: '退出 Agent',
  review: '独立评审', decision: '决策', binding: '绑定 Agent',
};
const ACTION_STATE: Record<string, string> = {
  prepared: '待发送', unknown: '待核对', passed: '已通过', failed: '未通过', invalidated: '已失效',
  bound: '已绑定', open: '待处理', decision: '已提出',
  'decision.answered': '已答复', 'decision.superseded': '已失效',
};
const FACT_KIND: Record<string, string> = { supervision: '监督推进', milestone: '阶段成果' };

function actionState(a: ManagementActionDto): string {
  return ACTION_STATE[a.state] ?? label(a.state);
}

// Filters and the expanded row survive tab switches, leaving the Thread and browser back.
const viewKey = (profile: string) => `chief-time.management.${profile}`;
function recall(profile: string): { kind: string; agent: string; open: string | null } | null {
  try {
    const value = JSON.parse(sessionStorage.getItem(viewKey(profile)) ?? 'null');
    return value && typeof value === 'object' ? value : null;
  } catch { return null; }
}

export function Management() {
  const { state, go } = useChief();
  const [raw, setRaw] = useState(false);
  const remembered = recall(state.served.profileId);
  const [factKind, setFactKind] = useState(remembered?.kind ?? 'all');
  const [agent, setAgent] = useState(remembered?.agent ?? 'all');
  const [openFact, setOpenFact] = useState<string | null>(remembered?.open ?? null);
  useEffect(() => {
    try { sessionStorage.setItem(viewKey(state.served.profileId), JSON.stringify({ kind: factKind, agent, open: openFact })); }
    catch { /* private mode: the view still works, it just forgets */ }
  }, [state.served.profileId, factKind, agent, openFact]);
  const actions = state.management;
  const records = managementRows(state);
  const facts = state.thread.managementFacts;
  const shownFacts = facts.filter(f =>
    (factKind === 'all' || f.kind === factKind) &&
    (agent === 'all' || (f.agentId ?? 'thread') === agent));
  const handle = (id: string | null) => id
    ? state.thread.agents.find(a => a.id === id)?.handle ?? 'Agent'
    : 'Thread 级';
  return (
    <section className="ct-scroll ct-management" aria-label="管理记录">
      <div className="ct-management-head">
        <div>
          <h2 className="ct-h2">管理记录</h2>
          <p className="ct-meta">Chief → Agent 的派发、跟进、评审、验收与退出；监督推进与阶段成果按 Agent 和类型组合筛选。原始证据默认折叠在另一视图。</p>
        </div>
        <div className="ct-filter" role="group" aria-label="记录类型">
          <button type="button" aria-pressed={!raw} onClick={() => setRaw(false)}>管理动作</button>
          <button type="button" aria-pressed={raw} onClick={() => setRaw(true)}>原始证据</button>
        </div>
      </div>
      {!raw ? (
        <>
          {facts.length ? (
            <div className="ct-filter ct-mgmt-filters" role="group" aria-label="管理记录筛选">
              <select aria-label="按 Agent 筛选" value={agent} onChange={e => setAgent(e.target.value)}>
                <option value="all">全部 Agent</option>
                <option value="thread">Thread 级</option>
                {[...new Map(facts.filter(f => f.agentId).map(f => [f.agentId!, handle(f.agentId)])).entries()]
                  .map(([id, name]) => <option key={id} value={id}>{name}</option>)}
              </select>
              <button type="button" aria-pressed={factKind === 'all'} onClick={() => setFactKind('all')}>全部类型</button>
              <button type="button" aria-pressed={factKind === 'supervision'} onClick={() => setFactKind('supervision')}>监督推进</button>
              <button type="button" aria-pressed={factKind === 'milestone'} onClick={() => setFactKind('milestone')}>阶段成果</button>
            </div>
          ) : null}
          {facts.length ? (
            <>
              <p className="ct-meta">{shownFacts.length} 条监督记录</p>
              {!shownFacts.length ? <p className="ct-meta">当前组合没有记录。无实质变化的检查不生成记录。</p> : null}
              {shownFacts.map(f => <FactRow key={f.id} fact={f} handle={handle(f.agentId)} go={go}
                open={openFact === f.id} onToggle={next => setOpenFact(next ? f.id : null)} />)}
            </>
          ) : <p className="ct-meta">还没有监督推进或阶段成果。</p>}
          <p className="ct-meta">{actions.length} 条管理动作</p>
          {!actions.length ? <p className="ct-meta">还没有可归类的管理动作。未识别的旧记录只在「原始证据」中显示。</p> : null}
          {actions.map(a => (
            <details className="ct-record ct-action" data-kind={a.kind} key={a.id}>
              <summary>
                <span className="ct-tag" data-tone="neutral">{ACTION[a.kind] ?? a.kind}</span>
                <span className="ct-record-brief">{a.actor} → {a.target || a.workerId || a.todoId || 'Thread'}</span>
                <span className="ct-chip" data-tone={a.state === 'unknown' ? 'warn' : undefined}>{actionState(a)}</span>
                <time className="ct-meta">{formatTime(a.created)}</time>
              </summary>
              <div className="ct-record-meta">
                {a.todoId ? <span>{a.todoId}</span> : null}
                <span>效果：{a.effect || '未确认'}</span>
                {a.decisionId ? <button type="button" className="ct-link" onClick={() => go({ tab: 'chat', focus: a.decisionId })}>查看决策 ›</button> : null}
                <span className="ct-grow" />
                {a.body ? <CopyButton text={a.body} label="复制管理动作" /> : null}
              </div>
              <pre className="ct-raw">{a.body || '未记录正文'}</pre>
            </details>
          ))}
        </>
      ) : (
        <>
          <p className="ct-meta">{records.length} 条原始记录 · 原样保留，不进入主对话</p>
          {!records.length ? <p className="ct-meta">还没有原始记录。</p> : null}
          {records.map(m => (
            <details className="ct-record" data-kind={m.kind} key={m.id}>
              <summary>
                <span className="ct-tag" data-tone="neutral">{heading(m)}</span>
                <span className="ct-record-brief">{m.body.split('\n')[0] || m.id}</span>
                <time className="ct-meta">{formatTime(m.created)}</time>
              </summary>
              <div className="ct-record-meta">
                <span>{m.kind}</span>
                <span>{m.speaker}{m.displayName ? ` · ${m.displayName}` : ''}</span>
                {m.todoId ? <span>{m.todoId}</span> : null}
                {m.state ? <span>{label(m.state)}</span> : null}
                {m.source ? <span>来源 {m.source}</span> : null}
                <span className="ct-grow" />
                <CopyButton text={m.body} label="复制原始记录" />
              </div>
              <pre className="ct-raw">{m.body}</pre>
            </details>
          ))}
        </>
      )}
    </section>
  );
}

// A short user-facing judgment, not an event log: reason, action and result stay together.
function FactRow({ fact, handle, go, open, onToggle }: {
  fact: ManagementFactDto; handle: string; open: boolean; onToggle: (open: boolean) => void;
  go: (patch: Partial<import('../../module/types.ts').ThreadRoute>) => void;
}) {
  const { state } = useChief();
  const body = [fact.reason, fact.action, fact.result, fact.nextStep].filter(Boolean).join('\n');
  const artifactName = (id: string) => state.thread.artifacts.find(a => a.id === id)?.title ?? id.slice(0, 8);
  return (
    <details className="ct-record ct-fact" data-kind={fact.kind} data-agent={fact.agentId ?? 'thread'}
      open={open} onToggle={e => onToggle(e.currentTarget.open)}>
      <summary>
        <span className="ct-tag" data-tone={fact.kind === 'milestone' ? 'ok' : 'neutral'}>{FACT_KIND[fact.kind] ?? fact.kind}</span>
        <span className="ct-record-brief">{fact.title} · {handle}</span>
        <time className="ct-meta">{formatTime(fact.at)}</time>
      </summary>
      <div className="ct-record-body">
        <dl className="ct-fact-facts">
          <dt>判断 / 原因</dt><dd>{fact.reason}</dd>
          <dt>动作</dt><dd>{fact.action}</dd>
          <dt>结果</dt><dd>{fact.result}</dd>
          <dt>下一步</dt><dd>{fact.nextStep || '未记录'}</dd>
        </dl>
        <div className="ct-record-meta">
          <CopyButton text={body} label="复制管理记录" />
        </div>
        {fact.refs.length ? (
          <div className="ct-record-meta">
            {fact.refs.map(ref => ref.kind === 'decision'
              ? <button key={ref.kind + ref.id} type="button" className="ct-link" onClick={() => go({ tab: 'chat', focus: ref.id })}>决策 {ref.label} ›</button>
              : ref.kind === 'artifact'
                ? ref.versionId
                  ? <button key={ref.kind + ref.id} type="button" className="ct-link"
                      onClick={() => go({ tab: 'artifacts', artifact: { id: ref.id, versionId: ref.versionId! }, artifactFrom: 'management' })}>
                      产物 {artifactName(ref.id)} · 打开当时版本 ›
                    </button>
                  : <span key={ref.kind + ref.id} className="ct-warn-text">产物 {artifactName(ref.id)} · 未记录版本（缺口）</span>
                : <span key={ref.kind + ref.id} className="ct-meta">{ref.kind} {ref.label}</span>)}
          </div>
        ) : null}
      </div>
      <pre className="ct-raw">{body}</pre>
    </details>
  );
}
