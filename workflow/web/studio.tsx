import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode, type RefObject } from 'react';
import type { RuntimeOption } from '../../ui/host.ts';
import { GATE, type Definition } from '../src/definition.ts';
import type { Run, RunProposal, Saved, Scenario } from '../src/types.ts';
import type { Known, WorkflowApi } from './api.ts';
import { changesOf } from './changes.ts';
import { Graph, inputsOf, outputsOf } from './graph.tsx';
import { RunView, time } from './runs.tsx';
import type { TemplateKey } from './templates.ts';

export type Tab = 'graph' | 'source' | 'debug' | 'versions' | 'run';
/** `change` waits for the person; `base` is the draft it was made for. */
export type Message = { role: 'user' | 'assistant'; text: string; updated?: boolean; list?: string[]; change?: Definition; base?: Definition; settled?: string; remembered?: string[]; launch?: RunProposal & { key: string; runId?: string; root?: string } };

const TABS: [Tab, string][] = [['graph', '执行图'], ['source', 'DSL'], ['debug', '调试'], ['versions', '版本']];
const SUGGEST: Partial<Record<TemplateKey, string[]>> = { release: ['取消 X 集群全量后的观察', '将单机改为 2 台', '观察窗口改为 10 分钟', '将构建分支改为 dev'], build: ['将构建分支改为 dev', '将版本设置为 v1.3.0'] };
const STARTERS: [TemplateKey, string, string][] = [['release', '渐进式发布', '镜像 → 工单 → 审批 → Canary'], ['build', '构建镜像', '分支 → 编译 → 版本'], ['delivery', '研发交付', '开发 → Review → 回测 → 合入'], ['support', '客户支持', '问题调查 → 审核 → 答复']];
const sendKey = (send: () => void) => (e: KeyboardEvent) => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') send(); };

export type ModelChoice = { runtimes: RuntimeOption[] | null; failed: boolean; missing?: boolean; value: string; onChange: (value: string) => void };
/** The value is [runtime id, model id] as JSON, or empty for automatic. */
export function ModelPicker({ runtimes, failed, missing, value, onChange }: ModelChoice) {
  const usable = runtimes?.some(r => r.ready) ?? false;
  const [choice = '', model = ''] = JSON.parse(usable && value ? value : '[]') as string[], picked = runtimes?.find(r => r.id === choice);
  return <span className="modelpick"><select aria-label="执行入口" disabled={!usable} value={missing ? ':missing' : choice} onChange={e => {
      const next = runtimes?.find(r => r.id === e.target.value);
      onChange(next ? JSON.stringify([next.id, next.requiresModel ? next.models[0]!.id : '']) : '');
    }}>
      {missing && <option disabled value=":missing">请重新选择</option>}
      <option value="">{failed ? '暂不可读' : !runtimes ? '正在读取…' : usable ? '自动选择' : '没有可用的程序'}</option>{usable && runtimes!.map(r => <option key={r.id} value={r.id} disabled={!r.ready}>{r.name}{!r.ready && '（不可用）'}</option>)}</select>
    {picked && <select aria-label="模型" value={model} onChange={e => onChange(JSON.stringify([choice, e.target.value]))}>{!picked.requiresModel && <option value="">默认模型</option>}{picked.models.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}</select>}</span>;
}

export function Welcome({ text, setText, note, busy, models, onSend, onStarter, onMemory, conversation }: { conversation?: ReactNode; text: string; setText: (text: string) => void; note: string; busy: boolean; models: ModelChoice; onSend: () => void; onStarter: (key: TemplateKey) => void; onMemory: () => void }) {
  const box = useRef<HTMLTextAreaElement>(null);
  useEffect(() => { box.current?.focus(); }, []);
  return <div className="welcome">{conversation ?? <h2>你想怎样工作？说一句就行</h2>}
    <div className="homecomposer"><textarea ref={box} rows={4} aria-label="描述工作流程" placeholder="例如：构建镜像，创建上线单，审批后单机发布，观察指标再扩量…" value={text} onChange={e => setText(e.target.value)} onKeyDown={sendKey(onSend)}/><div className="row"><button type="button" onClick={onMemory}>记忆</button><span className="push"/><ModelPicker {...models}/><button type="button" className="primary" disabled={busy} onClick={onSend}>{busy ? '处理中…' : conversation ? '发送' : '生成流程'}</button></div></div>
    <p className="hint homenote" role="status">{note}</p>{!conversation && <><p className="hint starters">也可以从模板开始：</p><div className="startergrid">{STARTERS.map(([key, title, steps]) => <button type="button" key={key} data-starter={key} onClick={() => onStarter(key)}><b>{title}</b><span>{steps}</span></button>)}</div></>}</div>;
}

export type StudioProps = {
  run?: ReactNode; onReviewRun: (index: number) => void; api: WorkflowApi; draft: Definition; errors: string[]; known: Known; saved: Saved | undefined; template: TemplateKey | null; messages: Message[]; busy: boolean; models: ModelChoice;
  tab: Tab; onTab: (tab: Tab) => void; selected: string; onSelected: (id: string) => void; prompt: string; setPrompt: (text: string) => void; promptBox: RefObject<HTMLTextAreaElement | null>;
  simulation: Run | null; onSimulate: (scenarios: Record<string, Scenario>) => Promise<void>; onSend: () => void; onSettle: (index: number, apply: boolean) => void; onMemory: () => void;
  onPublish: () => void; publishing: boolean; onRun: (version: number) => void; onEdit: (version: number) => void; onDefault: (version: number) => Promise<void>; toast: (text: string) => void;
};

export function Studio(p: StudioProps) {
  const { draft, known, tab } = p, [details, setDetails] = useState(false), valid = !p.errors.length;
  const ask = (text: string) => { p.setPrompt(text); p.promptBox.current?.focus(); };
  return <><div className="studio-tabs">{(p.run ? [...TABS, ['run', '运行'] as [Tab, string]] : TABS).map(([id, title]) => <button type="button" key={id} className={tab === id ? 'active' : ''} aria-pressed={tab === id} onClick={() => p.onTab(id)}>{title}</button>)}<div className="push"/><small>{draft.id} · 草稿</small></div>
    <div className={'studio-grid' + (details ? ' details-open' : '')}><Chat {...p} ask={ask}/>
      <div className="center">
        {tab === 'run' && p.run}
        {tab === 'graph' && <div><div className="canvasbar"><span>工作流执行图</span><span className="push"/><span className="pill muted">{draft.nodes.length} 节点 · {draft.edges.length} 连接</span></div><div className="canvas"><Graph definition={draft} ops={known.ops} selected={p.selected} onSelect={id => { p.onSelected(id); setDetails(true); }}/></div></div>}
        {tab === 'source' && <div><div className="canvasbar"><span>唯一 Workflow 定义</span><span className="push"/><span className="pill muted">只读 · 通过 Chat 修改</span></div><div className="sourcebody"><p className="hint">服务端保存和执行的就是这份 JSON。要修改请用 Chat。</p><textarea aria-label="Workflow 定义" spellCheck={false} readOnly value={JSON.stringify(draft, null, 2)}/></div></div>}
        {tab === 'debug' && <Debug {...p}/>}
        {tab === 'versions' && <Versions {...p} valid={valid}/>}
        {tab !== 'run' && <div className="diagnostic"><strong>Compiler</strong><span className={'pill ' + (valid ? 'green' : 'red')}>{p.errors.length} errors</span><span className="hint">{valid ? '引用、类型、审批绑定、分支和结束都通过' : p.errors.join(' · ')}</span></div>}</div>
      {details && <Inspector definition={draft} known={known} id={p.selected} onClose={() => setDetails(false)} onAsk={title => { setDetails(false); ask(`调整「${title}」：`); }}/>}</div></>;
}

function Chat({ draft, template, messages, busy, models, prompt, setPrompt, promptBox, onSend, onSettle, onMemory, onReviewRun, ask }: StudioProps & { ask: (text: string) => void }) {
  const log = useRef<HTMLDivElement>(null);
  useEffect(() => { log.current!.scrollTop = log.current!.scrollHeight; }, [messages, busy]);
  return <aside className="panel assistant"><div className="panelhead chathead"><div><strong>对话</strong><p>直接说要改什么</p></div><button type="button" onClick={onMemory}>记忆</button></div>
    <div className="chat" ref={log} role="log" aria-label="对话">{messages.map((m, i) => <div key={i} className={'chatmsg ' + m.role}>{m.role === 'assistant' && <strong>Workflow Bot</strong>}<p>{m.text}</p>{m.list && <ul className="changes">{m.list.map(c => <li key={c}>{c}</li>)}</ul>}
      {m.change && !m.settled ? <div className="row"><button type="button" className="primary" onClick={() => onSettle(i, true)}>应用</button><button type="button" onClick={() => onSettle(i, false)}>放弃</button></div>
        : m.settled ? <span className={'pill gap-8 ' + (m.updated ? 'blue' : 'muted')}>{m.settled}</span> : m.role === 'assistant' && m.updated && <span className="pill gap-8 blue">已更新草稿</span>}
      {m.launch && <RunCard launch={m.launch} onReview={() => onReviewRun(i)}/>}
      {m.remembered && m.remembered.length > 0 && <p className="hint">已记住：{m.remembered.join('；')}</p>}</div>)}{busy && <div className="chatmsg assistant" role="status"><strong>Workflow Bot</strong><p>正在处理…</p></div>}</div>
    <div className="suggestions">{((template && SUGGEST[template]) ?? ['补充回测检查', '确认后再执行']).map(text => <button type="button" key={text} onClick={() => ask(text)}>{text}</button>)}</div>
    <div className="promptbox"><textarea ref={promptBox} rows={4} aria-label="修改 Workflow" placeholder="继续描述要修改的内容…" value={prompt} onChange={e => setPrompt(e.target.value)} onKeyDown={sendKey(onSend)}/><div className="row"><span className="hint chatcontext">上下文：{draft.title}</span><span className="push"/><ModelPicker {...models}/><button type="button" className="primary" disabled={busy} onClick={onSend}>{busy ? '处理中…' : '发送'}</button></div></div><div className="smallprint">由 Workflow Bot 提出变更，你应用后才生效。</div></aside>;
}

export function RunCard({ launch, onReview }: { launch: NonNullable<Message['launch']>; onReview: () => void }) {
  return <div className="row wrap"><code>{launch.version}</code>
    {launch.runId ? <span className="pill green">已启动</span> : <button type="button" className="primary" onClick={onReview}>核对并运行</button>}
  </div>;
}

function Inspector({ definition, known, id, onClose, onAsk }: { definition: Definition; known: Known; id: string; onClose: () => void; onAsk: (title: string) => void }) {
  const n = definition.nodes.find(x => x.id === id) ?? definition.nodes[0]!, bindings = Object.entries(n.bindings ?? {}), title = (to: string) => definition.nodes.find(x => x.id === to)?.title ?? to;
  return <aside className="panel inspector" aria-label="节点详情"><div className="panelhead row"><div><strong>节点详情</strong><p>{n.id} · {n.call}</p></div><span className="push"/><button type="button" aria-label="关闭详情" onClick={onClose}>×</button></div>
    <div><h3 className="gap-7">{n.title}</h3><div className="pill blue">{known.ops[n.call]?.workflow ? '调用 Workflow' : '执行节点'}</div>
      <div className="subcard"><strong>参数</strong>{Object.entries(n.config ?? {}).map(([k, v]) => <div key={k} className="inspect-data"><small>{k}</small><b>{String(v)}</b></div>)}</div>
      <div className="subcard"><strong>输入映射</strong>{bindings.length ? bindings.map(([k, v]) => <div key={k} className="binding">{k}<code>{v}</code></div>) : <p className="hint">通过当前定义中的节点配置提供输入。</p>}</div>
      <div className="subcard"><strong>下一步</strong>{definition.edges.filter(e => e.from === n.id).map(e => <div key={e.when} className="hint">{e.when} · {title(e.to)}</div>)}</div><button type="button" className="primary" onClick={() => onAsk(n.title)}>在当前 Chat 中调整</button></div>
    <div className="subcard"><strong>执行契约</strong><div className="fields"><div><b>输入</b><br/>{inputsOf(n.call, known.ops)}</div><div><b>输出</b><br/>{outputsOf(n.call, known.ops)}</div><div><b>版本</b><br/>{n.call}</div></div></div><div className="subcard"><strong>调用边界</strong><p className="hint">Workflow 版本与参数在执行前固定。业务 OP 来自已接入的能力；授权来自调用者，不由 Prompt 产生。</p></div></aside>;
}

function Debug({ api, draft, errors, simulation, onSimulate }: StudioProps) {
  const [scenarios, setScenarios] = useState<Record<string, Scenario>>({}), [busy, setBusy] = useState(false), gates = draft.nodes.filter(n => n.call === GATE);
  const start = async () => { setBusy(true); await onSimulate(Object.fromEntries(gates.map(g => [g.id, scenarios[g.id] ?? 'pass']))); setBusy(false); };
  return <div><div className="canvasbar"><span>执行调试</span><span className="push"/><span className="pill muted">不产生外部操作</span></div><div className="debugbody"><div className="card compact"><h3>模拟运行</h3><p className="hint">用当前草稿走一遍真实引擎。外部操作全部模拟，观察窗口不等待。</p>
    <div className="row wrap"><span className="row wrap">{gates.length ? gates.map(g => <label key={g.id}>{g.title} <select value={scenarios[g.id] ?? 'pass'} onChange={e => setScenarios({ ...scenarios, [g.id]: e.target.value as Scenario })}><option value="pass">达标</option><option value="fail">超过阈值</option><option value="unknown">证据不足</option></select></label>) : <span className="hint">这个流程没有门禁。</span>}</span>
      <button type="button" className="primary" disabled={busy || errors.length > 0} onClick={() => void start()}>开始模拟</button></div></div><div className="card compact simulation">{simulation ? <RunView key={simulation.id} api={api} id={simulation.id}/> : <p className="hint">选好每个门禁的结果，然后开始。</p>}</div></div></div>;
}

function Versions({ draft, saved, valid, publishing, onPublish, onRun, onEdit, onDefault, toast }: StudioProps & { valid: boolean }) {
  return <div><div className="canvasbar"><span>版本与变更</span><span className="push"/><button type="button" className="primary" disabled={!valid || publishing} onClick={onPublish}>发布草稿</button></div><div className="sourcebody card"><h3>已发布版本</h3>
    {saved?.versions.length ? [...saved.versions].reverse().map(v => <div key={v.n} className="wfrun"><strong>v{v.n} · {time(v.publishedAt)} {saved.default === v.n && <span className="pill green">当前默认</span>}</strong><span className="hint">{v.by} 发布 · {v.definition.nodes.length} 个节点 · 不可变</span><div className="row wrap"><button type="button" onClick={() => onRun(v.n)}>真实运行</button><button type="button" onClick={() => onEdit(v.n)}>基于版本编辑</button>
      <button type="button" onClick={() => { const list = changesOf(v.definition, draft); toast(list.length ? list.join(' · ') : `当前草稿与 v${v.n} 一致`); }}>比较草稿</button>{saved.default !== v.n && <button type="button" onClick={() => void onDefault(v.n)}>设为默认</button>}</div></div>)
      : <p className="hint">还没有发布过。发布后可以真实运行，也可以被其他 Workflow 调用。</p>}</div></div>;
}
