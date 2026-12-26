import { useRef, useState, type ReactNode } from 'react';
import { peers } from '../api/http.ts';
import type { RuntimeBindingDto, RuntimeChoicesDto } from '../api/types.ts';
import { Confirm } from './Confirm.tsx';
import { FoundMagpie } from './Discovery.tsx';
import { useRead } from './useRead.ts';

type Choice = RuntimeChoicesDto['choices'][number];
type Role = 'chief' | 'development';
const ROLES = [['chief', '主控', '理解目标，拆分和安排工作，盯进度'], ['development', '开发', '写代码，跑测试']] as const;
const KIND: Record<string, string> = { codex: 'Codex', 'claude-code': 'Claude Code' };

// A custom entry is chosen by its exact version; the others by where the model comes from.
export const choiceId = (saved?: RuntimeBindingDto) => !saved ? '' : saved.source === 'native' || saved.source === 'magpie' ? `${saved.source}:${saved.kind}` : saved.ref;

const providerOf = (id: string) => id.includes('/') ? id.slice(0, id.indexOf('/')) : '';

export function ModelFields({ choices, choice, model, provider, disabled, prefix = '', change }: {
  choices: Choice[]; choice: string; model: string; provider?: string; disabled: boolean; prefix?: string;
  change: (choice: string, model: string, provider?: string) => void;
}) {
  const entry = choices.find(c => c.id === choice);
  const kind = entry?.kind ?? '';
  const native = choices.find(c => c.source === 'native' && c.kind === kind);
  const gateway = choices.find(c => c.source === 'magpie' && c.kind === kind);
  const commands = choices.filter(c => c.source === 'custom' && c.kind === kind);
  const runtimes = new Set(choices.map(c => c.kind));
  const configured = !model && provider === undefined && entry?.source !== 'magpie' && entry?.configuredProvider;
  const viaGateway = entry?.source === 'magpie' || Boolean(configured);
  const current = configured ? entry?.configuredModel ?? '' : model;
  const selected = provider ?? (configured || (viaGateway ? providerOf(model) : entry?.source === 'custom' ? ':custom' : ':native'));
  const providers = new Set(gateway?.models.map(m => providerOf(m.id)));
  const models = viaGateway ? gateway?.models.filter(m => providerOf(m.id) === selected) ?? [] : entry?.models ?? [];
  const unavailable = current && !models.some(m => m.id === current);
  const custom = entry?.source === 'custom';
  return <>
    <label>Runtime<select aria-label={prefix + 'Runtime'} disabled={disabled} value={kind} onChange={e => {
      const next = e.target.value;
      const target = choices.find(c => c.kind === next && c.source === 'native' && c.ready)
        ?? choices.find(c => c.kind === next && c.ready);
      change(target?.id ?? '', '');
    }}>
      <option value="" disabled={!prefix}>{choice && !entry ? '入口已失效' : '选择 Runtime'}</option>
      {[...runtimes].map(k => <option key={k} value={k} disabled={!choices.some(c => c.kind === k && c.ready)}>{KIND[k] ?? k}</option>)}
    </select></label>
    {entry && <>
      <label>Provider<select aria-label={prefix + 'Provider'} disabled={disabled} value={selected} onChange={e => {
        const value = e.target.value;
        if (value === ':native' && native) change(native.id, '', value);
        else if (gateway) change(gateway.id, '', value);
      }}>
        {native && <option value=":native" disabled={!native.ready}>原生配置</option>}
        {selected === ':custom' && <option disabled value=":custom">由入口管理</option>}
        {viaGateway && !providers.has(selected) && <option disabled value={selected}>{selected || '选择 Provider'}（不可用）</option>}
        {gateway && <optgroup label="Magpie">{[...providers].map(key =>
          <option key={key} value={key} disabled={!gateway.ready}>{key || '未分组'}</option>)}</optgroup>}
      </select></label>
      <label>模型<select aria-label={prefix + '模型'} disabled={disabled || (viaGateway ? !gateway?.ready : custom)}
        value={unavailable ? '' : current} onChange={e => change(viaGateway ? gateway!.id : entry.id, e.target.value, selected)}>
        <option value="">{viaGateway ? '选择模型…' : custom ? '由入口管理' : '程序自己的默认模型'}</option>
        {models.map(m => <option key={m.id} value={m.id}>{viaGateway && selected ? m.id.slice(selected.length + 1) : m.label}</option>)}
      </select></label>
      {unavailable && <p role="status">原模型 {current} 已不在列表中，请重新选择。</p>}
      {commands.length > 0 && <details className="peer-entry"><summary>入口 · {entry.name}</summary>
        <label>已配置的入口<select aria-label={prefix + '已配置的入口'} disabled={disabled}
          value={custom ? entry.id : ''} onChange={e => change(e.target.value, '')}>
          <option value="" disabled>选择已有入口</option>
          {commands.map(c => <option key={c.id} value={c.id} disabled={!c.ready}>{c.name}</option>)}
        </select></label>
      </details>}
    </>}
  </>;
}

export function ExecutionSettings({ machine, label }: { machine: string; label: string }) {
  const [load] = useState(() => (signal: AbortSignal) => peers.choices(machine, signal));
  const [revision, refresh] = useState(0);
  const { data, down } = useRead(load, revision, 15000);
  const reload = () => refresh(v => v + 1);
  const [note, say] = useState(''), [using, setUsing] = useState(false);
  /** Take one model for a role, straight from the list it is in. */
  const use = async (roles: readonly Role[], choice: string, model: string) => {
    if (using || down || !data) return;
    setUsing(true); say('');
    try {
      for (const role of roles) if (!(await peers.setRuntimeDefault(machine, { role, choice, model, expect: data.defaults?.[role]?.ref ?? '' }))?.[role]) throw Error('没有收到可核对的回执，请刷新后核对。');
      say('已保存，下一个新任务生效。');
    } catch (error) { say(error instanceof Error ? error.message : '未确认保存，请刷新后核对。'); }
    finally { setUsing(false); reload(); }
  };
  const first = data?.choices.find(c => c.ready && c.modelPolicy !== 'required'), unset = data ? ROLES.filter(([role]) => !data.defaults?.[role]) : [];
  const row = (c: Choice) => <EntryRow key={c.id} choice={c} defaults={data?.defaults} off={using || down} onUse={(role, model) => void use([role], c.id, model)}
    remove={c.source === 'custom' ? <Confirm label="移除" ask={`移除后不能再选 ${c.name}。已经在用它的任务不受影响，程序文件也不会删。`} disabled={using || down} act={() => peers.removeRuntime(machine, c.id)} done={reload}/> : null}/>;
  return <>
    <p className="peer-settings-sub">一个任务由两个角色完成：主控安排，开发动手。在这里选它们各用什么程序和模型。正在运行的任务不受影响。</p>
    {down && <p role="status">{label} 暂时连不上{data ? '，下面是上次读到的内容，暂不能修改。' : '。'} <button type="button" className="ct-button" onClick={reload}>重试</button></p>}
    {!data ? !down && <p role="status">正在读取…</p> : <>
      <section className="peer-settings-card" aria-label="新任务默认执行">
        <h2>新任务由谁执行</h2>
        {unset.length > 0 && <div className="peer-exec-unset" role="status"><span>{unset.map(([, name]) => name).join('和')}还没有选，新任务现在不能开始。</span>
          {first && <button type="button" className="ct-button" disabled={using || down} onClick={() => void use(unset.map(([role]) => role), first.id, '')}>{unset.length > 1 ? '都' : ''}用 {first.name}</button>}</div>}
        <div className="peer-exec-table">
          {ROLES.map(([role, name, job]) => <DefaultRow key={role} {...{ machine, role, name, job, data, down, reload }}/>)}
        </div>
      </section>
      <MagpieSettings {...{ machine, data, down, reload, row }}/>
      <section className="peer-settings-card" aria-label="可用的执行入口">
        <h2>这台机器上的程序</h2>
        <p>展开模型，点「主控」或「开发」就会用它。</p>
        <ul className="peer-exec-table">
          {data.choices.filter(c => c.source === 'native').map(row)}
        </ul>
        <p className="peer-settings-note">「可用」表示在这台机器上找到了程序，没有检查登录和实际调用。</p>
        {note && <p role="status">{note}</p>}
        <details><summary>高级 · 已配置的入口</summary>
          <ul className="peer-exec-table">{data.choices.filter(c => c.source === 'custom').map(row)}</ul>
          <AddProgram machine={machine} disabled={down} onAdded={reload}/>
        </details>
      </section>
    </>}
  </>;
}

function DefaultRow({ machine, role, name, job, data, down, reload }: {
  machine: string; role: Role; name: string; job: string; data: RuntimeChoicesDto; down: boolean; reload: () => void;
}) {
  const saved = data.defaults?.[role];
  const [edit, setEdit] = useState<{ choice: string; model: string; provider?: string; expect: string }>();
  const [feedback, setFeedback] = useState('');
  const [busy, setBusy] = useState(false);
  const lock = useRef(false);
  const choice = edit?.choice ?? choiceId(saved);
  const model = edit?.model ?? saved?.model ?? '';
  const entry = data.choices.find(c => c.id === choice);
  const changed = Boolean(edit) && (choice !== choiceId(saved) || model !== (saved?.model ?? ''));
  const valid = !choice || Boolean(entry?.ready && (entry.modelPolicy !== 'required' || model) && (!model || entry.models.some(m => m.id === model)));
  const change = (next: { choice: string; model: string; provider?: string }) => { setEdit({ ...next, expect: edit?.expect ?? saved?.ref ?? '' }); setFeedback(''); };
  const save = async () => {
    if (lock.current || !edit || !valid || down) return;
    lock.current = true; setBusy(true); setFeedback('');
    try {
      const receipt = await peers.setRuntimeDefault(machine, { role, choice, model, expect: edit.expect });
      if (!receipt || Boolean(receipt[role]) !== Boolean(choice)) throw Error('没有收到可核对的回执，请刷新后核对。');
      setFeedback(choice ? '已保存，下一个新任务生效。' : '已清除默认。');
    } catch (error) { setFeedback(error instanceof Error ? error.message : '未确认保存，请刷新后核对。'); }
    finally { lock.current = false; setBusy(false); setEdit(undefined); reload(); }
  };
  const off = busy || down || data.defaults === undefined;
  return <form className="peer-exec-row" aria-label={name + '的默认执行'} onSubmit={e => { e.preventDefault(); void save(); }}>
    <div><b>{name}</b><small>{job}</small></div>
    <ModelFields choices={data.choices} prefix={name + '的'} choice={choice} model={model} provider={edit?.provider}
      disabled={off} change={(choice, model, provider) => change({ choice, model, provider })}/>
    {changed && <div className="peer-provider-actions">
      <button type="submit" className="ct-button" disabled={off || !valid}>{busy ? '正在保存…' : '保存'}</button>
      <button type="button" className="ct-button" disabled={busy} onClick={() => setEdit(undefined)}>取消</button>
    </div>}
    {feedback && <p role="status">{feedback}</p>}
  </form>;
}

/** A command of the person's own that starts Claude Code or Codex, for example through a company wrapper. */
function AddProgram({ machine, disabled, onAdded }: { machine: string; disabled: boolean; onAdded: () => void }) {
  const [form, setForm] = useState<{ name: string; kind: string; executable: string; args: string }>(), [busy, setBusy] = useState(false), [error, setError] = useState('');
  if (!form) return <div><button type="button" className="ct-button" disabled={disabled} onClick={() => { setError(''); setForm({ name: '', kind: 'claude-code', executable: '', args: '' }); }}>添加程序</button></div>;
  const put = (key: keyof typeof form) => (e: { target: { value: string } }) => { setForm({ ...form, [key]: e.target.value }); setError(''); };
  return <form className="peer-settings-inset" aria-label="添加程序" onSubmit={async e => {
    e.preventDefault(); if (busy) return; setBusy(true); setError('');
    try { await peers.addRuntime(machine, { ...form, name: form.name.trim(), executable: form.executable.trim(), args: form.args.trim() }); setForm(undefined); onAdded(); }
    catch (reason) { setError(reason instanceof Error ? reason.message : '没有收到结果，请刷新后核对。'); } finally { setBusy(false); }
  }}>
    <p>加一个你自己的命令，它最终要启动 Claude Code 或 Codex。密钥不要写在参数里。</p>
    <div className="peer-settings-grid"><label>名字<input required value={form.name} maxLength={40} placeholder="my-claude" autoComplete="off" spellCheck={false} onChange={put('name')}/></label>
      <label>它启动的是<select value={form.kind} onChange={put('kind')}><option value="claude-code">Claude Code</option><option value="codex">Codex</option></select></label>
      <label>程序的完整路径<input required value={form.executable} maxLength={512} placeholder="/usr/local/bin/my-claude" autoComplete="off" spellCheck={false} onChange={put('executable')}/></label>
      <label>参数（可不填，用空格分开）<input value={form.args} maxLength={512} autoComplete="off" spellCheck={false} onChange={put('args')}/></label></div>
    <div className="peer-provider-actions"><button type="submit" className="ct-button" disabled={busy || disabled}>{busy ? '正在添加…' : '添加'}</button><button type="button" className="ct-button" disabled={busy} onClick={() => setForm(undefined)}>取消</button></div>
    {error && <p role="alert">{error}</p>}
  </form>;
}

type Use = (role: Role, model: string) => void;
function EntryRow({ choice, defaults, off, onUse, remove }: { choice: Choice; defaults: RuntimeChoicesDto['defaults']; off: boolean; onUse: Use; remove: ReactNode }) {
  const roles = ROLES.filter(([role]) => choiceId(defaults?.[role]) === choice.id), usedBy = roles.map(([, name]) => name);
  return <li className="peer-exec-row" data-off={!choice.ready || undefined}>
    <div><b>{choice.name}</b>{usedBy.map(name => <span key={name} className="peer-exec-tag">{name}默认</span>)}
      {choice.configuredModel && <small>{choice.configuredModel.replace('/', ' / ')}</small>}</div>
    <span>{choice.source === 'native' ? '原生程序' : choice.source === 'magpie' ? '经过 Magpie' : `自定义命令，运行 ${KIND[choice.kind] ?? choice.kind}`}</span>
    {choice.models.length ? <Models choice={choice} defaults={defaults} off={off || !choice.ready} onUse={onUse}/> : <span className="peer-muted">{!choice.ready ? '' : choice.source === 'native' ? '程序自己的默认模型' : choice.configuredModel ? '沿用命令配置' : '模型由这个命令决定'}</span>}
    <span className="peer-exec-state" data-state={choice.ready ? 'ok' : undefined}>{choice.ready ? '可用' : choice.source === 'native' ? '未安装' : choice.reason ?? '不可用'}</span>
    {choice.source === 'custom' && <div className="peer-exec-own">{choice.ready && ROLES.map(([role, name]) => <button type="button" key={role} className="ct-button" aria-pressed={usedBy.includes(name)} disabled={off || usedBy.includes(name)} aria-label={`${name}用 ${choice.name}`} onClick={() => onUse(role, '')}>{name}</button>)}{remove}</div>}
  </li>;
}

function Models({ choice, defaults, off, onUse }: { choice: Choice; defaults: RuntimeChoicesDto['defaults']; off: boolean; onUse: Use }) {
  const models = choice.modelPolicy === 'optional' ? [{ id: '', label: '程序自己的默认模型' }, ...choice.models] : choice.models;
  return <details className="peer-exec-models"><summary>{choice.models.length} 个模型</summary>
    <ul>{models.map(m => <li key={m.id}><span>{m.label}</span>{ROLES.map(([role, name]) => {
      const on = choiceId(defaults?.[role]) === choice.id && (defaults?.[role]?.model ?? '') === m.id;
      return <button type="button" key={role} className="ct-button" aria-pressed={on} disabled={off || on} aria-label={`${name}用 ${choice.name} 的 ${m.label}`} onClick={() => onUse(role, m.id)}>{name}</button>;
    })}</li>)}</ul></details>;
}

function MagpieSettings({ machine, data, down, reload, row }: { machine: string; data: RuntimeChoicesDto; down: boolean; reload: () => void; row: (choice: Choice) => ReactNode }) {
  const [editing, setEditing] = useState(false);
  const [status, setStatus] = useState('');
  const provider = data.magpieProvider;
  const saved = (count: number) => { setEditing(false); setStatus(`已连接，读到 ${count} 个模型。`); reload(); };
  return <section className="peer-settings-card" aria-label="Magpie">
    <div className="peer-settings-section-head">
      <div><h2>Magpie</h2><p>通过这台机器上的 Magpie，让 Codex 和 Claude Code 使用其他模型。</p></div>
      {provider && !editing && <div className="peer-provider-actions">
        {Boolean(provider.configuredPort) && <button type="button" className="ct-button" onClick={() => { setStatus(''); reload(); }}>刷新模型</button>}
        <button type="button" className="ct-button" disabled={down} onClick={() => { setStatus(''); setEditing(true); }}>{provider.configuredPort ? '更改端口' : '手动填写端口'}</button>
        {Boolean(provider.configuredPort) && <Confirm label="断开" ask="断开后，正在用 Magpie 模型的任务会停下来，直到重新连接。Magpie 本身不受影响。" disabled={down} act={() => peers.editMagpie(machine, { action: 'remove', port: provider.configuredPort!, expect: provider.configuredPort! })} done={() => { setStatus('已断开。'); reload(); }}/>}
      </div>}
    </div>
    {!provider ? <p role="status">这台机器上的 Hoopoe 版本较旧，更新后才能在这里设置。</p> : <>
      {provider.configuredPort ? <div className="peer-exec-table"><div className="peer-exec-row">
        <b>本机连接</b>
        <code>{provider.endpoint}</code>
        <span>{provider.models.length} 个模型</span>
        <span className="peer-exec-state" data-state={down ? undefined : provider.state === 'ready' ? 'ok' : 'stop'}>{down ? '状态未知' : provider.state === 'ready' ? '已连接' : '连接异常'}</span>
      </div><ul className="peer-exec-table peer-exec-inner">{data.choices.filter(c => c.source === 'magpie').map(row)}</ul></div> : !down && !editing && <FoundMagpie machine={machine} onConnected={saved}/>}
      {provider.error && !down && <p role="alert">{provider.error}</p>}
      {editing && <MagpieEditor machine={machine} port={provider.port ?? 3425} expect={provider.configuredPort ?? 0}
        credentialed={Boolean(provider.credentialed)} disabled={down} onSave={saved} onCancel={() => setEditing(false)}/>}
      {status && <p role="status">{status}</p>}
    </>}
  </section>;
}

function MagpieEditor({machine,port,expect,credentialed,disabled,onSave,onCancel}: {
  machine:string;port:number;expect:number;credentialed:boolean;disabled:boolean;onSave:(count:number)=>void;onCancel:()=>void;
}) {
  const [draft,setDraft]=useState(String(port));
  const [checked,setChecked]=useState<{port:number;count:number}|null>(null);
  const [feedback,setFeedback]=useState('');
  const [busy,setBusy]=useState(false);
  const locked=useRef(false);
  const value=Number(draft);
  const valid=/^[0-9]{1,5}$/.test(draft) && value>=1 && value<=65535;
  async function submit(action:'probe'|'save') {
    if(locked.current || disabled || !valid || (action==='save' && checked?.port!==value)) return;
    locked.current=true;setBusy(true);setFeedback('');
    if(action==='probe') setChecked(null);
    try {
      const r=await peers.editMagpie(machine,{action,port:value,expect});
      if(r.port!==value || typeof r.modelCount!=='number' || r.saved!==(action==='save')) throw Error('没有收到可核对的配置回执。');
      if(r.saved) onSave(r.modelCount);
      else setChecked({port:value,count:r.modelCount});
    } catch(e) {
      setChecked(null);
      setFeedback(e instanceof Error?e.message:'结果未确认，请刷新当前 Core 后核对。');
    } finally {locked.current=false;setBusy(false);}
  }
  return <form className="peer-magpie-editor peer-settings-inset" onSubmit={e=>{e.preventDefault(); void submit('save');}}>
    <label>Magpie 端口 <div><code>127.0.0.1:</code><input type="number" min={1} max={65535} step={1}
      aria-label="Magpie 端口" value={draft} readOnly={credentialed} disabled={busy} onChange={e=>{setDraft(e.target.value);setChecked(null);setFeedback('');}}/></div></label>
    {credentialed && <p>这个连接使用了密钥。要更改端口或密钥，请在这台机器上用命令行。</p>}
    <div className="peer-provider-actions">
      <button type="button" className="ct-button" disabled={busy || disabled || !valid} onClick={()=>void submit('probe')}>检查连接</button>
      <button type="submit" className="ct-button" disabled={busy || disabled || !valid || checked?.port!==value}>保存</button>
      <button type="button" className="ct-button" disabled={busy} onClick={onCancel}>取消</button>
    </div>
    {busy && <p role="status">正在连接…</p>}
    {checked && <p role="status">检查通过，读到 {checked.count} 个模型。还没保存。</p>}
    {feedback && <p role="status">{feedback}</p>}
  </form>;
}
