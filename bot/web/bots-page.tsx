import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { ChevronLeft, PanelRight, Plus } from 'lucide-react';
import { plainClick, reason, type Keep, type RuntimeOption } from '../../ui/host.ts';
import { SideHandle } from '../../ui/side-handle.tsx';
import { useRead } from '../../ui/use-read.ts';
import type { BotFace, BotState, BotSummary, BotTalk, BotView } from '../src/view.ts';
import type { BotsApi } from './api.ts';
import { Dormant } from './dormant.tsx';
import { Face } from './face.tsx';
import { Panel, type Toast } from './panel.tsx';
import { Talk } from './talk.tsx';
import './bots.css';

/** An entry the host adds, such as a Bot it configures elsewhere. */
/** When a person can also talk to it, `page` is beside the conversation: what the host keeps of it. */
export type HostBot = { id: string; name: string; job: string; face: BotFace; page: ReactNode; /** Reached from somewhere else than the list. */ unlisted?: true };
/** Where a built-in Bot is talked to. */
export type BotHome = { label: string; href: string; open: () => void };
export type BotsHost = { api: BotsApi; keep: Keep; runtimes: (signal: AbortSignal) => Promise<RuntimeOption[]>; message: (text: string) => ReactNode; homes: Record<string, BotHome>;
  taskView?: (thread: string, channel: string, title: string) => ReactNode;
  /** What the host shows above the list, such as whose Bots these are. */ top?: ReactNode;
  /** Where a person sets up a Runtime. */ configure: BotHome };

const AGENT: Record<string, string> = { claude: 'Claude Code', codex: 'Codex', pi: 'Pi' }, STATE: Record<BotState, string> = { need: '在等你决定', work: '正在工作', off: '已停用', '': '空闲' };
const when = (t: number) => { if (!t) return ''; const d = new Date(t), now = new Date(); return d.toDateString() === now.toDateString() ? d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }) : d.toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' }); };

/** Bots as an application of its own: who there is, one conversation with one of them, and what that one carries. The host owns the address. */
export function BotsPage({ host, extra = [], foot, selected, onSelect }: { host: BotsHost; extra?: HostBot[]; /** What the host adds under the list. */ foot?: ReactNode; selected: string | null; onSelect: (id: string | null) => void }) {
  const { data, error, again } = useRead(host.api.list, 5000), { data: runtimes } = useRead(host.runtimes, 15_000), ready = runtimes?.some(r => r.ready), [starting, start] = useState(false), [toast, setToast] = useState<Toast | null>(null);
  useEffect(() => { if (!toast) return; const t = setTimeout(() => setToast(null), 4000); return () => clearTimeout(t); }, [toast]);
  const id = selected ?? 'chief', own = extra.find(b => b.id === id), talked = data?.find(b => b.id === id), [about, setAbout] = useState<string | null>(null), go = (to: string | null) => { start(false); setAbout(null); onSelect(to); };
  // A Bot that can be talked to a moment after it was published does not take the page from under the person who is on it.
  const files = own && (about === id || !talked && (data || error)); useEffect(() => { if (files) setAbout(id); }, [files, id]);
  const tabs = own && talked && <div className="bot-tabs" role="group" aria-label="看什么"><button type="button" aria-pressed={!files} onClick={() => setAbout(null)}>对话</button><button type="button" aria-pressed={!!files} onClick={() => setAbout(id)}>职责与版本</button></div>
  // Nothing can think without a Runtime, so everyone is grey until there is one. What waits for the person still says so.
  const asleep = <B extends { state: BotState; line: string; dormant?: true }>(b: B): B => ready === false ? { ...b, state: b.state === 'need' ? 'need' : '', grey: true } : b.dormant ? { ...b, state: '', grey: true } : b;
  const row = (b: { grey?: boolean; dormant?: true; id: string; name: string; face: BotFace; state: BotState; line: string; at: number }) => <button type="button" key={b.id} className="bot-row" data-state={b.state} aria-current={id === b.id ? 'page' : undefined} onClick={() => go(b.id)}><Face face={b.face} size={36} state={b.state} grey={b.grey}/>
    <span><span className="bot-top"><b>{b.name}</b>{b.state === 'work' ? <span className="bot-turning" role="img" aria-label="正在工作"/> : b.dormant ? <em>未启用</em> : <time>{when(b.at)}</time>}</span><small>{b.line}</small></span></button>;
  return <div className="bots" data-view={selected === null ? 'list' : 'talk'}>
    <aside className="bot-list"><SideHandle keep={host.keep}/>{host.top}<header><h1>Bots</h1><button type="button" className="bot-icon" aria-label="新建 Bot" title="新建 Bot" onClick={() => { onSelect('chief'); start(true); }}><Plus size={18} aria-hidden="true"/></button></header>
      <nav aria-label="Bot 列表">{ready === false && <p className="bot-setup">还没有可用的执行入口。<a href={host.configure.href} onClick={plainClick(host.configure.open)}>去配置</a>，配好就能激活它们。</p>}
        {data?.map(b => row(asleep(b)))}{extra.filter(b => !b.unlisted && !data?.some(d => d.id === b.id)).map(b => row(asleep({ ...b, state: '', line: b.job, at: 0 })))}
        {error && <p className="bot-quiet" role="status">{error.message}{data && '（显示上次读取的结果）'} <button type="button" className="bot-btn" onClick={again}>重试</button></p>}</nav>{foot}</aside>
    {files ? <main className="bot-talk bot-own" aria-label={own.name}><header><Back go={() => go(null)}/><span className="bot-who"><Face face={talked?.face ?? own.face} size={38}/><span><h2>{own.name}</h2><small>{own.job}</small></span></span>{tabs}</header><div className="bot-page">{own.page}</div></main>
      : <One key={id} id={id} host={host} bots={data ?? []} runtimes={runtimes} starting={starting && id === 'chief'} started={() => start(false)} go={go} changed={again} toast={setToast} tabs={tabs}/>}
    {toast && <div className="bot-toast" role="status">{toast.text}{toast.undo && <button type="button" onClick={() => { toast.undo!(); setToast(null); }}>撤销</button>}</div>}
  </div>;
}
/** Which program and model answers, chosen where the person writes. */
function ModelPick({ bot, agent, runtimes, save }: { bot: BotView; agent: RuntimeOption | undefined; runtimes: RuntimeOption[] | undefined; save: (patch: { choice: string; model: string }) => Promise<void> }) {
  const [busy, setBusy] = useState(false), off = busy || !runtimes, pick = (choice: string, model: string) => { setBusy(true); void save({ choice, model }).finally(() => setBusy(false)); };
  return <span className="bot-models"><select className="bot-model" aria-label="执行入口" value={agent?.id ?? ''} disabled={off} onChange={e => {
      const next = runtimes?.find(r => r.id === e.target.value);
      if (next) pick(next.id, next.requiresModel ? next.models[0]!.id : '');
    }}>
      {!agent && <option value="">执行入口暂不可读</option>}{runtimes?.map(r => <option key={r.id} value={r.id} disabled={!r.ready}>{r.name}{!r.ready && '（不可用）'}</option>)}</select>
    <select className="bot-model" aria-label="模型" value={bot.model} disabled={off || !agent} onChange={e => pick(agent!.id, e.target.value)}>{!agent?.requiresModel && <option value="">默认模型</option>}
      {bot.model && !agent?.models.some(m => m.id === bot.model) && <option value={bot.model} disabled>{bot.model}（已下线）</option>}{agent?.models.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}</select></span>;
}
const Back = ({ go }: { go: () => void }) => <button type="button" className="bot-icon bot-back" aria-label="返回列表" onClick={go}><ChevronLeft size={20} aria-hidden="true"/></button>;

function One({ id, host, bots, runtimes, starting, started, go, changed, toast, tabs }: { id: string; tabs?: ReactNode; host: BotsHost; bots: BotSummary[]; runtimes: RuntimeOption[] | undefined; starting: boolean; started: () => void; go: (id: string | null) => void; changed: () => void; toast: (t: Toast) => void }) {
  const { api } = host, { data: bot, setData: setBot, error, again } = useRead(useCallback((s: AbortSignal) => api.read(id, s), [api, id]));
  const [busy, setBusy] = useState(false), talk = useRead(useCallback((s: AbortSignal) => api.talk(id, s), [api, id]), busy ? 1200 : 5000), [panel, setPanel] = useState(false), [sheet, setSheet] = useState(false);
  const was = useRef(''), now = talk.data?.busy ?? '';
  useEffect(() => { setBusy(!!now); if (was.current && !now) { again(); changed(); } was.current = now; }, [now, again, changed]);
  useEffect(() => { const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') setSheet(false); }; addEventListener('keydown', esc); return () => removeEventListener('keydown', esc); }, []);
  const act = async (work: () => Promise<BotTalk>) => { try { talk.setData(await work()); talk.again(); again(); changed(); started(); return true; } catch (e) { toast({ text: reason(e) }); return false; } };
  if (!bot) return <main className="bot-talk"><header><Back go={() => go(null)}/></header><p className="bot-quiet bot-page" role="status">{error ? error.message : '正在读取…'}</p></main>;
  if (bot.dormant) return <main className="bot-talk bot-own" aria-label={bot.name}><header><Back go={() => go(null)}/><span className="bot-who"><span><h2>{bot.name}</h2><small>{bot.builtin ? '还没有启用' : '模板，还没有创建'}</small></span></span></header>
    <Dormant bot={bot} runtimes={runtimes} configure={host.configure} activate={async ask => { const next = await api.activate(id, ask); setBot(next); talk.again(); changed(); }}/></main>;
  const lacking = bot.talks && !!runtimes && !runtimes.some(r => r.ready);
  const listed = bots.find(b => b.id === id), state: BotState = bot.paused ? 'off' : now ? 'work' : listed?.state === 'work' ? '' : listed?.state ?? '', home = host.homes[id];
  const agent = bot.choice ? runtimes?.find(r => r.id === bot.choice) : bot.builtin ? runtimes?.[0] : runtimes?.find(r => r.agent === bot.agent);
  const how = `${agent?.name ?? AGENT[bot.agent] ?? '执行入口暂不可读'} · ${agent?.models.find(m => m.id === bot.model)?.label ?? (bot.model || '默认模型')}`;
  const toggle = () => matchMedia('(min-width: 1161px)').matches ? setPanel(p => !p) : setSheet(s => !s);
  return <>
    <main className="bot-talk" aria-label={bot.name}><header><Back go={() => go(null)}/><button type="button" className="bot-who" aria-label={`查看 ${bot.name} 的资料`} onClick={toggle}><Face face={bot.face} size={38} state={state} grey={lacking}/><span><h2>{bot.name}</h2><small>{bot.talks ? STATE[state] + ' · ' : ''}{bot.job}</small></span></button>
      {tabs}
      <button type="button" className="bot-btn bot-more" aria-label="记忆与设置" onClick={toggle}><PanelRight size={16} aria-hidden="true"/><span>记忆与设置</span></button></header>
      {lacking && <div className="bot-ask bot-lacking"><b>还差一步：配置执行入口</b><p>我要用 Claude Code 或 Codex 来思考。配好以后回到这里，就能开始。</p><p className="bot-opts"><a className="bot-btn bot-main" href={host.configure.href} onClick={plainClick(host.configure.open)}>去配置</a></p></div>}
      {bot.talks ? <Talk bot={bot} bots={bots} talk={talk.data} host={host} how={how} model={bot.editable || bot.builtin || bot.given ? <ModelPick bot={bot} agent={agent} runtimes={runtimes} save={async patch => { try { setBot(await api.save(bot.id, patch)); changed(); } catch (e) { toast({ text: reason(e) }); } }}/> : how} starting={starting} act={act} go={go} retry={talk.again} error={talk.error?.message ?? ''}/>
        : <div className="bot-log"><article className="bot-msg"><p>它在{home ? ` ${home.label} ` : '所属的应用'}里和你对话。它记住的事在右边的资料里。</p>{home && <p className="bot-opts"><a className="bot-btn" href={home.href} onClick={plainClick(home.open)}>打开 {home.label}</a></p>}</article></div>}
    </main>
    <aside className="bot-panel" data-panel={panel} data-sheet={sheet} aria-label={`关于 ${bot.name}`}><button type="button" className="bot-icon bot-close" aria-label="关闭资料" onClick={() => setSheet(false)}><ChevronLeft size={20} aria-hidden="true"/></button>
      <Panel key={bot.id} bot={bot} state={state} host={host} update={(b: BotView) => { setBot(b); changed(); }} act={act} gone={() => { changed(); go(null); }} toast={toast}/></aside>
  </>;
}
