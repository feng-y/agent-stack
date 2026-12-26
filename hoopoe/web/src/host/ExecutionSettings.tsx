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

export function choiceId(saved?: RuntimeBindingDto) {
  if (!saved) return '';
  if (saved.source === 'direct') return saved.ref.split('@')[0]!;
  if (saved.source === 'native' || saved.source === 'magpie') return `${saved.source}:${saved.kind}`;
  return saved.ref;
}

const providerOf = (id: string) => id.includes('/') ? id.slice(0, id.indexOf('/')) : '';

export function ModelFields({ choices, choice, model, provider, disabled, prefix = '', change }: {
  choices: Choice[]; choice: string; model: string; provider?: string; disabled: boolean; prefix?: string;
  change: (choice: string, model: string, provider?: string) => void;
}) {
  const entry = choices.find(c => c.id === choice);
  const kind = entry?.kind ?? '';
  const native = choices.find(c => c.source === 'native' && c.kind === kind);
  const gateway = choices.find(c => c.source === 'magpie' && c.kind === kind);
  const direct = choices.filter(c => c.source === 'direct' && c.kind === kind);
  const runtimes = new Set(choices.filter(c => c.source !== 'custom').map(c => c.kind));
  const configured = !model && provider === undefined && entry?.source === 'native' && entry.configuredProvider;
  const viaGateway = entry?.source === 'magpie' || Boolean(configured);
  const current = configured ? entry?.configuredModel ?? '' : model;
  const selected = provider ?? (configured || (viaGateway ? providerOf(model)
    : entry?.source === 'direct' ? ':' + entry.id : entry?.source === 'custom' ? '' : ':native'));
  const providers = new Set(gateway?.models.map(m => providerOf(m.id)));
  const models = viaGateway ? gateway?.models.filter(m => providerOf(m.id) === selected) ?? [] : entry?.models ?? [];
  const unavailable = current && !models.some(m => m.id === current);
  const custom = entry?.source === 'custom';
  return <>
    <label>Runtime<select aria-label={prefix + 'Runtime'} disabled={disabled} value={kind} onChange={e => {
      const next = e.target.value;
      const target = choices.find(c => c.kind === next && c.source === 'native' && c.ready)
        ?? choices.find(c => c.kind === next && c.source !== 'custom' && c.ready);
      change(target?.id ?? '', '');
    }}>
      <option value="" disabled={!prefix}>{choice && !entry ? '请重新选择 Runtime' : '选择 Runtime'}</option>
      {[...runtimes].map(k => <option key={k} value={k} disabled={!choices.some(c => c.kind === k && c.source !== 'custom' && c.ready)}>{KIND[k] ?? k}</option>)}
    </select></label>
    {!entry && <>
      <label>Provider<select aria-label={prefix + 'Provider'} disabled><option>选择 Provider</option></select></label>
      <label>模型<select aria-label={prefix + '模型'} disabled><option>选择模型…</option></select></label>
    </>}
    {entry && <>
      <label>Provider<select aria-label={prefix + 'Provider'} disabled={disabled} value={selected} onChange={e => {
        const value = e.target.value;
        if (value === ':native' && native) change(native.id, '', value);
        else if (value.startsWith(':direct-')) change(value.slice(1), '', value);
        else if (gateway) change(gateway.id, '', value);
      }}>
        {native && <option value=":native" disabled={!native.ready}>原生配置</option>}
        {direct.map(c => <option key={c.id} disabled={!c.ready} value={':' + c.id}>{c.name} · 直连</option>)}
        {custom && <option disabled value="">选择 Provider</option>}
        {viaGateway && !providers.has(selected) && <option disabled value={selected}>{selected || '选择 Provider'}（不可用）</option>}
        {gateway && <optgroup label="Magpie">{[...providers].map(key =>
          <option key={key} value={key} disabled={!gateway.ready}>{key || '未分组'}</option>)}</optgroup>}
      </select></label>
      <label>模型<select aria-label={prefix + '模型'} disabled={disabled || (viaGateway ? !gateway?.ready : custom)}
        value={unavailable ? '' : current} onChange={e => change(viaGateway ? gateway!.id : entry.id, e.target.value, selected)}>
        <option value="">{!viaGateway && entry.source === 'native' ? '程序自己的默认模型' : '选择模型…'}</option>
        {models.map(m => <option key={m.id} value={m.id}>{viaGateway && selected ? m.id.slice(selected.length + 1) : m.label}</option>)}
      </select></label>
      {unavailable && <p role="status">原模型 {current} 已不在列表中，请重新选择。</p>}
      {custom && <p role="status">请选择 Provider 和模型。</p>}
      {!current && (viaGateway || entry.modelPolicy === 'required') && <p role="status">请选择模型后再保存。</p>}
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
  const first = data?.choices.find(c => c.ready && c.source === 'native'), unset = data ? ROLES.filter(([role]) => !data.defaults?.[role]) : [];
  const row = (c: Choice) => <EntryRow key={c.id} choice={c} defaults={data?.defaults} off={using || down}
    onUse={(role, model) => void use([role], c.id, model)}/>;
  return <>
    <p className="peer-settings-sub">一个任务由两个角色完成：主控安排，开发动手。在这里选择各自的 Runtime、Provider 和模型。正在运行的任务不受影响。</p>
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
      <section className="peer-settings-card" aria-label="直连 Provider">
        <h2>Provider</h2>
        {data.choices.filter(c => c.source === 'direct').map(c => <div key={c.id}>
          <ul className="peer-exec-table">{row(c)}</ul>
          <ProviderEditor machine={machine} disabled={down} onAdded={reload} entry={c} connected={!!data.magpie}/>
        </div>)}
        <ProviderEditor machine={machine} disabled={down} onAdded={reload} connected={!!data.magpie}/>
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

const protocols: Record<string,string> = {
  responses:'OpenAI Responses', anthropic:'Anthropic Messages', chat:'OpenAI Chat Completions', gemini:'Gemini',
};

function ProviderEditor({ machine, disabled, onAdded, entry, connected }: {
  machine: string; disabled: boolean; onAdded: () => void; entry?: Choice; connected: boolean;
}) {
  const [open, setOpen] = useState(false), [busy, setBusy] = useState(false);
  const [protocol, setProtocol] = useState('responses'), [note, say] = useState('');
  const [gateway, setGateway] = useState(false), [found, setFound] = useState<string[]>([]);
  const [models, setModels] = useState(''), [detected, setDetected] = useState<string[]>([]);
  const [expect, setExpect] = useState('');
  const via = gateway || protocol === 'chat' || protocol === 'gemini';
  const label = entry ? '编辑 ' + entry.name : '添加 Provider';
  const empty = {url:'',token:'',models:'',protocol:''};
  if (!open) return <div className="peer-provider-actions">
    <button type="button" className="ct-button" disabled={disabled} onClick={() => {
      say(''); setOpen(true); setFound([]); setDetected([]); setGateway(false);
      setProtocol(entry?.kind === 'claude-code' ? 'anthropic' : 'responses');
      setModels(entry?.models.map(m => m.id).join(', ') ?? ''); setExpect(entry?.revision ?? '');
    }}>{label}</button>
    {entry && <Confirm label="删除" disabled={disabled} ask={'从可选列表删除 ' + entry.name + '？已绑定的 Task 继续使用原配置和凭据。对应的 Bot 需要重新选择模型。'}
      act={async () => {
        const r = await peers.provider(machine, {...empty,name:entry.name,action:'delete',expect:entry.revision});
        if (r.removed !== entry.name) throw Error('请刷新后核对。');
      }} done={onAdded}/>}
    {note && <p role="status">{note}</p>}
  </div>;
  return <form className="peer-settings-inset" aria-label={label} autoComplete="off" onChange={() => say('')} onSubmit={async e => {
    e.preventDefault();
    if (busy || disabled) return;
    const action = (e.nativeEvent as SubmitEvent).submitter?.getAttribute('value') || 'save';
    const fields = new FormData(e.currentTarget);
    const get = (key: string) => String(fields.get(key) ?? '').trim();
    const name = get('name');
    setBusy(true); say('');
    try {
      const r = await peers.provider(machine, {name, protocol, url:get('url'), token:get('token'), models, action, expect,
        admin:action === 'save' && via ? get('admin') : ''});
      if (action === 'list' && r.models) {
        setFound(r.models); say(r.models.length ? '勾选要使用的模型。' : '服务没有返回模型，可手动填写。');
      } else if (action === 'detect' && r.protocols) {
        setDetected(r.protocols); say(r.protocols.length ? '点击检测通过的协议即可选择。' : '没有协议通过测试，请核对模型和 Token。');
      } else if (action === 'test' && r.tested) say(protocols[protocol] + ' 连接测试通过，模型为 ' + r.tested + '。');
      else if (action === 'save' && r.saved === name) {
        setOpen(false); say(via ? '已保存到 Magpie。请在 Magpie 的模型列表里选择。' : '已保存。请为主控或开发选择模型。'); onAdded();
      } else throw Error('请刷新后核对 Provider。');
    } catch (reason) { say(reason instanceof Error ? reason.message : '请刷新后核对 Provider。'); }
    finally { setBusy(false); }
  }}>
    <fieldset disabled={busy || disabled} className="peer-provider-fields">
      <div className="peer-settings-grid">
        <label>名称<input name="name" required readOnly={!!entry} defaultValue={entry?.name} maxLength={24} pattern="[a-z][a-z0-9_\-]{0,23}" placeholder="my-provider"/></label>
        <label>协议<select value={protocol} onChange={e => { setProtocol(e.target.value); setFound([]); }}>
          {Object.entries(protocols).map(([key,title]) => <option key={key} value={key} disabled={!!entry && ['chat','gemini'].includes(key)}>{title}</option>)}
        </select></label>
        <label>Base URL<input name="url" type="url" required defaultValue={entry?.url} onChange={() => {setFound([]); setDetected([]);}}
          placeholder={protocol === 'anthropic' ? 'https://example.com' : protocol === 'gemini' ? 'https://example.com/v1beta' : 'https://example.com/v1'}/></label>
        <label>Token<input name="token" type="password" required={!entry} autoComplete="new-password" maxLength={4096}
          onChange={() => {setFound([]); setDetected([]);}} placeholder={entry ? '留空沿用原 Token' : ''}/></label>
        <label>模型 ID<input required value={models} onChange={e => {setModels(e.target.value);setDetected([]);}} placeholder="多个模型用逗号分隔"/></label>
      </div>
      <div className="peer-provider-actions">
        <button type="submit" className="ct-button" formNoValidate value="list">获取模型</button>
        <button type="submit" className="ct-button" formNoValidate value="detect">检测协议</button>
        <button type="submit" className="ct-button" formNoValidate value="test">测试连接</button>
      </div>
      <p>检测协议会用首个模型试调四种协议。未填写模型时，Hoopoe 会先获取列表。测试连接只试调当前协议。试调可能计费。</p>
      {found.length > 0 && <div className="peer-provider-list">{found.map(id => {
        const current = models.split(/[,，\s]+/).filter(Boolean);
        return <label key={id}><input type="checkbox" checked={current.includes(id)} onChange={e => {
          setModels((e.target.checked ? [...current,id] : current.filter(x => x !== id)).join(', ')); setDetected([]);
        }}/>{id}</label>;
      })}</div>}
      {detected.map(api => <button key={api} type="button" className="ct-button" disabled={!!entry && ['chat','gemini'].includes(api)}
        onClick={() => {setProtocol(api);say('');}}>{protocols[api]}</button>)}
      {!entry && !['chat','gemini'].includes(protocol) && <label><input type="checkbox" checked={gateway} onChange={e => setGateway(e.target.checked)}/>通过 Magpie 使用两个 Runtime</label>}
      {via ? <>
        <p>Magpie 负责协议转换和保存。请在 Magpie 中编辑或删除。Hoopoe 不保存管理密钥。</p>
        {connected ? <label>Magpie 管理密钥<input type="password" autoComplete="new-password" name="admin" required/></label> : <p>请先在下方连接 Magpie。</p>}
      </> : <p>{protocol === 'responses' ? 'Codex' : 'Claude Code'} 直连。执行机器保存 Token。已绑定的 Task 沿用原配置。</p>}
      <div className="peer-provider-actions">
        <button type="submit" value="save" className="ct-button" disabled={via && !connected}>{via ? '保存到 Magpie' : '保存 Provider'}</button>
        <button type="button" className="ct-button" onClick={() => {setOpen(false);say('');}}>取消</button>
      </div>
    </fieldset>
    {(busy || note) && <p role="status">{busy ? '正在处理…' : note}</p>}
  </form>;
}

type Use = (role: Role, model: string) => void;
function EntryRow({ choice, defaults, off, onUse }: { choice: Choice; defaults: RuntimeChoicesDto['defaults']; off: boolean; onUse: Use }) {
  const roles = ROLES.filter(([role]) => choiceId(defaults?.[role]) === choice.id), usedBy = roles.map(([, name]) => name);
  return <li className="peer-exec-row" data-off={!choice.ready || undefined}>
    <div><b>{choice.name}</b>{usedBy.map(name => <span key={name} className="peer-exec-tag">{name}默认</span>)}
      {choice.configuredModel && <small>{choice.configuredModel.replace('/', ' / ')}</small>}</div>
    <span>{choice.source === 'native' ? '原生程序' : choice.source === 'magpie' ? '经过 Magpie' : choice.kind === 'codex' ? 'OpenAI Responses · Codex' : 'Anthropic Messages · Claude Code'}</span>
    {choice.models.length ? <Models choice={choice} defaults={defaults} off={off || !choice.ready} onUse={onUse}/> : <span className="peer-muted">{!choice.ready ? '' : choice.source === 'native' ? '程序自己的默认模型' : '没有模型'}</span>}
    <span className="peer-exec-state" data-state={choice.ready ? 'ok' : undefined}>{choice.ready ? (choice.source === 'direct' ? '已配置' : '可用') : choice.source === 'native' ? '未安装' : choice.reason ?? '不可用'}</span>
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
