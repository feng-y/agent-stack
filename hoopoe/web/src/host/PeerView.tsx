
import { useEffect, useRef, useState } from 'react';
import { ArrowUp, Menu, Paperclip, Settings, Sparkles, X } from 'lucide-react';
import { peers } from '../api/http.ts';
import type { AgentDetailDto, StateDto, ThreadSummary } from '../api/types.ts';
import { Markdown } from '../components/Markdown.tsx';
import { ChatMessage } from '../features/chat/ChatMessage.tsx';
import { rows } from '../features/chat/provenance.ts';
import { formatClock, label } from '../components/ui.tsx';
import { workStatusText } from '../components/coreText.ts';
import { deliver, draftKey, newMessageId, pendingKey, readPending } from '../module/send.ts';
import type { DraftStore } from '../module/index.ts';

// Read-only observation keeps the last snapshot on disconnect. No automatic mutation retry.
function useRead<T>(load: (signal: AbortSignal) => Promise<T>, refresh = 0, interval = 8000) {
  const [data, setData] = useState<T>();
  const [down, setDown] = useState(false);
  useEffect(() => {
    const ctl = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const value = await load(ctl.signal);
        if (!ctl.signal.aborted) { setData(value); setDown(false); }
      } catch {
        if (!ctl.signal.aborted) setDown(true);
      }
      if (!ctl.signal.aborted) timer = setTimeout(poll, interval);
    }
    void poll();
    return () => { ctl.abort(); clearTimeout(timer); };
  }, [load, refresh, interval]);
  return { data, down };
}

function PeerHealth({ id }: { id: string }) {
  const [read] = useState(() => (signal: AbortSignal) => peers.status(id, signal));
  const { data, down } = useRead(read, 0, 15000);
  return <small>{down ? '暂不可用' : data ? `已连接 · v${data.version}` : '正在检查…'}</small>;
}

export function MachineSettings({ machine, onSelect }: { machine: string; onSelect: (id: string) => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [open, setOpen] = useState(false);
  function show() { dialog.current?.showModal(); setOpen(true); }
  return <>
    <button type="button" className="host-nav" onClick={show}><span className="host-nav-label"><Settings size={16} aria-hidden /> 设置 · 机器</span></button>
    <dialog ref={dialog} className="host-machines" onClose={() => setOpen(false)} aria-labelledby="machine-title">
      <div className="ct-row"><h2 className="ct-grow" id="machine-title">机器</h2>
        <button type="button" className="ct-icon-button" onClick={() => dialog.current?.close()} aria-label="关闭设置"><X size={16} /></button></div>
      {open && <MachineList machine={machine} onSelect={id => { dialog.current?.close(); onSelect(id); }} />}
    </dialog>
  </>;
}

function MachineList({ machine, onSelect }: { machine: string; onSelect: (id: string) => void }) {
  const [read] = useState(() => peers.list);
  const { data, down } = useRead(read);
  const list = data ?? [{ key: 'local', label: '本机', local: true }];
  return <>
    {down && <p role="status">本机 Core 未返回机器列表，仍可打开本机任务。</p>}
    {list.map(m => <button type="button" className="host-machine-row" key={m.key} onClick={() => onSelect(m.key)} aria-current={machine === m.key ? 'true' : undefined}>
      <b>{m.label}</b>{m.local ? <small>当前工作台</small> : <PeerHealth id={m.key} />}
    </button>)}
    <p className="host-small">机器使用本机 Core 的 SSH 配置。添加、改名和移除由本机 Core CLI 管理。</p>
  </>;
}


const DATE = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
const date = (value?: number | null) => value && Number.isFinite(value) ? DATE.format(value * 1000) : '';
const nativeId = (machine: string, address: string) => /^t[0-9a-z]+$/i.test(address) ? machine + '/' + address : address;
const phaseLabels: Record<string, string> = { pending: '未开始', active: '进行中', reviewing: '评审中', completed: '已完成', blocked: '阻塞' };

export function PeerView({ machine, goal, onOpen, onMachine, draftStore }: {
  machine: string; goal: string | null; onOpen: (goal: string | null) => void; onMachine: (machine: string) => void; draftStore: DraftStore;
}) {
  const [read] = useState(() => (signal: AbortSignal) => peers.goals(machine, signal));
  const { data, down } = useRead(read, 0, 15000);
  const [tab, setTab] = useState<'attention' | 'active' | 'history' | null>(null);
  const [mobile, showMobile] = useState(false);
  const tasks = (data ?? []).filter((t): t is Exclude<ThreadSummary, {unavailable: true}> => !t.unavailable);
  const history = tasks.filter(t => t.ended || t.workStatus === 'completed');
  const attention = tasks.filter(t => !history.includes(t) && (t.counts.asks > 0 || t.counts.pending > 0));
  const active = tasks.filter(t => !history.includes(t) && !attention.includes(t));
  const selected = goal ? tasks.find(t => t.thread === goal) : attention[0] ?? active[0] ?? history[0];
  const current = tab ?? (history.includes(selected!) ? 'history' : active.includes(selected!) ? 'active' : attention.length ? 'attention' : 'active');
  const visible = current === 'attention' ? attention : current === 'active' ? active : history;
  const selectedId = goal || selected?.thread;
  return <div data-chief-time="" className="ct-root peer-root">
    <header className="peer-topbar">
      <div className="peer-brand"><strong>H</strong> Hoopoe <span>工作台</span></div>
      <div className="peer-top-actions">
        <button type="button" className="peer-mobile-toggle" onClick={() => showMobile(!mobile)} aria-expanded={mobile}><Menu size={16} /> 任务</button>
        <span className="peer-machine" data-down={down || undefined}><i />{machine}{down ? ' · 暂不可用' : ''}</span>
        <MachineSettings machine={machine} onSelect={onMachine} />
      </div>
    </header>
    <section className="peer-tasks" data-mobile-open={mobile || undefined} aria-label="远端任务">
      <div className="peer-side-head"><h2>我的任务</h2><small>{tasks.length} 项</small></div>
      <div className="peer-filters" aria-label="任务分类">
        {([['attention','待我决定',attention.length],['active','进行中',active.length],['history','历史',history.length]] as const)
          .map(([id, name, count]) => <button type="button" key={id} aria-pressed={current === id} onClick={() => setTab(id)}>{name}{count ? <small>{count}</small> : null}</button>)}
      </div>
      <div className="peer-task-list">
        {down && <p role="status">列表暂不可用{data ? '，显示上次读取的结果' : ''}。</p>}
        {visible.map(t => <button type="button" className="peer-task" key={t.thread}
          aria-current={selectedId === t.thread ? 'true' : undefined} onClick={() => { onOpen(t.thread); showMobile(false); }}>
          <b>{t.title || t.goal || t.thread}</b><small>{t.project || machine} · {workStatusText(t.workStatus)}{t.counts.asks ? ` · ${t.counts.asks} 待决策` : ''}</small>
        </button>)}
        {!down && !visible.length && <p className="peer-muted">{data ? '暂无这一类任务' : '正在读取…'}</p>}
        {data?.some(t => t.unavailable) && <p className="peer-muted">{data.filter(t => t.unavailable).length} 个任务暂不可读</p>}
      </div>
    </section>
    {selectedId ? <PeerThread key={JSON.stringify([machine, selectedId])} machine={machine} goal={selectedId}
      title={selected?.title} deepLink={goal ? undefined : `?machine=${encodeURIComponent(machine)}&thread=${encodeURIComponent(selectedId)}`} draftStore={draftStore} /> :
      <main className="ct-main peer-empty"><h2>{data ? '没有可显示的任务' : '正在连接任务目录'}</h2><p>任务详情会显示当前阶段、对话、交付证据和执行 Agent。</p></main>}
  </div>;
}

function DeliveryEvidence({ state }: { state: StateDto }) {
  const { thread } = state;
  const review = state.todos.map(t => t.latestReview).find(r => r?.current);
  const artifacts = thread.artifacts;
  if (!review && !artifacts.length) return <p className="peer-evidence-empty">还没有关联交付证据。对话结论不视为已验收。</p>;
  const target = review?.target;
  const mr = target && /^[a-z0-9.-]+(?::[0-9]+)?$/i.test(target.host) && /^[\w.-]+(?:\/[\w.-]+)*$/.test(target.project)
    && !target.project.split('/').some(p => p === '..' || p === '.')
    ? `https://${target.host}/${target.project}/-/merge_requests/${target.mr}` : null;
  return <details className="peer-evidence"><summary>交付证据 <small>{artifacts.length} 份材料{review && ' · 有评审记录'}</small></summary>
    {review && <div className="peer-review">
      <b>独立评审 · {label(review.state)}{review.headSha ? ` · ${review.headSha.slice(0, 12)}` : ''}</b>
      {mr && <a href={mr} target="_blank" rel="noopener noreferrer">查看 MR</a>}
      {review.method && <div><strong>测试了什么</strong><Markdown text={review.method} /></div>}
      {review.result && <div><strong>测试结果</strong><Markdown text={review.result} /></div>}
      {review.omissions && <div><strong>未覆盖</strong><Markdown text={review.omissions} /></div>}
    </div>}
    {artifacts.length > 0 && <ul>{artifacts.map((a, i) => <li key={a.versionId || a.id || i}>
      {'url' in a && /^https?:\/\//i.test(a.url) ?
        <a href={a.url} target="_blank" rel="noopener noreferrer">{a.title || '查看证据'}</a> : <span>{a.title || '远端文件'}</span>}
      <small>{[a.category ? label(a.category) : '', a.state ? label(a.state) : '', 'path' in a ? a.path : ''].filter(Boolean).join(' · ')}</small>
    </li>)}</ul>}
  </details>;
}

function TaskSummary({ state, goal, deepLink }: { state: StateDto; goal: string; deepLink?: string }) {
  const { thread } = state;
  const phases = [...thread.phases].sort((a,b) => a.ordinal - b.ordinal);
  const current = state.todos.find(t => t.status === 'blocked') ?? state.todos.find(t => t.status === 'active' || t.status === 'reviewing');
  const next = thread.asks[0]?.question || current?.nextAction;
  const blocker = thread.stalled[0] ? `长时间未推进：${thread.stalled[0].goal}` : current?.status === 'blocked' ? (current.nextAction || '此步骤标记为阻塞，未记录原因') : null;
  return <div className="peer-summary-block" aria-label="任务状态总览">
    <p className="peer-breadcrumb">{thread.project || 'Hoopoe'} <span>/</span> 任务对话</p>
    <div className="peer-title-row"><h1>{thread.title || thread.goal || goal}</h1><span className="peer-status" data-state={thread.workStatus}>{thread.asks.length ? '待我决定' : workStatusText(thread.workStatus)}</span></div>
    <p className="ct-summary peer-meta">{deepLink ? <a href={deepLink}>{goal}</a> : goal}
      {date(thread.updated) && <span>最近记录 {date(thread.updated)} · 北京时间</span>}
      <span>{thread.progress.done}/{thread.progress.total} 已完成 · {thread.counts.active} Agent</span></p>
    <dl className="peer-metrics">
      <div><dt>接管时间</dt><dd>{date(thread.createdAt) || '未记录'}</dd></div>
      <div><dt>约定交付</dt><dd>{date(thread.deliveryDueAt) || '未记录'}</dd></div>
      <div><dt>实际交付</dt><dd>{date(thread.deliveredAt) || '未记录'}</dd></div>
    </dl>
    {phases.length ? <ol className="peer-phases">{phases.map(p => <li key={p.id} data-state={p.status}><b>{p.title}</b><small>{phaseLabels[p.status] || p.status}</small></li>)}</ol>
      : <p className="peer-muted">尚未记录流水线阶段{thread.progress.currentGoal ? ` · 当前：${thread.progress.currentGoal}` : ''}</p>}
    {blocker && <p className="peer-next"><b>阻塞</b> {blocker}</p>}
    <details className="peer-next peer-next-detail">
      <summary><b>下一步</b> <span>{next ? `${thread.asks.length ? '等你确认：' : ''}${next}` : '未记录'}</span></summary>
    </details>
  </div>;
}

function PeerThread({ machine, goal, title, deepLink, draftStore }: { machine: string; goal: string; title?: string; deepLink?: string; draftStore: DraftStore }) {
  const [read] = useState(() => (signal: AbortSignal) => peers.state(machine, goal, signal));
  const [refresh, reload] = useState(0);
  const { data: state, down } = useRead(read, refresh);
  const [agent, selectAgent] = useState<string>();
  const [drawer, showDrawer] = useState(false);
  const log = useRef<HTMLDivElement>(null);
  const items = state ? rows(state) : [];
  const last = items.at(-1)?.m.id;
  const atBottom = useRef(false);
  useEffect(() => { if (atBottom.current && log.current) log.current.scrollTop = log.current.scrollHeight; }, [last]);
  return <>
    <main className="ct-main peer-thread">
      {down && <p className="peer-offline" role="status">远端暂不可用{state ? '，下方为上次读取的状态' : ''}。<button className="ct-button" type="button" onClick={() => reload(x => x + 1)}>重试</button></p>}
      {state ? <>
        <div className="ct-chat">
          <div className="ct-scroll peer-log" ref={log} onScroll={() => {
            const el = log.current;
            if (el) atBottom.current = el.scrollHeight - el.clientHeight - el.scrollTop < 72;
          }}>
            <TaskSummary state={state} goal={goal} deepLink={deepLink} />
            <button type="button" className="peer-mobile-toggle peer-agent-toggle" onClick={() => showDrawer(!drawer)} aria-expanded={drawer}>执行 Agent · {state.thread.agents.length}</button>
            <section className="peer-conversation" aria-label="远端对话">
              {!items.length && <p className="peer-muted">暂无对话记录。</p>}
              {items.map(({ kind, m }) => <ChatMessage key={m.id} own={kind === 'user'} body={m.body}
                timestamp={new Date(m.created * 1000).toISOString()} clock={formatClock(m.created)}
                tags={kind === 'ask' ? <span className="ct-chip">决策记录</span> : kind === 'user' && m.state ? <span className="ct-chip">{label(m.state)}</span> : undefined} />)}
              <DeliveryEvidence state={state} />
            </section>
          </div>
          <PeerComposer key={state.served.profileId} state={state} machine={machine} goal={goal} store={draftStore} down={down} onSent={() => { atBottom.current = true; reload(x => x + 1); }} />
        </div>
      </> : <div className="peer-empty"><h2>{title || goal}</h2><p>{down ? '目前无法读取该任务。' : '正在读取任务…'}</p></div>}
    </main>
    <aside className="peer-agents" data-mobile-open={drawer || undefined} aria-label="远端 Agent 状态">
      <div className="peer-side-head"><h2>执行 Agent</h2><small>{state?.thread.agents.length ?? '—'}</small>
        <button type="button" className="peer-mobile-toggle" aria-label="关闭执行 Agent" onClick={() => showDrawer(false)}><X size={16} /></button></div>
      {state && !state.thread.agents.length && <p className="peer-muted">未记录 Agent</p>}
      {state?.thread.agents.map(a => <div className="peer-agent" key={a.id}>
        <button type="button" className="peer-agent-head" aria-expanded={agent === a.id} onClick={() => selectAgent(agent === a.id ? undefined : a.id)}>
          <code>{nativeId(machine, a.address) || a.handle}</code><small>{a.runtime || '未记录 Runtime'} · {label(a.nativeStatus)}</small>
          {date(a.updated) && <small>{date(a.updated)}</small>}</button>
        {agent === a.id && <PeerAgent key={a.id} machine={machine} goal={goal} agent={a.id} state={state} />}
      </div>)}
      <p className="peer-muted">Agent 已结束，不等于任务已验收。</p>
    </aside>
  </>;
}

function PeerAgent({ machine, goal, agent, state }: { machine: string; goal: string; agent: string; state: StateDto }) {
  const [read] = useState(() => (signal: AbortSignal) => peers.agent(machine, goal, agent, signal));
  const { data, down } = useRead<AgentDetailDto>(read);
  const facts = state.thread.managementFacts.filter(f => f.agentId === agent);
  const actions = state.management.filter(a => a.workerId === agent);
  return <div className="peer-agent-detail">
    {down && <p role="status">详情暂不可用。</p>}
    {data && <><b>{nativeId(machine, data.agent.address) || data.agent.handle}</b>{data.agent.goal && <p>{data.agent.goal}</p>}
      {data.agent.conclusion && <p>{data.agent.conclusion}</p>}
      {data.agent.nextStep || data.agent.nextAction ? <p>下一步：{data.agent.nextStep || data.agent.nextAction}</p> : null}</>}
    <strong>Hoopoe 监管记录</strong>
    {facts.length || actions.length ? <ol className="peer-agent-events">
      {facts.slice(0, 8).map(f => <li key={f.id}><time>{date(f.at)}</time> <b>{f.title}</b><p>{[f.action, f.result, f.nextStep].filter(Boolean).join(' · ')}</p></li>)}
      {!facts.length && actions.slice(0, 8).map(a => <li key={a.id}><time>{date(a.created)}</time> {label(a.kind)} · {label(a.state)}</li>)}
    </ol> : <p>暂无监管记录</p>}
  </div>;
}


function PeerComposer({ state, machine, goal, store, down, onSent }: {
  state: StateDto; machine: string; goal: string; store: DraftStore; down: boolean; onSent: () => void;
}) {
  const scope = JSON.stringify([machine, goal, state.served.profileId]);
  const dk = draftKey(scope, '@chief'), pk = pendingKey(scope, '@chief');
  const [pending, setPending] = useState(() => readPending(store, pk));
  const [draft, setDraft] = useState(() => pending?.body || store.get(dk) || '');
  const editor = useRef<HTMLTextAreaElement>(null);
  const [link, setLink] = useState<string | null>(null);
  const append = (value: string) => { setDraft(value); store.set(dk, value); editor.current?.focus(); };
  function addLink() {
    const input = link?.trim() || '';
    try {
      const url = new URL(input);
      if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password) throw Error();
      append(draft + (draft ? '\n\n' : '') + '证据：' + url.href);
      setLink(null);
    } catch { setFeedback('请填写不带凭据的完整 HTTP/HTTPS 链接。'); }
  }
  const [feedback, setFeedback] = useState('');
  const busy = useRef(false);
  const [sending, setSending] = useState(false);
  const observed = pending && state.messages.some(m => m.id === `input:${pending.messageId}`);
  useEffect(() => {
    if (!observed || busy.current) return;
    store.remove(pk); store.remove(dk); setPending(null); setDraft('');
    setFeedback('已在远端记录中确认收到。');
  }, [observed, store, pk, dk, sending]);
  async function send() {
    if (busy.current || !draft.trim() || down || state.profile.frozen) return;
    busy.current = true; setSending(true);
    const input = pending ?? { recipient: '@chief' as const, body: draft.trim(), messageId: newMessageId() };
    setPending(input);
    try {
      const result = await deliver({ postMessage: payload => peers.message(machine, goal, state.served.profileId, payload) }, store, pk, input);
      if (result.kind === 'sent') {
        setPending(null); setDraft(''); store.remove(dk);
        setFeedback(`远端已记录：${label(result.state)}。这不是 Agent 回复。`);
      } else if (result.kind === 'unknown') {
        setFeedback('尚未确认是否收到。先查远端记录，再用原消息 ID 重试。');
      } else {
        setPending(null);
        setFeedback(`发送未完成（${result.kind === 'conflict' ? '状态冲突' : '远端拒绝'}）。`);
      }
      onSent();
    } finally { busy.current = false; setSending(false); }
  }
  return <form className="ct-composer" onSubmit={e => { e.preventDefault(); void send(); }}>
    {feedback && <p role="status">{feedback}</p>}
    {!feedback && pending && <p role="status">有一条消息的送达尚未确认。</p>}
    <textarea ref={editor} className="ct-textarea" rows={2} aria-label="发给远端 Hoopoe 的消息" placeholder="给 Hoopoe 发消息…"
      readOnly={Boolean(pending) || state.profile.frozen} value={draft} onChange={e => { setDraft(e.target.value); store.set(dk, e.target.value); }} />
    {link !== null && <div className="ct-row peer-link">
      <input type="url" aria-label="证据链接" placeholder="https://…" value={link} onChange={e => setLink(e.target.value)}
        onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); addLink(); } if (e.key === 'Escape') setLink(null); }} />
      <button type="button" className="ct-button" onClick={addLink}>添加</button>
      <button type="button" className="ct-icon-button" aria-label="关闭链接输入" onClick={() => setLink(null)}><X size={14} /></button>
    </div>}
    <div className="ct-row"><button type="button" className="peer-skill" aria-label="添加证据链接"
      disabled={!!pending || state.profile.frozen} onClick={() => setLink(link === null ? '' : null)}><Paperclip size={14} /></button>
      <button type="button" className="peer-skill" disabled={!!pending || state.profile.frozen}
      aria-label="引用 Skill" onClick={() => { const next = draft + (draft && !draft.endsWith(' ') ? ' $' : '$'); append(next); }}><Sparkles size={14} /> Skill</button>
      <small className="ct-grow">发给 Hoopoe · 远端审批在所属机器处理</small>
      <button type="submit" className="ct-send" aria-label={pending ? '用原消息 ID 重试' : '发送到远端'} disabled={sending || down || !draft.trim() || state.profile.frozen}><ArrowUp size={16} /></button></div>
  </form>;
}

