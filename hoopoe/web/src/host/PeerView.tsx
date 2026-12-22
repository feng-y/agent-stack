import { DecisionCard } from '../features/chat/AskCard.tsx';
import { Criteria, GoalCard } from '../features/progress/GoalCard.tsx';
import { goalForUser, goalStateText } from '../features/progress/goal.ts';
import { decisionText } from '../features/chat/provenance.ts';
import { NativeInteraction } from './NativeInteraction.tsx';
import type { DirectRuntimeState } from '../api/http.js';

import { useEffect, useId, useRef, useState, type RefObject } from 'react';
import { ChevronRight, MessageSquare, PanelLeft, PanelRight, Pin, Plus, Search, Settings, X } from 'lucide-react';
import { agentGroups, candidateEvidence, deliveryReport, evidenceLink } from './report.ts';
import { peers } from '../api/http.ts';
import { useRead } from './useRead.ts';
import { WorkbenchPanels } from './WorkbenchPanels.tsx';
import { WORKBENCH_DRAWER_QUERY } from './workbenchLayout.ts';
import { BotSettings, PipelineSettings, ProjectMemorySettings } from './WorkspaceTemplates.tsx';
import './settings-workbench.css';
import type { AgentDetailDto, ChannelDto, RuntimeChoicesDto, StateDto, ThreadSummary } from '../api/types.ts';
import { Markdown } from '../components/Markdown.tsx';
import { ChatMessage } from '../features/chat/ChatMessage.tsx';
import { assignmentSections, agentRuntimeName, agentUpdate, channelTasks, excerpt, goalName, pipelineFocus, stageTimes, taskBrief, taskBuckets, UNOWNED, workbenchChat } from './workbench.ts';
import { label } from '../components/ui.tsx';
import { workStatusText } from '../components/coreText.ts';
import { deliver, draftKey, newMessageId, pendingKey, readPending } from '../module/send.ts';
import type { DraftStore } from '../module/index.ts';

function PeerHealth({ id }: { id: string }) {
  const [read] = useState(() => (signal: AbortSignal) => peers.status(id, signal));
  const { data, down } = useRead(read, 0, 15000);
  return <small title={data && `Core v${data.version}`}>{down ? '连接异常' : data ? '已连接' : '正在检查…'}</small>;
}

const WORKSPACE_SETTINGS = [['workspace','工作区与项目'], ['execution','模型与默认执行'],
  ['pipeline','Pipeline'], ['bot','Bot 与记忆']] as const;
export type SettingsRoute = typeof WORKSPACE_SETTINGS[number][0] | 'project';
export function settingsRoute(value: string | null): SettingsRoute | null {
  if (value === 'project') return value;
  return WORKSPACE_SETTINGS.find(([id]) => id === value)?.[0] ?? null;
}

export const DEFAULT_WORKSPACE_KEY = 'workbench:default-core';

function useFolded() {
  const [folded, setFolded] = useState(() => {
    try {
      const saved = JSON.parse(localStorage.getItem('hoopoe.workbench.layout.v3') ?? '{}');
      return { catalog: saved?.catalog === true, context: saved?.context === true };
    } catch { return { catalog: false, context: false }; }
  });
  const toggle = (panel: keyof typeof folded) => setFolded(old => ({...old,[panel]:!old[panel]}));
  useEffect(() => {
    try { localStorage.setItem('hoopoe.workbench.layout.v3',JSON.stringify(folded)); } catch { /* storage optional */ }
  },[folded]);
  return { ...folded, toggle };
}

function WorkspaceSwitch({ machine, onSelect }: { machine: string; onSelect: (id: string) => void }) {
  const [read] = useState(() => peers.list);
  const { data, down } = useRead(read, 0, 15000);
  const owner = data?.find(entry => entry.key === machine);
  const host = owner?.ssh ? `Host ${owner.ssh} · Core ${owner.node}` : machine === 'local' ? '本机 Core' : machine;
  return <div className="peer-workspace-switch">
    <label>
      <select aria-label="工作区" title={host} value={machine} onChange={e => onSelect(e.target.value)}>
        {!owner && <option value={machine}>{machine === 'local' ? '本机' : machine}</option>}
        {data?.map(entry => <option value={entry.key} key={entry.key}>{entry.label}</option>)}
      </select>
    </label>
    <div className="peer-workspace-health">
      <span title={host}>工作区 · <PeerHealth key={machine} id={machine}/></span>
      {down && <small role="status">已登记工作区暂不可读</small>}
    </div>
  </div>;
}

type ProjectPreference = { expanded?: boolean; pinned?: boolean };

function readProjectPreferences(store: DraftStore, key: string): Record<string, ProjectPreference> {
  try {
    const saved = JSON.parse(store.get(key) ?? '{}');
    return saved && typeof saved === 'object' && !Array.isArray(saved) ? saved : {};
  } catch { return {}; }
}

export function MachineSettings({ machine, onSelect }: { machine: string; onSelect: (id: string) => void }) {
  const settings = useRef<HTMLDialogElement>(null);
  const [open, setOpen] = useState(false);
  return <>
    <button type="button" className="host-nav" onClick={() => { settings.current?.showModal(); setOpen(true); }}>
      <span className="host-nav-label"><Settings size={16} aria-hidden /> 设置 · 机器</span>
    </button>
    <dialog ref={settings} className="host-machines" onClose={() => setOpen(false)} aria-labelledby="machine-title">
      <div className="ct-row"><h2 className="ct-grow" id="machine-title">机器</h2>
        <button type="button" className="ct-icon-button" onClick={() => settings.current?.close()} aria-label="关闭设置"><X size={16}/></button></div>
      {open && <MachineList machine={machine} onSelect={id => { settings.current?.close(); onSelect(id); }}/>}
    </dialog>
  </>;
}

function WorkspaceEnrollment({onSaved,onOpen}: {onSaved:()=>void; onOpen:(id:string)=>void}) {
  const [form,change]=useState({key:'',label:'',ssh:'',node:'',cli:''});
  const [saving,setSaving]=useState(false);
  const [saved,setSaved]=useState<string>();
  const [error,setError]=useState('');
  const lock=useRef(false);
  const basics=[['label','工作区名称','开发机'],['ssh','已有 SSH 别名','dev-linux']] as const;
  const connection=[['node','Core ID','运行 hoopoe-cli core-peer-id'],
    ['cli','Core 安装路径','/home/you/.local/bin/hoopoe-core']] as const;
  const [open,setOpen]=useState(false);
  const details=useRef<HTMLDetailsElement>(null);
  const field=([key,label,hint]: (typeof basics | typeof connection)[number])=><label key={key}>{label}
    <input required value={form[key]} placeholder={hint} maxLength={key==='cli'?600:key==='node'?32:80}
      disabled={saving} autoComplete="off" spellCheck={false}
      onChange={e=>{change({...form,[key]:e.target.value});setSaved(undefined);setError('');}}/>
  </label>;
  return <>
    <button type="button" className="ct-button" aria-expanded={open} onClick={()=>setOpen(value=>!value)}>新增工作区</button>
    <section className="peer-settings-card peer-workspace-enrollment" aria-label="新增工作区" hidden={!open}>
    <h3>连接已安装 Hoopoe Core 的主机</h3>
    <p>连接一台已安装 Hoopoe Core 的主机。使用这台机器已有的 SSH 连接，不输入密码或私钥。</p>
    <form noValidate onSubmit={async e=>{
      e.preventDefault(); if (lock.current) return;
      for (const [key,label] of [...basics,...connection]) {
        if (!form[key].trim()) {
          if (key==='node' || key==='cli') { if (details.current) details.current.open=true; }
          setError('请填写'+label+'。'); return;
        }
      }
      lock.current=true;setSaving(true);setError('');setSaved(undefined);
      try {
        const normalized={key:form.key.trim() || form.ssh.trim(),label:form.label.trim(),ssh:form.ssh.trim(),node:form.node.trim(),cli:form.cli.trim()};
        const result=await peers.addWorkspace(normalized);
        if (result?.key!==normalized.key) throw Error('未收到工作区回执。先刷新列表。');
        setSaved(result.key);onSaved();
      } catch (reason) {setError(reason instanceof Error?reason.message:'未确认新增，先刷新列表。');}
      finally {lock.current=false;setSaving(false);}
    }}>
      <div className="peer-settings-grid">{basics.map(field)}</div>
      <details ref={details}><summary>连接核验参数</summary>
        <p>Core ID 和安装路径用于核验远程 Core，浏览器不会猜测或自动替换。</p>
        <div className="peer-settings-grid">{connection.map(field)}</div><label>工作区标识
        <input value={form.key} disabled={saving} placeholder="默认使用 SSH 别名" maxLength={64}
          onChange={e=>{change({...form,key:e.target.value});setSaved(undefined);setError('');}}/>
      </label></details>
      <button type="submit" className="ct-button" disabled={saving || Boolean(saved)}>{saving?'正在核验连接…':'核验并添加工作区'}</button>
    </form>
    {error && <p role="alert">{error}</p>}
    {saved && <p role="status">已连接并保存。 <button type="button" className="ct-button" onClick={()=>onOpen(saved)}>打开新工作区</button></p>}
  </section></>;
}

function SettingsPage({ machine, route, channel, info, projects, loading, down, preferred, onPrefer, onSelect, onLinked, onRetry, onExecutionSettings, onOpenWorkspace, onOpenProject }: {
  machine: string; route: SettingsRoute; channel: string | null; info?: ChannelDto; projects?: ChannelDto[]; loading: boolean; down: boolean;
  preferred: string; onPrefer: (id: string) => boolean; onSelect: (route: SettingsRoute | null) => void;
  onLinked: (entry: ChannelDto) => void; onRetry: () => void; onExecutionSettings: () => void; onOpenWorkspace: (id:string) => void; onOpenProject: (id:string) => void;
}) {
  const [read] = useState(() => peers.list);
  const [check, recheck] = useState(0);
  const { data: machines, down: machinesDown } = useRead(read, check, 15000);
  const [chosen, select] = useState(preferred);
  const [feedback, setFeedback] = useState('');
  const [editing, edit] = useState<ChannelDto>();
  const [selectedProject,selectProject]=useState('');
  const editor = useRef<HTMLDialogElement>(null);
  const addProject = useRef<HTMLDialogElement>(null);
  const owner = machines?.find(m => m.key === machine);
  const label = owner?.label ?? (machine === 'local' ? '本机' : machine);
  const binding = machines?.find(m => m.key === chosen);
  const project = route === 'project';
  return <>
    <header className="peer-bar">
      <button type="button" className="peer-ctl" onClick={() => onSelect(null)}>返回工作台</button>
      <b>设置</b>
      <span className="peer-grow"/>
      <small>作用范围：{project && channel ? channel + ' · ' : ''}{label}{route === 'pipeline' && ' · 仅影响新任务'}</small>
    </header>
    <main className="peer-settings-page">
      <nav className="peer-settings-nav" aria-label="设置范围">
        {WORKSPACE_SETTINGS.map(([id, title]) => <button type="button" key={id} aria-current={route === id ? 'page' : undefined}
          onClick={() => onSelect(id)}>{title}</button>)}
        {project && <span aria-current="page">项目设置</span>}
      </nav>
      <div className="ct-scroll peer-settings-content peer-settings-v4">
        <h1>{project ? '项目设置' : WORKSPACE_SETTINGS.find(([id]) => id === route)?.[1]}</h1>
        {route === 'workspace' && <>
          <p className="peer-settings-sub">先选工作区，再管理连接、本机默认工作区和已关联项目。</p>
          <section className="peer-settings-card" aria-label="已登记工作区">
            <div className="peer-settings-section-head"><div><h2>工作区</h2><p>已登记不等于连接可用。</p></div></div>
            {machinesDown && <p role="status">工作区列表暂不可读。</p>}
            {!machines && !machinesDown && <p role="status">正在读取工作区…</p>}
            <ul className="peer-settings-list">{(machines??[]).map(m=><li key={m.key}>
              <div><b>{m.label}</b><small>{m.key===machine ? <>当前工作区 · <PeerHealth key={check} id={machine}/></> : '已登记 · 打开后核验连接'}{preferred===m.key && ' · 浏览器默认'}</small></div>
              {m.key!==machine && <button type="button" className="ct-button" disabled={machinesDown} onClick={()=>onOpenWorkspace(m.key)}>打开 {m.label}</button>}
            </li>)}</ul>
            <WorkspaceEnrollment onSaved={() => recheck(v => v + 1)} onOpen={onOpenWorkspace}/>
            <details className="peer-settings-disclosure"><summary>连接详情</summary>
              <p>{label} · <PeerHealth key={check} id={machine}/></p>
              {owner?.ssh && <p>Host <code>{owner.ssh}</code> · Core <code>{owner.node}</code></p>}
              <button type="button" className="ct-button" onClick={() => recheck(value => value + 1)}>重新检查连接</button>
            </details>
            <div className="peer-settings-form-row">
              <label>浏览器默认工作区<select value={chosen} disabled={machinesDown || !machines}
                onChange={e => { select(e.target.value); setFeedback(''); }}>
                {!binding && <option value={chosen}>{chosen}</option>}
                {machines?.map(m => <option key={m.key} value={m.key}>{m.label}</option>)}
              </select></label>
              <button type="button" className="ct-button" disabled={machinesDown || !binding || chosen===preferred}
                onClick={() => setFeedback(onPrefer(chosen) ? '已保存默认工作区。' : '浏览器无法保存默认工作区。')}>设为默认工作区</button>
            </div>
            {feedback && <p role="status">{feedback}</p>}
          </section>
          <section className="peer-settings-card" aria-label="工作区设置入口">
            <div className="peer-settings-section-head"><div><h2>{label} 的项目</h2><p>目录由当前 Core 读取；同名项目不会切换到别的机器。</p></div>
              <button type="button" className="ct-button" aria-haspopup="dialog" disabled={down || loading}
                onClick={() => addProject.current?.showModal()}>关联已有项目</button></div>
            {down ? <p role="status">项目暂不可读。 <button type="button" className="ct-button" onClick={onRetry}>重试</button></p>
              : loading ? <p role="status">正在读取项目…</p> : !projects?.length && <p>这个工作区还没有关联项目。</p>}
            <ul className="peer-settings-list">{(projects??[]).map(entry=><li key={entry.name}>
              <div><b>{entry.name}</b><small>{entry.repo}</small></div>
              <button type="button" className="ct-button" disabled={down} onClick={()=>onOpenProject(entry.name)}>打开项目</button>
            </li>)}</ul>
            <ChannelLinker machine={machine} dialog={addProject} disabled={down || loading} linked={entry => {
              onLinked(entry); onOpenProject(entry.name);
            }}/>
          </section>
        </>}
        {route === 'execution' && <ExecutionSettings machine={machine} label={label}/>}
        {route === 'pipeline' && <PipelineSettings machine={machine}/>}
        {route === 'bot' && <>
          <BotSettings machine={machine} onRuntimeSettings={onExecutionSettings}/>
          <section className="peer-settings-card" aria-label="选择项目记忆">
            <h2>项目记忆</h2><p>只查看并编辑所属项目的记忆，不会混到工作区共用记忆。</p>
            {down ? <p role="status">项目暂不可读。</p> : !projects?.length ? <p>没有可选择的项目。</p> :
              <label>选择项目<select value={projects.some(entry=>entry.name===selectedProject)?selectedProject:''}
                onChange={e=>selectProject(e.target.value)}>
                <option value="">选择项目…</option>{projects.map(entry=><option key={entry.name} value={entry.name}>{entry.name}</option>)}
              </select></label>}
            {!down && selectedProject && projects?.some(entry=>entry.name===selectedProject) &&
              <ProjectMemorySettings key={selectedProject} machine={machine} channel={selectedProject}/>}
          </section>
        </>}
        {project && <>
          {down ? <p role="status">项目目录暂不可读。 <button type="button" className="ct-button" onClick={onRetry}>重试</button></p>
            : loading ? <p role="status">正在读取项目目录…</p> : !info && <p>这台 Core 没有登记此项目。</p>}
          {info && <>
            <section aria-label="项目目录">
              <h2>项目目录</h2>
              <p>源 repo <code>{info.repo}</code></p>
              <p>worktree 根目录 <code>{info.worktreeRoot}</code></p>
              <button type="button" className="ct-button" disabled={down} onClick={() => edit(info)}>编辑 {info.name} 目录</button>
              {editing && <ChannelLinker key={editing.name} machine={machine} dialog={editor} disabled={down}
                initial={editing} onClose={() => edit(undefined)} linked={onLinked}/>}
            </section>
            <ProjectMemorySettings key={info.name} machine={machine} channel={info.name}/>
          </>}
        </>}
      </div>
    </main>
  </>;
}

const RUNTIME_GROUPS = [['native','原生'],['magpie','Magpie'],['custom','自定义']] as const;
const RUNTIME_ROLES = [['chief','主控'],['development','开发'],['review','Review'],['multica','回测']] as const;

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
  return <form className="peer-magpie-editor" onSubmit={e=>{e.preventDefault(); void submit('save');}}>
    <label>Magpie 端口 <div><code>127.0.0.1:</code><input type="number" min={1} max={65535} step={1}
      aria-label="Magpie 端口" value={draft} readOnly={credentialed} disabled={busy} onChange={e=>{setDraft(e.target.value);setChecked(null);setFeedback('');}}/></div></label>
    {credentialed && <p>沿用这台 Core 已配置的凭据。要更改端口或凭据，请在这台机器上使用 CLI。</p>}
    <div className="peer-provider-actions">
      <button type="button" className="ct-button" disabled={busy || disabled || !valid} onClick={()=>void submit('probe')}>检查模型目录</button>
      <button type="submit" className="ct-button" disabled={busy || disabled || !valid || checked?.port!==value}>保存</button>
      <button type="button" className="ct-button" disabled={busy} onClick={onCancel}>取消</button>
    </div>
    {busy && <p role="status">正在联系当前 Core…</p>}
    {checked && <p role="status">检查通过，读到 {checked.count} 个模型。尚未保存。</p>}
    {feedback && <p role="status">{feedback}</p>}
  </form>;
}

type ExecutionChoices = { machine: string; label: string; data?: RuntimeChoicesDto; down: boolean; reload: () => void };

function ExecutionSettings({ machine, label }: { machine: string; label: string }) {
  const [load] = useState(() => (signal: AbortSignal) => peers.choices(machine, signal));
  const [revision, refresh] = useState(0);
  const { data, down } = useRead(load, revision, 15000);
  const choices = { machine, label, data, down, reload: () => refresh(v => v + 1) };
  return <>
    <p className="peer-settings-sub">识别原生 Runtime、导入 Magpie，或使用此 Core 已登记的自定义入口。</p>
    <RuntimeDefaults {...choices}/>
    <h2 className="peer-settings-inventory-title">可选执行入口</h2>
    <RuntimeInventory {...choices}/>
    <p className="peer-settings-note">端点由所选 Core 访问，127.0.0.1 指该机器。凭据不会回显。模型目录可读与实际调用是两条验证。</p>
  </>;
}

function RuntimeDefaults({ machine, label, data, down, reload }: ExecutionChoices) {
  const [role,setRole]=useState<'chief'|'development'>('chief');
  const [choice,pick]=useState('');
  const [model,pickModel]=useState('');
  const [feedback,notice]=useState('');
  const [busy,setBusy]=useState(false);
  const lock=useRef(false);
  const saved=data?.defaults?.[role];
  const configured=data?.defaults!==undefined;
  const entry=data?.choices.find(x=>x.id===choice);
  const valid=Boolean(entry?.ready && (entry.modelPolicy!=='required'||model)
    && (!model || entry.models.some(x=>x.id===model)));
  const persist=async (clear=false)=>{
    if(lock.current||down||!configured||(clear?!saved:!valid)) return;
    lock.current=true;setBusy(true);notice('');
    try {
      const r=await peers.setRuntimeDefault(machine,{role,choice:clear?'':choice,model:clear?'':model,expect:saved?.ref||''});
      if(!r || (clear ? Boolean(r[role]) : !r[role])) throw Error('没有收到可核对的默认入口回执。');
      notice(clear?'已清除默认执行入口。':'已保存默认执行入口。');
      pick('');pickModel('');
    } catch(e) {notice(e instanceof Error?e.message:'未确认保存，请刷新后再试。');}
    finally {lock.current=false;setBusy(false);reload();}
  };
  const describe=(value:typeof saved)=>value ? (value.source==='custom' ? value.ref.split('@')[0] :
    (value.kind==='codex'?'Codex':'Claude Code')+' · '+(value.source==='magpie'?'Magpie':'原生'))+(value.model?' · '+value.model:'') : '未设置';
  return <section className="peer-settings-card" aria-label="新任务默认执行摘要">
    <h2>新任务默认执行</h2>
    {down ? <p role="status">当前 Core 不可读，不能确认生效配置。</p>
      : !data ? <p role="status">正在读取有效默认值…</p>
      : !configured ? <p>当前 Core 未报告默认入口。</p> : <dl className="peer-settings-grid peer-defaults">
        <div><dt>主控</dt><dd>{describe(data.defaults?.chief)}</dd></div>
        <div><dt>开发</dt><dd>{describe(data.defaults?.development)}</dd></div>
      </dl>}
    <details className="peer-settings-disclosure peer-runtime-picker" aria-label="工作区默认执行">
    <summary>更改默认值</summary>
    <p>新建任务采用已保存的默认值。尚未绑定主控的任务也可在首次启动时采用当前默认主控。</p>
    {down ? <p role="status">当前 Core 暂不可用。</p> :
      !data ? <p role="status">正在读取…</p> :
      !configured ? <p>该 Core 还不支持工作区默认入口。</p> :
      <form onSubmit={e=>{e.preventDefault();void persist();}}>
        <label>角色<select aria-label="默认角色" disabled={busy} value={role} onChange={e=>{setRole(e.target.value as typeof role);pick('');pickModel('');notice('');}}>
          <option value="chief">主控</option><option value="development">开发</option>
        </select></label>
        <p>当前默认：{describe(saved)}</p>
        <label>执行入口<select aria-label="默认执行入口" disabled={busy} value={choice} onChange={e=>{pick(e.target.value);pickModel('');notice('');}}>
          <option value="">选择入口…</option>
          {RUNTIME_GROUPS.map(([group,name])=><optgroup key={group} label={name}>
            {data.choices.filter(c=>c.source===group).map(c=><option key={c.id} value={c.id} disabled={!c.ready}>{c.name}</option>)}
          </optgroup>)}
        </select></label>
        {entry && entry.modelPolicy!=='hidden' && <label>模型<select aria-label="默认模型" disabled={busy} value={model} onChange={e=>pickModel(e.target.value)}>
          <option value="">{entry.modelPolicy==='optional'?'沿用原生默认':'选择模型…'}</option>
          {entry.models.map(m=><option key={m.id} value={m.id}>{m.label}</option>)}
        </select></label>}
        {entry?.modelPolicy==='hidden' && <p>使用自定义入口自己的模型和 Provider。</p>}
        <div className="peer-provider-actions">
          <button type="submit" className="ct-button" disabled={busy || !valid}>保存默认</button>
          {saved && <button type="button" className="ct-button" disabled={busy} onClick={()=>void persist(true)}>清除默认</button>}
        </div>
      </form>}
    {feedback && <p role="status">{feedback}</p>}
  </details></section>;
}

function RuntimeInventory({ machine, label, data, down, reload }: ExecutionChoices) {
  const [connecting,setConnecting]=useState(false);
  const [status,setStatus]=useState('');
  const [editing,setEditing]=useState<{port:number;expect:number;credentialed:boolean}|null>(null);
  const provider=data?.magpieProvider;
  const available = data?.choices.filter(c=>c.source==='magpie' && c.ready) ?? [];
  const models = provider?.models ?? [...new Map(available.flatMap(c=>c.models).map(m=>[m.id,m])).values()];
  const providerState = provider?.state ?? (data?.magpie ? available.length ? 'ready' : 'unavailable' : 'unconfigured');
  const providerLabel = down ? '状态未确认' : !data ? '检查中' : providerState==='ready' ? '模型目录可读' :
    providerState==='unavailable' ? '连接异常' : '未连接';
  return <section className="peer-runtime-inventory" aria-label="模型与 Provider">
    <div aria-label="原生账户" role="group"><h3>原生 Runtime</h3>
      {data?.choices.filter(c => c.source === 'native' && c.ready).map(choice =>
        <details key={choice.id} className="peer-listrow">
          <summary><b>{choice.name} · 原生</b><span>{down ? '状态未确认' : 'CLI 可用 · 模型由当前 Core 报告'}</span>
            <span className="peer-badge">查看详情 ↗</span></summary>
          <p>Core 找到 CLI。登录与实际调用状态尚未核验。</p>
          {choice.models.length > 0 && <ul>{choice.models.map(model => <li key={model.id}>{model.label}</li>)}</ul>}
        </details>)}
      {data?.choices.some(c => c.source === 'native' && !c.ready) &&
        <details className="peer-missing-runtimes"><summary>未就绪的原生 Runtime</summary>
          <ul>{data.choices.filter(c => c.source === 'native' && !c.ready).map(choice =>
            <li key={choice.id}>{choice.name} · {down ? '状态未确认' : '未找到 CLI'}</li>)}</ul>
        </details>}
    </div>
    <h3>Magpie 模型服务</h3>
    <details className="peer-listrow peer-magpie" aria-label="Magpie Provider">
      <summary><b>Magpie · {data?.magpie ? '已导入' : '未连接'}</b><span>{providerLabel}</span>
        <span className="peer-badge">模型与校验 ↗</span></summary>
      {provider?.endpoint && <code>{provider.endpoint}</code>}
      <p>{down ? '当前无法读取这个 Core。不会用另一台机器的配置替代。'
        : providerState==='ready' ? `已读到 ${models.length} 个模型，实际模型调用仍需单独验证。`
        : providerState==='unavailable' ? '配置已保留；请检查这个 Core 上的网关或凭据，再刷新。'
        : '连接此 Core 的本机 Magpie 后，就可以在任务里选模型。'}</p>
      {provider?.error && !down && <small role="status">{provider.error}</small>}
      <div className="peer-provider-actions">
        {!editing && provider?.configuredPort!==undefined && <button type="button" className="ct-button" disabled={down || !provider.port} onClick={()=>{
          setStatus('');setEditing({port:provider.port!,expect:provider.configuredPort!,credentialed:!!provider.credentialed});
        }}>{data?.magpie?'编辑连接':'配置 Magpie'}</button>}
        {!editing && data && !data.magpie && provider?.configuredPort===undefined && <button type="button" className="ct-button" disabled={connecting || down} onClick={async()=>{
          setConnecting(true);
          try {
            const result=await peers.connectMagpie(machine);
            setStatus(result?.configured ? '已保存连接，正在重新读取模型目录。' : '尚未确认连接。');
          } catch (e) {
            setStatus(e instanceof Error ? e.message : '无法连接此 Core 的 Magpie。');
          } finally { setConnecting(false);reload(); }
        }}>{connecting?'连接中…':'连接此 Core 的 Magpie'}</button>}
        <button type="button" className="ct-button" disabled={connecting} onClick={()=>{setEditing(null);setStatus('');reload();}}>刷新模型目录</button>
      </div>
      {editing && <MagpieEditor machine={machine} {...editing} disabled={down}
        onCancel={()=>setEditing(null)} onSave={count=>{setEditing(null);setStatus(`已保存到 ${label}，读到 ${count} 个模型。`);reload();}}/>}
      {status && <p role="status">{status}</p>}
      {!down && models.length > 0 && <details className="peer-provider-models"><summary>查看模型 · {models.length}</summary>
        <ul>{models.map(m=><li key={m.id}>{m.label}</li>)}</ul></details>}
    </details>
    {data?.choices.some(c => c.source === 'custom') && <div role="group" aria-label="自定义执行入口"><h3>自定义命令</h3>
      {data.choices.filter(choice => choice.source === 'custom').map(choice => <div key={choice.id} className="peer-listrow">
        <div className="peer-listrow-summary"><b>{choice.name} · 自定义入口</b>
          <span>{down ? '状态未确认' : choice.ready ? '按命令自身配置运行' : choice.reason}</span></div>
      </div>)}
    </div>}
  </section>;
}

function RuntimePicker({ machine, goal, state, changed, initialRole }: {machine:string;goal:string;state:StateDto;changed:()=>void;initialRole:string}) {
  const dialog=useRef<HTMLDialogElement>(null);
  const [open,setOpen]=useState(false);
  return <>
    <button type="button" className="peer-runtime-open" onClick={()=>{setOpen(true);dialog.current?.showModal();}} aria-haspopup="dialog">选择执行入口</button>
    <dialog ref={dialog} className="peer-progress-dialog peer-runtime-picker" aria-labelledby="runtime-picker-title" onClose={()=>setOpen(false)}>
      <div className="peer-dialog-head"><h2 id="runtime-picker-title">选择执行入口</h2>
      <button type="button" className="ct-icon-button" aria-label="关闭执行入口" onClick={()=>dialog.current?.close()}><X size={16}/></button></div>
      {open && <RuntimePickerFields machine={machine} goal={goal} state={state} changed={changed} initialRole={initialRole}/>}
    </dialog>
  </>;
}

function RuntimePickerFields({machine,goal,state,changed,initialRole}:{machine:string;goal:string;state:StateDto;changed:()=>void;initialRole:string}) {
  const [load]=useState(()=>(signal:AbortSignal)=>peers.choices(machine,signal));
  const {data,down}=useRead(load);
  const [role,setRole]=useState(initialRole);
  const [chosen,pick]=useState('');
  const [model,setModel]=useState('');
  const [feedback,report]=useState('');
  const [saving,setSaving]=useState(false);
  const locked=useRef(false);
  const c=data?.choices.find(c=>c.id===chosen);
  const valid=Boolean(c?.ready && (c.modelPolicy!=='required' || model) &&
    (!model || c.models.some(item=>item.id===model)));
  return <form onSubmit={async e=>{
    e.preventDefault();
    if (!c || !valid || down || state.profile.frozen || locked.current) return;
    locked.current=true;setSaving(true);
    try {
      const result=await peers.selectRuntime(machine,goal,{profile:state.served.profileId,role,choice:c.id,
        model:c.modelPolicy==='hidden'?'':model,expect:state.thread.runtimeBindings?.[role]?.ref||''});
      if (!result?.ref) throw Error('missing Runtime receipt');
      report(`已绑定 ${c.name}${result.model ? ' · '+result.model : ''}。不会改正在运行的会话。`);
      changed();
    } catch (e) {
      report(e instanceof Error ? e.message : '未确认绑定，请刷新任务后核对。');
      changed();
    } finally { locked.current=false;setSaving(false); }
  }}>
    <p className="peer-muted">执行机器：{machine==='local'?'本机':machine}</p>
    {down && <p role="status">执行 Core 暂不可用，不沿用旧列表派发。</p>}
    <label>任务角色<select value={role} onChange={e=>{setRole(e.target.value);report('');}}>
      {RUNTIME_ROLES.map(([id,name])=><option key={id} value={id}>{name}</option>)}
    </select></label>
    <label>入口<select value={chosen} onChange={e=>{pick(e.target.value);setModel('');report('');}}>
      <option value="">选择入口…</option>
      {RUNTIME_GROUPS.map(([group,label])=><optgroup key={group} label={label}>
        {data?.choices.filter(c=>c.source===group).map(c=><option key={c.id} value={c.id} disabled={!c.ready}>
          {c.name}{c.ready?'':' · '+c.reason}
        </option>)}
      </optgroup>)}
    </select></label>
    {c && c.modelPolicy!=='hidden' && <label>模型<select value={model} onChange={e=>setModel(e.target.value)}>
      <option value="">{c.modelPolicy==='optional'?'沿用原生默认':'选择 Magpie 模型…'}</option>
      {c.models.map(m=><option key={m.id} value={m.id}>{m.label}</option>)}
    </select></label>}
    {c?.modelPolicy==='hidden' && <p className="peer-muted">模型由此入口自己管理。</p>}
    {c?.source==='native' && !c.models.length && <p className="peer-muted">没有本机模型列表，仍可沿用原生默认。</p>}
    {feedback && <p role="status">{feedback}</p>}
    <button type="submit" className="ct-button" disabled={!valid || down || saving || state.profile.frozen}>绑定到任务</button>
  </form>;
}

function MachineList({ machine, onSelect }: { machine: string; onSelect: (id: string) => void }) {
  const [read] = useState(() => peers.list);
  const { data, down } = useRead(read);
  const list = data ?? [{ key: 'local', label: '本机', local: true }];
  return <>
    {down && <p role="status">本机 Core 未返回机器列表，仍可打开本机任务。</p>}
    {list.map(m => <button type="button" className="host-machine-row" key={m.key} onClick={() => onSelect(m.key)} aria-current={machine === m.key ? 'true' : undefined}>
      <b>{m.label}</b>{m.local ? <small>当前工作台</small> : <PeerHealth id={m.key} />}
    </button>)}

  </>;
}


const CLOCK = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
const DATE = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
const date = (value?: number | null) => value && Number.isFinite(value) ? DATE.format(value * 1000) : '';
const nativeId = (machine: string, address: string) => /^t[0-9a-z]+$/i.test(address) ? machine + '/' + address : address;
const phaseLabels: Record<string, string> = { unverified: '待核验', pending: '未开始', active: '进行中', reviewing: '评审中', completed: '已完成', blocked: '阻塞' };

const WORKBENCH_TABS = [['all','全部任务'],['attention','待我决定'],['active','正在推进'],['follow','需跟进'],['history','历史任务']] as const;
type WorkbenchTab = typeof WORKBENCH_TABS[number][0];

const EMPTY_TASK={title:'',goal:'',acceptance:'',pipeline:'',scope:'observe',bot:''};
type TaskForm=typeof EMPTY_TASK;

function TaskCreator({machine,channel,disabled,store,created,openImmediately,onClose}:{
  machine:string;channel:string;disabled:boolean;store:DraftStore;created:(id:string)=>void;
  openImmediately?:boolean; onClose?:()=>void;
}) {
  const dialog=useRef<HTMLDialogElement>(null);
  const [open,setOpen]=useState(false);
  useEffect(()=>{if(openImmediately&&!dialog.current?.open){dialog.current?.showModal();setOpen(true);}},[openImmediately]);
  const [revision,reload]=useState(0);
  const [readOptions]=useState(()=>(signal:AbortSignal)=>peers.taskOptions(machine,signal));
  const {data:options,down}=useRead(readOptions,revision,15000,open);
  const key=`hoopoe.newTask:${machine}:${channel}`;
  const [queued,setQueued]=useState<{requestId:string;form:TaskForm}|null>(()=>{
    try {return JSON.parse(store.get(key)||'null');} catch {return null;}
  });
  const [data,setData]=useState<TaskForm>(()=>queued?.form || EMPTY_TASK);
  const [sending,setSending]=useState(false);
  const [feedback,setFeedback]=useState('');
  const locked=useRef(false);
  const fields=[['title','任务名'],['goal','交付目标'],['acceptance','验收条件']] as const;
  const pipeline = queued?.form.pipeline || data.pipeline || options?.defaultPipeline || '';
  const botVersions = options?.developmentBotVersions ?? [];
  const supportsBot = pipeline === 'rook-delivery@1' && data.scope === 'develop';
  const selectedBot = supportsBot ? data.bot ?? '' : '';
  const botUnavailable = Boolean(selectedBot && !botVersions.some(bot => bot.id === selectedBot));
  const canSubmit = !disabled && !sending && (queued || (!down && !botUnavailable && options?.pipelines.some(p=>p.id===pipeline)));
  return <>
    {!openImmediately && <button type="button" className="peer-create-task" disabled={disabled} aria-haspopup="dialog"
      onClick={()=>{dialog.current?.showModal();setOpen(true);}}>交办任务</button>}
    <dialog ref={dialog} className="peer-progress-dialog peer-runtime-picker" aria-labelledby="create-task-title" onClose={()=>{setOpen(false);onClose?.();}}>
      <div className="peer-dialog-head"><h2 id="create-task-title">交办任务 · {channel}</h2>
        <button type="button" className="ct-icon-button" aria-label="关闭新建任务" onClick={()=>dialog.current?.close()}><X size={16}/></button></div>
      <form onSubmit={async e=>{
        e.preventDefault();
        if (locked.current || !canSubmit) return;
        locked.current=true;setSending(true);
        const request=queued ?? {requestId:newMessageId(),form:{...data,pipeline,bot:selectedBot}};
        const {bot,...form}=request.form;
        try {
          store.set(key,JSON.stringify(request));setQueued(request);
          const result=await peers.createTask(machine,{requestId:request.requestId,...form,...(bot?{bot}:{}),project:channel,channel});
          if (!result?.thread) throw Error('未收到任务编号，不能确认创建结果');
          store.remove(key);setQueued(null);setData(EMPTY_TASK);setFeedback('');dialog.current?.close();created(result.thread);
        } catch(e) {
          reportCreateError(e);
        } finally { locked.current=false;setSending(false); }
      }}>
        <p className="peer-muted">所属 Core：{machine==='local'?'本机':machine} · 项目 {channel}。创建不会启动 Agent。</p>
        {fields.map(([name,label])=><label key={name}>{label}
          <input required disabled={!!queued} value={data[name]} maxLength={name==='title'?200:2000}
            onChange={e=>setData({...data,[name]:e.target.value})}/></label>)}
        {down ? <p role="status">当前 Core 的任务模板暂不可读。 <button type="button" className="ct-button" onClick={()=>reload(v=>v+1)}>重试</button></p>
          : !options && <p role="status">正在读取任务模板…</p>}
        <label>交付 Pipeline<select disabled={!!queued || down || !options} value={pipeline} onChange={e=>setData({...data,pipeline:e.target.value,bot:''})}>
          {pipeline && !options?.pipelines.some(p=>p.id===pipeline) && <option value={pipeline}>{pipeline}</option>}
          {options?.pipelines.map(p=><option key={p.id} value={p.id}>{p.name} · {p.id}</option>)}
        </select></label>
        <label>范围<select disabled={!!queued} value={data.scope} onChange={e=>setData({...data,scope:e.target.value,bot:''})}>
          <option value="observe">仅登记，不授予执行权限</option>
          <option value="develop">允许独立 worktree、派发和交互，不含合入或上线</option>
        </select></label>
        {supportsBot && (botVersions.length > 0 || selectedBot) ? <label>开发 Bot 版本<select
          value={selectedBot} disabled={!!queued || down || !options} onChange={e=>setData({...data,bot:e.target.value})}>
          <option value="">工作区默认{options?.developmentBot ? ' · '+options.developmentBot.name : ''}</option>
          {botUnavailable && <option value={selectedBot}>{selectedBot} · 当前不可选</option>}
          {botVersions.map(bot=><option key={bot.id} value={bot.id}>{bot.name} · {bot.id}</option>)}
        </select></label> : supportsBot && !down && options?.developmentBot && <p className="peer-muted">开发 Bot · {options.developmentBot.name}（工作区默认）</p>}
        {supportsBot && botUnavailable && !queued && <p role="status">该版本已不可选，请重新选择或改用默认 Bot。</p>}
        {feedback && <p role="status">{feedback}</p>}
        <button type="submit" className="ct-button" disabled={!canSubmit}>{queued?'核对或用原编号重试':'创建任务（不启动）'}</button>
      </form>
    </dialog>
  </>;
  function reportCreateError(e:unknown) {
    const code = e && typeof e==='object' && 'code' in e ? e.code : null;
    // Core checks its idempotency record before checking version eligibility.
    // Only a definite rejection here proves this exact Task was not created.
    const botRetired = code === 'conflict' && e instanceof Error && e.message === 'select a published development Bot';
    const pipelineRetired = code === 'conflict' && e instanceof Error && e.message === 'select a published Pipeline template';
    if (code === 'invalid' || botRetired || pipelineRetired) {
      store.remove(key);setQueued(null);
    }
    if (botRetired || pipelineRetired) {
      reload(v=>v+1);
      setData(form => ({...form, pipeline: '', bot: ''}));
      setFeedback(botRetired
        ? '该 Bot 版本已不可选。任务未创建，请重新选择或改用默认 Bot。'
        : '该 Pipeline 版本已不可选。任务未创建，请重新选择或改用当前 Pipeline。');
    } else {
      setFeedback(e instanceof Error?e.message:'未确认创建结果，请用同一任务编号核对。');
    }
  }
}

function WorkspaceTaskCreator({machine,projects,disabled,store,created}:{
  machine:string;projects:ChannelDto[];disabled:boolean;store:DraftStore;created:(id:string,channel:string)=>void;
}) {
  const dialog=useRef<HTMLDialogElement>(null);
  const [project,select]=useState('');
  const [confirmed,confirm]=useState('');
  const onlyProject=projects.length===1?projects[0]?.name:undefined;
  const chosen=onlyProject??project;
  const close=()=>confirm('');
  return <>
    <button type="button" className="peer-create-task" disabled={disabled||!projects.length} aria-haspopup="dialog"
      onClick={()=>{
        if(onlyProject) confirm(onlyProject);
        else dialog.current?.showModal();
      }}>交办任务</button>
    <dialog ref={dialog} className="peer-progress-dialog peer-runtime-picker" aria-labelledby="choose-task-project">
      <div className="peer-dialog-head"><h2 id="choose-task-project">选择任务所属项目</h2>
        <button type="button" className="ct-icon-button" aria-label="取消选择项目" onClick={()=>dialog.current?.close()}><X size={16}/></button></div>
      <form onSubmit={e=>{e.preventDefault();if(!disabled&&projects.some(p=>p.name===chosen)){dialog.current?.close();confirm(chosen);}}}>
        <label>项目<select value={chosen} onChange={e=>select(e.target.value)} required>
          <option value="">选择已有项目…</option>
          {projects.map(p=><option key={p.name} value={p.name}>{p.name}</option>)}
        </select></label>
        <button type="submit" className="ct-button" disabled={disabled||!projects.some(p=>p.name===chosen)}>继续交办</button>
      </form>
    </dialog>
    {confirmed&&<TaskCreator key={confirmed} machine={machine} channel={confirmed} store={store}
      disabled={disabled||!projects.some(p=>p.name===confirmed)} openImmediately onClose={close}
      created={id=>{close();created(id,confirmed);}}/>}
  </>;
}

function DirectRuntimeControls({machine,goal,profile,revision,onChanged}:{
  machine:string; goal:string; profile:string; revision:number; onChanged:()=>void
}) {
  const [current,setCurrent]=useState<DirectRuntimeState|null>(null);
  const [runtime,setRuntime]=useState<'claude'|'codex'>('claude');
  const [model,setModel]=useState('');
  const [error,setError]=useState('');
  const [busy,setBusy]=useState(false);
  const [editing,setEditing]=useState(false);
  useEffect(()=>{
    const abort=new AbortController();
    let next:ReturnType<typeof setTimeout>|undefined;
    const poll=async()=>{
      try {
        const value=await peers.directRuntime(machine,goal,abort.signal);
        if(abort.signal.aborted)return;
        setCurrent(value);
        if(!editing){setRuntime((value.selection??value).runtime);setModel((value.selection??value).model??'');}
      } catch(e){if(!abort.signal.aborted)setError(String(e instanceof Error?e.message:e));}
      if(!abort.signal.aborted)next=setTimeout(()=>void poll(),2300);
    };
    void poll();
    return ()=>{abort.abort();if(next!==undefined)clearTimeout(next);};
  },[machine,goal,revision,editing]);
  const save=async()=>{
    if(!current || current.pipelineStage || busy)return;
    setBusy(true);setError('');
    try {
      const result=await peers.selectDirectRuntime(machine,goal,{profile,runtime,model:model.trim(),
        epoch:String(current.epoch),expectModel:current.model??''});
      setCurrent(result);setEditing(false);onChanged();
    } catch(e){setError(String(e instanceof Error?e.message:e));}
    finally{setBusy(false);}
  };
  return <details className="peer-task-id">
    <summary>直连 Runtime 与模型</summary>
    {current?.pipelineStage && <p>当前由 Pipeline 按阶段配置 Runtime。可直接处理原生请求。</p>}
    {current && !current.pipelineStage && <div>
      <label>Runtime <select value={runtime} disabled={busy}
        onChange={e=>{setEditing(true);setRuntime(e.target.value as 'claude'|'codex');setModel('');}}>
        <option value="claude">Claude Code</option><option value="codex">Codex</option>
      </select></label>
      <label>模型 ID <input value={model} disabled={busy} placeholder="留空使用工作区启动配置"
        onChange={e=>{setEditing(true);setModel(e.target.value);}} /></label>
      <button type="button" disabled={busy||(!current.selection?.error&&runtime===(current.selection??current).runtime&&model.trim()===((current.selection??current).model??''))}
        onClick={()=>void save()}>应用到下一轮</button>
      {current.selection?.error
        ? <p role="alert">旧 Runtime 尚未确认退出，未切换。可重新申请，或选回当前配置取消。</p>
        : current.selection && <p>已排队切换到 {current.selection.runtime==='claude'?'Claude Code':'Codex'}{current.selection.model?' / '+current.selection.model:''}，当前轮次结算后生效。</p>}
    </div>}
    {error&&<p role="alert">{error}</p>}
  </details>;
}

function StartTask({machine,goal,state,disabled,refresh}:{machine:string;goal:string;state:StateDto;disabled:boolean;refresh:()=>void}) {
  const [feedback,setFeedback]=useState('');
  const [sending,setSending]=useState(false);
  const locked=useRef(false);
  if (state.profile.frozen || (state.profile.bindingPresent && state.profile.mode!=='stopped') || state.thread.workStatus==='completed') return null;
  const reason = feedback || (state.thread.workbenchStart && state.thread.chiefStart?.reason);
  return <div className="peer-start-task">
    <button type="button" className="peer-runtime-open" disabled={disabled || sending} onClick={async()=>{
      if (locked.current) return;
      locked.current=true;setSending(true);
      try {
        const r=await peers.startTask(machine,goal,state.served.profileId);
        setFeedback(r?.state==='started' || r?.state==='running' ? '已读到主控启动回执。' : r?.reason || '启动尚未确认。请先查当前状态。');
      } catch(e){setFeedback(e instanceof Error?e.message:'启动结果未确认，先核对，勿重复派发。');}
      finally {locked.current=false;setSending(false);refresh();}
    }}>{state.profile.bindingPresent ? '恢复 Hoopoe' : state.thread.workbenchStart && state.thread.chiefStart ? '核对启动' : '启动 Hoopoe'}</button>
    {disabled && !state.thread.workbenchStart && <small>先为主控选入口</small>}
    {reason && <p role="status">{reason}</p>}
  </div>;
}

export function PeerView({ machine, channel, goal, settings, onOpen, onChannel, onMachine, onSettings, draftStore }: {
  machine: string; channel: string | null; goal: string | null; settings: SettingsRoute | null; draftStore: DraftStore;
  onSettings: (route: SettingsRoute | null) => void;
  onOpen: (goal: string, channel: string | null) => void; onChannel: (channel: string | null) => void; onMachine: (machine: string) => void;
}) {
  const [read] = useState(() => (signal: AbortSignal) => peers.goals(machine, signal));
  const [readChannels] = useState(() => (signal: AbortSignal) => peers.channels(machine, signal));
  const [reloadTasks, refreshTasks] = useState(0);
  const [linked, relink] = useState(0);
  const { data, down, error } = useRead(read, reloadTasks, 15000);
  const channels = useRead(readChannels, linked, 15000);
  const [preferred, setPreferred] = useState(() => draftStore.get(DEFAULT_WORKSPACE_KEY) ?? 'local');
  const linkDialog = useRef<HTMLDialogElement>(null);
  const retry = () => { refreshTasks(v => v + 1); relink(v => v + 1); };
  const canLink = !down && !channels.down && channels.data !== undefined;
  const openLink = () => { if (canLink) linkDialog.current?.showModal(); };
  const [search, setSearch] = useState('');
  const [workspaceTab, setWorkspaceTab] = useState<WorkbenchTab>('all');
  const reportDialog = useRef<HTMLDialogElement>(null);
  const [hasState, setHasState] = useState(false);
  const [narrowPanel, setNarrowPanel] = useState<'navigation' | 'details' | null>(null);
  const sidebarToggle = useRef<HTMLButtonElement>(null);
  const detailsToggle = useRef<HTMLButtonElement>(null);
  const folded = useFolded();
  const [narrow, setNarrow] = useState(() => matchMedia(WORKBENCH_DRAWER_QUERY).matches);
  useEffect(() => {
    const size = matchMedia(WORKBENCH_DRAWER_QUERY);
    const change = () => {
      setNarrow(size.matches);
      setNarrowPanel(null);
    };
    size.addEventListener('change', change);
    return () => size.removeEventListener('change', change);
  }, []);
  const sidebarOpen = narrow ? narrowPanel === 'navigation' : !folded.catalog;
  const contextOpen = narrow ? narrowPanel === 'details' : !folded.context;
  const panelOpen = narrow && narrowPanel !== null;
  const togglePanel = (panel: 'navigation' | 'details') => {
    if (narrow) setNarrowPanel(open => open === panel ? null : panel);
    else folded.toggle(panel === 'navigation' ? 'catalog' : 'context');
  };
  const preferencesKey = `hoopoe.project-navigation:${machine}`;
  const [preferences, setPreferences] = useState(() => readProjectPreferences(draftStore, preferencesKey));
  const updateProject = (name: string, change: ProjectPreference) => {
    const next = { ...preferences, [name]: { ...preferences[name], ...change } };
    setPreferences(next);
    draftStore.set(preferencesKey, JSON.stringify(next));
  };
  const tasks = (data ?? []).filter((t): t is Exclude<ThreadSummary, {unavailable: true}> => !t.unavailable);
  const selected = goal ? tasks.find(t => t.thread === goal) : undefined;
  const current = selected ? selected.channel ?? UNOWNED : channel;
  const unowned = channelTasks(tasks, UNOWNED);
  const closePanels = () => setNarrowPanel(null);
  const pick = (id: string | null) => { setWorkspaceTab('all'); onChannel(id); closePanels(); };
  const focusWorkspace = (tab: WorkbenchTab) => { setWorkspaceTab(tab); if(goal || channel!==null) onChannel(null); closePanels(); };
  const workspaceBuckets=taskBuckets(tasks);
  const countsFresh=data!==undefined&&!down;
  const openTask = (id: string, project: string | null) => { onOpen(id, project); closePanels(); };
  const openSettings = (route: SettingsRoute | null) => { onSettings(route); closePanels(); };
  const selectWorkspace = (id: string) => { closePanels(); onMachine(id); };
  const projects = [
    ...(channels.data ?? []).map(c => ({ name: c.name, title: c.name, display: c.name })),
    ...(unowned.length ? [{ name: UNOWNED, title: '未归属', display: '未归属' }] : []),
  ].sort((a, b) => Number(!!preferences[b.name]?.pinned) - Number(!!preferences[a.name]?.pinned));
  const recordChannel = (entry: ChannelDto) => {
    channels.setData(old => {
      const current = old ?? [];
      return current.some(c => c.name === entry.name)
        ? current.map(c => c.name === entry.name ? entry : c)
        : [...current, entry];
    });
    relink(v => v + 1);
  };
  const info = channels.data?.find(c => c.name === current);
  const preferMachine = (id: string) => {
    draftStore.set(DEFAULT_WORKSPACE_KEY, id);
    if (draftStore.get(DEFAULT_WORKSPACE_KEY) !== id) return false;
    setPreferred(id);
    return true;
  };
  const query = search.trim().toLocaleLowerCase();
  const openReport = () => reportDialog.current?.showModal();
  return <div data-chief-time="" className="ct-root peer-root peer-v3 peer-apple" onKeyDown={event => {
    if (event.key !== 'Escape' || !panelOpen || (event.target instanceof Element && event.target.closest('dialog'))) return;
    closePanels();
    (narrowPanel === 'navigation' ? sidebarToggle : detailsToggle).current?.focus();
  }}>
    {settings ? <SettingsPage key={JSON.stringify([machine, settings === 'project' ? current : null])} machine={machine}
      route={settings} channel={current} info={info} projects={channels.data} down={channels.down} loading={channels.data === undefined}
      preferred={preferred} onPrefer={preferMachine} onSelect={openSettings} onLinked={recordChannel} onOpenWorkspace={selectWorkspace} onOpenProject={pick} onExecutionSettings={() => openSettings('execution')} onRetry={retry}/> : <>
    <header className="peer-bar">
      <button ref={sidebarToggle} type="button" className="peer-ctl peer-panel-toggle" aria-label={sidebarOpen ? '折叠侧栏' : '展开侧栏'}
        aria-expanded={sidebarOpen} aria-controls="peer-workspace-sidebar"
        title={sidebarOpen ? '折叠侧栏' : '展开侧栏'} onClick={() => togglePanel('navigation')}>
        <PanelLeft size={18} aria-hidden="true"/>
      </button>
      <b>Hoopoe</b><span className="peer-grow"/>
      {goal && <>
        <button type="button" className="peer-plain" aria-haspopup="dialog" disabled={!hasState} onClick={openReport}>查看交付</button>
        <button ref={detailsToggle} type="button" className="peer-ctl peer-panel-toggle" onClick={() => togglePanel('details')} aria-controls="peer-task-context"
          aria-label={contextOpen ? '折叠任务详情' : '展开任务详情'} aria-expanded={contextOpen}
          title={contextOpen ? '折叠任务详情' : '展开任务详情'}>
          <PanelRight size={18} aria-hidden="true"/>
        </button>
      </>}
    </header>
    <WorkbenchPanels narrow={narrow} navigation={sidebarOpen} details={Boolean(goal) && contextOpen} onFold={panel => {
      togglePanel(panel);
      (panel === 'navigation' ? sidebarToggle : detailsToggle).current?.focus();
    }}>
    <nav id="peer-workspace-sidebar" className="peer-tasks" data-mobile-open={sidebarOpen || undefined} aria-label="项目与任务">
      <WorkspaceSwitch machine={machine} onSelect={selectWorkspace}/>
      <section className="peer-workspace-overview" aria-label="工作区任务概览">
        <div><small>任务概览</small><button type="button" className="peer-plain"
          aria-current={!goal&&current===null&&workspaceTab==='all'?'page':undefined}
          onClick={()=>focusWorkspace('all')}>全部任务</button></div>
        <div className="peer-workspace-counters">
          {WORKBENCH_TABS.filter(([key])=>key!=='all'&&key!=='history').map(([key,label])=>
            <button key={key} type="button" aria-pressed={!goal&&current===null&&workspaceTab===key}
              data-status={key} onClick={()=>focusWorkspace(key)}>
              <b>{countsFresh?workspaceBuckets[key].length:'—'}</b><span>{label}</span>
            </button>)}
        </div>
        {!countsFresh&&<small role="status">{down?'任务状态待核对':'正在读取任务状态'}</small>}
      </section>
      <label className="peer-search"><Search size={14}/>
        <input type="search" aria-label="搜索任务" placeholder="搜索任务" value={search} onChange={e => setSearch(e.target.value)}/>
      </label>
      <div className="peer-task-list">
        {channels.down && <p className="peer-muted" role="status">项目暂不可读{channels.data ? '，显示上次读取的结果' : ''}。</p>}
        {!query && <div className="peer-project-heading"><small>项目</small>
          <button type="button" className="peer-project-action" aria-haspopup="dialog" aria-label="关联已有 repo 目录"
            title="关联已有 repo 目录" disabled={!canLink} onClick={openLink}><Plus size={14}/></button>
        </div>}
        {!query && projects.some(project => preferences[project.name]?.pinned) && <small className="peer-tree-label">置顶</small>}
        {projects.map(project => {
          const children = channelTasks(tasks, project.name).sort((a, b) => b.updated - a.updated).filter(task =>
            !query || [task.title, task.goal, task.thread, project.name].some(value => value?.toLocaleLowerCase().includes(query)));
          if (query && !children.length) return null;
          const expanded = !!query || (preferences[project.name]?.expanded ?? current === project.name);
          const pinned = preferences[project.name]?.pinned === true;
          return <div className="peer-project" key={project.name}>
            <div className="peer-project-header">
              <button type="button" className="peer-project-row" aria-label={project.title} aria-expanded={expanded}
                onClick={() => updateProject(project.name, { expanded: !expanded })}>
                <ChevronRight size={13}/><span>{project.display}</span>
                {countsFresh && <small className="peer-project-count">{children.length}</small>}
              </button>
              <button type="button" className="peer-project-action" aria-label={`置顶 ${project.title}`} aria-pressed={pinned}
                title={pinned ? '取消置顶' : '置顶'} onClick={() => updateProject(project.name, { pinned: !pinned })}><Pin size={13}/></button>
              <button type="button" className="peer-project-action" aria-label={`打开 ${project.title} 项目`}
                title="打开项目" onClick={() => pick(project.name)}><ChevronRight size={14}/></button>
            </div>
            {expanded && <div className="peer-project-threads" role="group" aria-label={`${project.title} 的任务`}>
              {children.map(task => <button type="button" className="peer-project-row peer-thread-tree-row" key={task.thread}
                aria-current={goal === task.thread ? 'page' : undefined}
                onClick={() => openTask(task.thread, task.channel ?? null)}>
                <MessageSquare size={12} aria-hidden="true"/><span>{goalName(task.thread, task.title, task.goal)}</span>
              </button>)}
              {!children.length && <p className="peer-muted">{down ? '任务暂不可读' : data ? '暂无任务' : '正在读取任务…'}</p>}
            </div>}
          </div>;
        })}
        {query && !tasks.some(task => [task.title, task.goal, task.thread, task.channel].some(value => value?.toLocaleLowerCase().includes(query)))
          && <p className="peer-muted">没有匹配的任务</p>}
        {data?.some(t => t.unavailable) && <p className="peer-muted">{data.filter(t => t.unavailable).length} 个任务暂不可读</p>}
        {!query && <button type="button" className="peer-plain peer-archive-link" aria-current={!goal&&current===null&&workspaceTab==='history'?'page':undefined}
          onClick={()=>focusWorkspace('history')}>历史任务</button>}
      </div>
      <footer className="peer-sidebar-settings" aria-label="设置入口">
        <button type="button" className="peer-sidebar-setting" onClick={() => openSettings('workspace')}>
          <Settings size={15} aria-hidden="true"/> 设置
        </button>
      </footer>
    </nav>
    {narrow && (sidebarOpen || contextOpen) && <button className="peer-scrim" type="button" aria-label="关闭侧栏面板" onClick={closePanels}/>}
    <ChannelLinker machine={machine} dialog={linkDialog} disabled={!canLink} linked={entry => {
          recordChannel(entry);
          updateProject(entry.name, { expanded: true });
          pick(entry.name);
        }}/>
    {goal ? <PeerThread key={JSON.stringify([machine, goal])} machine={machine} goal={goal}
      channel={selected ? selected.channel ?? null : channel} onChannel={pick}
      title={selected && goalName(selected.thread, selected.title, selected.goal)} draftStore={draftStore} contextOpen={contextOpen} panelOpen={panelOpen}
      reportDialog={reportDialog} onReportReady={setHasState} onClosePanels={closePanels} onConfigure={() => openSettings('execution')}/> :
      <ChannelPage key={current ?? ''} machine={machine} channel={current} info={info} panelOpen={panelOpen}
        projects={channels.data ?? []} workspaceTab={workspaceTab} clearWorkspaceTab={()=>focusWorkspace('all')}
        tasks={channelTasks(tasks, current)} loading={!data || !channels.data} down={down || channels.down}
        unauthenticated={error === 'unauthenticated' || channels.error === 'unauthenticated'} store={draftStore}
        emptyWorkspace={current === null && channels.data?.length === 0} onLink={openLink} onRetry={retry}
        onSettings={() => openSettings('project')}
        onOpen={id => openTask(id, tasks.find(task => task.thread === id)?.channel ?? null)}
        created={(id, project) => { refreshTasks(v => v + 1); openTask(id, project); }}/>}
    </WorkbenchPanels>
    </>}
  </div>;
}

function ChannelPage({ machine, channel, info, tasks, loading, down, unauthenticated, emptyWorkspace, onLink, onRetry, onSettings, store, onOpen, created, panelOpen, projects, workspaceTab, clearWorkspaceTab }: {
  machine: string; channel: string | null; info?: ChannelDto; tasks: Exclude<ThreadSummary, {unavailable: true}>[]; panelOpen: boolean;
  loading: boolean; down: boolean; unauthenticated: boolean; emptyWorkspace: boolean;
  projects: ChannelDto[]; workspaceTab: WorkbenchTab; clearWorkspaceTab:()=>void;
  onLink: () => void; onRetry: () => void; onSettings: () => void; store: DraftStore; onOpen: (id: string) => void; created: (id: string, channel: string) => void;
}) {
  const [projectTab, setProjectTab] = useState<WorkbenchTab>('all');
  const tab = channel===null?workspaceTab:projectTab;
  const buckets = taskBuckets([...tasks].sort((a, b) => b.updated - a.updated));
  const priority = [...new Set([...buckets.attention, ...buckets.follow, ...buckets.active, ...buckets.all])];
  const visible = tab === 'all' ? priority : buckets[tab];
  const title = channel === null ? '任务工作台' : channel === UNOWNED ? '未归属' : channel;
  return <main className="ct-main peer-channel" aria-label={title} inert={panelOpen}>
    <header className="peer-chat-heading peer-channel-head">
      <div><h1>{title}</h1>
        <small>{info ? <>源 repo <code>{info.repo}</code> · worktree 根目录 <code>{info.worktreeRoot}</code></>
          : channel === UNOWNED ? '交办时没有记录 Channel 的任务。不按文本推断 repo。'
          : channel === null ? '先看待你决定的任务，也可从项目直接打开具体任务。' : down ? 'Channel 状态未确认。' : loading ? '正在读取…' : '这台 Core 没有登记此 Channel。'}</small></div>
      {info && <div className="peer-channel-actions">
        <button type="button" className="ct-button" onClick={onSettings}>项目设置</button>
        <TaskCreator machine={machine} channel={info.name} disabled={down || loading} store={store} created={id=>created(id,info.name)}/>
      </div>}
      {channel===null&&projects.length>0&&<WorkspaceTaskCreator machine={machine} projects={projects}
        disabled={down||loading} store={store} created={created}/>}
    </header>
    {channel === null && tab!=='all' && <div className="peer-filters" aria-label="工作区任务分类">
      <span>筛选：{WORKBENCH_TABS.find(([key])=>key===tab)?.[1]}</span>
      <button type="button" onClick={clearWorkspaceTab}>清除筛选</button>
    </div>}
    {channel !== null && tasks.length > 0 && <div className="peer-filters" aria-label="任务分类">
      {WORKBENCH_TABS.map(([id,name])=><button type="button" key={id} aria-pressed={tab===id}
        onClick={()=>setProjectTab(id)}>{name}{buckets[id].length?<small>{buckets[id].length}</small>:null}</button>)}
    </div>}
    <div className="ct-scroll peer-channel-list">
      {down && <p role="status">
        {unauthenticated ? <>浏览器会话已失效。请使用所属 Core 提供的工作台链接重新连接。</>
          : <>工作区暂不可用{tasks.length || info ? '，保留上次读取的结果' : ''}。 <button type="button" className="ct-button" onClick={onRetry}>重试</button></>}
      </p>}
      {!down && !loading && emptyWorkspace && <div className="peer-conversation-empty">
        <strong>此工作区还没有 Channel</strong><p>关联已有的 repo 后，即可在 Channel 交办任务。</p>
        <button type="button" className="ct-button" aria-haspopup="dialog" onClick={onLink}>关联已有项目</button>
      </div>}
      {visible.length > 0 && <table className="peer-thread-table"><thead><tr><th>任务</th><th>当前阶段</th><th>状态</th><th>更新</th></tr></thead>
        <tbody>{visible.map(t => <tr key={t.thread}>
          <td><button type="button" className="peer-thread-link" onClick={() => onOpen(t.thread)}>{goalName(t.thread, t.title, t.goal)}</button>
            {channel === null && <small>{t.channel ? t.channel : '未归属'}</small>}</td>
          <td>{t.stage ? `${t.stage.title} · ${phaseLabels[t.stage.status] || t.stage.status}` : t.pipeline ? '无当前阶段' : '未绑定 Pipeline'}</td>
          <td>{t.delivery?.status === 'live' ? '已上线' : t.counts.asks ? `待你决定 · ${t.counts.asks}` : workStatusText(t.workStatus)}</td>
          <td>{date(t.updated)}</td>
        </tr>)}</tbody></table>}
      {!down && !loading && !emptyWorkspace && !visible.length && (tab === 'all' && info
        ? <div className="peer-conversation-empty"><strong>{title} 还没有任务</strong></div>
        : <p className="peer-muted">暂无这一类任务。</p>)}
      {loading && !down && <p className="peer-muted">正在读取…</p>}
    </div>
  </main>;
}

function ChannelLinker({ machine, dialog, disabled, linked, initial, onClose }: {
  machine: string; dialog: React.RefObject<HTMLDialogElement | null>; disabled: boolean; linked: (entry: ChannelDto) => void;
  initial?: ChannelDto; onClose?: () => void;
}) {
  const [form, setForm] = useState<ChannelDto>(initial ?? { name: '', repo: '', worktreeRoot: '' });
  const [feedback, setFeedback] = useState('');
  const [sending, setSending] = useState(false);
  const title = useId();
  const autoOpen = Boolean(onClose);
  useEffect(() => { if (autoOpen && !dialog.current?.open) dialog.current?.showModal(); }, [autoOpen, dialog]);
  const fields = [['name', 'Channel 名称', 'rook'], ['repo', '源 repo 路径（已有的 Git 顶层目录）', '/abs/path/to/repo'],
    ['worktreeRoot', 'worktree 根目录（已有目录）', '/abs/path/to/worktrees']] as const;
  return <dialog ref={dialog} className="peer-progress-dialog peer-runtime-picker" aria-labelledby={title} onClose={onClose}>
      <div className="peer-dialog-head"><h2 id={title}>{initial ? `编辑 ${initial.name} 目录` : '关联 repo 目录'}</h2>
        <button type="button" className="ct-icon-button" aria-label="关闭关联 repo" onClick={() => dialog.current?.close()}><X size={16}/></button></div>
      <form onSubmit={async e => {
        e.preventDefault();
        if (sending || disabled) return;
        setSending(true); setFeedback('');
        try {
          const result = await peers.linkChannel(machine, form, initial);
          if (result?.name !== form.name) throw Error('未收到 Channel 回执，请刷新后核对。');
          linked(result); dialog.current?.close(); setForm({ name: '', repo: '', worktreeRoot: '' });
        } catch (e) { setFeedback(e instanceof Error ? e.message : '未确认关联结果，请刷新后核对。'); }
        finally { setSending(false); }
      }}>
        <p className="peer-muted">所属 Core：{machine === 'local' ? '本机' : machine}。只登记这台机器上已有的目录，不创建 repo 或目录。</p>
        {fields.map(([name, label, hint]) => <label key={name}>{label}
          <input required readOnly={Boolean(initial) && name === 'name'} disabled={sending}
            value={form[name]} placeholder={hint} onChange={e => setForm({ ...form, [name]: e.target.value })}/></label>)}
        {feedback && <p role="status">{feedback}</p>}
        <button type="submit" className="ct-button" disabled={sending || disabled}>{initial ? '保存目录绑定' : '关联'}</button>
      </form>
    </dialog>;
}


function ReportEvidence({ state, openArtifact, title = '已记录的材料（含历史）' }: { state: StateDto; openArtifact: OpenArtifact; title?: string }) {
  const { evidence, tests } = deliveryReport(state);
  if (!evidence.length && !tests.length) return null;
  const show = (list: typeof evidence) => <ul className="peer-evidence-list">{list.map(ref => <li key={ref.key}>
    {ref.pin ? <button type="button" className="peer-plain" aria-haspopup="dialog" onClick={() => openArtifact(ref.pin!.id, ref.pin!.version)}>{ref.title} · {ref.pin.version.slice(0, 12)} ↗</button> : ref.href ? <a href={ref.href} target="_blank" rel="noopener noreferrer">{ref.title}</a> :
      <details><summary>{ref.title}{ref.context ? ` · ${ref.context}` : ''}</summary><code>{ref.value}</code></details>}
    {ref.href && ref.context && <small>{ref.context}</small>}
  </li>)}</ul>;
  return <section className="peer-report-section" aria-label={title}>
    <h2>{title} <span>{evidence.length || tests.length}</span></h2>
    {show(evidence.slice(0, 3))}
    {evidence.length > 3 && <details className="peer-fold"><summary>其余 {evidence.length - 3} 条</summary>{show(evidence.slice(3))}</details>}
    {tests.map(({ task, result }) => <details className="peer-fold" key={result.id}>
      <summary>{task.goal} · 评审{result.state === 'passed' ? '通过' : result.state === 'failed' ? '未通过' : '待确认'}{result.headSha ? ` · ${result.headSha.slice(0, 10)}` : ''}</summary>
      {[['怎么测',result.method],['结果',result.result],['没覆盖',result.omissions]].map(([title,body])=>body && <div key={title}><b>{title}</b><Markdown text={body}/></div>)}
    </details>)}
  </section>;
}

function TaskReport({ state, goal, deepLink, openArtifact }: { state: StateDto; goal: string; deepLink?: string; openArtifact: OpenArtifact }) {
  const { thread } = state;
  const r = deliveryReport(state);
  const ask = r.asks[0];
  const latest = r.lastChief;
  const raw = latest?.body.trim() || '';
  const first = raw.split(/\n\s*\n/)[0]?.trim() || '';
  // Only display a real paragraph verbatim. Do not turn an arbitrary log excerpt into a new conclusion.
  const preview = first.length > 12 && first.length <= 240 && !first.startsWith('```') ? first : '';
  const full = preview && raw !== preview ? raw.slice(first.length).trim() : preview ? '' : raw;
  const phases = [...(thread.pipeline?.stages || thread.phases)].sort((a,b)=>a.ordinal-b.ordinal);
  const phaseHeading = thread.pipeline ? '流水线' : '历史检查清单';
  const live = thread.pipeline?.delivery;
  const milestones = thread.managementFacts.filter(f=>f.kind==='milestone').sort((a,b)=>b.at-a.at);
  const launch = state.management.filter(a=>['dispatch','review','merge'].includes(a.kind) && ['confirmed','passed','failed'].includes(a.state));
  const times = [['接管时间',r.times[0]], ['约定交付',r.times[1]], ['实际交付',r.times[2]]] as const;
  const question = state.thread.asks.length > 0;
  const next = live ? '本次上线已核验，无待执行发布步骤。' : question ? '待你给出正式决定' : taskBrief(state).action;
  return <article className="peer-report" aria-label="Hoopoe 进展汇报">
    <header className="peer-report-header">
      <div className="peer-breadcrumb">{thread.project && !thread.project.startsWith('/') ? thread.project : 'Hoopoe'} / 任务对话</div>
      <div className="peer-title-row"><h1>{goalName(goal, thread.title, thread.goal)}</h1><span className="peer-status" data-state={live ? 'completed' : thread.workStatus}>{live ? '已上线' : r.status}</span></div>
      <p className="peer-report-by">{deepLink ? <a href={deepLink}>{goal}</a> : goal}{date(thread.updated) && <time dateTime={new Date(thread.updated*1000).toISOString()}>任务状态记录于 {date(thread.updated)} · 北京时间</time>}</p>
      <dl className="peer-metrics" data-known={r.times.some(Boolean) || undefined}>{times.map(([key,value])=><div key={key}><dt>{key}</dt><dd>{date(value) || '未记录'}</dd></div>)}</dl>
      {phases.length ? <ol className="peer-phases" aria-label={phaseHeading}>{phases.map(p=><li key={p.id} data-state={p.status}><b>{p.title}{p.status==='completed' ? ' ✓' : ''}</b><small>{live && p.status !== 'completed' ? '原门禁未归档' : phaseLabels[p.status] || p.status}</small></li>)}</ol>
        : <p className="peer-report-gap">未记录流水线阶段。</p>}
      <p className="peer-report-next-line"><b>下一步</b> {next}</p>
    </header>
    <p className="peer-report-speaker"><b>Hoopoe</b>{latest && date(latest.created) ? <time>{date(latest.created)}</time> : null}</p>
    <p className="peer-lead"><strong>{live ? '已上线 · '+live.version.slice(0,8) : r.status}。</strong>{!live && thread.progress.total > 0 && <span> {thread.progress.total} 项里，{r.completion.length} 项标记完成。</span>}
      {!live && r.current?.status === 'blocked' && !ask && <span> 当前卡在「{r.current.goal}」。</span>}</p>
    {!live && ask && <section className="peer-report-next" aria-label="需要你确认">
      <h2>现在需要你确认{r.asks.length > 1 ? `（${r.asks.length} 件事）` : ''}</h2>
      {r.asks.map(a => <details key={a.id} open={a.question.length <= 120 || undefined}>
        <summary>{a.question.length > 120 ? a.question.slice(0, 108) + '…' : a.question}</summary>
        {a.question.length > 120 && <Markdown text={a.question}/>}
        {a.basis && <Markdown text={a.basis}/>}
      </details>)}
      <p>答复请回到任务对话中的决定卡。</p>
    </section>}
    {latest && <section className="peer-report-section">
      <h2>已记录的交付结论 <time dateTime={new Date(latest.created * 1000).toISOString()}>{date(latest.created)}</time></h2>
      {preview && <Markdown text={preview}/>}
      {full && <details className="peer-fold"><summary>查看完整汇报</summary><Markdown text={full}/></details>}
    </section>}
    <section className="peer-report-section">
      <h2>实现了什么</h2>
      {!r.completion.length && <p className="peer-report-gap">还没有标记完成的工作项。</p>}
      {r.completion.length > 0 && <>
      <ul>{r.completion.slice(0,3).map(t => <li key={t.id}>{t.goal}</li>)}</ul>
      {r.completion.length > 3 && <details className="peer-fold"><summary>其余 {r.completion.length - 3} 项</summary><ul>{r.completion.slice(3).map(t=><li key={t.id}>{t.goal}</li>)}</ul></details>}
      </>}
    </section>
    <section className="peer-report-section" aria-label="测试了什么">
      <h2>测试了什么</h2>
      {r.tests.length ? r.tests.map(({ task,result })=><div key={result.id} className="peer-test">
        <b>{task.goal}{result.headSha ? ` · ${result.headSha.slice(0,10)}` : ''}</b>
        {result.method && <Markdown text={result.method}/>}
        {result.result ? <Markdown text={result.result}/> : <p>尚未记录测试结果。</p>}
        {result.omissions && <div><strong>未覆盖</strong><Markdown text={result.omissions}/></div>}
      </div>) : <p className="peer-report-gap">未记录结构化测试范围和结果。可以查看下方已有回测报告，不能据此推断已验收。</p>}
    </section>
    <StageReceipts state={state}/>
    <ReportEvidence state={state} openArtifact={openArtifact}/>
    {(milestones.length || launch.length) ? <section className="peer-report-section" aria-label="重要进展">
      <h2>重要进展</h2>
      <ol className="peer-milestones">
      {milestones.length ? milestones.slice(0,3).map(f=><li key={f.id}><time>{date(f.at)}</time> <b>{f.title}</b>
        {f.result && <p>{f.result}</p>}</li>) : launch.slice(0,3).map(a=><li key={a.id}><time>{date(a.created)}</time> {a.kind==='dispatch' ? '派发' : a.kind==='review' ? '评审' : '合入操作'} · {label(a.state)}</li>)}
      </ol>
    </section> : null}
  </article>;
}



function StageReceipts({ state }: { state: StateDto }) {
  const stages = state.thread.pipeline?.stages ?? [];
  const evidence = candidateEvidence(state);
  if (!stages.some(stage => stage.receipt)) return null;
  return <section className="peer-report-section" aria-label="阶段回执">
      <h2>阶段回执</h2>
      {stages.filter(stage=>stage.receipt).map(stage=><details key={stage.id} className="peer-fold">
        <summary>{stage.title} · {!evidence.verifiedStages.includes(stage) && '历史或待核验 · '}{stage.receipt!.source==='operator-readback'?'人工核验':'Core 回执'} · {stage.receipt!.candidate.slice(0,10)}</summary>
        <p>候选：<code>{stage.receipt!.candidate}</code></p>
        {stage.receipt!.merge_commit && <p>合入版本：<code>{stage.receipt!.merge_commit}</code></p>}
        {stage.receipt!.environment && <p>环境：{stage.receipt!.environment}</p>}
        {stage.receipt!.evaluation_id && <p>评估：{stage.receipt!.evaluation_id}</p>}
        {stage.receipt!.deployment_id && <p>部署：{stage.receipt!.deployment_id}</p>}
      </details>)}
    </section>;
}

function Supervision({ state }: { state: StateDto }) {
  const evidence = state.thread.supervision;
  if (!evidence) return null;
  const labels = { unregistered: '尚未登记', watching: '监督中', waiting: '等待核对', paused: '已暂停', ended: '已结束' };
  return <section aria-label="后台监督">
    <p>后台监督 · {labels[evidence.state]}</p>
    {evidence.lastCheckedAt && <p>上次核对 <time dateTime={new Date(evidence.lastCheckedAt * 1000).toISOString()}>{date(evidence.lastCheckedAt)}</time></p>}
    {evidence.nextCheckAt && <p>下次核对 <time dateTime={new Date(evidence.nextCheckAt * 1000).toISOString()}>{date(evidence.nextCheckAt)}</time>
      {evidence.nextCheckDue && <span> · 已到期</span>}</p>}
  </section>;
}

function RuntimeObservation({state,stale}:{state:StateDto;stale:boolean}) {
  const {thread}=state;
  const evidence=thread.pipeline?.workerObservation;
  const stage=pipelineFocus(thread.pipeline).current;
  const shown=evidence?.stage===stage?.id?evidence:undefined;
  const mark=shown?({dispatched:'已派发，等待接手回执',received:'Worker 已接手',finished:'Worker 已结束，待阶段验收',
    failed:'Worker 执行失败',unconfirmed:'原派发结果未确认',candidate_reported:'候选已回报，待阶段验收'}[shown.state]):'当前阶段没有绑定的接手回执';
  return <section className="peer-runtime-observation" aria-label="运行观察">
    <h2>运行观察</h2>
    {stale&&<p role="status">连接中断，仅显示上次读回</p>}
    <p><b>Pipeline</b> · {stage?.title??'无当前阶段'}</p>
    {thread.supervision?<Supervision state={state}/>:<p>后台监督 · 未记录</p>}
    {thread.supervisionBacklog && <p role="status">
      {thread.supervisionBacklog.candidateCount ? '候选回执已入队，尚未处理' : 'Worker 完成回执已入队，尚未处理'}
      {' · '}{thread.supervisionBacklog.pendingCount} 条 · 最早 {date(thread.supervisionBacklog.oldestQueuedAt)}
      {thread.supervisionBacklog.delayed && ' · 当前唤醒尚未结算'}
    </p>}
    <p><b>Worker</b> · {mark}</p>
    {shown&&<p className="peer-muted">{shown.source==='hc'&&'HC · '}{agentRuntimeName(shown.runtime==='claude'?'claude-code':shown.runtime)}
      {' · '}{date(shown.updatedAt)} · <code>{shown.dispatch.slice(-18)}</code></p>}
  </section>;
}

function elapsed(start: number, end: number) {
  if (end < start) return '';
  const minutes = Math.floor((end - start) / 60);
  if (minutes < 1) return '不足 1 分钟';
  const days = Math.floor(minutes / 1440);
  const hours = Math.floor(minutes / 60) % 24;
  return days ? `${days} 天 ${hours} 小时` : hours ? `${hours} 小时 ${minutes % 60} 分钟` : `${minutes} 分钟`;
}

type OpenArtifact = (id: string, version: string) => void;
type ExactProof = ReturnType<typeof candidateEvidence>['proofs'][number];

function ProofLink({ proof, open, stale = false }: { proof: ExactProof; open: OpenArtifact; stale?: boolean }) {
  return <button type="button" className="peer-proof" aria-haspopup="dialog" onClick={() => open(proof.id, proof.version)}>
    {proof.title} · {stale ? '上次核验' : '已核验'} · <code title={proof.candidate}>{proof.candidate.slice(0, 10)}</code> · {proof.artifactTitle} ↗
  </button>;
}

function FixedTaskProgress({ state, goal, deepLink, machine, down, refresh, onConfigure, dialog, focusDecision, focusGoal, openArtifact }: {
  state: StateDto; goal: string; deepLink?: string; machine: string; down: boolean;
  refresh: () => void; onConfigure: () => void; dialog: RefObject<HTMLDialogElement | null>; focusDecision: (id: string) => void; focusGoal: (todoId: string) => void; openArtifact: OpenArtifact;
}) {
  const { thread } = state;
  const r = deliveryReport(state);
  const brief = taskBrief(state);
  const stagesDialog = useRef<HTMLDialogElement>(null);
  const times = [['接管时间',r.times[0]], ['约定交付',r.times[1]], ['实际交付',r.times[2]]] as const;
  const phases = thread.pipeline?.stages ?? [];
  const live = thread.pipeline?.delivery;
  const focus = pipelineFocus(thread.pipeline);
  const { current: active, next } = live ? { current: undefined, next: undefined } : focus;
  const initial = state.profile.mode === 'stopped' && !state.profile.bindingPresent && next?.ordinal === 0
    && thread.workStatus === 'waiting' && !thread.chiefStart;
  const start = thread.workbenchStart;
  const legacyNotStarted = !start && initial;
  const canStart = start === 'start' || start === 'resume';
  const needsChiefRuntime = !thread.runtimeBindings?.chief && !state.profile.bindingPresent;
  const evidence = candidateEvidence(state);
  const openStageArtifact: OpenArtifact = (id, version) => { stagesDialog.current?.close(); openArtifact(id, version); };
  const waiting = thread.pipeline?.observed?.blockedReason || (active?.status === 'blocked' ? label(state.profile.health) : '');
  const rookIds = [...new Set(state.todos.flatMap(t => t.rook?.task ? [t.rook.task] : []))];
  const displayId = rookIds.length === 1 ? rookIds[0] : null;
  const chiefApproval = state.profile.health === 'chief approval pending' && !brief.decision;
  const runtimeBlock = thread.workStatus === 'blocked' ? ({
    'chief runtime rate limited': '阻塞：模型限流',
    'chief runtime error': '阻塞：运行环境报错',
    'chief native dialog pending': '阻塞：主控有待处理弹窗',
    'chief approval pending': '主控等待审批',
  } as Record<string, string>)[state.profile.health] ?? '已阻塞' : null;
  const initialStatus = start === 'observe' ? '已登记，未启动' : '未启动';
  const startIssue = canStart && thread.chiefStart
    ? (thread.chiefStart.state === 'waiting_for_native_readiness' ? '等待启动核对' : '启动受阻') : null;
  const taskStatus = live ? '已上线' : runtimeBlock ?? (brief.decision?.kind === 'merge' ? '等你确认合入'
    : brief.decision ? r.status : chiefApproval ? '主控等待审批' : startIssue ?? (initial ? initialStatus : r.status));
  const owner = brief.owner === '你' ? '你' : brief.owner ? nativeId(machine,brief.owner) || brief.owner : '未记录责任人';
  const review = brief.review;
  const currentCandidate = evidence.identity?.sealed ? evidence.identity.candidate : null;
  const currentReview = review && currentCandidate && review.sha === currentCandidate ? review : null;
  const proof = evidence.proofs[0]?.title || (currentReview ? '独立验收：'+(currentReview.state === 'passed' ? '通过' : currentReview.state === 'failed' ? '未通过' : '未完成')+(currentReview.sha ? ' · '+currentReview.sha.slice(0,10) : '') : null);
  const stageElapsed = active?.created && !down && ['active', 'reviewing'].includes(active.status)
    ? elapsed(active.created, Math.floor(Date.now() / 1000)) : '';
  const openDecision = () => {
    if (!brief.decision) return;
    stagesDialog.current?.close();
    focusDecision(brief.decision.id);
  };
  const nextAction = live ? '上线已核验' : brief.decision ? brief.action
    : start === 'observe' ? (initial ? '仅登记，未授权推进。' : '当前 Todo 未授权启动。')
    : start === 'configure' ? '所属工作区未配置默认主控执行入口。'
    : start === 'waiting' && initial ? '当前 Todo 暂不具备自动推进条件。'
    : canStart ? (start === 'resume' ? '恢复 Hoopoe' : startIssue ? '核对启动' : '启动 Hoopoe')
    : legacyNotStarted ? (needsChiefRuntime ? '选择主控执行入口' : '启动 Hoopoe')
    : active?.id==='review' && ['active','reviewing'].includes(active.status) && !active.receipt
      ? '等待当前阶段的独立 Review 回执' : brief.action;
  return <section className="peer-task-strip" aria-label="任务进展">
    <div className="peer-task-strip-line">
      <strong>{active?.title ?? (next ? `待开始 · ${next.title}` : live ? '交付完成' : '未记录当前阶段')}{stageElapsed && ` · ${stageElapsed}`}</strong>
      {(down || !active || brief.decision || runtimeBlock || active.status === 'blocked') &&
        <span className="peer-strip-status">{down ? 'Core 离线' : taskStatus}</span>}
      <div className="peer-task-strip-next">下一步：{down ? '恢复连接后核对'
        : brief.decision ? <button className="peer-plain" type="button" onClick={openDecision}>{nextAction}</button>
        : brief.goalTodoId ? <button className="peer-plain" type="button" onClick={() => focusGoal(brief.goalTodoId!)}>{brief.action}</button>
        : canStart && !live
          ? <StartTask key={state.served.profileId} machine={machine} goal={goal} state={state} disabled={down} refresh={refresh}/>
          : <>{waiting && active?.status === 'pending' ? '等待核对' : nextAction}{start === 'configure' && !live &&
            <button type="button" className="peer-thread-link" onClick={onConfigure}>打开默认执行设置</button>}</>}</div>
      <button type="button" className="peer-badge peer-strip-open" aria-haspopup="dialog" onClick={()=>stagesDialog.current?.showModal()}>查看 Pipeline ↗</button>
    </div>
    <dialog ref={stagesDialog} className="peer-progress-dialog peer-stage-dialog" aria-labelledby="task-stage-title">
      <div className="peer-dialog-head"><h2 id="task-stage-title">阶段与证据</h2>
        <button type="button" className="ct-icon-button" aria-label="关闭阶段与证据" onClick={()=>stagesDialog.current?.close()}><X size={16}/></button></div>
    <div className="peer-progress-bar">
      <div className="peer-progress-name">
        <div className="peer-breadcrumb">交付 · {machine}</div>
        <div className="peer-title-row"><h2>任务进展</h2><span className="peer-status" data-state={live ? 'completed' : chiefApproval ? 'blocked' : thread.workStatus}>{taskStatus}</span></div>
      </div>
      <div className="peer-progress-actions">
        <button type="button" onClick={() => dialog.current?.showModal()} aria-haspopup="dialog">进展与证据</button>
      </div>
    </div>
    <section className="peer-delivery-overview" aria-label="交付摘要">
      <h3>{live || brief.progress?.result || thread.workStatus === 'completed' ? '交付摘要' : '交付目标'}</h3>
      {thread.goal && <p>{thread.goal}</p>}
      <p>{live ? '主流量已上线 · '+live.version.slice(0,8)+' · 发布 '+live.run.replace(/^caster:/,'') : brief.progress?.result ? excerpt(brief.progress.result,115)
        : thread.goal && thread.goal !== goalName(goal,thread.title,thread.goal) ? excerpt(thread.goal,115)
        : thread.workStatus === 'completed' ? '任务已标完成。' : '尚未记录交付摘要。'}</p>
    </section>
    <div className="peer-progress-facts">
      {displayId && <span title={goal}>{displayId}</span>}
      <details className="peer-task-id"><summary>任务标识</summary>{deepLink ? <a href={deepLink}>{goal}</a> : <code>{goal}</code>}</details>
      {date(thread.updated) && <time dateTime={new Date(thread.updated * 1000).toISOString()}>最后记录 {date(thread.updated)} · 北京时间</time>}
    </div>
    <section className="peer-tracking-pipeline" aria-label="任务流水线">
      <Supervision state={state}/>
      {waiting && <p className="peer-task-waiting">等待原因：{waiting}</p>}
      {thread.pipeline?.localReview && currentCandidate === thread.pipeline.localReview.candidate && <p title={thread.pipeline.localReview.candidate}>
        本地独立复审通过 · {thread.pipeline.localReview.candidate.slice(0, 12)}
      </p>}
      {phases.length
        ? <><h3>交付 Pipeline <small>{thread.pipeline?.name}</small></h3><ol aria-label="流水线">{phases.map(p=><li key={p.id} data-state={evidence.stageStatus(p)} aria-current={p.id === active?.id ? 'step' : undefined} data-next={p.id === next?.id || undefined}>
          <div className="peer-stage-label"><span title={p.title}>{p.title}</span><small>{p.id === active?.id ? '当前 · ' : p.id === next?.id ? '下一阶段 · ' : ''}{live && p.status !== 'completed' ? (!p.observed ? '回执未归档' : '') : <>{p.observed && '门禁 · '}{evidence.stageStatus(p) === 'unverified' ? '待核对' : phaseLabels[p.status] || p.status}</>}</small></div>
          {p.observed && <small title={`${p.observed.candidate} · ${p.observed.run || p.observed.source}`}>
            实际进度 · {({created:'已创建发布单',merged:'已合入',opened:'MR 已开启',closed:'MR 已关闭',building:'构建中',deploying:'部署中',live:'已上线',deployed:'已部署',evaluating:'评估中',passed:'评估通过',failed:'失败',blocked:'阻塞','missing-merge-sha':'缺少合入 SHA','wrong-target':'目标分支不符',unknown:'待核对'} as Record<string,string>)[p.observed.status] || p.observed.status}
          </small>}
          <StageTimes stage={p}/>
          {evidence.proofs.filter(proof => proof.stageId === p.id).map(proof => <ProofLink key={proof.receipt + proof.version} proof={proof} open={openStageArtifact} stale={down}/>)}
          {p.id === active?.id && <div className="peer-current-stage">
            <strong>当前阶段 · {p.title}</strong><p>{p.acceptance}</p>
            {!evidence.verifiedStages.includes(p) && <p>当前阶段未记录已核验证据</p>}
            {evidence.verifiedStages.includes(p) && !evidence.proofs.some(proof => proof.stageId === p.id) && <p>阶段已核验，未记录独立产出附件。</p>}
            {p.startupBlocker ? <p>Worker 已启动，当前会话尚未就绪。请在 Herdr 会话 <code>{p.startupBlocker.address}</code>
              确认{p.startupBlocker.reason === 'directory_trust' ? '目录信任' : ' Hook 审核'}：<code>{p.startupBlocker.worktree}</code>。</p>
              : p.todoId && p.todoId === brief.decision?.todoId
              ? <button type="button" onClick={openDecision}>{brief.action} ↗</button>
              : <p>{p.todoId && p.todoId === brief.currentTodoId ? excerpt(brief.action,118) : '阶段下一步未记录'}</p>}
          </div>}
        </li>)}</ol></>
        : <p>未绑定 Pipeline。{thread.phases.length ? '原工作清单保留在「进展与证据」。' : ''}</p>}
    </section>
    {thread.pipeline?.directRuntime && <details className="peer-task-id" open>
      <summary>原生 Runtime</summary>
      {(() => {
        const event=thread.pipeline?.directRuntime?.event;
        if (!event) return null;
        const status=({
          session: '会话已建立', submitted: '已提交，待原生确认', input: '原生已确认接收',
          request: event.requestKind === 'approval' ? '等待原生审批' : '等待原生输入',
          settled: '原生轮次已结束', model_selected: '下一轮模型已选择', runtime_switched: '已切换 Runtime，待新派发',
        } as Record<string,string>)[event.kind] ?? event.kind;
        return <p>{event.runtime || event.to ? <><code>{event.runtime || event.to}</code> · </> : null}{status}
          {event.model && <> · <code>{event.model}</code></>}
          {event.outcome && <> · {({succeeded:'成功',failed:'失败',interrupted:'已中断',unknown:'结果未确认'} as Record<string,string>)[event.outcome] || event.outcome}</>}</p>;
      })()}
    </details>}
    {thread.pipeline?.dispatches?.length ? <details className="peer-task-id" open>
      <summary>开发派发 · {thread.pipeline.dispatches.length}</summary>
      <ul>{thread.pipeline.dispatches.map(d => <li key={d.id}>
        <code title={d.id}>{d.address || d.id.slice(0, 8)}</code> · {({
          prepared: '待启动', start_unconfirmed: '启动结果未确认', awaiting_binding: '启动已提交，待确认绑定',
          input_prepared: '修订指令待发送', input_unconfirmed: '修订指令接收结果未确认',
          awaiting_input: '已绑定，待确认收到任务', input_received: '已收到任务',
          candidate_reported: '已回报候选，待核验证据', ended_without_report: '执行已结束，未回报候选',
          absent: '确认未启动', cancelled: '已取消', ignored: '无需继续',
        } as Record<string, string>)[d.state] || d.state}
        {d.report && <> · <code title={d.report.candidate}>{d.report.candidate.slice(0, 8)}</code></>}
      </li>)}</ul>
    </details> : null}
    <dl className="peer-tracking-times">
      {times.filter(([name])=>!live || name !== '实际交付').map(([name,time])=><div key={name}><dt>{name}</dt><dd>{date(time) || '未记录'}</dd></div>)}
      {live && <div><dt>上线核验</dt><dd>{date(live.verifiedAt)}</dd></div>}
    </dl>
    <div className="peer-tracking-next">
      <b>任务下一步</b>
      {live ? <span>上线已核验，无待执行发布步骤。{live.unrecordedGates.includes('review') && ' Review 回执未归档，不影响已上线结论。'}</span> : brief.decision
        ? <button className="peer-decision-open" type="button" onClick={openDecision}>{brief.action} <span aria-hidden="true">↗</span></button>
        : <span title={nextAction}>{!initial && !canStart && thread.workStatus !== 'completed' && <small>{owner}：</small>}{excerpt(nextAction,118)}</span>}
    </div>
    <div className="peer-delivery-record">
      {live ? <button type="button" onClick={()=>dialog.current?.showModal()}><b>依据</b> 发布 {live.run.replace(/^caster:/,'')}</button> : proof
        ? <button type="button" onClick={()=>dialog.current?.showModal()} title={proof}><b>依据</b> {excerpt(proof,74)}</button>
        : brief.progress ? <button type="button" onClick={()=>dialog.current?.showModal()} title={brief.progress.title}><b>最近进展</b> {excerpt(brief.progress.title,74)}</button> : null}
      {!live && brief.decision && brief.decision.basis && !proof && <button type="button" onClick={openDecision}><b>依据</b> 查看原决策记录</button>}
    </div>
    {!live && (!start || thread.pipeline?.directRuntime) && <section className="peer-execution-controls" aria-label="执行设置">
      <h3>执行设置</h3>
    {down ? <p>任务状态暂不可读，执行设置已停用。</p> : thread.pipeline?.directRuntime
      ? <DirectRuntimeControls key={state.served.profileId} machine={machine} goal={goal} profile={state.served.profileId}
          revision={thread.pipeline.directRuntime.sequence??thread.pipeline.directRuntime.epoch} onChanged={refresh}/>
      : <RuntimePicker key={state.served.profileId} machine={machine} goal={goal} state={state} changed={refresh} initialRole={needsChiefRuntime ? 'chief' : 'development'}/>}
    {!down && !thread.pipeline?.directRuntime && <StartTask key={state.served.profileId+'-start'} machine={machine} goal={goal} state={state} disabled={needsChiefRuntime} refresh={refresh}/>}
    </section>}
    {Boolean(Object.keys(thread.runtimeBindings ?? {}).length) && <details className="peer-task-runtime">
      <summary>Task Runtime 绑定</summary>
      <ul>{Object.entries(thread.runtimeBindings ?? {}).map(([role,b])=><li key={role}><small>{role}</small><code>{b.ref}{b.model ? ` · ${b.model}` : ''}</code></li>)}</ul>
    </details>}
    {thread.developmentBot && <p>开发 Bot · {thread.developmentBot.name} <code>{thread.developmentBot.version}</code></p>}
    </dialog>
    <dialog ref={dialog} className="peer-progress-dialog" aria-labelledby="progress-details-title">
      <div className="peer-dialog-head"><h2 id="progress-details-title">任务进展详情</h2><button type="button" className="ct-icon-button" aria-label="关闭进展详情" onClick={()=>dialog.current?.close()}><X size={18}/></button></div>
      <TaskReport state={state} goal={goal} deepLink={deepLink} openArtifact={(id, version) => { dialog.current?.close(); openArtifact(id, version); }}/>
    </dialog>
  </section>;
}

function StageTimes({ stage }: { stage: NonNullable<StateDto['thread']['pipeline']>['stages'][number] }) {
  const { recordedAt, observedAt } = stageTimes(stage);
  return <>
    {recordedAt ? <small className="peer-stage-times">阶段记录 {date(recordedAt)}</small> : null}
    {observedAt ? <small className="peer-stage-times">外部观测 {date(observedAt)}</small> : null}
  </>;
}

function PeerThread({ machine, goal, channel, onChannel, title, deepLink, draftStore, contextOpen, panelOpen, onConfigure, reportDialog, onReportReady, onClosePanels }: {
  machine: string; goal: string; channel?: string | null; onChannel: (channel: string) => void; title?: string; deepLink?: string; draftStore: DraftStore;
  contextOpen: boolean; panelOpen: boolean; onConfigure: () => void; reportDialog: RefObject<HTMLDialogElement | null>;
  onReportReady: (ready: boolean) => void; onClosePanels: () => void;
}) {
  const [read] = useState(() => (signal: AbortSignal) => peers.state(machine, goal, signal));
  const [refresh, reload] = useState(0);
  const { data: state, down } = useRead(read, refresh);
  const [agent, selectAgent] = useState<string | null>();
  const artifactDialog = useRef<HTMLDialogElement>(null);
  const [artifact, selectArtifact] = useState<{ id: string; version: string }>();
  const openArtifact = (id: string, version: string) => {
    selectArtifact({ id, version });
    artifactDialog.current?.showModal();
  };
  const log = useRef<HTMLDivElement>(null);
  const [fullHistory, showHistory] = useState(false);
  const [sent, rememberSent] = useState<ReadonlySet<string>>(() => new Set());
  const chat = state ? workbenchChat(state, sent) : null;
  const include = (row: NonNullable<typeof chat>['history'][number]) => !(row.kind === 'user' && row.m.id.startsWith('outbox:answer:'));
  const items = (fullHistory ? chat?.history : chat?.featured)?.filter(include) ?? [];
  const hidden = (chat?.history.filter(include).length ?? 0) - (chat?.featured.filter(include).length ?? 0);
  const groups = agentGroups(state?.thread.agents ?? []);
  const evidence = state && candidateEvidence(state);
  const latestProof = evidence?.proofs.at(-1);
  const brief = state && taskBrief(state);
  const represented = new Set(items.flatMap(row => row.kind === 'ask' ? [row.decisionId] : []));
  const reloadState = () => reload(x => x + 1);
  const focusDecision = (id: string) => focusCard('ask-' + id);
  const focusCard = (id: string) => {
    onClosePanels();
    requestAnimationFrame(() => {
      const card = document.getElementById(id);
      card?.focus({preventScroll: true});
      card?.scrollIntoView({block: 'nearest'});
    });
  };
  useEffect(() => {
    onReportReady(Boolean(state));
    return () => onReportReady(false);
  }, [Boolean(state), onReportReady]);
  const decision = (id: string, created: number) => state && <DecisionCard key={id} state={state} decisionId={id} created={created}
    disabled={down || state.profile.frozen} refresh={reloadState} openReport={openArtifact}
    answer={input => peers.answer(machine, goal, state.served.profileId, input)}/>;
  const shownAgent = agent;
  const last = items.at(-1)?.m.id;
  const atBottom = useRef(true);
  const follow = useRef(false);
  useEffect(() => {
    const el = log.current;
    if (!el || !atBottom.current || !last) return;
    if (follow.current || fullHistory) el.scrollTop = el.scrollHeight;
  }, [last, fullHistory]);
  return <>
    <main className="ct-main peer-thread" inert={panelOpen}>
      {down && <p className="peer-offline" role="status">任务 Core 暂不可用{state ? `，下方为 ${date(state.served.servedAt)} 同步的状态` : ''}。<button className="ct-button" type="button" onClick={() => reload(x => x + 1)}>重试</button></p>}
      {state ? <>
        <header className="peer-chat-heading">
          <div className="peer-thread-path">{channel ? <button type="button" className="peer-plain"
            onClick={() => onChannel(channel)}>{channel}</button> : '未归属'} <span aria-hidden="true">/</span> 任务</div>
          <h1>{goalName(goal,state.thread.title,state.thread.goal)}</h1>
          <FixedTaskProgress state={state} goal={goal} deepLink={deepLink} machine={machine} down={down}
            refresh={reloadState} onConfigure={onConfigure} dialog={reportDialog} focusDecision={focusDecision} focusGoal={id => focusCard('goal-' + id)} openArtifact={openArtifact}/>
        </header>
        <div className="ct-chat peer-chat" aria-label="Hoopoe 对话">
          {(fullHistory || hidden > 0) && <div className="peer-chat-bar">
            <span>{fullHistory ? '近期对话记录' : ''}</span>
            {(fullHistory || Boolean(hidden)) && <button type="button" aria-pressed={fullHistory}
              onClick={() => { atBottom.current = true; follow.current = false; showHistory(!fullHistory); }}>
              {fullHistory ? '返回监管对话' : `查看对话记录 · ${hidden}`}
            </button>}
          </div>}
          <div className="ct-scroll peer-log" role="log" aria-label="监管与关键进展" tabIndex={0} ref={log} onScroll={() => {
            const el = log.current;
            if (el) atBottom.current = el.scrollHeight - el.clientHeight - el.scrollTop < 72;
          }}>
            <section className="peer-conversation">
              {!items.length && <div className="peer-conversation-empty"><strong>还没有监管消息</strong><p>可以给 Hoopoe 补充要求或附上证据，消息会记录在当前任务。</p></div>}
              {items.map(row => row.kind === 'ask' ? decision(row.decisionId, row.m.created) : <ChatMessage
                key={row.m.id} own={row.kind === 'user'} body={row.m.body}
                timestamp={new Date(row.m.created * 1000).toISOString()} clock={CLOCK.format(row.m.created * 1000)}
                receipt={row.kind === 'user' && row.m.state ? label(row.m.state) : undefined}
                tags={row.kind === 'user' && row.m.feedbackReceipt?.candidate ? <span className="ct-chip">
                  {row.m.feedbackReceipt.verificationStage === 'local-review' ? '新候选已通过本地复审 · ' : ''}
                  <code>{row.m.feedbackReceipt.candidate}</code>
                </span> : undefined}>
              </ChatMessage>)}
              {latestProof && <div className="peer-material-milestone" aria-label={down ? '上次核验的阶段里程碑' : '已核验的阶段里程碑'}><ProofLink proof={latestProof} open={openArtifact} stale={down}/></div>}
              {state.thread.asks.filter(ask => !represented.has(ask.id)).map(ask => decision(ask.id, ask.created))}
              {state.todos.map(todo => <GoalCard key={'goal-' + todo.id} todo={todo} disabled={down || state.profile.frozen} refresh={reloadState}
                act={input => peers.actOnGoal(machine, goal, state.served.profileId, input)}/>)}
            </section>
          </div>
          <PeerComposer key={state.served.profileId} state={state} machine={machine} goal={goal} store={draftStore} down={down}
            onSent={id => { rememberSent(previous => new Set([...previous, `input:${id}`])); atBottom.current = true; follow.current = true; reload(x => x + 1); }} />
        </div>
      </> : <div className="peer-empty"><h2>{title || goal}</h2><p>{down ? '目前无法读取该任务。' : '正在读取任务…'}</p></div>}
    </main>
    <aside id="peer-task-context" className="peer-agents peer-task-context" data-mobile-open={contextOpen || undefined} aria-label="任务详情">
      {state ? <>
        <section aria-label="当前阶段和下一步">
          <h2>{evidence?.current?.title ?? (state.thread.pipeline?.delivery ? '交付完成' : '当前阶段')}</h2>
          <p>{down ? 'Core 离线，恢复连接后核对' : evidence?.current ? phaseLabels[evidence.current.status] || '待核对' : '无活动阶段'}</p>
          {brief?.action && <p>下一步：{brief.action}</p>}
        </section>
        {state.todos.filter(todo => todo.goalState && todo.status !== 'cancelled').map(todo => <section key={todo.id} aria-label="目标与验收">
          <h2>目标 · {goalStateText(todo)}</h2>
          <p>{excerpt(todo.goal, 118)}</p>
          <Criteria todo={todo}/>
        </section>)}
        {(!!state.thread.asks.length || state.todos.some(goalForUser)) && <section aria-label="待我决定">
          <h2>待我决定</h2>
          {state.todos.filter(goalForUser).map(todo => <button key={'goal-' + todo.id} type="button" className="peer-plain"
            onClick={() => focusCard('goal-' + todo.id)}>{goalForUser(todo) === 'confirm' ? '确认目标' : '验收目标'}：{excerpt(todo.goalDraft?.goal ?? todo.goal, 60)} ↗</button>)}
          {state.thread.asks.map(ask => <button key={ask.id} type="button"
            className="peer-plain" onClick={() => focusDecision(ask.id)}>{excerpt(decisionText(ask.question), 78)} ↗</button>)}
        </section>}
        <section aria-label="当前候选证据">
          <h2>当前候选证据</h2>
          {evidence?.identity?.candidate && <p><code title={evidence.identity.candidate}>{evidence.identity.candidate.slice(0, 10)}</code></p>}
          {!evidence?.verifiedStages.length && <p>当前候选尚无已核验的阶段证据。</p>}
          {evidence?.current && !evidence.verifiedStages.includes(evidence.current) &&
            <p>{evidence.current.title}尚未核验。</p>}
          {evidence?.verifiedStages.filter(stage => !evidence.proofs.some(proof => proof.stageId === stage.id)).map(stage =>
            <p key={stage.id}>{stage.title} · {down ? '上次核验' : '已核验'} · 无独立产出附件</p>)}
          {evidence?.proofs.map(proof => <p key={proof.receipt + proof.version}><ProofLink proof={proof} open={openArtifact} stale={down}/></p>)}
          <button type="button" className="peer-plain" aria-haspopup="dialog" onClick={() => reportDialog.current?.showModal()}>历史与其他记录 ↗</button>
        </section>
        <RuntimeObservation state={state} stale={down}/>
        <details className="peer-worker-details" aria-label="远端 Agent 状态">
          <summary>Worker 与运行详情 ↗</summary>
          {state.thread.pipeline?.directRuntime &&
            <DirectRuntimeChat key={state.served.profileId+'-native'} profile={state.served.profileId} machine={machine} goal={goal} changed={()=>reload(x=>x+1)}/>}
      {state && !groups.live.length && <div className="peer-agents-empty"><strong>当前没有执行中的 Agent</strong><p>派发后，这里会显示分工、HC ID 和回执。</p></div>}
      {state && assignmentSections(state, groups.live).map(group => <section className="peer-assignment" key={group.key}>
        <h3 title={group.name}>{excerpt(group.name,64)}</h3>
        {group.agents.map(a => {
          const update = agentUpdate(state, a);
          return <div className="peer-agent" key={a.id}>
            <button type="button" className="peer-agent-head" aria-expanded={shownAgent === a.id} onClick={() => selectAgent(shownAgent === a.id ? null : a.id)}>
              <span className="peer-agent-identity"><code>{nativeId(machine, a.address) || '未记录 HC ID'}</code><span className="peer-agent-state">HC · {update.hc}</span></span>
              <small>{agentRuntimeName(a.runtime)} · {update.turn === 'idle' ? '空闲' : label(update.turn)}</small>
              {update.receipt && <small>Action 回执 · {label(update.receipt.state)} · {date(update.receipt.updated)}</small>}
              {update.text && <span className="peer-agent-note">{update.text}</span>}
              {update.at && <small className="peer-agent-time">{date(update.at)}</small>}
            </button>
            {shownAgent === a.id && <PeerAgent key={a.id} machine={machine} goal={goal} agent={a.id} state={state} />}
          </div>;
        })}
      </section>)}
      {state && groups.history.length > 0 && <details className="peer-fold peer-agent-history"><summary>历史与退役 · {groups.history.length}</summary>
        {groups.history.map(a=><div className="peer-agent" key={a.id}>
          <button type="button" className="peer-agent-head" aria-expanded={shownAgent===a.id} onClick={()=>selectAgent(shownAgent===a.id ? null : a.id)}>
          <code>{nativeId(machine,a.address) || a.handle}</code><small>{a.group==='ended' ? '已结束' : '退役中'}{date(a.updated) ? ` · ${date(a.updated)}` : ''}</small></button>
          {shownAgent===a.id && <PeerAgent key={a.id} machine={machine} goal={goal} agent={a.id} state={state}/>}
        </div>)}
      </details>}
      {state && (groups.live.length > 0 || groups.history.length > 0) && <p className="peer-muted">Agent 已结束，不等于任务已验收。</p>}
        </details>
      </> : <p role="status">{down ? '任务详情暂不可读' : '正在读取任务详情…'}</p>}
    </aside>
    <dialog ref={artifactDialog} className="peer-progress-dialog" aria-labelledby="peer-artifact-title" onClose={() => selectArtifact(undefined)}>
      <div className="peer-dialog-head"><h2 id="peer-artifact-title">产出详情</h2>
        <button type="button" className="ct-icon-button" aria-label="关闭产出详情" onClick={() => artifactDialog.current?.close()}><X size={16}/></button>
      </div>
      {state && artifact && <PinnedOutput key={artifact.id + ':' + artifact.version}
        machine={machine} goal={goal} profile={state.served.profileId} {...artifact}/>}
    </dialog>
  </>;
}

function PinnedOutput({ machine, goal, profile, id, version }: {
  machine: string; goal: string; profile: string; id: string; version: string;
}) {
  const [load] = useState(() => (signal: AbortSignal) => peers.artifact(machine, goal, profile, id, version, signal));
  const { data, down } = useRead(load);
  if (down || !data) return <p role="status">{down ? '所属 Core 暂时无法读取该版本。' : '正在读取已固定版本…'}</p>;
  const link = data.url && evidenceLink(data.url);
  return <section className="peer-output">
    <h3>{data.title}</h3>
    <p>版本 <code>{version}</code></p>
    {link ? <a href={link} target="_blank" rel="noopener noreferrer">打开已固定链接 ↗</a>
      : data.current === false ? <p>当前文件已变化或不可用，无法显示已固定版本。</p>
      : data.content === null ? <p>已固定版本没有可显示的文本。</p>
      : <pre>{data.content}</pre>}
  </section>;
}

function PeerAgent({ machine, goal, agent, state }: { machine: string; goal: string; agent: string; state: StateDto }) {
  const [read] = useState(() => (signal: AbortSignal) => peers.agent(machine, goal, agent, signal));
  const { data, down } = useRead<AgentDetailDto>(read);
  const facts = state.thread.managementFacts.filter(f => f.agentId === agent);
  const actions = state.management.filter(a => a.workerId === agent);
  return <div className="peer-agent-detail">
    {down && <p role="status">详情暂不可用。</p>}
    {data && <><b>{nativeId(machine, data.agent.address) || data.agent.handle}</b>{data.agent.goal && <p>{data.agent.goal}</p>}
      {data.agent.conclusion && <p>{data.agent.conclusion}</p>}
      {data.agent.nextStep || data.agent.nextAction ? <p>下一步：{data.agent.nextStep || data.agent.nextAction}</p> : null}</>}
    <strong>Hoopoe 监管记录</strong>
    {facts.length || actions.length ? <ol className="peer-agent-events">
      {facts.slice(0, 8).map(f => <li key={f.id}><time>{date(f.at)}</time> <b>{f.title}</b><p>{[f.action, f.result, f.nextStep].filter(Boolean).join(' · ')}</p></li>)}
      {!facts.length && actions.slice(0, 8).map(a => <li key={a.id}><time>{date(a.created)}</time> {label(a.kind)} · {label(a.state)}</li>)}
    </ol> : <p>暂无监管记录</p>}
  </div>;
}


function DirectFollowups({machine,goal,profile,runtime,fresh,reload}:{machine:string;goal:string;profile:string;runtime:DirectRuntimeState;fresh:boolean;reload:()=>Promise<void>}) {
  const [editing,setEditing]=useState<{id:string;revision:number;body:string}|null>(null);
  const [saving,setSaving]=useState(false);
  const [error,setError]=useState('');
  const rows=runtime.queue??[];
  if(!rows.length)return null;
  const update=async(action:'edit'|'cancel'|'resume',row:{id:string;revision:number;body:string})=>{
    setSaving(true);setError('');
    try {
      await peers.directQueue(machine,goal,{profile,epoch:'',turn:row.id,action,revision:String(row.revision),text:action==='edit'?row.body:''});
      setEditing(null);await reload();
    } catch(error) {
      setError(error instanceof Error?error.message:String(error));
    } finally{setSaving(false);}
  };
  const explanations:Record<string,string>={
    waiting_for_turn:'当前轮次完成后按顺序发送。',
    previous_turn_unconfirmed:'上一轮结果未确认，不会自动发出。',
    previous_turn_unsuccessful:'上一轮未成功，确认要继续后再发送第一条。',
    runtime_selection_blocked:'切换 Runtime 失败，待发消息未发送。',
    task_scope_changed:'任务已暂停或执行权限已变更，待发消息未发送。',
  };
  return <section aria-label="待发消息">
    <b>待发消息（{rows.length}）</b>
    {runtime.queueBlock&&<p role="status">{explanations[runtime.queueBlock]??'队列暂停'}</p>}
    <ol>{rows.map((row,index)=><li key={row.id}>
      {editing?.id===row.id
        ? <><textarea aria-label="编辑待发消息" rows={2} value={editing.body} onChange={e=>setEditing({...editing,body:e.target.value})}/>
          <button type="button" disabled={!fresh||saving||!editing.body.trim()||editing.revision!==row.revision} onClick={()=>void update('edit',editing)}>保存</button>
          <button type="button" onClick={()=>setEditing(null)}>放弃编辑</button></>
        : <><p style={{whiteSpace:'pre-wrap'}}>{row.body}</p><button type="button" disabled={!fresh||saving} onClick={()=>setEditing(row)}>编辑</button></>}
      <button type="button" disabled={!fresh||saving} onClick={()=>void update('cancel',row)}>移除</button>
      {index===0&&(runtime.queueBlock==='previous_turn_unsuccessful'||runtime.queueBlock===null)&&<button type="button" disabled={!fresh||saving} onClick={()=>void update('resume',row)}>继续发送</button>}
    </li>)}</ol>
    {error&&<p role="alert">{error}</p>}
  </section>;
}

function DirectRuntimeChat({machine,goal,profile,changed}:{
  machine:string;goal:string;profile:string;changed:()=>void
}) {
  const [runtime,setRuntime]=useState<DirectRuntimeState|null>(null);
  const [text,setText]=useState('');
  const [issue,setIssue]=useState('');
  const [busy,setBusy]=useState(false);
  const [fresh,setFresh]=useState(false);
  const [refresh,refreshNative]=useState(0);
  const unresolved=useRef<{id:string;body:string;epoch:string;queue:boolean}|null>(null);
  useEffect(()=>{
    const abort = new AbortController();
    let next:ReturnType<typeof setTimeout>|undefined;
    const poll=async()=>{
      try {
        const current=await peers.directRuntime(machine,goal,abort.signal);
        if (!abort.signal.aborted) {
          setRuntime(current);setFresh(true);
          const prior=unresolved.current;
          if (prior && (current.turns?.some(t=>t.id===prior.id)||current.queue?.some(t=>t.id===prior.id))) {
            unresolved.current=null;
            setText(v=>v.trim()===prior.body?'':v);
            setIssue('');
          }
        }
      } catch(e) { if(!abort.signal.aborted){setFresh(false);setIssue(e instanceof Error?e.message:String(e));} }
      if(!abort.signal.aborted)next=setTimeout(()=>void poll(),2300);
    };
    void poll();
    return ()=>{abort.abort();if(next!==undefined)clearTimeout(next);};
  },[machine,goal,refresh]);
  const send=async(e:React.FormEvent)=>{
    e.preventDefault();
    if(!runtime || runtime.pipelineStage || !fresh || busy || !text.trim())return;
    if(unresolved.current && unresolved.current.body!==text.trim()){
      setIssue('上一条消息的结果未确认，请先核对，不要另外发一条。');return;
    }
    const req=unresolved.current??{id:crypto.randomUUID().replaceAll('-',''),body:text.trim(),epoch:String(runtime.epoch),queue:Boolean(runtime.pending||runtime.selection||runtime.queue?.length)};
    unresolved.current=req;setIssue('');setBusy(true);
    try {
      if(req.queue) await peers.directQueue(machine,goal,{profile,epoch:req.epoch,turn:req.id,text:req.body,action:'enqueue',revision:''});
      else await peers.directMessage(machine,goal,{profile,epoch:req.epoch,turn:req.id,text:req.body});
      unresolved.current=null;setText('');changed();
    } catch(err) {setIssue(err instanceof Error?err.message:String(err));}
    finally{setBusy(false);}
  };
  return <section aria-label="直连 Runtime 对话">
    {(runtime?.turns??[]).map(t=><article key={t.id}>
      <b>{runtime?.pipelineStage?'Pipeline':'你'}</b><p style={{whiteSpace:'pre-wrap'}}>{t.body}</p>
      {t.response && <><b>Runtime</b><p style={{whiteSpace:'pre-wrap'}}>{t.response}</p></>}
      {t.state==='unknown' && <small>结果未确认</small>}
    </article>)}
    {runtime&&<NativeInteraction machine={machine} goal={goal} profile={profile} runtime={runtime} fresh={fresh}
      refresh={()=>{refreshNative(v=>v+1);changed();}}/>}
    {runtime&&!runtime.pipelineStage&&<DirectFollowups machine={machine} goal={goal} profile={profile} runtime={runtime} fresh={fresh}
      reload={async()=>{setRuntime(await peers.directRuntime(machine,goal));changed();}}/>}
    {runtime?.pipelineStage ? <p>此轮由 Pipeline 派发。可在这里回答、审批或中断。</p> : <form onSubmit={send}>
      <label>发给直连 Runtime<textarea rows={2} value={text} onChange={e=>setText(e.target.value)}/></label>
      <button type="submit" disabled={!runtime||!fresh||busy||!text.trim()}>{runtime&&(runtime.pending||runtime.selection||runtime.queue?.length) ? '加入待发' : '发送'}</button>
    </form>}
    {runtime?.pending&&<small>等待当前原生轮次或核对回执</small>}
    {issue&&<p role="alert">{issue}</p>}
  </section>;
}

function PeerComposer({ state, machine, goal, store, down, onSent }: {
  state: StateDto; machine: string; goal: string; store: DraftStore; down: boolean; onSent: (id: string) => void;
}) {
  const scope = JSON.stringify([machine, goal, state.served.profileId]);
  const dk = draftKey(scope, '@chief'), pk = pendingKey(scope, '@chief');
  const [pending, setPending] = useState(() => readPending(store, pk));
  const [repair, setRepair] = useState<StateDto['thread']['feedbackCandidate']>(null);
  const task = Boolean(state.thread.pipeline);
  const candidate = state.thread.feedbackCandidate;
  const [draft, setDraft] = useState(() => pending?.body || store.get(dk) || '');
  const editor = useRef<HTMLTextAreaElement>(null);
  const [link, setLink] = useState<string | null>(null);
  const append = (value: string) => { setDraft(value); store.set(dk, value); editor.current?.focus(); };
  function addLink() {
    const input = link?.trim() || '';
    try {
      const url = new URL(input);
      if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password) throw Error();
      append(draft + (draft ? '\n\n' : '') + '证据：' + url.href);
      setLink(null);
    } catch { setFeedback('请填写不带凭据的完整 HTTP/HTTPS 链接。'); }
  }
  const [feedback, setFeedback] = useState('');
  const busy = useRef(false);
  const [sending, setSending] = useState(false);
  const observed = pending && state.messages.some(m => m.id === `input:${pending.messageId}`);
  useEffect(() => {
    if (!observed || busy.current) return;
    store.remove(pk); store.remove(dk); setPending(null); setDraft(''); setRepair(null);
    setFeedback('已在远端记录中确认收到。');
  }, [observed, store, pk, dk, sending]);
  async function send() {
    if (busy.current || !draft.trim() || down || state.profile.frozen) return;
    busy.current = true; setSending(true);
    const input = pending ?? { recipient: task ? '@task' as const : '@chief' as const,
      body: draft.trim(), messageId: newMessageId(), ...(repair ? {kind:'repair' as const,...repair} : {}) };
    setPending(input);
    try {
      const result = await deliver({ postMessage: payload => peers.message(machine, goal, state.served.profileId, payload) }, store, pk, input);
      if (result.kind === 'sent') {
        setPending(null); setDraft(''); setRepair(null); store.remove(dk);
        setFeedback(task && result.state === 'received'
          ? 'Hoopoe 已收件，尚未确认 Worker 接手。'
          : `已收到 Core 回执 · ${label(result.state)}`);
      } else if (result.kind === 'unknown') {
        setFeedback('尚未确认是否收到。先查远端记录，再用原消息 ID 重试。');
      } else {
        setPending(null);
        setFeedback(`发送未完成（${result.kind === 'conflict' ? '状态冲突' : '远端拒绝'}）。`);
      }
      onSent(input.messageId);
    } finally { busy.current = false; setSending(false); }
  }
  return <form className="peer-compose" onSubmit={e => { e.preventDefault(); void send(); }}>
    {feedback && <p role="status">{feedback}</p>}
    {!feedback && pending && <p role="status">有一条消息的送达尚未确认。</p>}
    {link !== null && <div className="ct-row peer-link">
      <input type="url" aria-label="证据链接" placeholder="https://…" value={link} onChange={e => setLink(e.target.value)}
        onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); addLink(); } if (e.key === 'Escape') setLink(null); }} />
      <button type="button" className="ct-button" onClick={addLink}>添加</button>
      <button type="button" className="ct-button" aria-label="引用 Skill" onClick={() => {
        append(draft + (draft && !draft.endsWith(' ') ? ' $' : '$'));
        setLink(null);
      }}>Skill</button>
      <button type="button" className="ct-icon-button" aria-label="关闭链接输入" onClick={() => setLink(null)}><X size={14} /></button>
    </div>}
    <div className="peer-compose-row">
      <button type="button" className="peer-plain" aria-label="添加证据链接"
        disabled={!!pending || down || state.profile.frozen} onClick={() => setLink(link === null ? '' : null)}><Plus size={16}/></button>
    <textarea ref={editor} className="ct-textarea" rows={1} aria-label={task ? '任务反馈' : '发给远端 Hoopoe 的消息'} placeholder={task ? '给 Hoopoe 补充要求或证据…' : '给 Hoopoe 发消息…'}
      readOnly={Boolean(pending) || state.profile.frozen} value={draft} onChange={e => { setDraft(e.target.value); store.set(dk, e.target.value); }} />
      {(repair || pending?.candidate || candidate) && <button type="button" className="ct-button"
        aria-pressed={Boolean(repair || pending?.kind === 'repair')} disabled={Boolean(pending) || state.profile.frozen}
        onClick={() => setRepair(repair ? null : candidate)}>
        {repair || pending?.candidate ? '返修 ' + (repair?.candidate ?? pending?.candidate)?.slice(0, 12) : '请求返修'}
      </button>}
      <button type="submit" className="ct-send" aria-label={pending ? '用原消息 ID 重试' : '发送到远端'} disabled={sending || down || !draft.trim() || state.profile.frozen}>发送</button></div>
  </form>;
}
