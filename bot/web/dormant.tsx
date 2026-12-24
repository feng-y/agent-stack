import { useState } from 'react';
import { plainClick, reason, type RuntimeOption } from '../../ui/host.ts';
import { sayWhen } from '../src/schedule.ts';
import { sourceLabel, type BotView } from '../src/view.ts';
import type { BotHome } from './bots-page.tsx';
import { Face } from './face.tsx';

/** A Bot that came with the product. It says what it would do, and what it needs before it can. */
export function Dormant({ bot, runtimes, configure, activate }: { bot: BotView; runtimes: RuntimeOption[] | undefined; configure: BotHome; activate: (ask: { choice: string; model: string; repo: string }) => Promise<void> }) {
  const verb = bot.builtin ? '启用' : '创建', usable = runtimes?.filter(r => r.ready) ?? [], needsRepo = bot.sources.some(s => s.kind === 'github' && !s.repo);
  const [chosen, setChoice] = useState(''), [model, setModel] = useState(''), [repo, setRepo] = useState(''), [busy, setBusy] = useState(false), [error, setError] = useState('');
  // Set up once in the settings, a Runtime is offered here by itself; the person still decides to enable.
  const choice = chosen || usable[0]?.id || '', picked = usable.find(r => r.id === choice), submit = async () => { setBusy(true); setError(''); try { await activate({ choice, model, repo }); } catch (e) { setError(reason(e)); setBusy(false); } };
  return <div className="bot-page"><form className="bot-dormant" aria-label={verb + ' ' + bot.name} onSubmit={e => { e.preventDefault(); void submit(); }}>
    <div className="bot-plan-head"><Face face={bot.face} size={64} grey={bot.builtin}/><span><b>{bot.name}</b><small>{bot.job}</small></span></div>
    <dl><dt>什么时候做</dt><dd>{bot.routines.length ? bot.routines.map(r => <span className="bot-line" key={r.id}>{sayWhen(r.when)}，{r.title}</span>) : '你找它的时候'}</dd>
      <dt>看什么</dt><dd>{bot.sources.length ? bot.sources.map((s, i) => <span className="bot-line" key={i}>{sourceLabel(s)}</span>) : '只看你发给它的内容'}</dd>
      <dt>职责</dt><dd><details><summary>查看完整职责</summary><div className="bot-duty">{bot.duty}</div></details></dd></dl>
    {runtimes && !usable.length ? <div className="bot-ask"><b>还差一步：配置执行入口</b><p>它要用 Claude Code 或 Codex 来思考。配好以后回到这里，就能{verb}。</p><p className="bot-opts"><a className="bot-btn bot-main" href={configure.href} onClick={plainClick(configure.open)}>去配置</a></p></div> : <>
    <fieldset disabled={busy}><legend>{usable.length && !needsRepo ? `可以${verb}了` : `${verb}前需要`}</legend>
      <label>执行入口<select required value={choice} onChange={e => { setChoice(e.target.value); setModel(''); }}>{!usable.length && <option value="">正在读取…</option>}{usable.map(r => <option key={r.id} value={r.id}>{r.name}</option>)}</select></label>
      <label>模型<select value={model} disabled={!picked} onChange={e => setModel(e.target.value)}><option value="">默认模型</option>{picked?.models.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}</select></label>
      {needsRepo && <label>GitHub 仓库<input required value={repo} onChange={e => setRepo(e.target.value)} placeholder="owner/name" autoComplete="off" spellCheck={false}/></label>}</fieldset>
    <div className="bot-opts"><button className="bot-btn bot-main" disabled={busy || !choice || needsRepo && !repo.trim()}>{busy ? `正在${verb}…` : verb}</button></div></>}
    {error && <p role="alert">{error}</p>}
    <p className="bot-quiet">{verb}前它不会醒来，也不会用到你的额度。它只读资料和回答，不能替你操作。</p>
  </form></div>;
}
