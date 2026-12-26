import { LaunchFacts } from './LaunchFacts.tsx';
import { AlertCircle, ExternalLink, History, LocateFixed, LogOut, Monitor, Users, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { errorCode } from '../../api/error.ts';
import type { AgentDto, ApiErrorCode, DeliveryReviewDto, MessageDto, NativeSnapshotDto, TodoDto } from '../../api/types.ts';
import { ERROR_TEXT, formatClock, label } from '../../components/ui.tsx';
import { useChief } from '../../module/context.ts';
import { nextActionText, recordText, summaryText } from '../../components/coreText.ts';
import { reviewState } from '../delivery/Delivery.tsx';

const initials = (handle: string) => handle.replace(/[^A-Za-z0-9]/g, '').slice(0, 2).toUpperCase() || 'AG';
const WORK_STATUS: Record<string, string> = {
  pending: '待开始', active: '进行中', reviewing: '待复核', accepted: '已通过', blocked: '受阻',
};

// The right rail is four collapsible blocks. Ask actions live only in the Chat; every button here locates or explains.
export function Agents({ wide = true }: { wide?: boolean }) {
  const { state, route, go, snapshot } = useChief();
  const [native, setNative] = useState<AgentDto | null>(null);
  const { agents, asks, counts } = state.thread;
  const pending = agents.filter(a => a.group === 'pending');
  const active = agents.filter(a => a.group === 'pending' || a.group === 'active');
  const retiring = agents.filter(a => a.group === 'retiring');
  const ended = agents.filter(a => a.group === 'ended');
  const selected = agents.find(a => a.id === route.agent) ?? pending[0] ?? active[0] ?? agents[0] ?? null;
  const question = (id: string) => asks.find(a => a.id === id)?.question ?? '';
  // The Chief's first offered option tells whether this is an approval or a review; no invented category.
  const pendingLabel = (agent: AgentDto) => {
    const first = agent.asks.flatMap(id => asks.find(a => a.id === id)?.options ?? [])[0];
    if (!first) return '待你处理';
    if (/复核|退回|修改/.test(first)) return '待复核';
    if (/批准|通过|授权/.test(first)) return '待批准';
    return '待你处理';
  };
  const focus = (agent: AgentDto, ask: string | null = agent.asks[0] ?? null) =>
    go({ agent: agent.id, focus: ask, tab: 'chat', agentsOpen: wide });
  // The default selection is routed like a click, so its timeline loads in the same snapshot cycle.
  useEffect(() => { if (!route.agent && selected) go({ agent: selected.id }); }, [route.agent, selected?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <aside className="ct-agents" id="ct-agents" aria-label="Agents">
      {!wide ? (
        <header className="ct-agents-head">
          <h2 className="ct-h2">Agents</h2>
          <button type="button" className="ct-icon-button" aria-label="关闭 Agents" onClick={() => go({ agentsOpen: false })}><X size={16} aria-hidden /></button>
        </header>
      ) : null}

      <details className="ct-panel" id="ct-pending" open>
        <summary>
          <span className="ct-panel-title"><AlertCircle size={15} aria-hidden />待处理 Agent</span>
          <span className="ct-panel-count ct-pending">{counts.pending}</span>
        </summary>
        {pending.length ? pending.map(a => (
          <div key={a.id} className="ct-pending-agent" data-selected={a.id === selected?.id || undefined}>
            <div className="ct-agent-head">
              <span className="ct-avatar" aria-hidden>{initials(a.handle)}</span>
              <span className="ct-grow ct-agent-id">
                <b>{a.handle}</b><span className="ct-runtime">{a.runtime}</span>
              </span>
              <span className="ct-tag" data-tone="warn">{pendingLabel(a)}</span>
            </div>
            <p className="ct-agent-brief">{a.currentWorkItem?.title || a.conclusion || nextActionText(a.nextAction) || '等待你的答复'}</p>
            {a.nextStep ? <p className="ct-meta">下一步：{a.nextStep}</p> : null}
            {a.asks.length > 1 ? (
              <ul className="ct-ask-links">
                {a.asks.map(id => <li key={id}><button type="button" className="ct-link" onClick={() => focus(a, id)}>{question(id)}</button></li>)}
              </ul>
            ) : null}
            <div className="ct-agent-actions">
              <button type="button" className="ct-button" onClick={() => go({ agent: a.id })}>查看详情</button>
              <button type="button" className="ct-button ct-primary ct-locate" onClick={() => focus(a)}>
                <LocateFixed size={14} aria-hidden /> 定位到主对话
              </button>
            </div>
          </div>
        )) : <p className="ct-meta ct-panel-empty">没有待处理 Agent。</p>}
      </details>

      <details className="ct-panel" open>
        <summary>
          <span className="ct-panel-title"><Users size={15} aria-hidden />活跃 Agent</span>
          <span className="ct-panel-count">{counts.active}</span>
        </summary>
        {active.length ? active.map(a => (
          <button key={a.id} type="button" className="ct-agent-row" data-selected={a.id === selected?.id || undefined} onClick={() => go({ agent: a.id })}>
            <span className="ct-avatar" aria-hidden>{initials(a.handle)}</span>
            <span className="ct-grow">
              <span className="ct-agent-id"><b>{a.handle}</b><span className="ct-runtime">{a.runtime}</span>
                {a.address ? <span className="ct-handle">{a.address}</span> : null}</span>
              <span className="ct-agent-brief">{a.conclusion || nextActionText(a.nextAction)}</span>
            </span>
            <span className="ct-tag" data-tone={a.group === 'pending' ? 'warn' : 'neutral'}>{a.group === 'pending' ? '待处理' : '活跃'}</span>
          </button>
        )) : <p className="ct-meta ct-panel-empty">暂无 Agent。Chief 需要时会组织 Agent。</p>}
      </details>

      <details className="ct-panel" open>
        <summary>
          <span className="ct-panel-title"><History size={15} aria-hidden />选中 Agent</span>
        </summary>
        {agents.length ? (
          <select className="ct-agent-select" aria-label="选择 Agent" value={selected?.id ?? ''} onChange={e => go({ agent: e.target.value })}>
            {agents.map(a => <option key={a.id} value={a.id}>{a.handle} · {a.runtime}{a.address ? ` · ${a.address}` : ''} · {a.group === 'pending' ? '待处理' : a.group === 'active' ? '活跃' : a.group === 'retiring' ? '待退出' : '已结束'}</option>)}
          </select>
        ) : <p className="ct-meta ct-panel-empty">暂无 Agent。</p>}
        {selected ? (
          <>
            <AgentFacts agent={selected} events={snapshot?.agent && !('error' in snapshot.agent) ? snapshot.agent.data.events : []}
              review={agentReview(state.todos, selected)} onNative={() => setNative(selected)} />
            {!snapshot?.agent ? <p className="ct-meta ct-panel-empty">正在读取…</p>
              : 'error' in snapshot.agent ? <p className="ct-error">{ERROR_TEXT[snapshot.agent.error]}</p>
              : <Timeline events={snapshot.agent.data.events} asks={new Set(asks.map(a => a.id))} />}
          </>
        ) : null}
      </details>

      <details className="ct-panel">
        <summary>
          <span className="ct-panel-title"><LogOut size={15} aria-hidden />待退出</span>
          <span className="ct-panel-count">{counts.retiring}</span>
        </summary>
        {retiring.length ? retiring.map(a => (
          <button key={a.id} type="button" className="ct-agent-row" onClick={() => go({ agent: a.id })}>
            <b>{a.handle}</b><span className="ct-grow" /><span className="ct-meta">{a.conclusion || '退出中'}</span>
          </button>
        )) : <p className="ct-meta ct-panel-empty">没有待退出 Agent。</p>}
        {ended.length ? (
          <details className="ct-ended">
            <summary>已结束 {ended.length}</summary>
            {ended.map(a => (
              <button key={a.id + a.updated} type="button" className="ct-agent-row" onClick={() => go({ agent: a.id })}>
                <b>{a.handle}</b><span className="ct-grow" /><span className="ct-meta">{a.conclusion || '已结束'}</span>
              </button>
            ))}
          </details>
        ) : null}
      </details>
      {native ? <NativeViewer agent={native} onClose={() => setNative(null)} /> : null}
    </aside>
  );
}

// A review of this Agent's own Todo is independent verification of its work.
// A review the Agent wrote for another Todo is its own review, not verification
// of its work; keep that fact and the reviewed Todo explicit.
type AgentReview = { review: DeliveryReviewDto; todoId: string; own: boolean };
function agentReview(todos: TodoDto[], agent: AgentDto): AgentReview | null {
  const own = agent.todoId ? todos.find(t => t.id === agent.todoId) : undefined;
  if (own?.latestReview) return { review: own.latestReview, todoId: own.id, own: true };
  const authored = todos.flatMap(t => t.latestReview ? [{ todoId: t.id, review: t.latestReview }] : [])
    .filter(r => r.review.reviewer === agent.id)
    .sort((a, b) => Number(b.review.current) - Number(a.review.current) || b.review.updated - a.review.updated);
  return authored[0] ? { ...authored[0], own: false } : null;
}

function AgentFacts({ agent, events, review, onNative }: {
  agent: AgentDto; events: MessageDto[]; review: AgentReview | null; onNative: () => void;
}) {
  const { state, go } = useChief();
  const ownReview = review?.own ? review : null;
  const authored = review && !review.own ? review : null;
  const verification = ownReview ? reviewState(ownReview.review) : { text: '未独立验证', tone: 'muted' };
  const authoredState = reviewState(authored?.review ?? null);
  const self = [...events].reverse().find(e => e.kind === 'worker_post');
  const interrupted = agent.routeState !== 'bound' ? '已断开'
    : ['unavailable', 'error', 'identity_changed'].includes(agent.nativeStatus) ? label(agent.nativeStatus) : '无';
  const cells: [string, string, string][] = [
    ['连接', agent.routeState === 'bound' ? '已连接' : '已断开', agent.routeState === 'bound' ? 'ok' : 'warn'],
    ['中断', interrupted, interrupted === '无' ? 'muted' : 'warn'],
    ['切换', agent.nativeStatus === 'identity_changed' ? '等待重新关联' : '无', agent.nativeStatus === 'identity_changed' ? 'warn' : 'muted'],
    ['退出', agent.group === 'retiring' ? '退出中' : agent.group === 'ended' ? '已退出' : '在岗',
      agent.group === 'retiring' || agent.group === 'ended' ? 'warn' : 'ok'],
  ];
  return (
    <div className="ct-agent-facts">
      <dl>
        <dt>运行</dt><dd>{agent.runtime} · {label(agent.nativeStatus)} · {agent.routeState === 'bound' ? '已连接' : '已断开'}</dd>
        <LaunchFacts launch={agent.launch}/>
        <dt>当前工作</dt><dd>{agent.goal || '未记录'}</dd>
        <dt>当前项</dt><dd>{agent.currentWorkItem ? agent.currentWorkItem.title : '尚未记录当前项'}</dd>
        <dt>事项状态</dt><dd>{agent.conclusion || '未记录'}</dd>
        <dt>下一步</dt><dd>{agent.nextStep || nextActionText(agent.nextAction) || '未记录'}</dd>
        <dt>Agent Todo List</dt>
        <dd>
          {agent.checklist.length ? (
            <ul className="ct-checklist">
              {agent.checklist.map(i => (
                <li key={i.id} data-status={i.status}>
                  <span className="ct-chip">{WORK_STATUS[i.status] ?? i.status}</span>{i.title}
                  {i.nextStep ? <small className="ct-meta"> · {i.nextStep}</small> : null}
                </li>
              ))}
            </ul>
          ) : '尚未记录工作清单'}
        </dd>
        <dt>Agent 自报</dt><dd>{self ? `${summaryText(recordText(self))} · ${formatClock(self.created)} · 未独立验证` : '未记录自报'}</dd>
        <dt>记录的证据</dt><dd>{agent.evidence.length ? `${agent.evidence.join('；')} · 未独立验证` : '未记录'}</dd>
        <dt>独立验证</dt><dd><span className="ct-chip" data-tone={verification.tone}>{verification.text}</span>{ownReview?.review.reviewerHandle ? ` · ${ownReview.review.reviewerHandle}` : ownReview ? '' : ' · 下一步：安排独立复审'}</dd>
        {authored ? <><dt>本人审核</dt><dd><span className="ct-chip" data-tone={authoredState.tone}>{authoredState.text}</span>{` · 针对 ${authored.todoId}`}</dd></> : null}
        <dt>Chief 判断</dt><dd>{state.thread.chiefConclusion ? `${state.thread.chiefConclusion} · 本 Thread 最近结算` : '未记录'}</dd>
      </dl>
      <div className="ct-agent-state" aria-label="Agent 状态转换">
        {cells.map(([name, value, tone]) => <span key={name} data-tone={tone}><small>{name}</small>{value}</span>)}
      </div>
      <div className="ct-agent-actions">
        <button type="button" className="ct-button" onClick={onNative}><Monitor size={14} aria-hidden /> 查看原生显示（只读）</button>
        <button type="button" className="ct-button ct-primary" onClick={() => go({ focus: agent.asks[0] ?? null, tab: 'chat' })}>
          <LocateFixed size={14} aria-hidden /> 定位到主对话
        </button>
      </div>
    </div>
  );
}

const NATIVE_ERROR: Partial<Record<ApiErrorCode, string>> = {
  ended: '原生终端会话已结束，不能再观察。',
  identity_changed: '原生终端身份已变化，观察已中断；请重新关联后再试。',
  not_found: 'Agent 已切换或终端已不可用。',
  conflict: 'Agent 当前没有绑定的原生终端，已断开。',
  unavailable: '原生终端暂时不可达。',
};

function nativeState(s: NativeSnapshotDto): { text: string; tone: string } {
  if (s.routeState !== 'bound') return { text: '已断开 · 只读', tone: 'warn' };
  if (['unavailable', 'error', 'identity_changed'].includes(s.nativeStatus)) return { text: `已中断 · ${label(s.nativeStatus)}`, tone: 'bad' };
  if (s.nativeStatus === 'ended') return { text: '已结束 · 只读', tone: 'warn' };
  return { text: `已连接 · ${label(s.nativeStatus)}${s.truncated ? ' · 内容截断' : ''}`, tone: 'ok' };
}

// Read-only observation of the bound native terminal. One read per open/retry; no polling, no input surface.
function NativeViewer({ agent, onClose }: { agent: AgentDto; onClose: () => void }) {
  const { api } = useChief();
  const [snap, setSnap] = useState<NativeSnapshotDto | null>(null);
  const [failure, setFailure] = useState<{ code: ApiErrorCode; message: string } | null>(null);
  const [attempt, setAttempt] = useState(0);
  const close = useRef<HTMLButtonElement>(null);
  const restore = useRef<HTMLElement | null>(null);
  useEffect(() => {
    restore.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    close.current?.focus();
    return () => restore.current?.focus();
  }, []);
  useEffect(() => {
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    addEventListener('keydown', key);
    return () => removeEventListener('keydown', key);
  }, [onClose]);
  useEffect(() => {
    let live = true;
    const abort = new AbortController();
    setSnap(null);
    setFailure(null);
    api.getNative(agent.id, abort.signal).then(d => { if (live) setSnap(d); },
      e => { if (live && !abort.signal.aborted) setFailure({ code: errorCode(e), message: e instanceof Error ? e.message : String(e) }); });
    return () => { live = false; abort.abort(); };
  }, [api, agent.id, attempt]);
  const state = snap ? nativeState(snap) : null;
  return (
    <div className="ct-modal" role="dialog" aria-modal="true" aria-label={`${agent.handle} 原生显示`}
      onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
      <section className="ct-modal-panel">
        <header className="ct-modal-head">
          <b>{agent.handle} · 原生显示</b>
          {state ? <span className="ct-chip" data-tone={state.tone}>{state.text}</span> : <span className="ct-chip">只读</span>}
          <span className="ct-grow" />
          <button ref={close} type="button" className="ct-icon-button" aria-label="关闭原生显示" onClick={onClose}><X size={16} aria-hidden /></button>
        </header>
        {failure ? (
          <div className="ct-modal-body">
            <p className="ct-error" role="alert">{NATIVE_ERROR[failure.code] ?? ERROR_TEXT[failure.code]}<span className="ct-meta">（{failure.message}）</span></p>
            <button type="button" className="ct-button" onClick={() => setAttempt(n => n + 1)}>重新读取</button>
          </div>
        ) : !snap ? (
          <p className="ct-meta ct-modal-body">正在连接原生终端…</p>
        ) : (
          <div className="ct-modal-body">
            <p className="ct-meta">只读观察：不能输入、发送或按键。读取于 {formatClock(snap.observedAt)}。</p>
            <pre className="ct-native-screen" tabIndex={0}>{snap.text || '（屏幕为空）'}</pre>
            {snap.truncated ? <p className="ct-meta">只显示最近 12000 个字符；完整屏幕可能更长。</p> : null}
            <button type="button" className="ct-button" onClick={() => setAttempt(n => n + 1)}>重新读取</button>
          </div>
        )}
      </section>
    </div>
  );
}

function title(e: MessageDto): string {
  if (e.id.startsWith('outbox:decision:')) return 'Chief · 提出决定';
  if (e.id.startsWith('outbox:answer:')) return '你 · 答复';
  if (e.kind === 'dispatch') return (e.speaker === 'Human' ? '你' : 'Chief') + ' → Agent';
  if (e.kind === 'worker_post') return 'Agent · 回报';
  if (e.kind === 'native_reply') return 'Agent · 原生回复';
  if (e.id.startsWith('joined:')) return 'Chief · 绑定 Agent';
  return 'Chief · 管理记录';
}

function eventUrls(body: string): string[] {
  const matches = body.match(/https?:\/\/[^\s)\]"'<>]+/g) ?? [];
  return [...new Set(matches)].slice(0, 2).map(url => url.replace(/[.,;]+$/, ''));
}

function Timeline({ events, asks }: { events: MessageDto[]; asks: Set<string> }) {
  const { go } = useChief();
  const visible = events.filter(e => e.kind !== 'native_input' && e.kind !== 'terminal_output').sort((a, b) => a.created - b.created);
  if (!visible.length) return <p className="ct-meta ct-panel-empty">还没有记录。</p>;
  return (
    <ol className="ct-timeline">
      {visible.map(e => {
        const decision = e.id.startsWith('outbox:decision:') ? e.id.slice(16) : e.id.startsWith('outbox:answer:') ? e.id.slice(14) : null;
        const urls = eventUrls(e.body);
        return (
          <li key={e.id} className="ct-event" data-open={decision && asks.has(decision) || undefined}>
            <div className="ct-event-main">
              <time className="ct-event-time">{formatClock(e.created)}</time>
              <div className="ct-event-body">
                <strong>{title(e)}</strong>
                <p className="ct-event-brief" title={recordText(e)}>{summaryText(recordText(e))}</p>
                {decision || urls.length ? (
                  <div className="ct-event-links">
                    {decision ? <button type="button" className="ct-link" onClick={() => go({ focus: decision, tab: 'chat' })}>查看原始决策 ›</button> : null}
                    {urls.map((url, i) => (
                      <a key={url} className="ct-event-link" href={url} target="_blank" rel="noreferrer noopener">
                        <ExternalLink size={12} aria-hidden /> 证据 {i + 1}
                      </a>
                    ))}
                  </div>
                ) : null}
                <details className="ct-event-raw">
                  <summary>技术详情</summary>
                  <pre className="ct-raw">{e.body}</pre>
                </details>
              </div>
            </div>
          </li>
        );
      })}
    </ol>
  );
}
