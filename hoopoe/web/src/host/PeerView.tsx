import { LaunchFacts } from '../features/agents/LaunchFacts.tsx';
import { DecisionCard } from '../features/chat/AskCard.tsx';
import { GoalCard } from '../features/progress/GoalCard.tsx';
import { goalForUser } from '../features/progress/goal.ts';
import { decisionText } from '../features/chat/provenance.ts';
import { NativeInteraction } from './NativeInteraction.tsx';
import type { DirectRuntimeState } from '../api/http.js';

import { SkillInput, type SkillInputHandle } from '../../../../ui/skill-input.tsx';
import { createPortal } from 'react-dom';
import { useCallback, useEffect, useId, useRef, useState, type RefObject } from 'react';
import { ArrowLeft, ArrowUp, FileText, PanelLeft, PanelRight, Plus, Settings, X } from 'lucide-react';
import { agentGroups, candidateEvidence, deliveryReport, evidenceLink } from './report.ts';
import { peers } from '../api/http.ts';
import { useRead } from './useRead.ts';
import { FoundProjects } from './Discovery.tsx';
import { Machines } from './Machines.tsx';
import { choiceId, ExecutionSettings, ModelFields } from './ExecutionSettings.tsx';
import { WorkbenchPanels } from './WorkbenchPanels.tsx';
import { WORKBENCH_DRAWER_QUERY } from './workbenchLayout.ts';
import { versionNumber } from './bot-files.ts';
import { PipelineSettings, ProjectMemorySettings } from './WorkspaceTemplates.tsx';
import './settings-workbench.css';
import type { AgentDetailDto, ChannelDto, StateDto, ThreadSummary, TaskAct } from '../api/types.ts';
import { Markdown } from '../components/Markdown.tsx';
import { ChatMessage } from '../features/chat/ChatMessage.tsx';
import { channelTasks, chatEvents, excerpt, firstThread, goalName, headline, INBOX_LABEL, agentRuntimeName, pipelineFocus, reportSentence, shortHashes, stageTimes, taskBrief, threadReport, tidy, UNOWNED, workbenchChat, workspaceInbox } from './workbench.ts';
import { executionOf, recordsOf } from './model/source.ts';
import { railModel, STAGE_LABEL, WORKER_STATE } from './model/rail.ts';
import { sidebarModel, sortTasks, TASK_FILTERS, type TaskFilter } from './model/sidebar.ts';
import { clock, date, dayTime, elapsed } from './model/time.ts';
import { SideHandle } from '../../../../ui/side-handle.tsx';
import { Confirm } from './Confirm.tsx';
import { closeTab, DEFAULT_WORKSPACE_KEY, openTab, readFolded, readProjects, readTabs, writeFolded, writeProjects, writeTabs, type Folded, type ProjectPreference } from './store/browser.ts';
import { EventLine, MessageMap, ProgressReport } from './view/Conversation.tsx';
import { Rail } from './view/Rail.tsx';
import { Sidebar } from './view/Sidebar.tsx';
import { TabStrip } from './view/TabStrip.tsx';
import { label } from '../components/ui.tsx';
import { checkingText, workStatusText } from '../components/coreText.ts';
import { deliver, draftKey, newMessageId, pendingKey, readPending } from '../module/send.ts';
import type { DraftStore } from '../module/index.ts';

function PeerHealth({ id }: { id: string }) {
  const [read] = useState(() => (signal: AbortSignal) => peers.status(id, signal));
  const { data, down } = useRead(read, 0, 15000);
  return <small title={data && `Core v${data.version}`} data-state={down ? 'stop' : data ? 'done' : undefined}>{down ? '连接异常' : data ? '已连接' : '正在检查…'}</small>;
}

/** What one workspace has. The page of all workspaces, `workspace`, is beside these and not among them. */
const WORKSPACE_SETTINGS = [['projects','项目'], ['execution','模型与默认执行'],
  ['pipeline','Pipeline']] as const;
export type SettingsRoute = typeof WORKSPACE_SETTINGS[number][0] | 'project' | 'workspace';
export function settingsRoute(value: string | null): SettingsRoute | null {
  if (value === 'project' || value === 'workspace') return value;
  return WORKSPACE_SETTINGS.find(([id]) => id === value)?.[0] ?? null;
}

function useFolded() {
  const [folded, setFolded] = useState(readFolded);
  const toggle = (panel: keyof Folded) => setFolded(old => ({ ...old, [panel]: !old[panel] }));
  useEffect(() => writeFolded(folded), [folded]);
  return { ...folded, toggle };
}

const ADD_WORKSPACE = '+'; // never a workspace key: keys start with a letter or digit
function WorkspaceSwitch({ machine, onSelect, onAdd }: { machine: string; onSelect: (id: string) => void; onAdd: () => void }) {
  const [read] = useState(() => peers.list);
  const { data, down } = useRead(read, 0, 15000);
  const owner = data?.find(entry => entry.key === machine);
  const host = owner?.ssh ? `Host ${owner.ssh} · Core ${owner.node}` : machine === 'local' ? '本机 Core' : machine;
  return <div className="peer-workspace-switch" title={host}>
    <select aria-label="工作区" value={machine} onChange={e => e.target.value === ADD_WORKSPACE ? onAdd() : onSelect(e.target.value)}>
      {!owner && <option value={machine}>{machine === 'local' ? '本机' : machine}</option>}
      {data?.map(entry => <option value={entry.key} key={entry.key}>{entry.label}</option>)}
      <option value={ADD_WORKSPACE}>添加工作区…</option>
    </select>
    <PeerHealth key={machine} id={machine}/>
    {down && <small role="status">列表暂不可读</small>}
  </div>;
}

/** The same choice above the pages of Bots and Workflow. */
export function WorkspacePick({ machine, onSelect }: { machine: string; onSelect: (id: string) => void }) {
  const [read] = useState(() => peers.list), { data } = useRead(read, 0, 15000);
  return <label className="workspace-pick"><span>工作区</span><select aria-label="工作区" value={machine} onChange={e => onSelect(e.target.value)}>
    {!data?.some(m => m.key === machine) && <option value={machine}>{machine === 'local' ? '本机' : machine}</option>}
    {data?.map(m => <option key={m.key} value={m.key}>{m.label}</option>)}</select></label>;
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

/** For a Core that is not at its usual place. */
function ManualMachine({onSaved,onOpen}: {onSaved:()=>void; onOpen:(id:string)=>void}) {
  const [form,change]=useState({key:'',label:'',ssh:'',node:'',cli:''});
  const [saving,setSaving]=useState(false);
  const [saved,setSaved]=useState<string>();
  const [error,setError]=useState('');
  const lock=useRef(false);
  const fields=[['label','工作区名称','开发机'],['ssh','已有 SSH 别名','dev-linux'],['node','Core ID','运行 hoopoe-cli core-peer-id'],
    ['cli','Core 安装路径','/home/you/.local/bin/hoopoe-core']] as const;
  return <>
    <details className="peer-settings-disclosure"><summary>Hoopoe 装在别的路径时，手动填写</summary>
    <form noValidate onSubmit={async e=>{
      e.preventDefault(); if (lock.current) return;
      const missing=fields.find(([key])=>!form[key].trim());
      if (missing) { setError('请填写'+missing[1]+'。'); return; }
      lock.current=true;setSaving(true);setError('');setSaved(undefined);
      try {
        const normalized={key:form.key.trim() || form.ssh.trim(),label:form.label.trim(),ssh:form.ssh.trim(),node:form.node.trim(),cli:form.cli.trim()};
        const result=await peers.addWorkspace(normalized);
        if (result?.key!==normalized.key) throw Error('未收到工作区回执。先刷新列表。');
        setSaved(result.key);onSaved();
      } catch (reason) {setError(reason instanceof Error?reason.message:'未确认新增，先刷新列表。');}
      finally {lock.current=false;setSaving(false);}
    }}>
      <p>Hoopoe 装在非默认路径时使用。</p>
      <div className="peer-settings-grid">{fields.map(([key,label,hint])=><label key={key}>{label}
        <input required value={form[key]} placeholder={hint} maxLength={key==='cli'?600:key==='node'?32:80}
          disabled={saving} autoComplete="off" spellCheck={false}
          onChange={e=>{change({...form,[key]:e.target.value});setSaved(undefined);setError('');}}/>
      </label>)}</div>
      <label>工作区标识
        <input value={form.key} disabled={saving} placeholder="默认使用 SSH 别名" maxLength={64}
          onChange={e=>{change({...form,key:e.target.value});setSaved(undefined);setError('');}}/>
      </label>
      <button type="submit" className="ct-button" disabled={saving || Boolean(saved)}>{saving?'正在核验连接…':'核验并添加工作区'}</button>
    </form>
    {error && <p role="alert">{error}</p>}
    {saved && <p role="status">已连接并保存。 <button type="button" className="ct-button" onClick={()=>onOpen(saved)}>打开新工作区</button></p>}
    </details>
  </>;
}

function SettingsPage({ keep, machine, route, channel, info, projects, loading, down, preferred, onPrefer, onSelect, onLinked, onRetry, onOpenWorkspace, onConfigure, onOpenProject }: {
  keep: DraftStore; machine: string; route: SettingsRoute; channel: string | null; info?: ChannelDto; projects?: ChannelDto[]; loading: boolean; down: boolean;
  preferred: string; onPrefer: (id: string) => boolean; onSelect: (route: SettingsRoute | null) => void;
  onLinked: (entry: ChannelDto) => void; onRetry: () => void; onOpenWorkspace: (id:string) => void; onConfigure: (id:string, route: SettingsRoute) => void; onOpenProject: (id:string) => void;
}) {
  const [read] = useState(() => peers.list);
  const [check, recheck] = useState(0);
  const { data: machines, down: machinesDown } = useRead(read, check, 15000);
  const [editing, edit] = useState<ChannelDto>();
  const editor = useRef<HTMLDialogElement>(null);
  const addProject = useRef<HTMLDialogElement>(null);
  const owner = machines?.find(m => m.key === machine);
  const label = owner?.label ?? (machine === 'local' ? '本机' : machine);
  const project = route === 'project';
  return <>
    <header className="peer-bar">
      <button type="button" className="peer-ctl peer-back" aria-label="返回工作台" title="返回工作台" onClick={() => onSelect(null)}><ArrowLeft size={16} aria-hidden="true"/></button>
      <nav className="peer-settings-tabs" aria-label="设置"><button type="button" aria-current={route === 'workspace' ? 'page' : undefined} onClick={() => onSelect('workspace')}>工作区</button>
        {(owner ? machines! : [{ key: machine, label }, ...machines ?? []]).map(m => <button type="button" key={m.key} aria-current={route !== 'workspace' && m.key === machine ? 'page' : undefined}
          onClick={() => onConfigure(m.key, route === 'workspace' || project ? 'projects' : route)}>{m.label}</button>)}</nav>
    </header>
    <main className="peer-settings-page" data-all={route === 'workspace' || undefined}>
      {route !== 'workspace' && <nav className="peer-settings-nav" aria-label={label + ' 的设置'}><SideHandle keep={keep}/>
        {WORKSPACE_SETTINGS.map(([id, title]) => <button type="button" key={id} aria-current={route === id ? 'page' : undefined}
          onClick={() => onSelect(id)}>{title}</button>)}
        {project && <span aria-current="page">项目设置{channel && '：' + channel}</span>}
      </nav>}
      <div className="ct-scroll peer-settings-content peer-settings-v4">
        <h1>{route === 'workspace' ? '工作区' : project ? '项目设置' : WORKSPACE_SETTINGS.find(([id]) => id === route)?.[1]}</h1>
        {route === 'workspace' && <>
          <p className="peer-settings-sub">一个工作区就是一台装了 Hoopoe 的机器，有自己的任务、项目和设置。其他机器通过 SSH 连接。</p>
          <section className="peer-settings-card" aria-label="已登记工作区">
            {machines ? <Machines machines={machines} current={machine} preferred={preferred} onPrefer={onPrefer} onChanged={() => recheck(v => v + 1)} onOpen={onOpenWorkspace} onConfigure={key => onConfigure(key, 'projects')}
              onRemoved={key => { if (key === preferred) onPrefer('local'); if (key === machine) onOpenWorkspace('local'); }}
              manual={<ManualMachine onSaved={() => recheck(v => v + 1)} onOpen={onOpenWorkspace}/>}/>
              : <p role="status">{machinesDown ? '工作区列表暂不可读。' : '正在读取…'}</p>}
          </section>
        </>}
        {route === 'projects' && <>
          <section className="peer-settings-card" aria-label="工作区设置入口">
            <div className="peer-settings-section-head"><p>{label} 上已关联的 Git 仓库。</p>
              <button type="button" className="ct-button" aria-haspopup="dialog" disabled={down || loading}
                onClick={() => addProject.current?.showModal()}>关联已有项目</button></div>
            {down ? <p role="status">项目暂不可读。 <button type="button" className="ct-button" onClick={onRetry}>重试</button></p>
              : loading ? <p role="status">正在读取项目…</p> : !projects?.length && <p>这个工作区还没有关联项目。</p>}
            <ul className="peer-settings-list">{(projects??[]).map(entry=><li key={entry.name}>
              <div><b>{entry.name}</b><small>{entry.repo}</small></div>
              <span className="peer-provider-actions"><button type="button" className="ct-button" disabled={down} onClick={()=>onOpenProject(entry.name)}>打开项目</button>
                <Confirm label="取消关联" ask={`只取消关联，代码目录和已有任务都保留。取消关联 ${entry.name}？`} disabled={down} act={() => peers.unlinkChannel(machine, entry)} done={onRetry}/></span>
            </li>)}</ul>
            <ChannelLinker machine={machine} dialog={addProject} disabled={down || loading} linked={entry => {
              onLinked(entry); onOpenProject(entry.name);
            }}/>
          </section>
        </>}
        {route === 'execution' && <ExecutionSettings machine={machine} label={label}/>}
        {route === 'pipeline' && <PipelineSettings machine={machine}/>}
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

const RUNTIME_ROLES = [['chief','主控'],['development','开发'],['review','Review'],['multica','回测']] as const;

function RuntimePicker({ machine, goal, state, changed, initialRole, composer, disabled }: {
  machine:string; goal:string; state:StateDto; changed:()=>void; initialRole:string; composer?:boolean; disabled?:boolean;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [open, setOpen] = useState(false);
  const direct = state.thread.pipeline?.directRuntime;
  const chief = state.thread.runtimeBindings?.chief;
  const model = state.thread.chiefSessionModel || chief?.model;
  const label = direct ? '直连模型' : model?.replace('/', ' / ') || (!chief ? '选择模型' :
    chief.source === 'custom' ? '模型未确认' : agentRuntimeName(chief.kind) + ' 默认');
  const title = composer ? '任务模型' : '选择执行入口';
  const id = useId();
  return <>
    <button type="button" className={composer ? 'peer-model' : 'peer-runtime-open'} disabled={disabled}
      onClick={() => { setOpen(true); dialog.current?.showModal(); }} aria-haspopup="dialog"
      aria-label={composer ? title + '，' + label : title} title={composer ? title + ' · ' + label : title}>
      {composer ? <>{label}{!direct && chief?.effort && <small> {chief.effort}</small>}</> : title}
    </button>
    <dialog ref={dialog} className="peer-progress-dialog peer-runtime-picker" aria-labelledby={id} onClose={() => setOpen(false)}>
      <div className="peer-dialog-head"><h2 id={id}>{title}</h2>
      <button type="button" className="ct-icon-button" aria-label="关闭执行入口" onClick={() => dialog.current?.close()}><X size={16}/></button></div>
      {open && (disabled ? <p>当前无法修改任务模型。</p> : direct
        ? <DirectRuntimeControls machine={machine} goal={goal} profile={state.served.profileId}
            revision={direct.sequence ?? direct.epoch} onChanged={changed} expanded/>
        : <RuntimePickerFields machine={machine} goal={goal} state={state} changed={changed} initialRole={initialRole}/>)}
    </dialog>
  </>;
}

function RuntimePickerFields({machine,goal,state,changed,initialRole}:{machine:string;goal:string;state:StateDto;changed:()=>void;initialRole:string}) {
  const [load]=useState(()=>(signal:AbortSignal)=>peers.choices(machine,signal));
  const {data,down}=useRead(load);
  const [role,setRole]=useState(initialRole);
  const [edit,setEdit]=useState<{choice:string;model:string;provider?:string;effort:string;expect:string}>();
  const [feedback,report]=useState('');
  const [saving,setSaving]=useState(false);
  const locked=useRef(false);
  const bound = state.thread.runtimeBindings?.[role];
  const saved = bound ?? (role === 'chief' || role === 'development' ? data?.defaults?.[role] : undefined);
  const chosen = edit?.choice ?? choiceId(saved);
  const model = edit?.model ?? saved?.model ?? '';
  const effort = edit?.effort ?? saved?.effort ?? '';
  const change = (choice:string, model:string, effort:string, provider?:string) => {
    setEdit({choice, model, provider, effort, expect:edit?.expect ?? bound?.ref ?? ''});
    report('');
  };
  const c=data?.choices.find(c=>c.id===chosen);
  const selected = c?.models.find(item => item.id === model);
  const frozen = role === 'chief' && state.profile.bindingPresent;
  const off = Boolean(down || saving || frozen || state.profile.frozen);
  const modified = edit && (chosen !== choiceId(bound) || model !== (bound?.model ?? '') || effort !== (bound?.effort ?? ''));
  const valid=Boolean(c?.ready && (c.modelPolicy!=='required' || model) &&
    (!model || selected) && (!effort || selected?.efforts?.includes(effort)));
  return <form onSubmit={async e=>{
    e.preventDefault();
    if (!c || !valid || !edit || !modified || off || locked.current) return;
    locked.current=true;setSaving(true);
    try {
      const result=await peers.selectRuntime(machine,goal,{profile:state.served.profileId,role,choice:c.id,
        model, ...(effort ? {effort} : {}), expect:edit.expect});
      if (!result?.ref || (result.model ?? '') !== model || (result.effort ?? '') !== effort) throw Error('未确认模型设置，请刷新任务核对。');
      setEdit({choice:c.id, model, effort, expect:result.ref});
      report('已保存。新建会话时生效，现有会话保持原模型。');
      changed();
    } catch (e) {
      report(e instanceof Error ? e.message : '未确认绑定，请刷新任务后核对。');
      changed();
    } finally { locked.current=false;setSaving(false); }
  }}>
    <p className="peer-muted">执行机器：{machine==='local'?'本机':machine}</p>
    {down && <p role="status">执行 Core 暂不可用，请稍后重试。</p>}
    <label>任务角色<select disabled={saving} value={role} onChange={e=>{setRole(e.target.value);setEdit(undefined);report('');}}>
      {RUNTIME_ROLES.map(([id,name])=><option key={id} value={id}>{name}</option>)}
    </select></label>
    {role === 'chief' && state.profile.bindingPresent && <p>主控最近使用的模型 · {state.thread.chiefSessionModel?.replace('/', ' / ') || '尚未确认'}</p>}
    {frozen ? <p>主控已有会话，不能直接换模型。你可以选择开发等其他角色。</p>
      : <p>设置只用于这个任务新建的会话。已有 Worker 继续使用原模型。</p>}
    {data && <ModelFields choices={data.choices} choice={chosen} model={model} provider={edit?.provider}
      disabled={off} change={(choice, value, provider) => change(choice, value, '', provider)}/>}
    {selected?.efforts?.length ? <label>推理强度<select disabled={off} value={effort} onChange={e=>change(chosen,model,e.target.value)}>
      <option value="">模型默认</option>
      {selected.efforts.map(level=><option key={level} value={level}>{level}</option>)}
    </select></label> : null}
    {c?.source==='native' && !c.models.length && <p className="peer-muted">没有本机模型列表，仍可沿用原生默认。</p>}
    {feedback && <p role="status">{feedback}</p>}
    {!frozen && <button type="submit" className="ct-button" disabled={!modified || !valid || off}>绑定到任务</button>}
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


const nativeId = (machine: string, address: string) => /^t[0-9a-z]+$/i.test(address) ? machine + '/' + address : address;
type WorkbenchTab = TaskFilter;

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
  const fields=[['title','任务名'],['goal','交付目标']] as const;
  const pipeline = queued?.form.pipeline || data.pipeline || options?.defaultPipeline || '';
  const botVersions = options?.developmentBotVersions ?? [];
  const launch = data.scope === 'superagent';
  const supportsBot = data.scope === 'develop' || launch;
  const selectedBot = supportsBot ? data.bot ?? '' : '';
  const botUnavailable = Boolean(selectedBot && !botVersions.some(bot => bot.id === selectedBot));
  const canSubmit = !disabled && !sending && (!launch || pipeline === 'standard-delivery@1') && (queued || (!down && !botUnavailable && options?.pipelines.some(p=>p.id===pipeline)));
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
        <p className="peer-muted">所属 Core：{machine==='local'?'本机':machine} · 项目 {channel}。{launch ? "创建后由默认 Codex 主控自动派发，不含合入或上线。" : "创建不会启动 Agent。"}</p>
        {fields.map(([name,label])=><label key={name}>{label}
          <input required disabled={!!queued} value={data[name]} maxLength={name==='title'?200:2000}
            onChange={e=>setData({...data,[name]:e.target.value})}/></label>)}
        <label>验收条件（每行一条）
          <textarea required disabled={!!queued} rows={3} maxLength={2000} value={data.acceptance}
            onChange={e=>setData({...data,acceptance:e.target.value})}/></label>
        {down ? <p role="status">当前 Core 的任务模板暂不可读。 <button type="button" className="ct-button" onClick={()=>reload(v=>v+1)}>重试</button></p>
          : !options && <p role="status">正在读取任务模板…</p>}
        <label>交付 Pipeline<select disabled={!!queued || down || !options} value={pipeline} onChange={e=>setData({...data,pipeline:e.target.value,...(launch?{scope:'develop'}:{})})}>
          {pipeline && !options?.pipelines.some(p=>p.id===pipeline) && <option value={pipeline}>{pipeline}</option>}
          {options?.pipelines.map(p=><option key={p.id} value={p.id}>{p.name} · {p.id}</option>)}
        </select></label>
        <label>范围<select disabled={!!queued} value={data.scope} onChange={e=>setData({...data,scope:e.target.value,bot:''})}>
          <option value="observe">仅登记，不授予执行权限</option>
          <option value="develop">允许独立 worktree、派发和交互，不含合入或上线</option>
          <option value="superagent" disabled={pipeline !== 'standard-delivery@1'}>创建并启动 · Codex 主控与原生开发 Worker</option>
        </select></label>
        {supportsBot && (botVersions.length > 0 || selectedBot) ? <label>由谁来做<select
          value={selectedBot} disabled={!!queued || down || !options} onChange={e=>setData({...data,bot:e.target.value})}>
          <option value="">开发 Bot</option>
          {botUnavailable && <option value={selectedBot}>{selectedBot} · 当前不可选</option>}
          {botVersions.map(bot=><option key={bot.id} value={bot.id}>{bot.name} · 版本 {versionNumber(bot.id)}</option>)}
        </select></label> : supportsBot && !down && options?.developmentBot && <p className="peer-muted">由开发 Bot 做。</p>}
        {supportsBot && botUnavailable && !queued && <p role="status">该版本已不可选，请重新选择或改用开发 Bot。</p>}
        {feedback && <p role="status">{feedback}</p>}
        <button type="submit" className="ct-button" disabled={!canSubmit}>{queued?'核对或用原编号重试':launch?'创建并启动':'创建任务（不启动）'}</button>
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
        ? '该 Bot 版本已不可选。任务未创建，请重新选择或改用开发 Bot。'
        : '该 Pipeline 版本已不可选。任务未创建，请重新选择或改用当前 Pipeline。');
    } else {
      setFeedback(e instanceof Error?e.message:'未确认创建结果，请用同一任务编号核对。');
    }
  }
}

function WorkspaceTaskCreator({machine,projects,disabled,store,created,request}:{
  request?:{project:string|null}|null; // opened from elsewhere: no button of its own
  machine:string;projects:ChannelDto[];disabled:boolean;store:DraftStore;created:(id:string,channel:string)=>void;
}) {
  const dialog=useRef<HTMLDialogElement>(null);
  const [project,select]=useState('');
  const [confirmed,confirm]=useState('');
  const onlyProject=projects.length===1?projects[0]?.name:undefined;
  const chosen=onlyProject??project;
  const close=()=>confirm('');
  const open=()=>{if(onlyProject) confirm(onlyProject);else dialog.current?.showModal();};
  useEffect(()=>{
    if(!request) return;
    if(request.project) confirm(request.project); else open();
  },[request]);
  return <>
    {request===undefined&&<button type="button" className="peer-create-task" disabled={disabled||!projects.length} aria-haspopup="dialog"
      onClick={open}>交办任务</button>}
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

function DirectRuntimeControls({machine,goal,profile,revision,onChanged,expanded}:{
  machine:string; goal:string; profile:string; revision:number; onChanged:()=>void; expanded?:boolean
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
  return <details className="peer-task-id" open={expanded}>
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

const ACTS: Record<TaskAct, { label: string; ask?: string }> = {
  authorize: { label: '授权执行', ask: '授权后，Hoopoe 可以为这个任务建工作目录、启动 Agent、给它们发消息。合入仍然要你确认。' },
  pause: { label: '暂停' }, resume: { label: '继续' },
  cancel: { label: '取消任务', ask: '取消后不再推进，记录会保留在历史任务里，之后可以恢复。已经在运行的 Agent 不会被强行关闭。' }, reopen: { label: '恢复任务' },
};
/** The one Todo a Task from this page starts with. */
const ownTodo = (state: StateDto) => state.todos.find(t => t.id === 'work') ?? (state.todos.length === 1 ? state.todos[0] : undefined);
/** What the person can do with the Task itself, by the state it is in. */
function TaskActs({ machine, goal, state, disabled, refresh }: { machine: string; goal: string; state: StateDto; disabled: boolean; refresh: () => void }) {
  const [asking, ask] = useState<TaskAct | null>(null), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const todo = ownTodo(state);
  if (!todo || state.profile.frozen || todo.status === 'completed') return null;
  const acts: TaskAct[] = todo.status === 'cancelled' ? ['reopen'] : [...(state.thread.workbenchStart === 'observe' ? ['authorize'] as const : []), todo.mode === 'paused' ? 'resume' : 'pause', 'cancel'];
  const run = async (action: TaskAct) => {
    setBusy(true); setError('');
    try { await peers.actOnGoal(machine, goal, state.served.profileId, { todoId: todo.id, action, revision: todo.revision, seen: '' }); ask(null); }
    catch (e) { setError(e instanceof Error ? e.message : '没有收到结果，请刷新后核对。'); } finally { setBusy(false); refresh(); }
  };
  return <div className="peer-task-acts" role="group" aria-label="任务操作">{asking ? <><span>{ACTS[asking].ask}</span>
      <button type="button" className="ct-button" data-main="" disabled={busy || disabled} onClick={() => void run(asking)}>确认{ACTS[asking].label}</button><button type="button" className="ct-button" disabled={busy} onClick={() => ask(null)}>不了</button></>
    : acts.map(a => <button type="button" key={a} className="ct-button" data-main={a === 'authorize' ? '' : undefined} disabled={busy || disabled} onClick={() => { setError(''); if (ACTS[a].ask) ask(a); else void run(a); }}>{ACTS[a].label}</button>)}
    {error && <p role="alert">{error}</p>}</div>;
}

function StartTask({machine,goal,state,disabled,refresh}:{machine:string;goal:string;state:StateDto;disabled:boolean;refresh:()=>void}) {
  const [feedback,setFeedback]=useState('');
  const [sending,setSending]=useState(false);
  const locked=useRef(false);
  if (state.profile.frozen || (state.profile.bindingPresent && state.profile.mode!=='stopped' && state.thread.workbenchStart!=='lost' && state.thread.workbenchStart!=='resume') || state.thread.workStatus==='completed') return null;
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
    }}>{state.thread.workbenchStart === 'lost' ? '重新启动主控' : state.profile.bindingPresent ? '恢复 Hoopoe' : state.thread.workbenchStart && state.thread.chiefStart ? '核对启动' : '启动 Hoopoe'}</button>
    {disabled && !state.thread.workbenchStart && <small>先为主控选入口</small>}
    {reason && <p role="status">{reason}</p>}
  </div>;
}

export function PeerView({ onChief, machine, channel, goal, settings, onOpen, onChannel, onMachine, onSettings, draftStore }: {
  onChief: () => void; machine: string; channel: string | null; goal: string | null; settings: SettingsRoute | null; draftStore: DraftStore;
  onSettings: (route: SettingsRoute | null) => void;
  onOpen: (goal: string, channel: string | null) => void; onChannel: (channel: string | null) => void; onMachine: (machine: string, settings?: SettingsRoute) => void;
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
  const [pendingSlot, setPendingSlot] = useState<HTMLSpanElement | null>(null);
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
  const [preferences, setPreferences] = useState(() => readProjects(draftStore, machine));
  const updateProject = (name: string, change: ProjectPreference) => {
    const next = { ...preferences, [name]: { ...preferences[name], ...change } };
    setPreferences(next);
    writeProjects(draftStore, machine, next);
  };
  const [tabs, setTabs] = useState(() => readTabs(draftStore, machine));
  const keepTabs = (next: string[]) => { setTabs(next); writeTabs(draftStore, machine, next); };
  useEffect(() => { if (goal && !tabs.includes(goal)) keepTabs(openTab(tabs, goal)); }, [goal, tabs]);
  const [creating, create] = useState<{ project: string | null } | null>(null);
  const searchBox = useRef<HTMLInputElement>(null);
  const tasks = (data ?? []).filter((t): t is Exclude<ThreadSummary, {unavailable: true}> => !t.unavailable);
  const selected = goal ? tasks.find(t => t.thread === goal) : undefined;
  const current = selected ? selected.channel ?? UNOWNED : channel;
  const closePanels = () => setNarrowPanel(null);
  const pick = (id: string | null) => { setWorkspaceTab('all'); onChannel(id); closePanels(); };
  const focusWorkspace = (tab: WorkbenchTab) => { setWorkspaceTab(tab); if(goal || channel!==null) onChannel(null); closePanels(); };
  const [focusCardId, setFocusCard] = useState('');
  // The first look is a conversation. Choosing the task list afterwards stays on the list.
  const landed = useRef(Boolean(goal || channel || settings));
  useEffect(() => {
    if (landed.current || !data) return;
    landed.current = true;
    if (goal || channel || settings) return; // opened by the person before the list came
    const first = firstThread(tasks);
    if (first) onOpen(first.thread, first.channel ?? null);
  }, [data]);
  const countsFresh=data!==undefined&&!down;
  const openTask = (id: string, project: string | null, card = '') => { setFocusCard(card); onOpen(id, project); closePanels(); };
  const openSettings = (route: SettingsRoute | null) => { onSettings(route); closePanels(); };
  const selectWorkspace = (id: string) => { closePanels(); onMachine(id); };
  const sidebar = sidebarModel({ tasks, unreadable: data?.filter(t => t.unavailable).length ?? 0, channels: channels.data ?? [], preferences, goal, project: current, query: search });
  const openTabs = tabs.flatMap(id => { const t = tasks.find(x => x.thread === id); return t ? [{ id, name: goalName(id, t.title, t.goal), current: goal === id }] : []; });
  const openFromTab = (id: string) => openTask(id, tasks.find(t => t.thread === id)?.channel ?? null);
  const shutTab = (id: string) => {
    const { tabs: rest, next } = closeTab(tabs, id);
    keepTabs(rest);
    if (goal !== id) return;
    if (next) openFromTab(next); else focusWorkspace('all');
  };
  useEffect(() => {
    const find = (event: KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== 'k' || settings) return;
      event.preventDefault();
      if (!sidebarOpen) togglePanel('navigation');
      requestAnimationFrame(() => searchBox.current?.focus());
    };
    window.addEventListener('keydown', find);
    return () => window.removeEventListener('keydown', find);
  });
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
  const openReport = () => reportDialog.current?.showModal();
  return <div data-chief-time="" className="ct-root peer-root peer-v3 peer-apple" onKeyDown={event => {
    if (event.key !== 'Escape' || !panelOpen || (event.target instanceof Element && event.target.closest('dialog'))) return;
    closePanels();
    (narrowPanel === 'navigation' ? sidebarToggle : detailsToggle).current?.focus();
  }}>
    {settings ? <SettingsPage keep={draftStore} key={JSON.stringify([machine, settings === 'project' ? current : null])} machine={machine}
      route={settings} channel={current} info={info} projects={channels.data} down={channels.down} loading={channels.data === undefined}
      preferred={preferred} onPrefer={preferMachine} onSelect={openSettings} onLinked={recordChannel} onOpenWorkspace={selectWorkspace} onConfigure={(id, route) => { closePanels(); onMachine(id, route); }} onOpenProject={pick} onRetry={retry}/> : <>
    <header className="peer-bar">
      <WorkspaceSwitch machine={machine} onSelect={selectWorkspace} onAdd={() => openSettings('workspace')}/>
      <button ref={sidebarToggle} type="button" className="peer-ctl peer-panel-toggle" aria-label={sidebarOpen ? '折叠侧栏' : '展开侧栏'}
        aria-expanded={sidebarOpen} aria-controls="peer-workspace-sidebar"
        title={sidebarOpen ? '折叠侧栏' : '展开侧栏'} onClick={() => togglePanel('navigation')}>
        <PanelLeft size={18} aria-hidden="true"/>
      </button>
      <TabStrip tabs={openTabs} page={goal ? null : current === null ? '任务工作台' : current === UNOWNED ? '未归属' : current}
        onOpen={openFromTab} onClose={shutTab} onNew={channels.data?.length && canLink ? () => create({ project: info?.name ?? null }) : null}/>
      <span className="peer-grow peer-pending-slot" ref={setPendingSlot}/>
      {goal && <>
        <button type="button" className="peer-plain" aria-haspopup="dialog" disabled={!hasState} onClick={openReport} aria-label="查看交付" title="查看交付">
          <FileText size={18} aria-hidden="true"/><span>查看交付</span>
        </button>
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
    <Sidebar onChief={onChief} model={sidebar} open={sidebarOpen} fresh={countsFresh} filter={!goal && current === null ? workspaceTab : null}
      notice={countsFresh ? '' : down ? '任务状态待核对' : '正在读取任务状态'}
      projectNotice={channels.down ? `项目暂不可读${channels.data ? '，显示上次读取的结果' : ''}。` : ''}
      query={search} searchBox={searchBox} canLink={canLink} canCreate={canLink && Boolean(channels.data?.length)}
      onQuery={setSearch} onFilter={focusWorkspace} onCreate={() => create({ project: info?.name ?? null })} onLink={openLink}
      onExpand={(name, expanded) => updateProject(name, { expanded })} onPin={(name, pinned) => updateProject(name, { pinned })} onAll={name => updateProject(name, { full: true })}
      onProject={pick} onThread={openTask}/>
    <WorkspaceTaskCreator machine={machine} projects={channels.data ?? []} disabled={!canLink} store={draftStore} request={creating}
      created={(id, project) => { refreshTasks(v => v + 1); openTask(id, project); }}/>
    {narrow && (sidebarOpen || contextOpen) && <button className="peer-scrim" type="button" aria-label="关闭侧栏面板" onClick={closePanels}/>}
    <ChannelLinker machine={machine} dialog={linkDialog} disabled={!canLink} linked={entry => {
          recordChannel(entry);
          updateProject(entry.name, { expanded: true });
          pick(entry.name);
        }}/>
    {goal ? <PeerThread pendingSlot={pendingSlot} key={JSON.stringify([machine, goal])} machine={machine} goal={goal} focus={focusCardId}
      channel={selected ? selected.channel ?? null : channel} onChannel={pick}
      title={selected && goalName(selected.thread, selected.title, selected.goal)} draftStore={draftStore} contextOpen={contextOpen} panelOpen={panelOpen}
      reportDialog={reportDialog} onReportReady={setHasState} onClosePanels={closePanels} onConfigure={() => openSettings('execution')}/> :
      <ChannelPage key={current ?? ''} machine={machine} channel={current} info={info} panelOpen={panelOpen}
        projects={channels.data ?? []} workspaceTab={workspaceTab} onWorkspaceTab={setWorkspaceTab}
        tasks={channelTasks(tasks, current)} loading={!data || !channels.data} down={down || channels.down}
        unauthenticated={error === 'unauthenticated' || channels.error === 'unauthenticated'} store={draftStore}
        emptyWorkspace={current === null && channels.data?.length === 0} onLink={openLink} onRetry={retry}
        onSettings={() => openSettings('project')}
        onOpen={(id, card) => openTask(id, tasks.find(task => task.thread === id)?.channel ?? null, card)}
        created={(id, project) => { refreshTasks(v => v + 1); openTask(id, project); }}/>}
    </WorkbenchPanels>
    </>}
  </div>;
}

function ChannelPage({ machine, channel, info, tasks, loading, down, unauthenticated, emptyWorkspace, onLink, onRetry, onSettings, store, onOpen, created, panelOpen, projects, workspaceTab, onWorkspaceTab }: {
  machine: string; channel: string | null; info?: ChannelDto; tasks: Exclude<ThreadSummary, {unavailable: true}>[]; panelOpen: boolean;
  loading: boolean; down: boolean; unauthenticated: boolean; emptyWorkspace: boolean;
  projects: ChannelDto[]; workspaceTab: WorkbenchTab; onWorkspaceTab: (tab: WorkbenchTab) => void;
  onLink: () => void; onRetry: () => void; onSettings: () => void; store: DraftStore; onOpen: (id: string, card?: string) => void; created: (id: string, channel: string) => void;
}) {
  const [projectTab, setProjectTab] = useState<WorkbenchTab>('all');
  const tab = channel===null?workspaceTab:projectTab;
  const buckets = sortTasks([...tasks].sort((a, b) => b.updated - a.updated));
  const priority = [...new Set([...buckets.attention, ...buckets.follow, ...buckets.active, ...buckets.all])];
  const visible = tab === 'all' ? priority : buckets[tab];
  const inbox = tab === 'attention' ? workspaceInbox(tasks) : [];
  const title = channel === null ? '任务工作台' : channel === UNOWNED ? '未归属' : channel;
  return <main className="ct-main peer-channel" aria-label={title} inert={panelOpen}>
    <header className="peer-chat-heading peer-channel-head">
      <div><h1>{title}</h1>
        <small>{info ? <>源 repo <code>{info.repo}</code> · worktree 根目录 <code>{info.worktreeRoot}</code></>
          : channel === UNOWNED ? '交办时没有记录 Channel 的任务。不按文本推断 repo。'
          : channel === null ? '先看待你处理的事，也可从项目直接打开具体任务。' : down ? 'Channel 状态未确认。' : loading ? '正在读取…' : '这台 Core 没有登记此 Channel。'}</small></div>
      {info && <div className="peer-channel-actions">
        <button type="button" className="ct-button" onClick={onSettings}>项目设置</button>
        <TaskCreator machine={machine} channel={info.name} disabled={down || loading} store={store} created={id=>created(id,info.name)}/>
      </div>}
      {channel===null&&projects.length>0&&<WorkspaceTaskCreator machine={machine} projects={projects}
        disabled={down||loading} store={store} created={created}/>}
    </header>
    {tasks.length > 0 && <div className="peer-filters" role="group" aria-label="任务分类">
      {TASK_FILTERS.map(([id,name])=><button type="button" key={id} aria-pressed={tab===id}
        onClick={()=>(channel === null ? onWorkspaceTab : setProjectTab)(id)}>{name}{buckets[id].length?<small>{buckets[id].length}</small>:null}</button>)}
    </div>}
    <div className="ct-scroll peer-channel-list">
      {down && <p role="status">
        {unauthenticated ? '登录已失效。'
          : <>工作区暂不可用{tasks.length || info ? '，保留上次读取的结果' : ''}。 <button type="button" className="ct-button" onClick={onRetry}>重试</button></>}
      </p>}
      {!down && !loading && emptyWorkspace && !inbox.length && <div className="peer-conversation-empty">
        <strong>此工作区还没有 Channel</strong><p>关联已有的 repo 后，即可在 Channel 交办任务。</p>
        <button type="button" className="ct-button" aria-haspopup="dialog" onClick={onLink}>关联已有项目</button>
      </div>}
      {/* The whole row opens the Task. The button inside it is for the keyboard; its click reaches the row. */}
      {inbox.length > 0 && <table className="peer-thread-table peer-inbox-table"><thead><tr><th>要做什么</th><th>事项</th><th>任务</th><th>开始等待</th></tr></thead>
        <tbody>{inbox.map(item => <tr key={item.task.thread + item.kind + item.id} onClick={() => onOpen(item.task.thread, item.id)}>
          <td><span className="peer-inbox-kind" data-kind={item.kind}>{INBOX_LABEL[item.kind]}</span></td>
          <td><button type="button" className="peer-thread-link">{item.text}</button></td>
          <td>{goalName(item.task.thread, item.task.title, item.task.goal)}</td><td>{date(item.since) || '未记录'}</td>
        </tr>)}</tbody></table>}
      {visible.length > 0 && !inbox.length && <table className="peer-thread-table"><thead><tr><th>任务</th><th>当前阶段</th><th>状态</th><th>更新</th></tr></thead>
        <tbody>{visible.map(t => <tr key={t.thread} onClick={() => onOpen(t.thread)}>
          <td><button type="button" className="peer-thread-link">{goalName(t.thread, t.title, t.goal)}</button>
            {channel === null && <small>{t.channel ? t.channel : '未归属'}</small>}</td>
          <td>{t.stage ? `${t.stage.title} · ${STAGE_LABEL[t.stage.status] || t.stage.status}` : t.pipeline ? '无当前阶段' : '未绑定 Pipeline'}</td>
          <td>{t.delivery?.status === 'live' ? '已上线' : t.counts.asks ? `待你决定 · ${t.counts.asks}` : workStatusText(t.workStatus)}</td>
          <td>{date(t.updated)}</td>
        </tr>)}</tbody></table>}
      {!down && !loading && !emptyWorkspace && !visible.length && (tab === 'all' && info
        ? <div className="peer-conversation-empty"><strong>{title} 还没有任务</strong></div>
        : tab === 'all' && channel === null ? <div className="peer-conversation-empty"><strong>还没有任务</strong><p>交办第一件事后，进展和待你处理的事会显示在这里。</p></div>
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
  const [opened, setOpened] = useState(false);
  const autoOpen = Boolean(onClose);
  useEffect(() => { if (autoOpen && !dialog.current?.open) dialog.current?.showModal(); }, [autoOpen, dialog]);
  const fields = [['name', 'Channel 名称', 'rook'], ['repo', '源 repo 路径（已有的 Git 顶层目录）', '/abs/path/to/repo'],
    ['worktreeRoot', 'worktree 根目录（已有目录）', '/abs/path/to/worktrees']] as const;
  const save = async (entry: ChannelDto) => {
    if (sending || disabled) return;
    setSending(true); setFeedback('');
    try {
      const result = await peers.linkChannel(machine, entry, initial);
      if (result?.name !== entry.name) throw Error('未收到 Channel 回执，请刷新后核对。');
      linked(result); dialog.current?.close(); setForm({ name: '', repo: '', worktreeRoot: '' });
    } catch (e) { setFeedback(e instanceof Error ? e.message : '未确认关联结果，请刷新后核对。'); }
    finally { setSending(false); }
  };
  const manual = <form onSubmit={e => { e.preventDefault(); void save(form); }}>
    {fields.map(([name, label, hint]) => <label key={name}>{label}
      <input required readOnly={Boolean(initial) && name === 'name'} disabled={sending}
        value={form[name]} placeholder={hint} onChange={e => setForm({ ...form, [name]: e.target.value })}/></label>)}
    <button type="submit" className="ct-button" disabled={sending || disabled}>{initial ? '保存目录绑定' : '关联'}</button>
  </form>;
  // showModal() moves focus into the dialog, so the machine is read only once someone opens it.
  return <dialog ref={dialog} className="peer-progress-dialog peer-runtime-picker" aria-labelledby={title}
      onFocus={() => setOpened(true)} onClose={() => { setOpened(false); onClose?.(); }}>
      <div className="peer-dialog-head"><h2 id={title}>{initial ? `编辑 ${initial.name} 目录` : '关联 repo 目录'}</h2>
        <button type="button" className="ct-icon-button" aria-label="关闭关联 repo" onClick={() => dialog.current?.close()}><X size={16}/></button></div>
      <p className="peer-muted">所属 Core：{machine === 'local' ? '本机' : machine}。只关联这台机器上已有的 Git 仓库。</p>
      {feedback && <p role="status">{feedback}</p>}
      {initial ? manual : <>
        {opened && <FoundProjects machine={machine} disabled={sending || disabled} onPick={entry => void save(entry)}/>}
        <details className="peer-settings-disclosure"><summary>手动填写目录</summary>{manual}</details>
      </>}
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
      {phases.length ? <ol className="peer-phases" aria-label={phaseHeading}>{phases.map(p=><li key={p.id} data-state={p.status}><b>{p.title}{p.status==='completed' ? ' ✓' : ''}</b><small>{live && p.status !== 'completed' ? '原门禁未归档' : STAGE_LABEL[p.status] || p.status}</small></li>)}</ol>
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
    {evidence.lastCheckedAt && <p>· 上次核对 <time dateTime={new Date(evidence.lastCheckedAt * 1000).toISOString()}>{date(evidence.lastCheckedAt)}</time></p>}
    {evidence.nextCheckAt && <p>下次核对 <time dateTime={new Date(evidence.nextCheckAt * 1000).toISOString()}>{date(evidence.nextCheckAt)}</time>
      {evidence.nextCheckDue && <span> · 已到期</span>}</p>}
  </section>;
}

/** The Worker of the current stage when no Agent is bound, as a native Pipeline runs it. */
function RuntimeObservation({state,stale}:{state:StateDto;stale:boolean}) {
  const {thread}=state;
  const evidence=thread.pipeline?.workerObservation;
  const stage=pipelineFocus(thread.pipeline).current;
  const shown=evidence?.stage===stage?.id?evidence:undefined;
  const mark=shown?WORKER_STATE[shown.state]:'当前阶段没有绑定的接手回执';
  return <section className="peer-runtime-observation" aria-label="运行观察">
    <h2>运行观察</h2>
    {stale&&<p role="status">连接中断，仅显示上次读回</p>}
    <p><b>Pipeline</b> · {stage?.title??'无当前阶段'}</p>
    {!thread.supervision&&<p>后台监督 · 未记录</p>}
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

type OpenArtifact = (id: string, version: string) => void;
type ExactProof = ReturnType<typeof candidateEvidence>['proofs'][number];

function ProofLink({ proof, open, stale = false }: { proof: ExactProof; open: OpenArtifact; stale?: boolean }) {
  return <button type="button" className="peer-proof" aria-haspopup="dialog" onClick={() => open(proof.id, proof.version)}>
    <span title={proof.candidate}>{proof.title} {stale ? '上次核验' : '已核验'}</span> · {tidy(proof.artifactTitle).replace(new RegExp(`^${proof.candidate.slice(0, 7)}[0-9a-f]*\\s*[·:：-]?\\s*`), '')} ↗
  </button>;
}

function TaskProgress({ state, goal, deepLink, machine, down, refresh, onConfigure, dialog, stagesDialog, focusDecision, focusGoal, openArtifact }: {
  state: StateDto; goal: string; deepLink?: string; machine: string; down: boolean;
  refresh: () => void; onConfigure: () => void; dialog: RefObject<HTMLDialogElement | null>; stagesDialog: RefObject<HTMLDialogElement | null>; focusDecision: (id: string) => void; focusGoal: (todoId: string) => void; openArtifact: OpenArtifact;
}) {
  const { thread } = state;
  const r = deliveryReport(state);
  const brief = taskBrief(state);
  const times = [['接管时间',r.times[0]], ['约定交付',r.times[1]], ['实际交付',r.times[2]]] as const;
  const phases = thread.pipeline?.stages ?? [];
  const live = thread.pipeline?.delivery;
  const focus = pipelineFocus(thread.pipeline);
  const { current: active, next } = live ? { current: undefined, next: undefined } : focus;
  const initial = state.profile.mode === 'stopped' && !state.profile.bindingPresent && next?.ordinal === 0
    && thread.workStatus === 'waiting' && !thread.chiefStart;
  const start = thread.workbenchStart;
  const legacyNotStarted = !start && initial;
  const canStart = start === 'start' || start === 'resume' || start === 'lost';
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
    'chief terminal ended': '阻塞：主控已退出',
    'chief runtime retrying': '模型没有回应，正在重试',
  } as Record<string, string>)[state.profile.health] ?? '已阻塞' : null;
  const initialStatus = start === 'observe' ? '已登记，未启动' : '未启动';
  const startIssue = canStart && thread.chiefStart
    ? (thread.chiefStart.state === 'waiting_for_native_readiness' ? '等待启动核对' : '启动受阻') : null;
  const own = ownTodo(state), halted = own?.status === 'cancelled' ? '已取消' : own?.mode === 'paused' && own.status !== 'completed' ? '已暂停' : null;
  const taskStatus = live ? '已上线' : halted ? halted : runtimeBlock ?? (brief.decision?.kind === 'accept' ? '等待你验收' : brief.decision?.kind === 'merge' ? '等你确认合入'
    : brief.decision ? r.status : chiefApproval ? '主控等待审批' : startIssue ?? (initial ? initialStatus : r.status));
  const owner = brief.owner === '你' ? '你' : brief.owner ? nativeId(machine,brief.owner) || brief.owner : '未记录责任人';
  const review = brief.review;
  const currentCandidate = evidence.identity?.sealed ? evidence.identity.candidate : null;
  const currentReview = review && currentCandidate && review.sha === currentCandidate ? review : null;
  const proof = evidence.proofs[0]?.title || (currentReview ? '独立验收：'+(currentReview.state === 'passed' ? '通过' : currentReview.state === 'failed' ? '未通过' : '未完成')+(currentReview.sha ? ' · '+currentReview.sha.slice(0,10) : '') : null);
  const finished = phases.length > 0 && phases.every(p => evidence.stageStatus(p) === 'completed');
  const stageTitle = live ? '交付完成' : finished ? 'Pipeline 已完成' : active?.title ??
    (next ? '待开始 · ' + next.title : thread.pipeline ? '未记录当前阶段' : '');
  const stageElapsed = active?.created && !down && ['active', 'reviewing'].includes(active.status)
    ? elapsed(active.created, Math.floor(Date.now() / 1000)) : '';
  const openDecision = () => {
    if (!brief.decision) return;
    stagesDialog.current?.close();
    focusDecision(brief.decision.id);
  };
  const nextAction = live ? '上线已核验' : halted === '已取消' ? '不再推进，可以恢复' : halted ? '点「继续」后接着做' : brief.decision ? brief.action
    : start === 'observe' ? '还没有授权，Hoopoe 不会开始。'
    : start === 'configure' ? '所属工作区未配置默认主控执行入口。'
    : start === 'waiting' && initial ? '当前 Todo 暂不具备自动推进条件。'
    : canStart ? (start === 'lost' ? '重新启动主控' : start === 'resume' ? '恢复 Hoopoe' : startIssue ? '核对启动' : '启动 Hoopoe')
    : legacyNotStarted ? (needsChiefRuntime ? '选择主控执行入口' : '启动 Hoopoe')
    : active?.id==='review' && ['active','reviewing'].includes(active.status) && !active.receipt
      ? '等待当前阶段的独立 Review 回执' : brief.action;
  return <section className="peer-task-strip" aria-label="任务进展">
    <div className="peer-task-strip-line">
      <strong>{stageTitle}{stageElapsed && ` · ${stageElapsed}`}</strong>
      {(down || halted || !active || brief.decision || runtimeBlock || active.status === 'blocked') &&
        <span className="peer-strip-status">{down ? 'Core 离线' : taskStatus}</span>}
      <div className="peer-task-strip-next">下一步：{down ? '恢复连接后核对'
        : brief.decision ? <button className="peer-plain" type="button" onClick={openDecision}>{nextAction}</button>
        : brief.goalTodoId ? <button className="peer-plain" type="button" onClick={() => focusGoal(brief.goalTodoId!)}>{brief.action}</button>
        : canStart && !live
          ? <StartTask key={state.served.profileId} machine={machine} goal={goal} state={state} disabled={down} refresh={refresh}/>
          : <>{waiting && active?.status === 'pending' ? '等待核对' : <span title={nextAction}>{excerpt(tidy(nextAction), 46)}</span>}{start === 'configure' && !live &&
            <button type="button" className="peer-thread-link" onClick={onConfigure}>打开默认执行设置</button>}</>}</div>
      <button type="button" className="peer-badge peer-strip-open" aria-haspopup="dialog" onClick={()=>stagesDialog.current?.showModal()}>查看 Pipeline ↗</button>
    </div>
    <TaskActs machine={machine} goal={goal} state={state} disabled={down} refresh={refresh}/>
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
      {thread.pipeline?.checking && <p className="peer-task-waiting" role="status" title={thread.pipeline.checking.command}>{checkingText(thread.pipeline.checking)}：{excerpt(thread.pipeline.checking.command, 60)}</p>}
      {waiting && <p className="peer-task-waiting">等待原因：{waiting}</p>}
      {thread.pipeline?.localReview && currentCandidate === thread.pipeline.localReview.candidate && <p title={thread.pipeline.localReview.candidate}>
        本地独立复审通过 · {thread.pipeline.localReview.candidate.slice(0, 12)}
      </p>}
      {phases.length
        ? <><h3>交付 Pipeline <small>{thread.pipeline?.name}</small></h3><ol aria-label="流水线">{phases.map(p=><li key={p.id} data-state={evidence.stageStatus(p)} aria-current={p.id === active?.id ? 'step' : undefined} data-next={p.id === next?.id || undefined}>
          <div className="peer-stage-label"><span title={p.title}>{p.title}</span><small>{p.id === active?.id ? '当前 · ' : p.id === next?.id ? '下一阶段 · ' : ''}{live && p.status !== 'completed' ? (!p.observed ? '回执未归档' : '') : <>{p.observed && '门禁 · '}{evidence.stageStatus(p) === 'unverified' ? '待核对' : STAGE_LABEL[p.status] || p.status}</>}</small></div>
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
    {thread.developmentBot && <p>由谁来做 · {thread.developmentBot.id === 'hoopoe-development' ? '开发 Bot' : thread.developmentBot.name} <code>{thread.developmentBot.version}</code></p>}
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

const EVENTS_SHOWN = 8;

function PeerThread({ pendingSlot, machine, goal, focus, channel, onChannel, title, deepLink, draftStore, contextOpen, panelOpen, onConfigure, reportDialog, onReportReady, onClosePanels }: {
  machine: string; goal: string; focus: string; channel?: string | null; onChannel: (channel: string) => void; title?: string; deepLink?: string; draftStore: DraftStore;
  contextOpen: boolean; panelOpen: boolean; onConfigure: () => void; reportDialog: RefObject<HTMLDialogElement | null>;
  pendingSlot: HTMLSpanElement | null;
  onReportReady: (ready: boolean) => void; onClosePanels: () => void;
}) {
  const [read] = useState(() => (signal: AbortSignal) => peers.state(machine, goal, signal));
  const [refresh, reload] = useState(0);
  const { data: state, down, error } = useRead(read, refresh);
  const [agent, selectAgent] = useState<string | null>();
  const artifactDialog = useRef<HTMLDialogElement>(null);
  const stagesDialog = useRef<HTMLDialogElement>(null);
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
  // Older events come back with the older messages.
  const wakes = new Set(items.flatMap(row => row.m.relation?.startsWith('chief-wake:') ? [row.m.relation.slice(11)] : row.m.id.startsWith('outbox:wake:') ? [row.m.id.slice(12)] : []));
  // Reports always stay: dropping one breaks the story. Only the quiet lines are limited.
  const recorded = state ? chatEvents(state, wakes) : [];
  const lines = new Set(recorded.filter(e => !e.body && (fullHistory || e.kind !== 'pipeline' || !e.id.endsWith(':done')))
    .slice(fullHistory ? 0 : -EVENTS_SHOWN));
  const events = recorded.filter(e => e.body || lines.has(e));
  const hidden = (chat?.history.filter(include).length ?? 0) - (chat?.featured.filter(include).length ?? 0) + recorded.length - events.length;
  const groups = agentGroups(state?.thread.agents ?? []);
  const evidence = state && candidateEvidence(state);
  const latestProof = evidence?.proofs.at(-1);
  const report = state && threadReport(state);
  const rail = state && railModel(recordsOf(state), executionOf(state, down), Math.floor(Date.now() / 1000));
  const represented = new Set(items.flatMap(row => row.kind === 'ask' ? [row.decisionId] : []));
  const reloadState = () => reload(x => x + 1);
  const focusDecision = (id: string) => focusCard('ask-' + id);
  const focusCard = (id: string) => {
    onClosePanels();
    requestAnimationFrame(() => {
      const card = document.getElementById(id);
      if (card instanceof HTMLDetailsElement) card.open = true;
      card?.focus({preventScroll: true});
      card?.scrollIntoView({block: 'nearest'});
    });
  };
  useEffect(() => {
    onReportReady(Boolean(state));
    return () => onReportReady(false);
  }, [Boolean(state), onReportReady]);
  const nextAsk = focus.startsWith('ask-') && state?.thread.asks.some(a => 'ask-' + a.id === focus) ? focus.slice(4)
    : [...(state?.thread.asks ?? [])].sort((a, b) => a.created - b.created)[0]?.id;
  const decision = (id: string, created: number) => state && <DecisionCard key={id} compact folded={id !== nextAsk} state={state} decisionId={id} created={created}
    disabled={down || state.profile.frozen} refresh={reloadState} openReport={openArtifact}
    answer={input => peers.answer(machine, goal, state.served.profileId, input)}/>;
  const shownAgent = agent;
  const last = items.at(-1)?.m.id;
  const atBottom = useRef(true);
  const follow = useRef(false);
  const waiting = state ? [
    ...[...state.thread.asks].sort((a, b) => a.created - b.created).map(ask => ({ id: 'ask-' + ask.id, text: headline(ask.question, 70) })),
    ...state.todos.filter(goalForUser).map(todo => ({ id: 'goal-' + todo.id, text: (goalForUser(todo) === 'confirm' ? '确认目标：' : '验收：') + excerpt(todo.goalDraft?.goal ?? todo.goal, 60) })),
  ] : [];
  // Open on the card that was asked for, else on the first one waiting for the user, else on the latest message.
  const placed = useRef<string>(undefined);
  useEffect(() => {
    const el = log.current;
    if (!el || placed.current === focus) return;
    placed.current = focus;
    const card = focus || waiting.length ? document.getElementById(focus || waiting[0]!.id) : null;
    if (card && el.contains(card)) el.scrollTop += card.getBoundingClientRect().top - el.getBoundingClientRect().top - 8;
    else el.scrollTop = el.scrollHeight;
  }, [Boolean(state), focus]);
  useEffect(() => {
    const el = log.current;
    if (!el || !atBottom.current || !last) return;
    if (follow.current || fullHistory) el.scrollTop = el.scrollHeight;
  }, [last, fullHistory]);
  return <>
    <main className="ct-main peer-thread" inert={panelOpen}>
      {down && <p className="peer-offline" role="status">{error === 'not_found' ? '当前工作区找不到此任务，请到「全部任务」查看当前工作区的任务' : '任务 Core 暂不可用'}{state ? `，下方为 ${date(state.served.servedAt)} 同步的状态` : ''}。<button className="ct-button" type="button" onClick={() => reload(x => x + 1)}>重试</button></p>}
      {state ? <>
        {pendingSlot && waiting.length > 0 && createPortal(
          <button type="button" className="peer-waiting" title={waiting[0]!.text} onClick={() => focusCard(waiting[0]!.id)}>{waiting.length} 待处理</button>,
          pendingSlot,
        )}
        <header className="peer-chat-heading">
          <h1>{goalName(goal,state.thread.title,state.thread.goal)}</h1>
        </header>
        <div className="ct-chat peer-chat" aria-label="Hoopoe 对话">
          <div className="ct-scroll peer-log" role="log" aria-label="监管与关键进展" tabIndex={0} ref={log} onScroll={() => {
            const el = log.current;
            if (el) atBottom.current = el.scrollHeight - el.clientHeight - el.scrollTop < 72;
          }}>
            {(fullHistory || hidden > 0) && <div className="peer-chat-bar">
              <span>{fullHistory ? '近期对话记录' : ''}</span>
              <button type="button" aria-pressed={fullHistory}
                onClick={() => { atBottom.current = true; follow.current = false; showHistory(!fullHistory); }}>
                {fullHistory ? '返回监管对话' : `查看对话记录 · ${hidden}`}
              </button>
            </div>}
            <section className="peer-conversation">
              {!items.length && !events.length && !waiting.length && <div className="peer-conversation-empty"><strong>还没有对话</strong><p>给 Hoopoe 发消息，或输入 $ 选择 Skill。</p></div>}
              {[...items.map(row => ({ at: row.m.created, row, event: undefined })), ...events.map(event => ({ at: event.at, row: undefined, event }))]
                .sort((a, b) => a.at - b.at).map(({ row, event }) => event ? <EventLine key={event.id} event={event}/>
                : row!.kind === 'ask' ? decision(row!.decisionId, row!.m.created) : (row => <ChatMessage
                key={row.m.id} own={row.kind === 'user'} body={row.kind === 'user' ? row.m.body : shortHashes(row.m.body)}
                timestamp={new Date(row.m.created * 1000).toISOString()} clock={clock(row.m.created)}
                receipt={row.kind === 'user' && row.m.state ? label(row.m.state) : undefined}
                tags={row.kind === 'user' && row.m.feedbackReceipt?.candidate ? <span className="ct-chip">
                  {row.m.feedbackReceipt.verificationStage === 'local-review' ? '新候选已通过本地复审 · ' : ''}
                  <code>{row.m.feedbackReceipt.candidate}</code>
                </span> : undefined}>
              </ChatMessage>)(row!))}
              {report && (fullHistory || report.unit === '任务' || report.criteria.length > 0) &&
                <ProgressReport report={report} sentence={reportSentence(state)} readAt={state.served.servedAt} stale={down}/>}
              {latestProof && <div className="peer-material-milestone" aria-label={down ? '上次核验的阶段里程碑' : '已核验的阶段里程碑'}><ProofLink proof={latestProof} open={openArtifact} stale={down}/></div>}
              {state.thread.asks.filter(ask => !represented.has(ask.id)).map(ask => decision(ask.id, ask.created))}
              {state.todos.map(todo => <GoalCard key={'goal-' + todo.id} todo={todo} disabled={down || state.profile.frozen} refresh={reloadState}
                act={input => peers.actOnGoal(machine, goal, state.served.profileId, input)}/>)}
            </section>
          </div>
          <MessageMap log={log} count={items.length + events.length}/>
          <PeerComposer key={state.served.profileId} state={state} machine={machine} goal={goal} store={draftStore} down={down} changed={reloadState}
            onSent={id => { rememberSent(previous => new Set([...previous, `input:${id}`])); atBottom.current = true; follow.current = true; reload(x => x + 1); }} />
        </div>
      </> : <div className="peer-empty"><h2>{title || goal}</h2><p>{down ? '目前无法读取该任务。' : '正在读取任务…'}</p></div>}
    </main>
    <aside id="peer-task-context" className="peer-agents peer-task-context" data-mobile-open={contextOpen || undefined} aria-label="任务详情">
      {state ? <>
        <Rail model={rail!} supervision={<Supervision state={state}/>} shownAgent={shownAgent ?? null}
          onAgent={id => selectAgent(shownAgent === id ? null : id)}
          progress={<>
            {channel && <button type="button" className="peer-plain" aria-label={channel} title="打开项目" onClick={() => onChannel(channel)}>#{channel}</button>}
            <TaskProgress state={state} goal={goal} deepLink={deepLink} machine={machine} down={down}
              refresh={reloadState} onConfigure={onConfigure} dialog={reportDialog} stagesDialog={stagesDialog} focusDecision={focusDecision} focusGoal={id => focusCard('goal-' + id)} openArtifact={openArtifact}/>
          </>}
          agentDetail={id => <PeerAgent key={id} machine={machine} goal={goal} agent={id} state={state}/>}>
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
        <details className="peer-worker-details" aria-label="远端 Agent 状态">
          <summary>Worker 与运行详情 ↗</summary>
          <RuntimeObservation state={state} stale={down}/>
          {state.thread.pipeline?.directRuntime &&
            <DirectRuntimeChat key={state.served.profileId+'-native'} profile={state.served.profileId} machine={machine} goal={goal} changed={()=>reload(x=>x+1)}/>}
      {state && groups.history.length > 0 && <details className="peer-fold peer-agent-history"><summary>历史与退役 · {groups.history.length}</summary>
        {groups.history.map(a=><div className="peer-agent" key={a.id}>
          <button type="button" className="peer-agent-head" aria-expanded={shownAgent===a.id} onClick={()=>selectAgent(shownAgent===a.id ? null : a.id)}>
          <code>{nativeId(machine,a.address) || a.handle}</code><small>{a.group==='ended' ? '已结束' : '退役中'}{date(a.updated) ? ` · ${date(a.updated)}` : ''}</small></button>
          {shownAgent===a.id && <PeerAgent key={a.id} machine={machine} goal={goal} agent={a.id} state={state}/>}
        </div>)}
      </details>}
      {state && (groups.live.length > 0 || groups.history.length > 0) && <p className="peer-muted">Agent 已结束，不等于任务已验收。</p>}
        </details>
        </Rail>
      </> : <p role="status">{down ? '任务详情暂不可读' : '正在读取任务详情…'}</p>}
    </aside>
    {state && <dialog ref={reportDialog} className="peer-progress-dialog" aria-labelledby="progress-details-title">
      <div className="peer-dialog-head"><h2 id="progress-details-title">任务进展详情</h2><button type="button" className="ct-icon-button" aria-label="关闭进展详情" onClick={()=>reportDialog.current?.close()}><X size={18}/></button></div>
      <TaskReport state={state} goal={goal} deepLink={deepLink} openArtifact={(id, version) => { reportDialog.current?.close(); openArtifact(id, version); }}/>
    </dialog>}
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
      <dl style={{overflowWrap:'anywhere'}}>
        <dt>Runtime</dt><dd>{agentRuntimeName(data.agent.runtime)}</dd>
        <LaunchFacts launch={data.agent.launch}/>
      </dl>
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
    {runtime && <p style={{overflowWrap:'anywhere'}}>
      {agentRuntimeName(runtime.runtime==='claude'?'claude-code':runtime.runtime)} · {runtime.model || '未指定模型'}
      {runtime.cwd && ` · 工作目录 ${runtime.cwd}`}
      {runtime.readOnly && ' · 只读'}
      {runtime.permissionMode && ` · 审批 ${runtime.permissionMode}`}
    </p>}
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

export function PeerComposer({ state, machine, goal, store, down, onSent, changed }: {
  changed: () => void;
  state: StateDto; machine: string; goal: string; store: DraftStore; down: boolean; onSent: (id: string) => void;
}) {
  const scope = JSON.stringify([machine, goal, state.served.profileId]);
  const dk = draftKey(scope, '@chief'), pk = pendingKey(scope, '@chief');
  const [pending, setPending] = useState(() => readPending(store, pk));
  const [repair, setRepair] = useState<StateDto['thread']['feedbackCandidate']>(null);
  const task = Boolean(state.thread.pipeline);
  const candidate = state.thread.feedbackCandidate;
  const [draft, setDraft] = useState(() => pending?.body || store.get(dk) || '');
  const editor = useRef<SkillInputHandle>(null);
  const loadSkills = useCallback((signal: AbortSignal) => peers.skills(machine, goal, signal), [machine, goal, state.thread.runtimeBindings?.chief?.ref]);
  const [link, setLink] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const append = (value: string) => { setDraft(value); store.set(dk, value); editor.current?.focus(); };
  function addLink() {
    const input = link?.trim() || '';
    try {
      const url = new URL(input);
      if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password) throw Error();
      append(draft + (draft ? '\n\n' : '') + '证据：' + url.href);
      setLink(null);
    } catch { setNotice('请填写不带凭据的完整 HTTP/HTTPS 链接。'); }
  }
  const [notice, setNotice] = useState<string | { messageId: string; state: string }>('');
  let feedback: string;
  if (typeof notice === 'string') {
    feedback = notice;
  } else {
    const receiptState = state.messages.find(m => m.id === `input:${notice.messageId}`)?.state ?? notice.state;
    feedback = task && receiptState === 'received'
      ? 'Hoopoe 已收件，尚未确认 Worker 接手。'
      : `已收到 Core 回执 · ${label(receiptState)}`;
  }
  const busy = useRef(false);
  const [sending, setSending] = useState(false);
  const observed = pending && state.messages.some(m => m.id === `input:${pending.messageId}`);
  useEffect(() => {
    if (!observed || busy.current) return;
    store.remove(pk); store.remove(dk); setPending(null); setDraft(''); setRepair(null);
    setNotice('已在远端记录中确认收到。');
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
        setNotice(result);
      } else if (result.kind === 'unknown') {
        setNotice('尚未确认是否收到。先查远端记录，再用原消息 ID 重试。');
      } else {
        setPending(null);
        setNotice(`发送未完成（${result.kind === 'conflict' ? '状态冲突' : '远端拒绝'}）。`);
      }
      onSent(input.messageId);
    } finally { busy.current = false; setSending(false); }
  }
  return <div className="peer-compose">
    {feedback && <p role="status">{feedback}</p>}
    {!feedback && pending && <p role="status">有一条消息的送达尚未确认。</p>}
    {link !== null && <div className="ct-row peer-link">
      <input autoFocus type="url" aria-label="证据链接" placeholder="https://…" value={link} onChange={e => setLink(e.target.value)}
        onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); addLink(); } if (e.key === 'Escape') setLink(null); }} />
      <button type="button" className="ct-button" onClick={addLink}>添加</button>
      <button type="button" className="ct-icon-button" aria-label="关闭链接输入" onClick={() => setLink(null)}><X size={14} /></button>
    </div>}
    <div className="peer-compose-row">
      <div className="peer-add" onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget)) setAdding(false); }}
        onKeyDown={e => { if (e.key === 'Escape') { setAdding(false); editor.current?.focus(); } }}>
        <button type="button" className="peer-plain" aria-label="添加内容" aria-expanded={adding}
          disabled={!!pending || down || state.profile.frozen} onClick={() => setAdding(!adding)}><Plus size={17}/></button>
        {adding && <div className="peer-add-options">
          <button type="button" onClick={() => { setAdding(false); setLink(null); editor.current?.openSkills(); }}>引用 Skill</button>
          <button type="button" onClick={() => { setAdding(false); setLink(''); }}>添加证据链接</button>
        </div>}
      </div>
      <SkillInput ref={editor} label={task ? '任务反馈' : '发给远端 Hoopoe 的消息'} placeholder="发消息，$ 选 Skill"
        value={draft} readOnly={Boolean(pending) || state.profile.frozen} loadSkills={loadSkills}
        onChange={value => { setDraft(value); store.set(dk, value); }} onSend={() => void send()}/>
      {(repair || pending?.candidate || candidate) && <button type="button" className="ct-button"
        aria-pressed={Boolean(repair || pending?.kind === 'repair')} disabled={Boolean(pending) || state.profile.frozen}
        onClick={() => setRepair(repair ? null : candidate)}>
        {repair || pending?.candidate ? '返修 ' + (repair?.candidate ?? pending?.candidate)?.slice(0, 12) : '请求返修'}
      </button>}
      <RuntimePicker machine={machine} goal={goal} state={state} initialRole="chief" changed={changed} composer
        disabled={down || state.profile.frozen || sending || !!pending}/>
      <button type="button" onClick={() => void send()} className="ct-send" aria-label={pending ? '用原消息 ID 重试' : '发送到远端'} disabled={sending || down || !draft.trim() || state.profile.frozen}><ArrowUp size={16} aria-hidden="true"/></button></div>
  </div>;
}
