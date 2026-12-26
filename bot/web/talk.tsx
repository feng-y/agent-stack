import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { ArrowUp, Bookmark, Clock } from 'lucide-react';
import { reason } from '../../ui/host.ts';
import { sayWhen } from '../src/schedule.ts';
import { BOT_TEMPLATES, templateBot } from '../src/templates.ts';
import { sourceLabel, type BotCard, type BotEntry, type BotTaskCard, type BotSummary, type BotTalk, type BotView } from '../src/view.ts';
import type { BotsHost } from './bots-page.tsx';
import { Face } from './face.tsx';

const day = (t: number) => { const d = new Date(t), now = new Date(), days = Math.round((new Date(now).setHours(0, 0, 0, 0) - new Date(t).setHours(0, 0, 0, 0)) / 864e5); return days === 0 ? '今天' : days === 1 ? '昨天' : d.toLocaleDateString('zh-CN', { month: 'long', day: 'numeric', ...(d.getFullYear() !== now.getFullYear() ? { year: 'numeric' } : {}) }); };

export type TalkProps = { bot: BotView; bots: BotSummary[]; talk: BotTalk | undefined; host: BotsHost; how: string; model: ReactNode; starting: boolean; act: (work: () => Promise<BotTalk>) => Promise<boolean>; go: (id: string) => void; retry: () => void; error: string };

/** One Bot's conversation. It has no beginning to choose and no end: there is only this one. */
export function Talk({ bot, bots, talk, host, how, model, starting, act, go, retry, error }: TalkProps) {
  const log = useRef<HTMLDivElement>(null), stay = useRef(true), entries = talk?.entries ?? [], last = entries.at(-1), chief = bot.id === 'chief';
  useLayoutEffect(() => { if (stay.current && log.current) log.current.scrollTop = log.current.scrollHeight; }, [last?.id, last?.card?.state, last?.card?.draft.face, last?.task?.state, talk?.busy, starting]);
  const waiting = chief ? bots.filter(b => b.state === 'need' && b.id !== 'chief') : [];
  const templates = BOT_TEMPLATES.filter(t => !t.main && !bots.some(b => b.id === templateBot(t.id)));
  const kits = chief && !talk?.busy && (starting || entries.length <= 1);
  return <>
    <div className="bot-log" ref={log} role="log" aria-label={`和 ${bot.name} 的对话`} onScroll={e => { const x = e.currentTarget; stay.current = x.scrollHeight - x.scrollTop - x.clientHeight < 80; }}>
      {!talk && <p className="bot-quiet">{error || '正在读取…'} {error && <button type="button" className="bot-btn" onClick={retry}>重试</button>}</p>}
      {entries.map((e, i) => <div key={e.id}>{e.at > 0 && day(e.at) !== (entries[i - 1]?.at ? day(entries[i - 1]!.at) : '') && <p className="bot-day">{day(e.at)}</p>}
        <Entry originals={e.task?.state === 'open' ? entries.slice(0, i).filter(x => x.from === 'me') : []} entry={e} last={e === last} host={host} how={how} bot={bot} bots={bots} act={act} go={go} busy={!!talk?.busy}/></div>)}
      {waiting.map(b => <article className="bot-msg" key={b.id}><p>{b.name}在等你决定：{b.line}</p><p className="bot-opts"><button type="button" className="bot-btn" onClick={() => go(b.id)}>去看看{b.name}</button></p></article>)}
      {kits && <details className="bot-msg" open={starting}><summary>从模板创建长期工作的 Bot</summary>
        <div className="bot-kits">{templates.map(t => <button type="button" className="bot-kit" key={t.id} title={t.job} onClick={() => go(templateBot(t.id))}><Face face={t.face} size={32}/><span><b>{t.name}</b><small>{t.about}</small></span></button>)}</div></details>}
      {talk?.busy && <p className="bot-busy" role="status"><span className="bot-turning"/>{talk.busy}</p>}
      {talk && !entries.length && <p className="bot-quiet">和{bot.name}说点什么。</p>}
    </div>
    <Write bot={bot} host={host} model={model} need={!!(last?.ask && !last.ask.done)} send={text => { stay.current = true; return act(() => host.api.say(bot.id, text)); }} starting={starting}/>
  </>;
}

type EntryProps = { originals: BotEntry[]; entry: BotEntry; last: boolean; bot: BotView; bots: BotSummary[]; host: BotsHost; how: string; busy: boolean; act: TalkProps['act']; go: TalkProps['go'] };
function Entry({ originals, entry: e, last, bot, bots, host, how, busy, act, go }: EntryProps) {
  const { api } = host, say = (text: string) => void act(() => api.say(bot.id, text));
  if (e.from === 'me') return <div className="bot-msg bot-me">{e.text}</div>;
  return <article className="bot-msg" data-from={e.from}>
    {e.why && <p className="bot-why"><Clock size={13} aria-hidden="true"/>{e.why}</p>}
    {e.from === 'task' && <p className="bot-why">{e.report?.state === 'not_started' ? '派出的 Task 没有启动' : '派出的 Task 结束了，这是它留下的结论'}</p>}
    {e.from === 'error' ? <p role="alert">{e.text}</p> : e.text && host.message(e.text)}
    {e.steps && <details className="bot-steps"><summary>看了 {e.steps.length} 处资料{e.steps.some(s => !s.ok) && `，${e.steps.filter(s => !s.ok).length} 处没有读到`}</summary><ul>{e.steps.map((s, i) => <li key={i} data-ok={s.ok}>{s.text}</li>)}</ul></details>}
    {e.hello && last && bot.routines.length > 0 && !busy && <p className="bot-opts"><button type="button" className="bot-btn" onClick={() => void act(() => api.run(bot.id, bot.routines[0]!.id))}>现在先做一次：{bot.routines[0]!.title}</button></p>}
    {e.task && <TaskCard task={e.task} originals={originals} host={host} busy={busy} press={(what, messages) => act(() => api.task(bot.id, e.id, what, messages))}/>}
    {e.card && <Card entry={e.id} card={e.card} how={how} bots={bots} api={api} here={bot.id} act={act} go={go}/>}
    {e.kept?.map(n => <p key={n.id}><span className="bot-kept"><Bookmark size={13} aria-hidden="true"/>记住了：{n.text}{n.everyone && '（所有 Bot 都知道）'}<button type="button" onClick={() => void act(async () => { await api.forget(bot.id, n.id); return api.talk(bot.id); })}>撤销</button></span></p>)}
    {e.ask && (e.ask.done ? <><p className="bot-asked">{e.ask.question}</p>{!e.ask.options.some(o => o.label === e.ask!.done) ? null : <p className="bot-quiet">你选了「{e.ask.done}」</p>}</> : <Ask question={e.ask.question}>{e.ask.options.map((o, i) => <button type="button" className={'bot-btn' + (i ? '' : ' bot-main')} key={i} disabled={busy} onClick={() => say(o.label)}>{o.label}{o.hint && <small>{o.hint}</small>}</button>)}</Ask>)}
    {e.clash && (e.clash.done ? <p className="bot-quiet">{e.clash.done === 'new' ? `已改为：${e.clash.text}` : `没有改，还是：${e.clash.old.text}`}</p> : <Ask question="这和我之前记住的不一样，以哪个为准？">
      <button type="button" className="bot-btn bot-main" onClick={() => void act(() => api.settle(bot.id, e.id, 'new'))}>改成：{e.clash.text}</button>
      <button type="button" className="bot-btn" onClick={() => void act(() => api.settle(bot.id, e.id, 'old'))}>保留：{e.clash.old.text}</button></Ask>)}
  </article>;
}
const Ask = ({ question, children }: { question: string; children: ReactNode }) => <div className="bot-ask"><b>{question}</b><div className="bot-opts">{children}</div></div>;

function Card({ entry, card: { draft, bot, changed, state, made }, how, bots, api, here, act, go }: { entry: string; card: BotCard; how: string; bots: BotSummary[]; api: BotsHost['api']; here: string; act: TalkProps['act']; go: TalkProps['go'] }) {
  const [repo, setRepo] = useState(''), unfilled = draft.sources.some(s => s.kind === 'github' && !s.repo), press = (what: 'make' | 'look' | 'drop') => void act(() => api.card(here, entry, what, repo));
  if (state === 'made') return made && made !== here && bots.some(b => b.id === made) ? <p className="bot-opts"><button type="button" className="bot-btn" onClick={() => go(made)}>{bot ? '已改好，去看看' : '去和'}{draft.name}{bot ? '' : '打个招呼'}</button></p> : <p className="bot-quiet">已改好</p>;
  if (state !== 'open') return <p className="bot-quiet">{state === 'old' ? '已被后面的卡片代替' : bot ? '没有改' : '没有创建'}</p>;
  const mark = (key: typeof changed[number], value: ReactNode) => changed.includes(key) ? <mark>{value}</mark> : value, shown = (key: typeof changed[number]) => !bot || changed.includes(key);
  return <form className="bot-plan" aria-label={bot ? `修改 ${draft.name}` : `新的 Bot：${draft.name}`} onSubmit={e => { e.preventDefault(); press('make'); }}>
    <div className="bot-plan-head"><Face face={draft.face} size={64}/><span><b>{mark('name', draft.name)}</b><small>{bot ? '还没改，确认后生效' : '还没创建，要改哪里直接说'}</small></span></div>
    <dl>{shown('job') && <><dt>做什么</dt><dd>{mark('job', draft.job)}</dd></>}
      {shown('duty') && <><dt>职责</dt><dd><details><summary>{mark('duty', '查看完整职责')}</summary><div className="bot-duty">{draft.duty}</div></details></dd></>}
      {shown('routines') && <><dt>定时</dt><dd>{mark('routines', draft.routines.length ? draft.routines.map((r, i) => <span className="bot-line" key={i}>{sayWhen(r.when)}，{r.title}{!r.on && '（已暂停）'}</span>) : '不会自己醒来')}</dd></>}
      {shown('sources') && <><dt>看什么</dt><dd>{mark('sources', draft.sources.length ? draft.sources.map((s, i) => <span className="bot-line" key={i}>{sourceLabel(s)}</span>) : '只看你发给它的内容')}</dd></>}
      {unfilled && <><dt><label htmlFor={'repo-' + entry}>仓库</label></dt><dd><input id={'repo-' + entry} required value={repo} onChange={e => setRepo(e.target.value)} placeholder="owner/name" autoComplete="off" spellCheck={false}/></dd></>}
      {!bot && <><dt>运行方式</dt><dd>{how}，只读资料和回答，不能替你操作</dd></>}</dl>
    <div className="bot-opts"><button className="bot-btn bot-main" disabled={unfilled && !repo.trim()}>{bot ? '确认修改' : '创建'}</button>{!bot && <button type="button" className="bot-btn" onClick={() => press('look')}>换个样子</button>}<button type="button" className="bot-btn" onClick={() => press('drop')}>不用了</button></div>
  </form>;
}

function TaskCard({ task, originals, host, busy, press }: {
  task: BotTaskCard; originals: BotEntry[]; host: BotsHost; busy: boolean;
  press: (what: 'send' | 'record' | 'drop', messages: string[]) => Promise<boolean>;
}) {
  const [selected, select] = useState(() => task.message && originals.some(e => e.id === task.message) ? [task.message] : []);
  const [saving, save] = useState(false);
  if (task.state === 'made' && task.thread && host.taskView) return host.taskView(task.thread, task.channel, task.title);
  if (task.state !== 'open') return <p className="bot-quiet">{{ sent: `正在「${task.channel}」登记任务…`, made: `任务「${task.title}」已登记。`, failed: `没有派出：${task.error ?? ''}`, gone: '没有派出', old: '已被后面的卡片代替' }[task.state]}</p>;
  const submit = async (action: 'send' | 'record' | 'drop') => {
    if (busy || saving) return;
    save(true);
    try { await press(action, selected); } finally { save(false); }
  };
  return <section className="bot-plan" aria-label={`交办任务：${task.title}`}>
    <div className="bot-plan-head"><span><b>{task.title}</b><small>尚未创建。要改哪里，直接在对话里说。</small></span></div>
    <dl><dt>项目</dt><dd>{task.channel}</dd><dt>目标</dt><dd>{task.goal}</dd><dt>验收</dt><dd>{task.acceptance}</dd>
      {!!originals.length && <><dt>原文</dt><dd><details><summary>随任务发送 {selected.length} 条消息 · 查看或更改</summary>
        <p className="bot-quiet">勾选的原文会交给 Agent。请先移除密钥等敏感信息。</p><div className="bot-originals">{originals.slice().reverse().map(e => <label key={e.id}>
          <input type="checkbox" checked={selected.includes(e.id)} onChange={event => select(event.target.checked ? [...selected, e.id] : selected.filter(id => id !== e.id))}/>
          <span className="bot-duty">{e.text}</span></label>)}</div>
      </details></dd></>}
      <dt>权限</dt><dd>开始执行后，Agent 可以在工作副本中读写代码。合入和发布需另行确认。仅登记不会启动 Agent。</dd></dl>
    <div className="bot-opts">{(['send','record','drop'] as const).map(action =>
      <button key={action} type="button" disabled={busy || saving} className={'bot-btn' + (action === 'send' ? ' bot-main' : '')} onClick={() => void submit(action)}>
        {{ send: '开始执行', record: '仅登记', drop: '不用了' }[action]}</button>)}</div>
  </section>;
}

function Write({ bot, host, model, need, send, starting }: { bot: BotView; host: BotsHost; model: ReactNode; need: boolean; send: (text: string) => Promise<boolean>; starting: boolean }) {
  const key = 'bot-draft:' + bot.id, box = useRef<HTMLTextAreaElement>(null);
  const [text, put] = useState(() => host.keep.get(key) ?? ''), [busy, setBusy] = useState(false), set = (v: string) => { put(v); host.keep.set(key, v); };
  useEffect(() => { if (starting) box.current?.focus(); }, [starting]);
  const [fileError, setFileError] = useState('');
  const file = useRef<HTMLInputElement>(null);
  const submit = async () => { const mine = text.trim(); if (!mine || busy || bot.paused) return; setBusy(true); if (await send(mine)) set(''); setBusy(false); };
  return <div className="bot-write"><form onSubmit={e => { e.preventDefault(); void submit(); }}>
    {fileError && <p role="alert">{fileError}</p>}
    <textarea ref={box} rows={2} aria-label={'发给 ' + bot.name} disabled={bot.paused} value={text} onChange={e => { setFileError(''); set(e.target.value); }}
      placeholder={bot.id === 'chief' ? '粘贴方案，或告诉我想交办什么' : bot.paused ? '已停用，启用后可以对话' : need ? '也可以直接用自己的话回答' : '交代一件事，或者问它'}
      onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void submit(); } }}/>
    <div className="bot-bar">{bot.id === 'chief' && <>
      <input hidden aria-label="选择方案文件" ref={file} type="file" accept=".md,.txt,text/plain,text/markdown" onChange={async event => {
        const doc = event.target.files?.[0]; event.target.value = '';
        if (!doc) return;
        setFileError('');
        if (doc.size > 60000) return setFileError('文件超过 60000 字节，请选择需要的段落。');
        setBusy(true);
        try {
          const content = new TextDecoder('utf-8', { fatal: true }).decode(await doc.arrayBuffer());
          if (!content.trim() || content.includes('\0')) throw Error();
          const next = [box.current?.value, content].filter(Boolean).join('\n\n');
          if (new TextEncoder().encode(next).length > 60000) return setFileError('合并后超过 60000 字节，请缩短草稿。');
          set(next); box.current?.focus();
        } catch { setFileError('请选取非空的 UTF-8 文本文件。'); }
        finally { setBusy(false); }
      }}/>
      <button type="button" className="bot-btn" disabled={busy || bot.paused} onClick={() => file.current?.click()}>导入方案</button>
    </>}{typeof model === 'string' ? <span>{model}</span> : model}<button type="submit" className="bot-send" aria-label="发送" disabled={busy || bot.paused || !text.trim()}><ArrowUp size={16} aria-hidden="true"/></button></div></form></div>;
}
