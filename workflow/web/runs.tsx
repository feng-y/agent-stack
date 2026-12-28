import { readThread, threadEvents, type ThreadEntry } from './thread.ts';
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { copyText, newKey, reason } from '../../ui/host.ts';
import { APPROVALS, GATE, OBSERVE, type Definition } from '../src/definition.ts';
import type { NodeStatus, Run, RunRow, Saved } from '../src/types.ts';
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
export function RunView({ api, id, changed }: { api: Pick<WorkflowApi, 'run' | 'act'>; id: string; changed?: () => void }) {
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
  const waiting = run.status !== 'running' ? null : at.waits ?? (at.status === 'unknown' ? 'unknown' : null);
  return <><div className="row wrap">{path.length > 1 && <button type="button" onClick={() => setPath(p => p.slice(0, -1))}>‹ 返回父运行</button>}<h3>{run.title}</h3><ModePill mode={run.mode}/><StatePill status={run.status} waiting={waiting}/><span className="push"/>
    {run.retry && <button type="button" disabled={busy} onClick={() => void act('retry')}>从「{titles.get(run.retry)?.title}」重试</button>}{run.status === 'running' && !run.parent && <button type="button" disabled={busy} onClick={() => { if (confirm('取消这次运行？已生效的外部操作不会撤销。')) void act('cancel'); }}>取消运行</button>}</div>
    <p className="hint mono">{run.workflow} · {run.id}</p>{run.note && <p>{run.note}</p>}
    {run.outputs && Object.keys(run.outputs).length > 0 && <Values title="结果" values={run.outputs} copy/>}
    {Object.keys(run.inputs).length > 0 && <Values title="输入" values={run.inputs}/>}
    {waiting === 'approval' && <Approval run={run} disabled={busy} decide={decision => void act('decide', { node: run.at, attempt: at.attempt, decision })}/>}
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

export function RunsPage({ api, picker, model, saved, start, shown, onShow }: { picker: ReactNode; model: string; saved: Saved[]; start: (s: Saved, n: number, thread: string) => void; api: WorkflowApi; shown: string | null; onShow: (id: string) => void }) {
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
  }, [api, turn, shown]);
  useEffect(() => { if (shown) detail.current?.scrollIntoView({ block: 'nearest' }); }, [shown]);
  const thread = rows?.find(r => r.id === shown)?.thread ?? shown;
  const members = (rows ?? []).filter(r => r.thread === thread).map(r => r.id).reverse();
  return <div className="pad"><details key={shown ?? 'list'} open={!shown} className="card tablewrap"><summary>全部运行{rows && `（${rows.length}）`}</summary>{error && <p role="status">{error}</p>}{rows && <table className="table"><thead><tr><th>流程</th><th>方式</th><th>状态</th><th>开始</th><th/></tr></thead><tbody>
      {rows.length ? rows.map(r => <tr key={r.id}><td>{r.title}<br/><small className="mono">{r.workflow}</small></td><td><ModePill mode={r.mode}/></td><td><StatePill status={r.status} waiting={r.waiting}/>{r.note && <><br/><small>{r.note}</small></>}</td><td>{time(r.createdAt)}</td><td><button type="button" onClick={() => onShow(r.id)}>查看</button></td></tr>)
        : <tr><td colSpan={5} className="hint">还没有运行。</td></tr>}</tbody></table>}</details>
    {shown && <div ref={detail} className="card rundetail">{thread && <>
      <WorkflowThread key={thread} api={api} chat={{ ask: api.chat, picker, model }} ids={[...new Set([thread, ...members, shown])]} changed={() => again(n => n + 1)}/>
      {rows?.find(r => r.id === shown)?.mode === 'real' && <label className="label">在这条对话中继续
        <select value="" onChange={e => {
          const s = saved.find(item => item.id === e.target.value);
          if (s?.default) start(s, s.default, thread);
        }}><option value="">选择另一个 Workflow…</option>{saved.map(s => {
          const v = s.versions.find(item => item.n === s.default);
          return v && <option key={s.id} value={s.id}>{v.definition.title} · v{v.n}</option>;
        })}</select></label>}
    </>}</div>}</div>;
}

/** Asks for the inputs, says what will really happen, and starts one run however often it is clicked. */
export function StartRun({ api, version, definition, known, thread, submission, onSubmitInputs, onClose, onStarted }: { thread?: string; submission?: { key: string; versionHash: string; inputs: Record<string, string> }; onSubmitInputs?: (inputs: Record<string, string>) => void; api: WorkflowApi; version: string; definition: Definition; known: Known; onClose: () => void; onStarted: (run: Run) => void }) {
  const dialog = useRef<HTMLDialogElement>(null), sending = useRef(false), [key] = useState(() => submission?.key ?? newKey()), [busy, setBusy] = useState(false), [note, say] = useState('');
  const [inputs, setInputs] = useState(() => Object.fromEntries(Object.entries(definition.inputs).map(([k, f]) => [k, submission?.inputs[k] ?? f.default ?? ''])));
  useEffect(() => { dialog.current?.showModal(); }, []);
  // What this page can see; the service checks every op again, also those inside other workflows.
  const calls = [...new Set(definition.nodes.map(n => n.call))], direct = calls.filter(k => !known.ops[k]?.workflow && !isControl(k)), missing = direct.filter(k => !known.ready.includes(k));
  const start = async () => {
    if (sending.current) return;
    sending.current = true; setBusy(true); say('');
    try { onSubmitInputs?.(inputs); onStarted(await api.start(version, inputs, key, thread, submission?.versionHash)); }
    catch (e) { say(reason(e)); }
    finally { sending.current = false; setBusy(false); }
  };
  return <dialog ref={dialog} aria-label="真实运行" onCancel={e => { if (sending.current) e.preventDefault(); }} onClose={onClose}><form onSubmit={e => { e.preventDefault(); void start(); }}><div className="row"><h2>真实运行 {definition.title}</h2><span className="push"/><button type="button" aria-label="关闭" disabled={busy} onClick={() => dialog.current?.close()}>×</button></div><p className="hint mono">{version}</p>
    {Object.entries(definition.inputs).map(([k, f]) => <label key={k} className="label">{k}（{f.type}）<input required disabled={busy} value={inputs[k] ?? ''} onChange={e => setInputs({ ...inputs, [k]: e.target.value })}/></label>)}
    <p>会真实执行：{direct.map(k => known.ops[k]?.title ?? k).join('、') || '没有外部操作'}{calls.some(k => known.ops[k]?.workflow) && '，以及子 Workflow 里的操作'}。</p>
    {missing.length > 0 && <p className="note">这些 op 还没有适配器，不能真实运行：{missing.join('、')}。见「集成与 API」。</p>}<p role="status">{note}</p>
    <div className="row"><button type="submit" className="primary" disabled={busy || missing.length > 0}>开始真实运行</button></div></form></dialog>;
}

function ReleaseProgress({ run }: { run: Run }) {
  if (!run.definition.nodes.some(n => n.call === 'release.deploy@1')) return null;
  const order = new Map(run.trail.map((event, index) => [event.node, index]));
  const steps = run.definition.nodes.filter(n => {
    const state = run.nodes[n.id];
    if (!state || state.status === 'pending') return false;
    return ['release.deploy@1', OBSERVE, GATE].includes(n.call)
      || APPROVALS.includes(n.call) && run.definition.edges.some(e => e.from === n.id && e.when === 'skipped');
  }).sort((a, b) => (run.nodes[a.id]!.startedAt ?? 0) - (run.nodes[b.id]!.startedAt ?? 0)
    || (order.get(a.id) ?? run.trail.length) - (order.get(b.id) ?? run.trail.length));
  if (!steps.length) return null;
  return <section aria-label="发布进展">{steps.map(n => {
    const state = run.nodes[n.id]!, decision = state.outputs?.decision;
    const text = n.call === GATE ? state.note || NODE[state.status]
      : state.waits === 'approval' ? '等待选择'
      : state.waits === 'time' && state.until ? '观察中 · ' + time(state.until) + ' 读取指标'
      : NODE[state.status];
    const outcome = decision === 'fail' ? 'failed' : decision === 'unknown' ? 'unknown' : decision === 'skipped' ? 'skipped' : state.status;
    return <div className="runnode" data-state={outcome} key={n.id}><b>{n.title}</b><span>{text}</span></div>;
  })}</section>;
}

function Approval({ run, disabled: busy, decide }: { run: Run; disabled: boolean; decide: (decision: 'approve' | 'reject') => void }) {
  const here = run.definition.nodes.find(n => n.id === run.at)!, at = run.nodes[run.at]!, subject = Object.entries(at.subject ?? {});
  const optional = run.definition.edges.some(e => e.from === run.at && e.when === 'skipped');
  return <div className="note approval"><b>{here.title}</b><p>{optional ? '请选择是否执行这一步。' : run.mode === 'real' ? '批准后将执行后续步骤。' : '批准后继续模拟。'}{subject.length > 0 && '请核对以下内容。'}</p>
      {subject.length > 0 && <dl>{subject.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{shown(v)}</dd></div>)}</dl>}{at.until && <p className="hint">{time(at.until)} 过期</p>}
      <div className="row"><button type="button" className="primary" disabled={busy} onClick={() => decide('approve')}>批准</button><button type="button" disabled={busy} onClick={() => decide('reject')}>{optional ? '跳过这一步' : '拒绝'}</button></div></div>;
}

/** The host owns Thread membership. Render from Workflow receipts, never from local chat history. */
export function WorkflowThread({ api, ids, changed, chat }: { chat?: ThreadChat; api: Pick<WorkflowApi, 'run' | 'act'>; ids: readonly string[]; changed?: () => void }) {
  const [entries, setEntries] = useState<ThreadEntry[]>([]), [error, say] = useState(''), [busy, setBusy] = useState(false);
  const [readError, setReadError] = useState('');
  const [turn, again] = useState(0), [detail, show] = useState<string>();
  const key = JSON.stringify(ids);
  useEffect(() => {
    let live = true, timer: ReturnType<typeof setTimeout>;
    const completed = new Map<string, Run>();
    const read = async () => {
      try {
        const next = await readThread(JSON.parse(key), async id => {
          const run = completed.get(id) ?? await api.run(id);
          if (run.status === 'succeeded') completed.set(id, run);
          return run;
        });
        if (!live) return;
        setReadError('');
        setEntries(next);
        if (!next.some(e => moving(e.run))) return;
      } catch (e) { if (!live) return; setReadError(reason(e)); }
      timer = setTimeout(read, 3000);
    };
    void read();
    return () => { live = false; clearTimeout(timer); };
  }, [key, api, turn]);
  const act = async (run: Run, verb: 'decide' | 'cancel' | 'retry', decision?: 'approve' | 'reject') => {
    setBusy(true); say('');
    try {
      const result = await api.act(run.id, verb, decision ? { node: run.at, attempt: run.nodes[run.at]!.attempt, decision } : {});
      setEntries(old => old.map(entry => entry.run.id === result.id ? { ...entry, run: result } : entry));
      changed?.();
    } catch (e) { say(reason(e)); }
    finally { setBusy(false); again(n => n + 1); }
  };
  const events = threadEvents(entries);
  const pending = entries.filter(({ run }) => run.status === 'running' && run.nodes[run.at]?.waits === 'approval');
  const current = pending[0] ?? entries.findLast(({ run }) => run.status === 'running');
  const focus = current?.run;
  const step = focus?.definition.nodes.find(n => n.id === focus.at);
  return <section className="wf-thread" aria-label="运行对话">
    <div className="row"><h3>运行对话</h3><span className="push"/><button onClick={() => { say(''); again(n => n + 1); }}>刷新进展</button></div>
    {error && <p role="alert">{error}</p>}
    {readError && <p role="alert">进展更新失败，刷新后再操作。{readError}</p>}
    {focus && step && <p role="status">{pending.length ? '需要你审批' : focus.nodes[focus.at]?.status === 'unknown' ? '需要核实结果' : '当前进展'} · {focus.title}{focus.title !== step.title && ' / ' + step.title}</p>}
    {!entries.length && !error && !readError && <p role="status">正在读取运行记录…</p>}
    <div aria-live="polite">{entries.map(({ run, depth }) => {
      const at = run.nodes[run.at]!, node = run.definition.nodes.find(n => n.id === run.at)!;
      const active = run.status === 'running', waiting = active ? at.waits ?? (at.status === 'unknown' ? 'unknown' : null) : null;
      const observations = run.definition.nodes.filter(n => run.nodes[n.id]?.outputs?.measurements);
      return <article className="wf-entry" key={run.id} data-child={depth > 0}>
        <div className="row wrap"><b>{run.title}</b><ModePill mode={run.mode}/><StatePill status={run.status} waiting={waiting}/>
          <span className="push"/><button className="quiet" onClick={() => show(detail === run.id ? undefined : run.id)}>{detail === run.id ? '收起详情' : '运行详情'}</button></div>
        <div className="hint">{time(run.updatedAt)} · {active ? node.title : run.note}{waiting === 'time' && at.until ? ' · ' + time(at.until) + ' 读取指标' : ''}</div>
        {run.outputs && Object.keys(run.outputs).length > 0 && <Values title="结果" values={run.outputs} copy/>}
        <ReleaseProgress run={run}/>
        {observations.map(n => <Values key={n.id} title={n.title} values={{ 观测值: run.nodes[n.id]!.outputs!.measurements }}/>)}
        {detail !== run.id && waiting === 'approval' && <Approval key={run.at + '/' + at.attempt} run={run} disabled={busy || !!readError} decide={decision => void act(run, 'decide', decision)}/>}
        {waiting === 'unknown' && <p>外部操作结果待核实。请打开运行详情核对证据。</p>}
        {detail !== run.id && !run.parent && active && <button disabled={busy || !!readError} onClick={() => { if (confirm('取消这次运行？已生效的外部操作不会撤销。')) void act(run, 'cancel'); }}>取消运行</button>}
        {detail !== run.id && !run.parent && run.retry && <button disabled={busy || !!readError} onClick={() => void act(run, 'retry')}>从失败步骤重试</button>}
        {detail === run.id && !readError && <RunView key={run.id} api={api} id={run.id} changed={() => { again(n => n + 1); changed?.(); }}/>}
      </article>;
    })}</div>
    {chat && <Questions chat={chat} entries={entries}/>}
    <details><summary>完整时间线（{events.length}）</summary>{events.map(e => <p key={e.key}><time className="hint">{time(e.at)}</time> · {e.title} · {e.text}</p>)}</details>
  </section>;
}

type ThreadChat = { ask: WorkflowApi['chat']; model: string; picker: ReactNode };

function Questions({ chat, entries }: { chat: ThreadChat; entries: ThreadEntry[] }) {
  const [text, write] = useState(''), [busy, wait] = useState(false), [error, say] = useState('');
  const [messages, setMessages] = useState<{ question: string; answer: string }[]>([]);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const question = text.trim();
    if (!question || busy) return;
    const [choice = '', model = ''] = JSON.parse(chat.model || '[]') as string[];
    const runs = entries.map(e => e.run.id);
    wait(true); say('');
    try {
      const reply = await chat.ask({ request: newKey(), text: question, choice, model, draft: null, runs: runs.slice(-32),
        history: messages.slice(-5).flatMap(m => ['用户：' + m.question, 'Bot：' + m.answer]) });
      setMessages(old => [...old, { question, answer: reply.message }]); write('');
    } catch (e) { say(reason(e)); } finally { wait(false); }
  };
  return <form className="wf-questions" onSubmit={submit}>
    {messages.map((m, i) => <div key={i}><p className="wf-question">{m.question}</p><p>{m.answer}</p></div>)}
    <label className="label">询问 Workflow Bot<input value={text} disabled={busy} onChange={e => write(e.target.value)} placeholder="当前停在哪一步？观察结果怎么样？"/></label>
    <div className="row wrap">{chat.picker}<span className="push"/><button type="submit" disabled={busy || !text.trim() || !entries.length}>{busy ? '正在读取进展…' : '提问'}</button></div>
    <p className="hint">回答基于{entries.length > 32 ? '最近 32 条' : ''}运行状态和观察指标。提问不会批准或执行操作。</p>
    {error && <p role="alert">{error}</p>}
  </form>;
}
