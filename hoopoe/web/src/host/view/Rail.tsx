import { useState, type ReactNode } from 'react';
import { Mark } from '../../components/Mark.tsx';
import type { RailModel } from '../model/rail.ts';

/** Records first, then what was running when Core was read. The two never share a section. */
export function Rail({ model, supervision, shownAgent, onAgent, agentDetail, onStages, children }: {
  model: RailModel; supervision: ReactNode; shownAgent: string | null; onAgent: (id: string) => void;
  agentDetail: (id: string) => ReactNode; onStages: (() => void) | null; children: ReactNode;
}) {
  const [tab, setTab] = useState<'overview' | 'goal'>('overview');
  const { steps, agents, goals } = model;
  const shown = goals.length ? tab : 'overview';
  return <div className="peer-rail">
    {goals.length > 0 && <div className="peer-rail-tabs" role="tablist" aria-label="任务详情内容">
      {([['overview', '概览'], ['goal', '目标']] as const).map(([id, name]) => <button type="button" role="tab" key={id} aria-selected={shown === id} onClick={() => setTab(id)}>{name}</button>)}</div>}
    <div className="peer-rail-scroll">
      {shown === 'goal' ? goals.map(g => <section key={g.id} aria-label={`目标 ${g.title}`}>
        <h2><span>{g.title}</span><small>第 {g.revision} 版</small></h2>
        <ul className="peer-rail-criteria">{g.criteria.map(c => <li key={c.id}><Mark kind={c.state} label={{ ok: '通过', no: '未通过', todo: '未验证' }[c.state]}/><span>{c.text}{c.why && <small>{c.why}</small>}</span></li>)}</ul>
      </section>) : <>
        <section className="peer-rail-pipeline" aria-label="Pipeline 进度">
          <h2>Pipeline {steps.length > 0 && <small>{model.done} / {steps.length}</small>}</h2>
          {!steps.length && <p className="peer-muted">还没有 Pipeline。</p>}
          <ol>{steps.map(p => <li key={p.id} data-state={p.state} aria-current={p.now ? 'step' : undefined} data-next={p.next || undefined}>
            <Mark kind={p.mark}/><div><b>{p.title}</b><small>{p.label}</small></div>
            {p.at && <small>{p.at}</small>}
            {p.acceptance && <p>{p.acceptance}</p>}
            {p.blocked && <p className="peer-rail-blocked">{p.blocked}</p>}
          </li>)}</ol>
          {onStages && <button type="button" className="peer-plain peer-rail-more" aria-haspopup="dialog" onClick={onStages}>阶段与证据 ↗</button>}
        </section>
        <section className="peer-rail-agents" aria-label="Agent 状态" data-stale={model.stale || undefined}>
          <h2>Agent <small title="执行状态来自最近一次读取，不代表验收结果">{model.reading}</small></h2>
          {!agents.length && <p className="peer-muted">当前没有执行中的 Agent。</p>}
          {agents.map(a => {
            const face = <><span><i className="peer-nav-dot" data-turn={a.turn} aria-hidden="true"/><b>{a.name}</b>{a.address && <code>{a.address}</code>}<small>{a.label}</small></span>
              {a.task && <small>{a.task}</small>}
              {a.note && <span className="peer-agent-note">{a.note}</span>}
              {a.at && <small>{a.at}</small>}</>;
            return <div className="peer-rail-agent" key={a.id ?? 'worker'} data-turn={a.turn}>
              {a.id ? <button type="button" className="peer-agent-head" aria-expanded={shownAgent === a.id} onClick={() => onAgent(a.id!)}>{face}</button> : <div className="peer-agent-head">{face}</div>}
              {a.id && shownAgent === a.id && agentDetail(a.id)}
            </div>;
          })}
          {supervision}
        </section>
        {children}
      </>}
    </div>
  </div>;
}
