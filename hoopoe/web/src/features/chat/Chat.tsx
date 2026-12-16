import { ArrowDown, ArrowUp, AtSign, Paperclip, RotateCw } from 'lucide-react';
import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react';
import { errorCode } from '../../api/error.ts';
import type { ChiefStart, PostMessageInput } from '../../api/types.ts';
import { Markdown } from '../../components/Markdown.tsx';
import { ERROR_TEXT, formatClock, formatDay, label } from '../../components/ui.tsx';
import { useChief } from '../../module/context.ts';
import { deliver, draftKey, newMessageId, pendingKey, readPending, startKey, type SendOutcome } from '../../module/send.ts';
import type { DraftStore } from '../../module/types.ts';
import { order, orderedPhases, planSummary } from '../progress/Progress.tsx';
import { DeliveryFields, reviewState } from '../delivery/Delivery.tsx';
import { AskCard } from './AskCard.tsx';
import { rows, type Row } from './provenance.ts';

export function Chat() {
  const followNext = useRef(false);
  return (
    <div className="ct-chat">
      <CollabBaseline />
      <MessageList followNext={followNext} />
      <Composer onSent={() => { followNext.current = true; }} />
    </div>
  );
}

// A compact, collapsible work baseline. It repeats neither the header counts nor the right rail.
function CollabBaseline() {
  const { state, go, draftStore } = useChief();
  const thread = state.thread;
  const key = `${state.served.profileId}:baseline`;
  // Once the user has written in this Thread, the compact baseline starts collapsed; an explicit toggle wins.
  const sent = state.messages.some(m => m.kind === 'human_input' || m.id.startsWith('outbox:answer:'));
  const [open, setOpen] = useState(() => {
    const remembered = draftStore.get(key);
    return remembered ? remembered !== 'closed' : !sent;
  });
  const agents = thread.agents.filter(a => a.group === 'active' || a.group === 'pending');
  const steps = order(state.todos.filter(t => t.status !== 'cancelled'));
  const plan = orderedPhases(thread.phases);
  const planned = planSummary(thread.phases);
  const progress = thread.progress;
  const ask = thread.asks[0];
  const current = progress.currentGoal
    ? progress.currentGoal
    : plan.length ? '计划已记录，尚未开始' : steps.length ? '计划已记录，尚未开始' : '尚未记录计划';
  return (
    <details className="ct-baseline" open={open} onToggle={e => {
      const next = e.currentTarget.open;
      setOpen(next);
      if (next) draftStore.remove(key); else draftStore.set(key, 'closed');
    }}>
      <summary className="ct-baseline-head">
        协作基线 <span className="ct-chip">实时</span>
        {ask ? (
          <button type="button" className="ct-baseline-jump" onClick={() => go({ tab: 'chat', focus: ask.id })}>
            待你决定：{ask.question} →
          </button>
        ) : null}
      </summary>
      <div className="ct-baseline-grid">
        <div>
          <span>分工</span>
          {agents.length ? agents.map(a => <b key={a.id}>{a.handle} → {a.goal || 'Chief'}</b>) : <b>尚无 Agent</b>}
        </div>
        <div>
          <span>计划</span>
          <b>{plan.length ? plan.map(p => p.title).join(' → ') : steps.length ? steps.map(t => t.goal).join(' → ') : '尚未记录计划'}</b>
          <small>{plan.length ? `${planned.done}/${planned.total} 已完成 · ${planned.blocked} 个阻塞`
            : steps.length ? `${progress.done}/${progress.total} 已完成 · ${progress.blocked} 个阻塞` : '没有虚构的进度'}</small>
        </div>
        <div>
          <span>当前与阻塞</span>
          <b>{current}</b>
          <small>{ask ? `${thread.counts.asks} 个待决策` : '无待决策'} · {progress.blocked ? `${progress.blocked} 个阻塞` : '无阻塞'}</small>
        </div>
      </div>
    </details>
  );
}

function DeliveryDigest({ todoId }: { todoId: string }) {
  const { state, go } = useChief();
  const entry = state.todos.find(t => t.id === todoId && t.latestReview);
  if (!entry) return null;
  const status = reviewState(entry.latestReview);
  return (
    <aside className="ct-delivery" data-tone={status.tone} aria-label="交付决定摘要">
      <header><b>交付决定 · {entry.id}</b><span className="ct-chip" data-tone={status.tone}>{status.text}</span></header>
      <DeliveryFields todo={entry} todos={state.todos} />
      <button type="button" className="ct-linklike" onClick={() => go({ tab: 'artifacts' })}>查看完整交付决定 →</button>
    </aside>
  );
}

function MessageList({ followNext }: { followNext: { current: boolean } }) {
  const list = useRef<HTMLDivElement>(null);
  const first = useRef(true);
  const atBottom = useRef(true);
  const [unseen, setUnseen] = useState(false);
  const { state, route, go } = useChief();
  const items = rows(state);
  const lastId = items.at(-1)?.m.id;

  // scrollIntoView would also scroll overflow:hidden ancestors and push the header out; scroll only the log.
  function show(el: HTMLElement, card: HTMLElement) {
    const box = el.getBoundingClientRect();
    const rect = card.getBoundingClientRect();
    // Align the target card's top with the log's top so no previous message is cut in half.
    el.scrollTop += rect.top - box.top - 10;
  }

  useLayoutEffect(() => {
    const el = list.current;
    if (!el || route.focus) return;
    if (first.current) {
      first.current = false;
      const open = new Set(state.thread.asks.map(a => a.id));
      const target = [...items].reverse().find((i): i is Extract<Row, { kind: 'ask' }> => i.kind === 'ask' && open.has(i.decisionId));
      const card = target ? el.querySelector<HTMLElement>(`[data-ask="${CSS.escape(target.decisionId)}"]`) : null;
      if (card) { show(el, card); return; }
    }
    if (atBottom.current || followNext.current) {
      followNext.current = false;
      el.scrollTop = el.scrollHeight;
      setUnseen(false);
    } else setUnseen(true);
  }, [lastId, followNext, route.focus]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!route.focus) return;
    const el = list.current;
    const card = el?.querySelector<HTMLElement>(`[data-ask="${CSS.escape(route.focus)}"]`);
    if (!el || !card) return;
    show(el, card);
    card.focus({ preventScroll: true });
    const timer = setTimeout(() => go({ focus: null }), 1600);
    return () => clearTimeout(timer);
  }, [route.focus]); // eslint-disable-line react-hooks/exhaustive-deps

  function onScroll() {
    const el = list.current!;
    atBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 32;
    if (atBottom.current) setUnseen(false);
  }

  let day = '';
  return (
    <div className="ct-messages-wrap">
      <div className="ct-messages" ref={list} onScroll={onScroll} tabIndex={0} role="log" aria-label="对话">
        {items.length ? items.map(item => {
          const d = formatDay(item.m.created);
          const divider = d !== day ? <div className="ct-day" key={'day' + d}>{d}</div> : null;
          day = d;
          return [divider, <Item key={item.m.id} item={item} deliveries={item.m.deliveryTodoIds} />];
        }) : <p className="ct-blank">从讨论开始。Chief 会读取你关联的方案和上下文，必要时再组织 Agent。</p>}
      </div>
      {unseen ? (
        <button type="button" className="ct-pill" onClick={() => { list.current!.scrollTop = list.current!.scrollHeight; }}>
          <ArrowDown size={14} aria-hidden /> 新消息
        </button>
      ) : null}
    </div>
  );
}

const RECEIPT: Record<string, string> = {
  received: '已入箱', recorded: '已记录（观测）', submitted: 'SuperAgent 已接收', processing: '处理中', waiting: '等待答复', not_dispatched: '未派发', queued: 'Chief 待读取', not_queued: '未入队', delivered: 'Chief 已收到', processed: 'Chief 已处理', replied: 'Chief 已回复',
};

function Item({ item, deliveries = [] }: { item: Row; deliveries?: string[] }) {
  const { state } = useChief();
  const m = item.m;
  const time = <time className="ct-time" dateTime={new Date(m.created * 1000).toISOString()}>{formatClock(m.created)}</time>;
  if (item.kind === 'ask') {
    return (
      <article className="ct-msg ct-ask-row" aria-label="Chief 的待决事项">
        {time}
        <span className="ct-rail" aria-hidden><i className="ct-node" data-role="chief" /></span>
        <div className="ct-msg-body"><AskCard message={m} decisionId={item.decisionId} /></div>
      </article>
    );
  }
  const user = item.kind === 'user';
  const handoff = user && m.body.startsWith('[Handoff ');
  return (
    <article className="ct-msg" data-own={user || undefined} aria-label={user ? '我的消息' : 'Chief 的消息'}>
      {time}
      <span className="ct-rail" aria-hidden><i className="ct-node" data-role={user ? 'user' : 'chief'} /></span>
      <div className="ct-msg-body">
        <header className="ct-msg-head">
          <b>{user ? '你' : 'Chief'}</b>
          {handoff ? <span className="ct-chip">交办 · {state.thread.source ?? '外部会话'}</span> : null}
          {user && m.state ? <span className="ct-receipt" data-state={m.state}>{RECEIPT[m.state] ?? label(m.state)}</span> : null}
        </header>
        {item.kind === 'user' && item.answerTo !== undefined ? <p className="ct-meta">答复：{item.answerTo}</p> : null}
        <div className={user ? 'ct-user-bubble' : 'ct-chief-text'}><Markdown text={m.body} /></div>
        {user ? null : <p className="ct-source"><span>Chief 判断</span></p>}
        {deliveries.map(id => <DeliveryDigest key={id} todoId={id} />)}
      </div>
    </article>
  );
}

type SendStatus = { kind: 'sending' } | SendOutcome | null;

const PROMPT_TEXT: Record<string, string> = {
  hooks_review: '在等你复核 codex hooks（Hooks need review）',
  update: '停在 codex 更新提示（Update available）',
  directory_trust: '在等你确认是否信任此目录',
};

function readStart(store: DraftStore, key: string): ChiefStart | null {
  try {
    return JSON.parse(store.get(key) ?? 'null') as ChiefStart | null;
  } catch {
    return null;
  }
}

// The blocker names the terminal and where it is shown; Chief Time never answers a native dialog for the user.
function startText(s: ChiefStart): string {
  if (s.state === 'waiting_for_native_readiness' && s.address) {
    const what = (s.prompt && PROMPT_TEXT[s.prompt]) || '尚未就绪';
    const where = s.herdr?.state === 'labelled' ? `在 Herdr 的 ${s.herdr.space} 中打开它` : `用 hc 打开 ${s.address}`;
    return `Chief 未就绪：终端 ${s.address} ${what}。请${where}处理，再点「重新检查」；草稿已保留，就绪后发送。`;
  }
  return `Chief 未就绪：${label(s.state)}${s.reason ? ' · ' + s.reason : ''}。草稿已保留。`;
}

function Composer({ onSent }: { onSent: () => void }) {
  const { api, draftStore, state, refresh } = useChief();
  const profileId = state.served.profileId;
  const recipient = '@chief';
  const pKey = pendingKey(profileId, recipient);
  const text = useRef<HTMLTextAreaElement>(null);
  const [body, setBody] = useState(() => draftStore.get(draftKey(profileId, recipient)) ?? '');
  const [pending, setPending] = useState(() => readPending(draftStore, pKey));
  const [status, setStatus] = useState<SendStatus>(null);
  const [attach, setAttach] = useState<string | null>(null);

  function edit(value: string) {
    setBody(value);
    if (value) draftStore.set(draftKey(profileId, recipient), value);
    else draftStore.remove(draftKey(profileId, recipient));
  }

  // The @ button writes the same mention into the draft; it does not change who receives the message.
  function mention() {
    const el = text.current;
    const at = el?.selectionStart ?? body.length;
    const prefix = at > 0 && !/\s/.test(body[at - 1]!) ? ' ' : '';
    const value = body.slice(0, at) + prefix + '@Chief ' + body.slice(at);
    edit(value);
    requestAnimationFrame(() => { const p = at + prefix.length + 7; el?.focus(); el?.setSelectionRange(p, p); });
  }

  async function attempt(input: PostMessageInput) {
    setPending(input);
    setStatus({ kind: 'sending' });
    onSent();
    const outcome = await deliver(api, draftStore, pKey, input);
    setStatus(outcome);
    if (outcome.kind !== 'unknown') setPending(null);
    if (outcome.kind === 'sent') {
      draftStore.remove(draftKey(profileId, input.recipient));
      setBody(current => (current === input.body ? '' : current));
    }
    refresh();
  }

  const frozen = state.profile.frozen;
  const bound = state.members.some(member => member.role === 'chief');
  const sKey = startKey(profileId);
  const [start, setStart] = useState<ChiefStart | null>(() => readStart(draftStore, sKey) ?? state.thread.chiefStart ?? null);
  const [starting, setStarting] = useState(false);

  // The core accepts input only once a Chief is bound, so an unbound Thread starts it first and keeps the draft otherwise.
  async function startChief(): Promise<boolean> {
    setStarting(true);
    try {
      const r = await api.startChief();
      setStart(r);
      const ready = r.state === 'started' || r.state === 'running';
      if (ready) draftStore.remove(sKey);
      else draftStore.set(sKey, JSON.stringify(r));
      return ready;
    } catch (failure) {
      setStart({ state: 'failed', reason: ERROR_TEXT[errorCode(failure)] });
      return false;
    } finally {
      setStarting(false);
      refresh();
    }
  }

  async function send() {
    if (!body.trim() || pending || starting || status?.kind === 'sending') return;
    if (!bound && !(await startChief())) return;
    void attempt({ recipient, body, messageId: newMessageId() });
  }

  function onKeyDown(event: KeyboardEvent) {
    if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
      event.preventDefault();
      void send();
    }
  }

  return (
    <form className="ct-composer" onSubmit={e => { e.preventDefault(); void send(); }}>
      {!bound && !frozen ? (
        <div className="ct-notice" role="status">
          <span>{start ? startText(start) : `Chief 未就绪（${label(state.profile.health)}）。发送时会先启动 Chief。`}</span>
          <button type="button" className="ct-button" onClick={() => void (body.trim() ? send() : startChief())} disabled={starting}>
            <RotateCw size={14} aria-hidden /> {starting ? '检查中…' : start ? '重新检查' : '启动 Chief'}
          </button>
        </div>
      ) : null}
      <SendNotice status={status} pending={pending} onRetry={() => pending && attempt(pending)}
        onDiscard={() => { draftStore.remove(pKey); setPending(null); setStatus(null); }} />
      {attach !== null ? <AttachInput value={attach} onChange={setAttach} onDone={() => { setAttach(null); refresh(); }} /> : null}
      <textarea ref={text} className="ct-textarea" value={body} onChange={e => edit(e.target.value)} onKeyDown={onKeyDown} rows={1}
        placeholder={frozen ? 'Profile 已冻结' : '与 Chief 沟通、补充要求或回复处理意见…'} aria-label="发给 Chief 的消息" disabled={frozen} />
      <div className="ct-composer-bar">
        <button type="button" className="ct-icon-button" aria-label="关联文件或链接" title="关联文件或链接" onClick={() => setAttach('')}>
          <Paperclip size={16} aria-hidden />
        </button>
        <button type="button" className="ct-icon-button" aria-label="提到 Chief" title="提到 Chief" onClick={mention} disabled={frozen}>
          <AtSign size={16} aria-hidden />
        </button>
        <span className="ct-grow" />
        <button type="submit" className="ct-send" aria-label="发送" disabled={frozen || starting || !body.trim() || !!pending || status?.kind === 'sending'}>
          <ArrowUp size={16} aria-hidden />
        </button>
      </div>
    </form>
  );
}

function AttachInput({ value, onChange, onDone }: { value: string; onChange: (v: string) => void; onDone: () => void }) {
  const { api } = useChief();
  const [error, setError] = useState('');
  async function add() {
    const v = value.trim();
    try {
      await api.addArtifact(/^https?:\/\//.test(v) ? { path: '', url: v, title: '' } : { path: v, url: '', title: '' });
      onDone();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure));
    }
  }
  return (
    <div className="ct-attach">
      <input autoFocus value={value} onChange={e => onChange(e.target.value)} placeholder="本机文件绝对路径或 http(s) 链接" aria-label="关联文件或链接"
        onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); void add(); } if (e.key === 'Escape') onDone(); }} />
      <button type="button" className="ct-button" onClick={add} disabled={!value.trim()}>关联</button>
      <button type="button" className="ct-button" onClick={onDone}>取消</button>
      {error ? <p className="ct-error" role="alert">{error}</p> : null}
    </div>
  );
}

function SendNotice({ status, pending, onRetry, onDiscard }: {
  status: SendStatus; pending: PostMessageInput | null; onRetry: () => void; onDiscard: () => void;
}) {
  if (status?.kind === 'sending') return <p className="ct-notice" role="status">提交中…</p>;
  if (status?.kind === 'conflict') return <p className="ct-error" role="alert">服务拒绝了这条消息（{status.message}）。文本保留在草稿中。</p>;
  if (status?.kind === 'rejected') return <p className="ct-error" role="alert">未发送：{ERROR_TEXT[status.code]}（{status.message}）文本保留在草稿中。</p>;
  if (!pending) return null;
  const reason = status?.kind !== 'unknown' ? '上一次发送没有得到回应。' : status.code === 'unknown' ? '响应丢失。' : ERROR_TEXT[status.code];
  return (
    <div className="ct-error" role="alert">
      <p>消息待核对：{reason}重试使用同一 ID，不会重复执行。</p>
      <div className="ct-row">
        <button type="button" className="ct-button" onClick={onRetry}><RotateCw size={14} aria-hidden /> 重试同一消息</button>
        <button type="button" className="ct-button" onClick={onDiscard}>放弃</button>
      </div>
    </div>
  );
}
