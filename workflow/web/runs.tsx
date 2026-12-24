import { useEffect, useRef, useState, type FormEvent } from 'react';
import { copyText, newKey, reason } from '../../ui/host.ts';
import type { Definition } from '../src/definition.ts';
import type { NodeStatus, Run, RunRow } from '../src/types.ts';
import type { Known, WorkflowApi } from './api.ts';

const STATUS = { running: ['运行中', 'blue'], succeeded: ['完成', 'green'], failed: ['已停止', 'red'], cancelled: ['已取消', 'muted'] } as const;
const WAITS: Record<string, string> = { approval: '等待审批', time: '等待观察窗口', child: '子运行进行中', unknown: '结果待核实' };
const NODE: Record<NodeStatus, string> = { pending: '未开始', running: '执行中', waiting: '等待', unknown: '结果未知', succeeded: '完成', skipped: '跳过', failed: '失败', cancelled: '已取消' };
export const time = (at: number) => new Date(at).toLocaleString('zh-CN', { hour12: false });
const shown = (v: unknown) => typeof v === 'string' ? v : JSON.stringify(v);
const isControl = (call: string) => /^(control\.|tool\.report@)/.test(call);
const moving = (r: Run) => r.status === 'running' || Object.values(r.nodes).some(n => n.operationId && (n.status === 'running' || n.status === 'unknown'));

const ModePill = ({ mode }: { mode: Run['mode'] }) => <span className={'pill ' + (mode === 'real' ? 'amber' : 'muted')}>{mode === 'real' ? '真实运行' : '模拟'}</span>;
function StatePill({ status, waiting }: { status: Run['status']; waiting: string | null }) {
  const [text, color] = STATUS[status], waits = status === 'running' && waiting ? WAITS[waiting] : undefined;
  return <span className={'pill ' + (waits && waiting !== 'time' ? 'amber' : color)}>{waits ?? text}</span>;
}

/** One run, kept current while anything about it is still open. */
export function RunView({ api, id, changed }: { api: WorkflowApi; id: string; changed?: () => void }) {
  const [path, setPath] = useState([id]), [run, setRun] = useState<Run | null>(null), [note, say] = useState(''), [busy, setBusy] = useState(false), [turn, again] = useState(0);
  const shownId = path.at(-1)!;
  useEffect(() => {
    let live = true, timer: ReturnType<typeof setTimeout>;
    const read = async () => {
      let next = 0;
      try { const value = await api.run(shownId); if (!live) return; setRun(old => JSON.stringify(old) === JSON.stringify(value) ? old : value); if (moving(value)) next = 1500; }
      catch (e) { if (!live) return; say(reason(e)); next = 5000; }
      if (next) timer = setTimeout(read, next);
    };
    void read();
    return () => { live = false; clearTimeout(timer); };
  }, [api, shownId, turn]);
  if (!run || run.id !== shownId) return <p className="hint">{note || '正在读取…'}</p>;

  const act = async (verb: 'decide' | 'cancel' | 'retry' | 'resolve', body?: object) => {
    setBusy(true); say('');
    try { setRun(await api.act(run.id, verb, body)); changed?.(); } catch (e) { say(reason(e)); } finally { setBusy(false); again(n => n + 1); }
  };
  const titles = new Map(run.definition.nodes.map(n => [n.id, n])), here = titles.get(run.at)!, at = run.nodes[run.at]!;
  const waiting = run.status !== 'running' ? null : at.waits ?? (at.status === 'unknown' ? 'unknown' : null), subject = Object.entries(at.subject ?? {});
  return <><div className="row wrap">{path.length > 1 && <button type="button" onClick={() => setPath(p => p.slice(0, -1))}>‹ 返回父运行</button>}<h3>{run.title}</h3><ModePill mode={run.mode}/><StatePill status={run.status} waiting={waiting}/><span className="push"/>
    {run.retry && <button type="button" disabled={busy} onClick={() => void act('retry')}>从「{titles.get(run.retry)?.title}」重试</button>}{run.status === 'running' && !run.parent && <button type="button" disabled={busy} onClick={() => void act('cancel')}>取消运行</button>}</div>
    <p className="hint mono">{run.workflow} · {run.id}</p>{run.note && <p>{run.note}</p>}
    {run.outputs && Object.keys(run.outputs).length > 0 && <Values title="结果" values={run.outputs} copy/>}
    {Object.keys(run.inputs).length > 0 && <Values title="输入" values={run.inputs}/>}
    {waiting === 'approval' && <div className="note approval"><b>{here.title}</b><p>批准后{run.mode === 'real' ? '会真实执行后面的步骤' : '继续模拟'}。批准的是下面这些内容：</p>
      <dl>{subject.length ? subject.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{shown(v)}</dd></div>) : <div><dd>没有绑定内容</dd></div>}</dl>{at.until && <p className="hint">{time(at.until)} 过期</p>}
      <div className="row"><button type="button" className="primary" disabled={busy} onClick={() => void act('decide', { node: run.at, attempt: at.attempt, decision: 'approve' })}>批准</button><button type="button" disabled={busy} onClick={() => void act('decide', { node: run.at, attempt: at.attempt, decision: 'reject' })}>拒绝</button></div></div>}
    {waiting === 'unknown' && <Resolve title={here.title} outputs={run.catalog[here.call]!.out} busy={busy} say={say} send={body => void act('resolve', { node: run.at, ...body })}/>}
    <p role="status" className="hint">{note}</p>
    <div>{run.definition.nodes.filter(n => run.nodes[n.id]!.status !== 'pending').map(n => { const s = run.nodes[n.id]!; return <div key={n.id} className="runnode" data-state={s.status}><b>{n.title}</b><span>{NODE[s.status]}{s.waits === 'time' && s.until ? '到 ' + time(s.until) : ''}{s.note ? ' · ' + s.note : ''}</span>
      {s.rounds?.map((r, i) => <button type="button" key={r} onClick={() => setPath(p => [...p, r])}>第 {i + 1} 轮</button>)}{s.childRun && <button type="button" onClick={() => setPath(p => [...p, s.childRun!])}>{s.rounds ? `第 ${s.rounds.length + 1} 轮` : '查看子运行'}</button>}{s.outputs && Object.keys(s.outputs).length > 0 && <details><summary>结果</summary><pre>{JSON.stringify(s.outputs, null, 2)}</pre></details>}</div>; })}</div>
    <details><summary>事件记录（{run.trail.length}）</summary>{run.trail.map((e, i) => <div key={i} className="event"><div className="idx">{i + 1}</div><div>{e.text}<p>{time(e.at)}</p></div></div>)}</details></>;
}

/** What a run was given, and what it came to. The reason to run a workflow is often one of these values. */
function Values({ title, values, copy }: { title: string; values: Record<string, unknown>; copy?: boolean }) {
  const [result, setResult] = useState({ of: '', text: '' });
  return <section className="values" aria-label={title}><h4>{title}</h4><dl>{Object.entries(values).map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{shown(v)}</dd>
    {copy && <button type="button" aria-label={'复制 ' + k} onClick={() => void copyText(shown(v)).then(ok => setResult({ of: k, text: ok ? '已复制' : '复制失败，请手动选择' }))}>{result.of === k ? result.text : '复制'}</button>}</div>)}</dl></section>;
}

/** A person says what the platform could not. */
function Resolve({ title, outputs, busy, say, send }: { title: string; outputs: Record<string, string>; busy: boolean; say: (text: string) => void; send: (body: object) => void }) {
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const took = ((event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement | null)?.value === 'yes', data = new FormData(event.currentTarget), found: Record<string, unknown> = {};
    try { if (took) for (const [k, type] of Object.entries(outputs)) { const raw = String(data.get(k) ?? '').trim(); found[k] = ['Receipt', 'Measurements'].includes(type) ? JSON.parse(raw || '{}') : raw; } }
    catch { say('Receipt 和 Measurements 需要填写 JSON'); return; }
    send({ took, evidence: String(data.get('evidence') ?? ''), ...(took ? { outputs: found } : {}) });
  };
  return <form className="note" onSubmit={submit}><b>{title}：不知道是否已生效</b><p>系统会继续核对，不会重复执行。你也可以去外部平台确认后填写：</p><label className="label">你核实到了什么<input name="evidence" required maxLength={2000}/></label>
    {Object.entries(outputs).map(([k, type]) => <label key={k} className="label">{k}（{type}，已生效时填写）<input name={k}/></label>)}<div className="row"><button type="submit" className="primary" value="yes" disabled={busy}>已生效，继续</button><button type="submit" value="no" disabled={busy}>没有生效</button></div></form>;
}

export function RunsPage({ api, shown, onShow }: { api: WorkflowApi; shown: string | null; onShow: (id: string) => void }) {
  const [rows, setRows] = useState<RunRow[] | null>(null), [error, setError] = useState(''), [turn, again] = useState(0), detail = useRef<HTMLDivElement>(null);
  useEffect(() => {
    let live = true, timer: ReturnType<typeof setTimeout>;
    const read = async () => {
      let next = 5000;
      try { const value = await api.runs(); if (!live) return; setRows(value); setError(''); next = value.some(r => r.status === 'running') ? 4000 : 0; } catch (e) { if (!live) return; setError(reason(e)); }
      if (next) timer = setTimeout(read, next);
    };
    void read();
    return () => { live = false; clearTimeout(timer); };
  }, [api, turn]);
  useEffect(() => { if (shown) detail.current?.scrollIntoView({ block: 'nearest' }); }, [shown]);
  return <div className="pad"><div className="hero"><div><h2>Runs</h2><p>每次运行固定自己的定义、子 Workflow 和适配器。之后的修改不影响它。</p></div></div>
    <div className="card tablewrap">{error && <p role="status">{error}</p>}{rows && <table className="table"><thead><tr><th>Workflow</th><th>方式</th><th>状态</th><th>开始</th><th/></tr></thead><tbody>
      {rows.length ? rows.map(r => <tr key={r.id}><td>{r.title}<br/><small className="mono">{r.workflow}</small></td><td><ModePill mode={r.mode}/></td><td><StatePill status={r.status} waiting={r.waiting}/>{r.note && <><br/><small>{r.note}</small></>}</td><td>{time(r.createdAt)}</td><td><button type="button" onClick={() => onShow(r.id)}>查看</button></td></tr>)
        : <tr><td colSpan={5} className="hint">还没有运行。</td></tr>}</tbody></table>}</div>
    {shown && <div ref={detail} className="card rundetail"><RunView key={shown} api={api} id={shown} changed={() => again(n => n + 1)}/></div>}</div>;
}

/** Asks for the inputs, says what will really happen, and starts one run however often it is clicked. */
export function StartRun({ api, version, definition, known, onClose, onStarted }: { api: WorkflowApi; version: string; definition: Definition; known: Known; onClose: () => void; onStarted: (run: Run) => void }) {
  const dialog = useRef<HTMLDialogElement>(null), [key] = useState(newKey), [busy, setBusy] = useState(false), [note, say] = useState('');
  const [inputs, setInputs] = useState(() => Object.fromEntries(Object.entries(definition.inputs).map(([k, f]) => [k, f.default ?? ''])));
  useEffect(() => { dialog.current?.showModal(); }, []);
  // What this page can see; the service checks every op again, also those inside other workflows.
  const calls = [...new Set(definition.nodes.map(n => n.call))], direct = calls.filter(k => !known.ops[k]?.workflow && !isControl(k)), missing = direct.filter(k => !known.ready.includes(k));
  const start = async () => { setBusy(true); say(''); try { onStarted(await api.start(version, inputs, key)); } catch (e) { say(reason(e)); setBusy(false); } };
  return <dialog ref={dialog} aria-label="真实运行" onClose={onClose}><form onSubmit={e => { e.preventDefault(); void start(); }}><div className="row"><h2>真实运行 {definition.title}</h2><span className="push"/><button type="button" aria-label="关闭" onClick={() => dialog.current?.close()}>×</button></div><p className="hint mono">{version}</p>
    {Object.entries(definition.inputs).map(([k, f]) => <label key={k} className="label">{k}（{f.type}）<input required value={inputs[k] ?? ''} onChange={e => setInputs({ ...inputs, [k]: e.target.value })}/></label>)}
    <p>会真实执行：{direct.map(k => known.ops[k]?.title ?? k).join('、') || '没有外部操作'}{calls.some(k => known.ops[k]?.workflow) && '，以及子 Workflow 里的操作'}。</p>
    {missing.length > 0 && <p className="note">这些 op 还没有适配器，不能真实运行：{missing.join('、')}。见「集成与 API」。</p>}<p role="status">{note}</p>
    <div className="row"><button type="submit" className="primary" disabled={busy || missing.length > 0}>开始真实运行</button></div></form></dialog>;
}
