import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { ArrowUp, Plus } from 'lucide-react';
import { newKey, plainClick, reason, type Keep, type RuntimeOption } from '../../ui/host.ts';
import { useRead } from '../../ui/use-read.ts';
import type { BotDraft, BotView } from '../src/view.ts';
import type { BotsApi } from './api.ts';
import '../../ui/app.css';
import './bots.css';

/** An entry the host adds, such as a Bot it configures elsewhere. */
export type HostBot = { id: string; name: string; note: string; page: ReactNode };
/** Where a built-in Bot is talked to. */
export type BotHome = { label: string; href: string; open: () => void };
export type BotsHost = { api: BotsApi; keep: Keep; runtimes: (signal: AbortSignal) => Promise<RuntimeOption[]>; message: (text: string) => ReactNode; homes: Record<string, BotHome> };

const NEW = 'new';
const AGENT: Record<string, string> = { claude: 'Claude Code', codex: 'Codex', pi: 'Pi' };
const TABS = [['chat', '对话'], ['definition', '定义'], ['memory', '长期记忆']] as const;
type Tab = typeof TABS[number][0];
type Said = { from: 'user' | 'bot' | 'error'; text: string; kept?: string[] };

/** Bots as an application of their own: the list on the left, one Bot on the right. The host owns the address. */
export function BotsPage({ host, extra = [], selected, onSelect }: { host: BotsHost; extra?: HostBot[]; selected: string | null; onSelect: (id: string | null) => void }) {
  const { data, error, again } = useRead(host.api.list), own = extra.find(b => b.id === selected);
  const entry = (id: string | null, name: string, note = '') => <button type="button" key={id ?? ''} aria-current={selected === id ? 'page' : undefined} onClick={() => onSelect(id)}>{name}{note && <small> · {note}</small>}</button>;
  return <div className="ui-app">
    <header className="ui-bar"><b>Bots</b><button type="button" className="ui-button" onClick={() => onSelect(NEW)}><Plus size={16} aria-hidden="true"/>创建 Bot</button></header>
    <nav className="ui-side" aria-label="Bot 列表">
      {entry(null, 'Bots 概览')}
      {data?.map(b => entry(b.id, b.name, b.builtin ? '内置' : b.paused ? '已停用' : ''))}
      {extra.map(b => entry(b.id, b.name, b.note))}
    </nav>
    <main className="ui-main" aria-label="Bots">
      {error && <p role="status">{error.message}{data && '（显示上次读取的结果）'} <button type="button" className="ui-button" onClick={again}>重试</button></p>}
      {selected === null ? <Overview homes={host.homes} onSelect={onSelect}/>
        : selected === NEW ? <><h1>创建 Bot</h1><Definition host={host} bot={null} saved={bot => { again(); onSelect(bot.id); }}/></>
        : own ? own.page : <BotDetail key={selected} id={selected} host={host} changed={again}/>}
    </main>
  </div>;
}

const HomeLink = ({ home, children }: { home: BotHome; children: ReactNode }) => <a className="ui-button" href={home.href} onClick={plainClick(home.open)}>{children}</a>;

function Overview({ homes, onSelect }: { homes: Record<string, BotHome>; onSelect: (id: string) => void }) {
  return <><h1>Bots</h1>
    <h2>一个 Bot 由三部分组成</h2><ul className="ui-list">
      <li><div><b>定义</b><small>它的职责，以及用哪个程序和模型。</small></div></li>
      <li><div><b>长期记忆</b><small>跨对话保留的事实。它会记下你说的长期习惯，你也可以自己添加和删除。</small></div></li>
      <li><div><b>对话</b><small>每次回答都带上定义和当前的长期记忆。这里的 Bot 只负责回答，不能执行操作。</small></div></li></ul>
    <h2>开始</h2><div className="ui-row"><button type="button" className="ui-button" onClick={() => onSelect(NEW)}>创建 Bot</button>{Object.entries(homes).map(([id, home]) => <HomeLink key={id} home={home}>打开 {home.label}</HomeLink>)}</div></>;
}

function BotDetail({ id, host, changed }: { id: string; host: BotsHost; changed: () => void }) {
  const { api } = host, load = useCallback((signal: AbortSignal) => api.read(id, signal), [api, id]);
  const { data: bot, setData, error } = useRead(load);
  const [picked, pick] = useState<Tab | null>(null);
  if (!bot) return <p role="status">{error ? error.message : '正在读取…'}</p>;
  const update = (next: BotView) => { setData(next); changed(); };
  const home = host.homes[id], tab = picked ?? (bot.builtin ? 'definition' : 'chat');
  return <><h1>{bot.name}</h1>
    <p>{bot.builtin ? '内置。模型在每次对话时选择。' : `${AGENT[bot.agent] ?? bot.agent} · ${bot.model || '默认模型'}${bot.paused ? ' · 已停用' : ''}`}</p>
    <div className="ui-tabs" role="tablist" aria-label="Bot 页签">{TABS.map(([key, title]) => <button type="button" role="tab" className="ui-button" key={key} aria-selected={tab === key} onClick={() => pick(key)}>{title}{key === 'memory' && bot.notes.length > 0 && ` ${bot.notes.length}`}</button>)}</div>
      {tab === 'chat' ? bot.builtin ? <p>它在{home ? ` ${home.label} ` : '所属的应用'}里和你对话。 {home && <HomeLink home={home}>打开 {home.label}</HomeLink>}</p> : <Chat bot={bot} host={host} remembered={() => void api.read(id).then(setData, () => {})}/>
        : tab === 'memory' ? <Memory bot={bot} api={api} update={update}/> : bot.editable ? <Definition key={bot.version} host={host} bot={bot} saved={update}/>
        : <><p>{bot.builtin ? '职责随产品一起更新，不能在这里修改。' : '这个 Bot 带有 Skill 或其他设置，请在安装它的地方修改。'}</p><pre className="ui-pre">{bot.role}</pre></>}
    </>;
}

function Definition({ host, bot, saved }: { host: BotsHost; bot: BotView | null; saved: (bot: BotView) => void }) {
  const { data, error } = useRead(host.runtimes, 60000), known = data?.find(r => r.agent === bot?.agent)?.id ?? '';
  const [draft, set] = useState<BotDraft>(() => ({ name: bot?.name ?? '', role: bot?.role ?? '', choice: '', model: bot?.model ?? '', paused: bot?.paused ?? false, expect: bot?.version ?? '' }));
  const [busy, setBusy] = useState(false), [feedback, say] = useState('');
  const choice = draft.choice || known, entry = data?.find(r => r.id === choice);
  const save = async (next: BotDraft) => {
    setBusy(true); say('');
    try { saved(await host.api.save(bot?.id ?? '', { ...next, choice })); say('已保存。'); } catch (error) { say(reason(error)); } finally { setBusy(false); }
  };
  return <form className="ui-form" aria-label="Bot 定义" onSubmit={e => { e.preventDefault(); void save(draft); }}>
    <label>名称<input required maxLength={100} value={draft.name} disabled={busy} onChange={e => set({ ...draft, name: e.target.value })}/></label>
    <label>职责<textarea required rows={8} value={draft.role} disabled={busy} placeholder="它负责什么，怎样回答，不该做什么" onChange={e => set({ ...draft, role: e.target.value })}/></label>
    <label>执行入口<select required value={choice} disabled={busy || !data} onChange={e => set({ ...draft, choice: e.target.value, model: '' })}>
      <option value="">{error ? '暂不可读' : data ? '选择…' : '正在读取…'}</option>{data?.map(c => <option key={c.id} value={c.id} disabled={!c.ready}>{c.name}{!c.ready && '（不可用）'}</option>)}</select></label>
    <label>模型<select value={draft.model} disabled={busy || !entry} onChange={e => set({ ...draft, model: e.target.value })}><option value="">默认模型</option>
      {draft.model && !entry?.models.some(m => m.id === draft.model) && <option value={draft.model} disabled>{draft.model}（已下线）</option>}{entry?.models.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}</select></label>
    <div className="ui-row"><button type="submit" className="ui-button" disabled={busy}>{busy ? '正在保存…' : bot ? '保存' : '创建'}</button>
      {bot && <button type="button" className="ui-button" disabled={busy} onClick={() => void save({ ...draft, paused: !bot.paused })}>{bot.paused ? '启用' : '停用'}</button>}</div>
    {feedback && <p role="status">{feedback}</p>}
  </form>;
}

function Memory({ bot, api, update }: { bot: BotView; api: BotsApi; update: (bot: BotView) => void }) {
  const [text, setText] = useState(''), [busy, setBusy] = useState(false), [feedback, say] = useState('');
  const act = async (work: () => Promise<BotView>) => { setBusy(true); say(''); try { update(await work()); return true; } catch (error) { say(reason(error)); return false; } finally { setBusy(false); } };
  return <><p>以后的每次对话都会带上这些内容。不要写密码或密钥。</p>
    {bot.notes.length ? <ul className="ui-list" aria-label="长期记忆">{bot.notes.map(n => <li key={n.id}><div>{n.text}</div>
      <button type="button" className="ui-button" disabled={busy} aria-label={'删除记忆：' + n.text} onClick={() => void act(() => api.forget(bot.id, n.id))}>删除</button></li>)}</ul> : <p>还没有记忆。</p>}
    <form className="ui-form" aria-label="添加记忆" onSubmit={e => { e.preventDefault(); void act(() => api.remember(bot.id, { request: newKey(), text })).then(ok => { if (ok) setText(''); }); }}>
      <label>添加<textarea required rows={2} value={text} disabled={busy} onChange={e => setText(e.target.value)}/></label>
      <button type="submit" className="ui-button" disabled={busy || !text.trim()}>添加记忆</button></form>
    {feedback && <p role="status">{feedback}</p>}</>;
}

/** Kept in this browser; what must last belongs in the Bot's memory. */
function Chat({ bot, host, remembered }: { bot: BotView; host: BotsHost; remembered: () => void }) {
  const key = 'bot-chat:' + bot.id;
  const [said, setSaid] = useState<Said[]>(() => { try { const v: unknown = JSON.parse(host.keep.get(key) ?? '[]'); return Array.isArray(v) ? v : []; } catch { return []; } });
  const [text, setText] = useState(''), [busy, setBusy] = useState(false), end = useRef<HTMLDivElement>(null), here = useRef(true);
  useEffect(() => { here.current = true; return () => { here.current = false; }; }, []);
  useEffect(() => { end.current?.scrollIntoView({ block: 'nearest' }); }, [said, busy]);
  const keep = (next: Said[]) => { host.keep.set(key, JSON.stringify(next.slice(-40))); if (here.current) setSaid(next); };
  const send = async () => {
    const mine = text.trim();
    if (!mine || busy) return;
    const before = said.filter(s => s.from !== 'error'), asked: Said[] = [...before, { from: 'user', text: mine }];
    setText(''); setBusy(true); keep(asked);
    try {
      const reply = await host.api.chat(bot.id, { request: newKey(), text: mine, history: before.slice(-20).map(s => (s.from === 'user' ? '用户：' : 'Bot：') + s.text) });
      keep([...asked, { from: 'bot', text: reply.message, ...(reply.remembered.length ? { kept: reply.remembered.map(n => n.text) } : {}) }]);
      if (reply.remembered.length) remembered();
    } catch (error) { keep([...before, { from: 'error', text: reason(error) }]); if (here.current) setText(mine); } finally { if (here.current) setBusy(false); }
  };
  if (bot.paused) return <p>这个 Bot 已停用。在「定义」里启用后可以对话。</p>;
  return <div className="bot-chat">
    <div className="bot-said" role="log" aria-label="对话">{!said.length && <p>和 {bot.name} 说点什么。</p>}{said.map((s, i) => <div key={i} data-from={s.from}>{s.from === 'bot' ? host.message(s.text) : <p>{s.text}</p>}{s.kept && <small>已记住：{s.kept.join('；')}</small>}</div>)}
      {busy && <p role="status">正在回答…</p>}<div ref={end}/></div>
    <form onSubmit={e => { e.preventDefault(); void send(); }}>
      <textarea rows={2} aria-label={'发给 ' + bot.name} placeholder="Enter 发送，Shift + Enter 换行" value={text} onChange={e => setText(e.target.value)}
        onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send(); } }}/>
      <button type="submit" className="ui-button" aria-label="发送" disabled={busy || !text.trim()}><ArrowUp size={16} aria-hidden="true"/></button></form>
    {said.length > 0 && !busy && <button type="button" className="ui-button" onClick={() => keep([])}>清空对话</button>}
  </div>;
}
