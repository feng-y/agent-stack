
import { useEffect, useRef, useState } from 'react';
import { ArrowUp, Menu, Settings, X } from 'lucide-react';
import { peers } from '../api/http.ts';
import type { AgentDetailDto, StateDto, ThreadSummary } from '../api/types.ts';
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

export function PeerView({ machine, goal, onOpen, onRail, draftStore }: {
  machine: string; goal: string | null; onOpen: (goal: string | null) => void; onRail: () => void; draftStore: DraftStore;
}) {
  const [read] = useState(() => (signal: AbortSignal) => peers.goals(machine, signal));
  const { data, down } = useRead(read, 0, 15000);
  const [tab, setTab] = useState<'active' | 'history'>('active');
  const visible = data?.filter(t => Boolean(!t.unavailable && t.ended) === (tab === 'history'));
  return <div data-chief-time="" className="ct-root peer-root">
    <section className="peer-tasks" aria-label="远端任务">
      <header className="ct-head"><div className="ct-row">
        <button type="button" className="ct-icon-button ct-narrow-only" aria-label="打开项目列表" onClick={onRail}><Menu size={18} /></button><h1 className="ct-title">{machine}</h1>
      </div><div className="ct-row">
        <button type="button" className="ct-button" aria-pressed={tab === 'active'} onClick={() => setTab('active')}>进行中</button>
        <button type="button" className="ct-button" aria-pressed={tab === 'history'} onClick={() => setTab('history')}>历史</button>
      </div></header>
      <div className="peer-task-list">
        {down && <p role="status">远端列表暂不可用{data ? '，显示上次读取的结果' : ''}。</p>}
        {visible?.map(t => <PeerGoal key={t.thread} t={t} selected={goal === t.thread} onOpen={onOpen} />)}
        {!down && !visible?.length && <p>{data ? '没有任务' : '正在读取远端任务…'}</p>}
      </div>
    </section>
    {goal ? <PeerThread key={JSON.stringify([machine, goal])} machine={machine} goal={goal} draftStore={draftStore} /> :
      <main className="ct-main peer-empty"><p>选择任务，查看对话、执行状态和交付证据。</p></main>}
  </div>;
}

function PeerGoal({ t, selected, onOpen }: { t: ThreadSummary; selected: boolean; onOpen: (goal: string) => void }) {
  return <button type="button" className="host-machine-row" aria-current={selected ? 'true' : undefined} onClick={() => onOpen(t.thread)}>
    <b>{t.unavailable ? t.thread : t.title || t.thread}</b>
    <small>{t.unavailable ? '暂不可读' : `${workStatusText(t.workStatus)} · ${t.counts.asks} 待决策`}</small>
  </button>;
}

function PeerThread({ machine, goal, draftStore }: { machine: string; goal: string; draftStore: DraftStore }) {
  const [read] = useState(() => (signal: AbortSignal) => peers.state(machine, goal, signal));
  const [refresh, reload] = useState(0);
  const { data: state, down } = useRead(read, refresh);
  const thread = state?.thread;
  const [agent, selectAgent] = useState<string>();
  const log = useRef<HTMLDivElement>(null);
  const items = state ? rows(state) : [];
  const last = items.at(-1)?.m.id;
  useEffect(() => { if (log.current) log.current.scrollTop = log.current.scrollHeight; }, [last]);
  return <main className="ct-main peer-thread">
    <header className="ct-head"><h2 className="ct-title">{thread?.title || goal}</h2>
      {thread && <p className="ct-summary">{workStatusText(thread.workStatus)} · {thread.progress.done}/{thread.progress.total} 已完成 · {thread.counts.active} Agent · {thread.counts.asks} 待决策 · {thread.progress.currentGoal || '未记录当前步骤'}</p>}
      {down && <p role="status">远端暂不可用{state ? '，下方为上次读取的状态' : ''}。<button className="ct-button" type="button" onClick={() => reload(x => x + 1)}>重试</button></p>}
    </header>
    {state && thread && <div className="peer-thread-columns">
      <div className="ct-chat">
        <div className="ct-scroll peer-log" ref={log} aria-label="远端对话">
          {thread.conclusion && <p className="ct-notice">{thread.conclusion}</p>}
          {!items.length && <p className="ct-meta">暂无对话记录。</p>}
          {items.map(({ kind, m }) => <ChatMessage key={m.id} own={kind === 'user'} body={m.body}
            timestamp={new Date(m.created * 1000).toISOString()} clock={formatClock(m.created)}
            tags={kind === 'ask' ? <span className="ct-chip">决策记录</span> : kind === 'user' && m.state ? <span className="ct-chip">{label(m.state)}</span> : undefined} />)}
        </div>
        <PeerComposer key={state.served.profileId} state={state} machine={machine} goal={goal} store={draftStore} down={down} onSent={() => reload(x => x + 1)} />
      </div>
      <aside className="peer-agents" aria-label="远端 Agent 状态">
        <h3>Agents <small>{thread.agents.length}</small></h3>
        {!thread.agents.length && <p className="ct-meta">未记录 Agent</p>}
        {thread.agents.map(a => <button type="button" key={a.id} className="host-machine-row" aria-expanded={agent === a.id} onClick={() => selectAgent(agent === a.id ? undefined : a.id)}>
          <b>{a.address || a.handle}</b><small>{a.runtime} · {label(a.nativeStatus)}</small></button>)}
        {agent && <PeerAgent key={agent} machine={machine} goal={goal} agent={agent} />}
      </aside>
    </div>}
  </main>;
}

function PeerAgent({ machine, goal, agent }: { machine: string; goal: string; agent: string }) {
  const [read] = useState(() => (signal: AbortSignal) => peers.agent(machine, goal, agent, signal));
  const { data, down } = useRead<AgentDetailDto>(read);
  return <div className="peer-agent-detail">
    {down && <p role="status">详情暂不可用。</p>}
    {data && <><b>{data.agent.address || data.agent.handle}</b><p>{data.agent.goal}</p>
      <p>{data.agent.conclusion || '未记录结论'}</p><p>{data.agent.nextStep || data.agent.nextAction}</p>
      {data.agent.evidence.map(e => <p key={e}>{e}</p>)}</>}
  </div>;
}

function PeerComposer({ state, machine, goal, store, down, onSent }: {
  state: StateDto; machine: string; goal: string; store: DraftStore; down: boolean; onSent: () => void;
}) {
  const scope = JSON.stringify([machine, goal, state.served.profileId]);
  const dk = draftKey(scope, '@chief'), pk = pendingKey(scope, '@chief');
  const [pending, setPending] = useState(() => readPending(store, pk));
  const [draft, setDraft] = useState(() => pending?.body || store.get(dk) || '');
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
    <textarea className="ct-textarea" rows={2} aria-label="发给远端 Hoopoe 的消息" placeholder="给 Hoopoe 发消息…"
      readOnly={Boolean(pending) || state.profile.frozen} value={draft} onChange={e => { setDraft(e.target.value); store.set(dk, e.target.value); }} />
    <div className="ct-row"><small className="ct-grow">仅普通消息。审批请到任务所属机器处理。</small>
      <button type="submit" className="ct-send" aria-label={pending ? '用原消息 ID 重试' : '发送到远端'} disabled={sending || down || !draft.trim() || state.profile.frozen}><ArrowUp size={16} /></button></div>
  </form>;
}

