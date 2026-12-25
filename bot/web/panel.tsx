import { useState, type FormEvent } from 'react';
import { reason } from '../../ui/host.ts';
import { sayWhen } from '../src/schedule.ts';
import { newFace, sourceLabel, type BotMemoryChange, type BotNote, type BotState, type BotTalk, type BotView } from '../src/view.ts';
import type { BotsHost } from './bots-page.tsx';
import { Face } from './face.tsx';

export type Toast = { text: string; undo?: () => void };
type Props = { bot: BotView; state: BotState; host: BotsHost; update: (bot: BotView) => void; act: (work: () => Promise<BotTalk>) => Promise<boolean>; gone: () => void; toast: (t: Toast) => void };

/** What a Bot carries: when it wakes, what it reads, what it remembers, what it is for and what runs it. */
export function Panel({ bot, state, host, update, act, gone, toast }: Props) {
  const { api } = host, [busy, setBusy] = useState(false), [leaving, leave] = useState(false), [duty, setDuty] = useState<string | null>(null), [text, setText] = useState(''), [everyone, setEveryone] = useState(false), [changes, setChanges] = useState<BotMemoryChange[] | null>(null);
  const change = async (work: () => Promise<BotView>, done?: Toast) => { setBusy(true); try { update(await work()); if (done) toast(done); return true; } catch (error) { toast({ text: reason(error) }); return false; } finally { setBusy(false); } };
  const history = () => api.memoryHistory(bot.id).then(setChanges, error => toast({ text: reason(error) }));
  const undo = (row: string) => change(() => api.undo(bot.id, row), { text: '已撤销' }).then(() => { if (changes) void history(); });
  // The undo puts the very note back, with its date and where it came from.
  const forget = (n: BotNote) => change(() => api.forget(bot.id, n.id), { text: '已忘记', undo: () => void api.memoryHistory(bot.id).then(rows => { const row = rows.find(r => r.removed.includes(n.text)); if (row) void undo(row.id); }, error => toast({ text: reason(error) })) }).then(ok => { if (ok && changes) void history(); return ok; });
  return <>
    <div className="bot-id"><Face face={bot.face} size={92} state={state}/><h2>{bot.name}</h2><p>{bot.job}</p><button type="button" className="bot-x" disabled={busy} onClick={() => void change(() => api.save(bot.id, { face: newFace([bot.face.c]) }))}>换个样子</button></div>
    {!bot.builtin && <section><h3>定时</h3>{bot.routines.map(r => <div className="bot-item" key={r.id}><div>{r.title}<small>{sayWhen(r.when)}{r.last && `，上次 ${new Date(r.last.at).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' })}${r.last.quiet ? ' 没有新内容' : ''}`}</small>
        {!bot.paused && <button type="button" className="bot-x" disabled={state === 'work'} onClick={() => void act(() => api.run(bot.id, r.id))}>现在做一次</button>}</div>
      <Switch on={r.on} label={r.title} disabled={busy} flip={() => void change(() => api.save(bot.id, { routines: bot.routines.map(x => x.id === r.id ? { ...x, on: !r.on } : x) }), { text: `「${r.title}」已${r.on ? '暂停' : '恢复'}` })}/></div>)}
      {!bot.routines.length && <p className="bot-quiet">没有定时。直接说「每天早上 9 点告诉我…」就能加上。</p>}</section>}
    {!bot.builtin && <section><h3>看什么</h3>{bot.sources.map((s, i) => <div className="bot-item" key={i}><div>{sourceLabel(s)}</div><button type="button" className="bot-x" disabled={busy} aria-label={'不再看：' + sourceLabel(s)}
        onClick={() => void change(() => api.save(bot.id, { sources: bot.sources.filter((_, n) => n !== i) }), { text: '不再看这个', undo: () => void change(() => api.save(bot.id, { sources: bot.sources })) })}>去掉</button></div>)}
      {!bot.sources.length && <p className="bot-quiet">只看你发给它的内容。可以说「以后也看 owner/name 的 PR」。</p>}</section>}
    <section><h3>长期记忆</h3>{bot.notes.map(n => <div className="bot-item" key={n.id}><div>{n.text}<small>{n.everyone ? '所有 Bot 都知道，' : ''}{new Date(n.createdAt).toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' })} {n.from === 'page' ? '你添加的' : '对话中记住的'}</small></div>
        <button type="button" className="bot-x" disabled={busy} aria-label={'忘记：' + n.text} onClick={() => void forget(n)}>忘记</button></div>)}
      {!bot.notes.length && <p className="bot-quiet">还没有记住什么。</p>}
      <form onSubmit={(e: FormEvent) => { e.preventDefault(); void change(() => api.remember(bot.id, text, everyone), { text: '记住了' }).then(ok => { if (ok) setText(''); }); }}>
        <div className="bot-add"><input aria-label="让它记住" placeholder="让它记住一件事" value={text} onChange={e => setText(e.target.value)}/><button className="bot-btn" disabled={busy || !text.trim()}>记住</button></div>
        <label className="bot-check"><input type="checkbox" checked={everyone} onChange={e => setEveryone(e.target.checked)}/>所有 Bot 都知道</label></form>
      <details onToggle={e => { if (e.currentTarget.open) void history(); else setChanges(null); }}><summary className="bot-quiet">修改记录</summary>
        {changes?.map(c => <div className="bot-item" key={c.id}><div>{[...c.added.map(t => '记住：' + t), ...c.removed.map(t => '忘记：' + t)].join('；')}
            <small>{new Date(c.at).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' })} {{ page: '你在这里改的', talk: '对话中改的', undo: '撤销的结果' }[c.by]}</small></div>
          <button type="button" className="bot-x" disabled={busy} aria-label={'撤销这次修改'} onClick={() => void undo(c.id)}>撤销</button></div>)}
        {changes && !changes.length && <p className="bot-quiet">还没有修改过。</p>}</details></section>
    <section><h3>职责{bot.editable && duty === null && <button type="button" onClick={() => setDuty(bot.duty)}>修改</button>}</h3>
      {duty === null ? bot.builtin && bot.id !== 'chief' ? <p className="bot-quiet">随产品一起更新，不能在这里修改。</p> : bot.given ? <p className="bot-quiet">在「职责与版本」里查看和修改。发布新版本后，下一句话就按新的来。</p> : <div className="bot-duty">{bot.duty}</div>
        : <form onSubmit={e => { e.preventDefault(); void change(() => api.save(bot.id, { duty }), { text: '职责已更新，下一句话开始生效' }).then(ok => { if (ok) setDuty(null); }); }}>
          <textarea rows={10} aria-label="职责" value={duty} onChange={e => setDuty(e.target.value)}/><div className="bot-opts"><button className="bot-btn bot-main" disabled={busy || !duty.trim()}>保存</button><button type="button" className="bot-btn" onClick={() => setDuty(null)}>取消</button></div></form>}</section>
    <section><h3>权限</h3><p className="bot-quiet">只读资料和回答，不能替你操作。</p>
      {!bot.builtin && <div className="bot-item"><div>{bot.paused ? '已停用，不会定时醒来' : '启用中'}</div><Switch on={!bot.paused} label="启用" disabled={busy} flip={() => void change(() => api.save(bot.id, { paused: !bot.paused }))}/></div>}</section>
    {!bot.builtin && !bot.given && <section><h3>删除</h3>{leaving ? <><p className="bot-quiet">它的对话、定时和自己的记忆会一起删掉，找不回来。它让所有 Bot 都知道的事会保留。</p>
      <div className="bot-opts"><button type="button" className="bot-btn bot-danger" disabled={busy} onClick={() => { setBusy(true); api.remove(bot.id).then(() => { toast({ text: `已删除 ${bot.name}` }); gone(); }, error => { toast({ text: reason(error) }); setBusy(false); leave(false); }); }}>确认删除</button><button type="button" className="bot-btn" disabled={busy} onClick={() => leave(false)}>不了</button></div></>
      : <button type="button" className="bot-btn" onClick={() => leave(true)}>删除 {bot.name}</button>}</section>}
  </>;
}
const Switch = ({ on, label, disabled, flip }: { on: boolean; label: string; disabled: boolean; flip: () => void }) => <button type="button" className="bot-switch" role="switch" aria-checked={on} aria-label={label} disabled={disabled} onClick={flip}/>;
