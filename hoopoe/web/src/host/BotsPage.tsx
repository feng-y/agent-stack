import { useEffect, useRef, useState } from 'react';
import { ArrowUp, Plus } from 'lucide-react';
import { bots, peers, type BotDraft, type BotView } from '../api/http.ts';
import { Markdown } from '../components/Markdown.tsx';
import type { DraftStore } from '../module/index.ts';
import { newMessageId } from '../module/send.ts';
import { useRead } from './useRead.ts';
import { BotSettings } from './WorkspaceTemplates.tsx';

const DEVELOPMENT = 'development', NEW = 'new';
const AGENT: Record<string, string> = { claude: 'Claude Code', codex: 'Codex', pi: 'Pi' }, CHOICE: Record<string, string> = { claude: 'native:claude-code', codex: 'native:codex' };
const TABS = [['chat', '对话'], ['definition', '定义'], ['memory', '长期记忆']] as const;
type Tab = typeof TABS[number][0];
type Said = { from: 'user' | 'bot' | 'error'; text: string; kept?: string[] };
const reason = (error: unknown) => error instanceof Error ? error.message : '没有收到回执，请重新读取。';

/** Bots as an application of their own: the list on the left, one Bot on the right. */
export function BotsPage({ selected, onSelect, onRuntimeSettings, draftStore }: { selected: string | null; onSelect: (id: string | null) => void; onRuntimeSettings: () => void; draftStore: DraftStore }) {
  const [refresh, reload] = useState(0);
  const { data, down } = useRead(bots.list, refresh, 15000);
  const entry = (id: string | null, name: string, note = '') => <button type="button" key={id ?? ''} aria-current={selected === id ? 'page' : undefined} onClick={() => onSelect(id)}>{name}{note && <small> · {note}</small>}</button>;
  return <div data-chief-time="" className="ct-root peer-root peer-v3 peer-apple">
    <header className="peer-bar"><b>Bots</b><span className="peer-grow"/>
      <button type="button" className="peer-ctl" onClick={() => onSelect(NEW)}><Plus size={16} aria-hidden="true"/> 创建 Bot</button></header>
    <main className="peer-settings-page" aria-label="Bots">
      <nav className="peer-settings-nav" aria-label="Bot 列表">
        {entry(null, 'Bots 概览')}
        {data?.map(b => entry(b.id, b.name, b.builtin ? '内置' : b.paused ? '已停用' : ''))}
        {entry(DEVELOPMENT, '开发 Bot', '内置')}
      </nav>
      <div className="ct-scroll peer-settings-content peer-settings-v4">
        {down && <p role="status">Bot 暂不可读{data ? '，显示上次读取的结果' : ''}。可能是这台 Core 没有安装 Bot 组件。 <button type="button" className="ct-button" onClick={() => reload(n => n + 1)}>重试</button></p>}
        {selected === null ? <Overview onSelect={onSelect}/>
          : selected === NEW ? <><h1>创建 Bot</h1><Definition bot={null} saved={bot => { reload(n => n + 1); onSelect(bot.id); }}/></>
          : selected === DEVELOPMENT ? <><h1>开发 Bot</h1><p>Hoopoe 的开发任务由它执行。</p><BotSettings machine="local" onRuntimeSettings={onRuntimeSettings}/></>
          : <BotDetail key={selected} id={selected} draftStore={draftStore} changed={() => reload(n => n + 1)}/>}
      </div>
    </main>
  </div>;
}

function Overview({ onSelect }: { onSelect: (id: string) => void }) {
  return <><h1>Bots</h1>
    <section><h2>一个 Bot 由三部分组成</h2><ul className="peer-settings-list">
      <li><div><b>定义</b><small>它的职责，以及用哪个程序和模型。</small></div></li>
      <li><div><b>长期记忆</b><small>跨对话保留的事实。它会记下你说的长期习惯，你也可以自己添加和删除。</small></div></li>
      <li><div><b>对话</b><small>每次回答都带上定义和当前的长期记忆。这里的 Bot 只负责回答，不能执行操作。</small></div></li></ul></section>
    <section><h2>开始</h2><div className="peer-provider-actions"><button type="button" className="ct-button" onClick={() => onSelect(NEW)}>创建 Bot</button><a className="ct-button" href="./workflow.html">和 Workflow Bot 编写流程</a></div></section></>;
}

function BotDetail({ id, draftStore, changed }: { id: string; draftStore: DraftStore; changed: () => void }) {
  const [load] = useState(() => (signal: AbortSignal) => bots.read(id, signal));
  const { data: bot, setData, error } = useRead(load, 0, 15000);
  const [picked, pick] = useState<Tab | null>(null);
  if (!bot) return <p role="status">{error === 'not_found' ? '没有这个 Bot。' : error ? 'Bot 暂不可读。' : '正在读取…'}</p>;
  const update = (next: BotView) => { setData(next); changed(); };
  const tab = picked ?? (bot.builtin ? 'definition' : 'chat');
  return <><h1>{bot.name}</h1>
    <p>{bot.builtin ? '内置。模型在每次对话时选择。' : `${AGENT[bot.agent] ?? bot.agent} · ${bot.model || '默认模型'}${bot.paused ? ' · 已停用' : ''}`}</p>
    <section><div className="peer-settings-toggle" role="group" aria-label="Bot 页签">{TABS.map(([key, title]) => <button type="button" className="ct-button" key={key} aria-pressed={tab === key} onClick={() => pick(key)}>{title}{key === 'memory' && bot.notes.length > 0 && ` ${bot.notes.length}`}</button>)}</div>
      {tab === 'chat' ? bot.builtin ? <p>它在 Workflow 里和你对话。 <a className="ct-button" href="./workflow.html">打开 Workflow</a></p> : <Chat bot={bot} store={draftStore} remembered={() => void bots.read(id).then(setData, () => {})}/>
        : tab === 'memory' ? <Memory bot={bot} update={update}/> : bot.editable ? <Definition key={bot.version} bot={bot} saved={update}/>
        : <><p>{bot.builtin ? '职责随 Hoopoe 一起更新，不能在这里修改。' : '这个 Bot 带有 Skill 或其他设置，请在安装它的地方修改。'}</p><pre className="peer-bot-text">{bot.role}</pre></>}
    </section></>;
}

function Definition({ bot, saved }: { bot: BotView | null; saved: (bot: BotView) => void }) {
  const [load] = useState(() => (signal: AbortSignal) => peers.choices('local', signal));
  const { data, down } = useRead(load, 0, 60000);
  const [draft, set] = useState<BotDraft>(() => ({ name: bot?.name ?? '', role: bot?.role ?? '', choice: bot ? CHOICE[bot.agent] ?? '' : '', model: bot?.model ?? '', paused: bot?.paused ?? false, expect: bot?.version ?? '' }));
  const [busy, setBusy] = useState(false), [feedback, say] = useState('');
  const entries = (data?.choices ?? []).filter(c => Object.values(CHOICE).includes(c.id)), entry = entries.find(c => c.id === draft.choice);
  const save = async (next: BotDraft) => {
    setBusy(true); say('');
    try { saved(await bots.save(bot?.id ?? '', next)); say('已保存。'); } catch (error) { say(reason(error)); } finally { setBusy(false); }
  };
  return <form aria-label="Bot 定义" onSubmit={e => { e.preventDefault(); void save(draft); }}>
    <label>名称<input required maxLength={100} value={draft.name} disabled={busy} onChange={e => set({ ...draft, name: e.target.value })}/></label>
    <label>职责<textarea required rows={8} value={draft.role} disabled={busy} placeholder="它负责什么，怎样回答，不该做什么" onChange={e => set({ ...draft, role: e.target.value })}/></label>
    <label>执行入口<select required value={draft.choice} disabled={busy || !data} onChange={e => set({ ...draft, choice: e.target.value, model: '' })}>
      <option value="">{down ? '暂不可读' : data ? '选择…' : '正在读取…'}</option>{entries.map(c => <option key={c.id} value={c.id} disabled={!c.ready}>{c.name}{!c.ready && '（不可用）'}</option>)}</select></label>
    <label>模型<select value={draft.model} disabled={busy || !entry} onChange={e => set({ ...draft, model: e.target.value })}><option value="">默认模型</option>
      {draft.model && !entry?.models.some(m => m.id === draft.model) && <option value={draft.model} disabled>{draft.model}（已下线）</option>}{entry?.models.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}</select></label>
    <div className="peer-provider-actions"><button type="submit" className="ct-button" disabled={busy}>{busy ? '正在保存…' : bot ? '保存' : '创建'}</button>
      {bot && <button type="button" className="ct-button" disabled={busy} onClick={() => void save({ ...draft, paused: !bot.paused })}>{bot.paused ? '启用' : '停用'}</button>}</div>
    {feedback && <p role="status">{feedback}</p>}
  </form>;
}

function Memory({ bot, update }: { bot: BotView; update: (bot: BotView) => void }) {
  const [text, setText] = useState(''), [busy, setBusy] = useState(false), [feedback, say] = useState('');
  const act = async (work: () => Promise<BotView>) => { setBusy(true); say(''); try { update(await work()); return true; } catch (error) { say(reason(error)); return false; } finally { setBusy(false); } };
  return <><p>以后的每次对话都会带上这些内容。不要写密码或密钥。</p>
    {bot.notes.length ? <ul className="peer-settings-list" aria-label="长期记忆">{bot.notes.map(n => <li key={n.id}><div>{n.text}</div>
      <button type="button" className="ct-button" disabled={busy} aria-label={'删除记忆：' + n.text} onClick={() => void act(() => bots.forget(bot.id, n.id))}>删除</button></li>)}</ul> : <p>还没有记忆。</p>}
    <form aria-label="添加记忆" onSubmit={e => { e.preventDefault(); void act(() => bots.remember(bot.id, { request: newMessageId(), text })).then(ok => { if (ok) setText(''); }); }}>
      <label>添加<textarea required rows={2} value={text} disabled={busy} onChange={e => setText(e.target.value)}/></label>
      <button type="submit" className="ct-button" disabled={busy || !text.trim()}>添加记忆</button></form>
    {feedback && <p role="status">{feedback}</p>}</>;
}

/** Kept in this browser; what must last belongs in the Bot's memory. */
function Chat({ bot, store, remembered }: { bot: BotView; store: DraftStore; remembered: () => void }) {
  const key = 'bot-chat:' + bot.id;
  const [said, setSaid] = useState<Said[]>(() => { try { const v = JSON.parse(store.get(key) ?? '[]'); return Array.isArray(v) ? v : []; } catch { return []; } });
  const [text, setText] = useState(''), [busy, setBusy] = useState(false), end = useRef<HTMLDivElement>(null), here = useRef(true);
  useEffect(() => { here.current = true; return () => { here.current = false; }; }, []);
  useEffect(() => { end.current?.scrollIntoView({ block: 'nearest' }); }, [said, busy]);
  const keep = (next: Said[]) => { store.set(key, JSON.stringify(next.slice(-40))); if (here.current) setSaid(next); };
  const send = async () => {
    const mine = text.trim();
    if (!mine || busy) return;
    const before = said.filter(s => s.from !== 'error'), asked: Said[] = [...before, { from: 'user', text: mine }];
    setText(''); setBusy(true); keep(asked);
    try {
      const reply = await bots.chat(bot.id, { request: newMessageId(), text: mine, history: before.slice(-20).map(s => (s.from === 'user' ? '用户：' : 'Bot：') + s.text) });
      keep([...asked, { from: 'bot', text: reply.message, ...(reply.remembered.length ? { kept: reply.remembered.map(n => n.text) } : {}) }]);
      if (reply.remembered.length) remembered();
    } catch (error) { keep([...before, { from: 'error', text: reason(error) }]); if (here.current) setText(mine); } finally { if (here.current) setBusy(false); }
  };
  if (bot.paused) return <p>这个 Bot 已停用。在「定义」里启用后可以对话。</p>;
  return <div className="bot-chat">
    <div className="bot-said" role="log" aria-label="对话">{!said.length && <p>和 {bot.name} 说点什么。</p>}{said.map((s, i) => <div key={i} data-from={s.from}>{s.from === 'bot' ? <Markdown text={s.text}/> : <p>{s.text}</p>}{s.kept && <small>已记住：{s.kept.join('；')}</small>}</div>)}
      {busy && <p role="status">正在回答…</p>}<div ref={end}/></div>
    <form onSubmit={e => { e.preventDefault(); void send(); }}>
      <textarea rows={2} aria-label={'发给 ' + bot.name} placeholder="Enter 发送，Shift + Enter 换行" value={text} onChange={e => setText(e.target.value)}
        onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send(); } }}/>
      <button type="submit" className="ct-button" aria-label="发送" disabled={busy || !text.trim()}><ArrowUp size={16} aria-hidden="true"/></button></form>
    {said.length > 0 && !busy && <button type="button" className="peer-plain" onClick={() => keep([])}>清空对话</button>}
  </div>;
}
