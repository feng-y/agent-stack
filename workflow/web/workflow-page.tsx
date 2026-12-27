import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import type { BotNote } from '../../bot/src/view.ts';
import { History, Library, MessageSquare, Plug, Plus, type LucideIcon } from 'lucide-react';
import { SideHandle } from '../../ui/side-handle.tsx';
import { newKey, reason, type Keep, type RuntimeOption } from '../../ui/host.ts';
import { check, contractOf, OPS, type Definition } from '../src/definition.ts';
import type { WorkflowBundle } from '../src/bundle.ts';
import type { Run, Saved } from '../src/types.ts';
import type { Known, WorkflowApi } from './api.ts';
import { changesOf } from './changes.ts';
import { DesignPage } from './design-page.tsx';
import { IntegrationPage, LibraryPage } from './pages.tsx';
import { RunsPage, StartRun } from './runs.tsx';
import { Studio, Welcome, ModelPicker, type Message, type Tab } from './studio.tsx';
import { templates, type TemplateKey } from './templates.ts';
import './workflow.css';

export type WorkflowHost = { api: WorkflowApi; keep: Keep; runtimes: (signal: AbortSignal) => Promise<RuntimeOption[]>; apiPrefix: string; /** What the host shows above the menu, such as whose workflows these are. */ top?: ReactNode };
type Page = 'studio' | 'library' | 'runs' | 'integration' | 'design';
const PAGES: Record<Page, [title: string, sub: string]> = { studio: ['新建流程', '说清楚你想怎样工作，生成后再改'], library: ['流程库', '你保存的流程，和可以直接用的模板'], runs: ['运行记录', '每次运行固定当时的定义，之后的修改不影响它'],
  integration: ['集成与 API', '哪些步骤能真实执行，怎样从外部调用'], design: ['产品方案', '最初的研究和设计'] };
const STARTER: Record<TemplateKey, string> = { release: '构建指定分支镜像，创建版本和上线单，审批后先发布 X 集群单机，观察指标通过后推全 X，再推其他集群。', build: '选择仓库和分支，构建 Docker 镜像，推送镜像并创建版本，输出不可变镜像 digest 和 tag。',
  delivery: '研发任务：先开发与独立 Review，再 Canary 和回测，确认后合入并发布。', support: '调查客户问题，输出处理建议，人工确认后给出答复。' };

/** The conversation and the draft it is about. `revision` is the saved draft this one started from; 0 means never saved. */
type Work = { draft: Definition | null; revision: number; template: TemplateKey | null; messages: Message[] };
const EMPTY: Work = { draft: null, revision: 0, template: null, messages: [] }, WORK = 'workflow-chat', MODEL = 'workflow-chat-model';
function restore(keep: Keep): Work {
  try { const v = JSON.parse(keep.get(WORK) ?? 'null') as Work | null; if (v?.draft?.nodes && Array.isArray(v.messages)) return v; } catch { /* a fresh Chat */ }
  return EMPTY;
}

/** The host owns the address: `page` and `run` come from it. */
export function WorkflowPage({ host, page: asked, run, onOpen }: { host: WorkflowHost; page: string | null; run: string | null; onOpen: (page: string | null, run?: string | null) => void }) {
  const { api, keep } = host, page: Page = asked && Object.hasOwn(PAGES, asked) ? asked as Page : 'studio';
  const [known, setKnown] = useState<Known>({ ops: { ...OPS, 'workflow.build@1': contractOf(templates.build) }, ready: [] }), [saved, setSaved] = useState<Saved[]>([]), [service, setService] = useState('正在连接…');
  const [work, setWork] = useState(() => restore(keep)), { draft, messages } = work;
  const [tab, setTab] = useState<Tab>('graph'), [selected, select] = useState(draft?.entry ?? ''), [prompt, setPrompt] = useState(''), [home, setHome] = useState(''), [homeNote, setHomeNote] = useState('');
  const [simulation, setSimulation] = useState<Run | null>(null), [starting, setStarting] = useState<{ version: string; definition: Definition; thread?: string } | null>(null), [memory, showMemory] = useState(false), [writing, setWriting] = useState(false);
  const [installed, setInstalled] = useState<Definition[]>([]);
  const [importing, setImporting] = useState(false);
  const [busy, setBusy] = useState(false), asking = useRef<object | null>(null), promptBox = useRef<HTMLTextAreaElement>(null);
  const [notice, setNotice] = useState({ text: '', n: 0 }), toast = useCallback((text: string) => setNotice(old => ({ text, n: old.n + 1 })), []);
  useEffect(() => { if (!notice.text) return; const timer = setTimeout(() => setNotice(old => ({ ...old, text: '' })), 3000); return () => clearTimeout(timer); }, [notice]);
  useEffect(() => { keep.set(WORK, JSON.stringify(work)); }, [keep, work]);
  const errors = useMemo(() => draft ? check(draft, known.ops) : [], [draft, known.ops]);

  const load = useCallback(async () => {
    try { const [k, d] = await Promise.all([api.catalog(), api.definitions()]); setKnown(k); setSaved(d); setService(''); return d; } catch (e) { setService(reason(e)); throw e; }
  }, [api]);
  useEffect(() => { void load().catch(e => toast(reason(e))); }, [load, page, toast]);
  useEffect(() => {
    if (page !== 'library') return;
    let active = true;
    api.templates().then(value => { if (active) setInstalled(value); }, () => { if (active) setInstalled([]); });
    return () => { active = false; };
  }, [api, page]);

  const [runtimes, setRuntimes] = useState<RuntimeOption[] | null>(null), [failed, setFailed] = useState(false), [model, setModel] = useState(() => keep.get(MODEL) ?? '');
  useEffect(() => { const abort = new AbortController(); host.runtimes(abort.signal).then(setRuntimes, () => { if (!abort.signal.aborted) setFailed(true); }); return () => abort.abort(); }, [host]);
  const chosen = runtimes?.some(r => r.ready && ['', ...r.models.map(m => m.id)].some(id => JSON.stringify([r.id, id]) === model)) ? model : '';
  const models = { runtimes, failed, missing: !!model && !chosen, value: chosen, onChange: (value: string) => { setModel(value); keep.set(MODEL, value); } };

  const ownId = (d: Definition, all = saved): Definition => { const taken = (id: string) => id === templates.build.id || all.some(s => s.id === id); let id = d.id; for (let n = 2; taken(id); n++) id = `${d.id}-${n}`; return { ...d, id }; };
  const stopAsking = () => { asking.current = null; setBusy(false); };
  const begin = (next: Work, open = true) => { setWork(next); select(next.template === 'release' ? 'build' : next.draft?.entry ?? ''); setSimulation(null); setTab('graph'); if (open && page !== 'studio') onOpen(null); };
  const saves = draft ? saved.find(s => s.id === draft.id) : undefined, unsaved = !!draft && JSON.stringify(saves?.draft) !== JSON.stringify(draft);
  const leave = () => !unsaved || confirm(`「${draft!.title}」有没保存的修改，要放弃吗？`);
  const newChat = () => { if (!leave()) return; stopAsking(); setHome(''); setHomeNote(''); setPrompt(''); begin(EMPTY); };
  const useTemplate = (key: TemplateKey, said: string, reply: (d: Definition) => string) => { if (!leave()) return; stopAsking(); const d = ownId(structuredClone(templates[key])); begin({ draft: d, revision: 0, template: key, messages: [{ role: 'user', text: said }, { role: 'assistant', text: reply(d), updated: true }] }); };
  const openSaved = (s: Saved) => { if (!leave()) return; stopAsking(); begin({ draft: s.draft, revision: s.revision, template: null, messages: [{ role: 'assistant', text: `已打开「${s.draft.title}」的草稿。直接说要改什么。` }] }); };

  const send = async () => {
    const fresh = !draft, text = (fresh ? home : prompt).trim();
    if (asking.current) return;
    if (models.missing) { toast('原执行入口或模型不可用，请重新选择。'); return; }
    if (!text) { if (fresh) toast('先描述你希望怎样工作，或选择一个示例。'); return; }
    if (messages.some(m => m.change && !m.settled)) { toast('先应用或放弃上面的变更'); return; }
    const turn = asking.current = {}, history = messages.slice(-12).map(m => (m.role === 'user' ? '用户：' : 'Bot：') + m.text + (m.settled ? `（${m.settled}）` : ''));
    setBusy(true); setHomeNote('');
    const say = (...more: Message[]) => setWork(old => ({ ...old, messages: [...old.messages, ...more] }));
    if (!fresh) { setPrompt(''); say({ role: 'user', text }); }
    try {
      const all = await load(), [choice = '', id = ''] = JSON.parse(chosen || '[]') as string[], reply = await api.chat({ request: newKey(), text, draft, history, choice, model: id });
      if (asking.current !== turn) return;
      const remembered = reply.remembered.map(n => n.text);
      if (fresh) {
        if (!reply.workflow) setHomeNote(reply.errors.length ? '生成的定义没有通过编译：' + reply.errors.join('；') : reply.message);
        else begin({ draft: ownId(reply.workflow, all), revision: 0, template: null, messages: [{ role: 'user', text }, { role: 'assistant', text: reply.message, updated: true, remembered }] });
      } else {
        const list = reply.workflow ? changesOf(draft, reply.workflow) : [];
        say({ role: 'assistant', remembered, text: reply.errors.length ? `${reply.message}\n\n这个变更没有通过编译，草稿没有变：${reply.errors.join('；')}` : reply.message, ...(reply.workflow && list.length ? { change: reply.workflow, base: draft, list } : {}) });
      }
    } catch (e) {
      if (asking.current !== turn) return;
      if (fresh) setHomeNote(reason(e)); else { say({ role: 'assistant', text: reason(e) }); setPrompt(old => old || text); }
    }
    stopAsking();
  };
  const settle = (index: number, apply: boolean) => {
    const { change, base, ...message } = messages[index]!;
    if (!change || message.settled) return;
    const stale = apply && JSON.stringify(base) !== JSON.stringify(draft), done = (settled: string, extra: Partial<Work> = {}, updated = false) => setWork(old => ({ ...old, ...extra, messages: old.messages.map((m, i) => i === index ? { ...message, settled, updated } : m) }));
    if (stale) { toast('草稿在这之后改过，请重新说一次要改什么'); done('草稿已变，未应用'); return; }
    if (!apply) { done('已放弃'); return; }
    const renamed = change.id !== draft!.id, next = renamed ? ownId(change) : change;
    if (!next.nodes.some(n => n.id === selected)) select(next.entry);
    setTab('graph'); done('已应用', { draft: next, ...(renamed ? { revision: 0 } : {}) }, true);
  };

  /** One write at a time; what went wrong is said and nothing is retried. */
  const write = async (act: () => Promise<void>) => { setWriting(true); try { await act(); } catch (e) { toast(reason(e)); } finally { setWriting(false); } };
  const saveDraft = async () => { const d = work.revision ? draft! : ownId(draft!), s = await api.save(d, work.revision); setWork(old => ({ ...old, draft: d, revision: s.revision })); await load(); return s; };
  const remove = async (s: Saved) => {
    if (!confirm(`删除「${s.draft.title}」和它的 ${s.versions.length} 个版本？运行记录会保留。`)) return;
    await write(async () => { await api.remove(s.id, s.revision); if (draft?.id === s.id) begin(EMPTY, false); await load(); toast('已删除'); });
  };
  const publish = () => write(async () => {
    const before = await saveDraft(), s = await api.publish(before.id, before.revision), n = s.versions.at(-1)!.n;
    await load(); setTab('versions'); toast(s.versions.length > before.versions.length ? `已发布 v${n}` : `内容和 v${n} 相同，没有新版本`);
  });
  const mine = draft ? saved.find(s => s.id === draft.id) : undefined, versionOf = (s: Saved, n: number) => s.versions.find(v => v.n === n)!.definition;
  const runReal = (s: Saved, n: number, thread?: string) => setStarting({ thread, version: `${s.id}@v${n}`, definition: versionOf(s, n) });

  const exportVersion = (n: number) => write(async () => {
    const bundle = await api.exportVersion(mine!.id, n);
    const url = URL.createObjectURL(new Blob([JSON.stringify(bundle, null, 2)], { type: 'application/json' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = `${bundle.root}.workflow.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });

  const [title, sub] = PAGES[page], working = page === 'studio' && draft, valid = !errors.length;
  const entry = (id: Page, Icon: LucideIcon, label: string) => <button type="button" aria-current={page === id ? 'page' : undefined} onClick={() => onOpen(id === 'studio' ? null : id)}><Icon size={16} aria-hidden="true"/>{label}</button>;
  return <div className="workflow-app"><div className="app"><nav className="nav" aria-label="Workflow"><SideHandle keep={keep}/>{host.top}<header><h2>Workflow</h2><button type="button" className="iconbtn" aria-label="新建流程" title="新建流程" onClick={newChat}><Plus size={18} aria-hidden="true"/></button></header>
      {entry('studio', MessageSquare, draft ? draft.title : '新建流程')}{entry('library', Library, '流程库')}{entry('runs', History, '运行记录')}{entry('integration', Plug, '集成与 API')}{service && <p className="nav-bottom" role="status">{service}</p>}</nav>
    <main><header className="header"><div><h1>{working ? draft.title : title}</h1><div className="subhead">{working ? draft.description : sub}</div></div>
      {page === 'library' && <div className="header-actions"><button type="button" onClick={() => { if (leave()) setImporting(true); }}>导入文件</button><button type="button" className="primary" onClick={newChat}>新建流程</button></div>}
      {working && <div className="header-actions"><span className={'pill ' + (valid ? 'green' : 'red')}>{valid ? '检查通过' : '有错误'}</span><button type="button" className="btn" disabled={writing} onClick={() => void write(async () => { await saveDraft(); toast('已保存草稿'); })}>保存</button><button type="button" className="btn" onClick={() => void load().then(() => toast(valid ? '检查通过' : '有错误，见下方'), e => toast(reason(e)))}>检查</button>
        <button type="button" className="btn" disabled={!valid} onClick={() => setTab('debug')}>模拟</button><button type="button" className="btn primary" disabled={!valid || writing} onClick={() => void publish()}>发布版本</button></div>}</header>
      {page === 'studio' && (draft ? <Studio api={api} draft={draft} errors={errors} known={known} saved={mine} template={work.template} messages={messages} busy={busy} models={models} tab={tab} onTab={setTab} selected={selected} onSelected={select} prompt={prompt} setPrompt={setPrompt} promptBox={promptBox}
          simulation={simulation} onSimulate={scenarios => write(async () => setSimulation(await api.simulate(draft, scenarios, newKey())))} onSend={() => void send()} onSettle={settle} onMemory={() => showMemory(true)} onPublish={() => void publish()} publishing={writing} toast={toast}
          onRun={n => runReal(mine!, n)} onExport={n => void exportVersion(n)} onEdit={n => { setWork(old => ({ ...old, draft: versionOf(mine!, n), revision: mine!.revision })); select(versionOf(mine!, n).entry); setTab('graph'); toast(`已把 v${n} 放进草稿，保存后生效`); }} onDefault={n => write(async () => { await api.setDefault(mine!.id, n); await load(); })}/>
        : <Welcome text={home} setText={setHome} note={homeNote} busy={busy} models={models} onSend={() => void send()} onMemory={() => showMemory(true)} onStarter={key => useTemplate(key, STARTER[key], d => `已打开示例「${d.title}」，共 ${d.nodes.length} 个节点。右侧为执行图，点击节点查看关键输入输出；继续在这里发消息修改。`)}/>)}
      {page === 'library' && <LibraryPage saved={saved} installed={installed} onInstalled={definition => {
        if (!leave()) return;
        stopAsking();
        begin({ draft: ownId(definition), revision: 0, template: null, messages: [] });
      }} onRemove={s => void remove(s)} onOpen={openSaved} onRun={runReal} onTemplate={key => useTemplate(key, '打开工作流：' + templates[key].title, () => '已加载该 Workflow 草稿。可以通过当前 Chat 修改参数、调用关系或执行路径。')}/>}
      {page === 'runs' && <RunsPage api={api} picker={<ModelPicker {...models}/>} model={chosen} saved={saved} start={runReal} shown={run} onShow={id => onOpen('runs', id)}/>}
      {page === 'integration' && <IntegrationPage known={known} apiPrefix={host.apiPrefix}/>}
      {page === 'design' && <DesignPage/>}</main></div>
    {starting && <StartRun api={api} known={known} {...starting} onClose={() => setStarting(null)} onStarted={r => { setStarting(null); onOpen('runs', r.id); }}/>}
    {importing && <ImportWorkflow api={api} onClose={() => setImporting(false)} onImported={s => {
      setImporting(false); stopAsking(); void load().catch(e => toast(reason(e)));
      begin({ draft: s.draft, revision: s.revision, template: null, messages: [] });
    }}/>}
    {memory && <Memory api={api} onClose={() => showMemory(false)}/>}
    {notice.text && <div className="toast" role="status">{notice.text}</div>}</div>;
}

function Memory({ api, onClose }: { api: WorkflowApi; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null), [notes, setNotes] = useState<BotNote[] | null>(null), [error, setError] = useState(''), [busy, setBusy] = useState(false);
  useEffect(() => { dialog.current?.showModal(); api.memory().then(setNotes, e => setError(reason(e))); }, [api]);
  const forget = async (id: string) => { setBusy(true); try { setNotes(await api.forget(id)); setError(''); } catch (e) { setError(reason(e)); } finally { setBusy(false); } };
  return <dialog ref={dialog} aria-label="Workflow Bot 的长期记忆" onClose={onClose}><div className="row"><h2>Workflow Bot 的长期记忆</h2><span className="push"/><button type="button" aria-label="关闭记忆" onClick={() => dialog.current?.close()}>×</button></div><p className="hint">创建和编排 Workflow 时，Bot 会读取这些内容。</p>
    {error && <p role="status">{error}</p>}{!notes ? !error && '正在读取…' : notes.length ? notes.map(n => <div key={n.id} className="memory-row"><span>{n.text}</span><button type="button" disabled={busy} aria-label={'删除记忆：' + n.text} onClick={() => void forget(n.id)}>删除</button></div>) : '还没有记住任何内容。在 Chat 里说「记住……」即可。'}</dialog>;
}

function ImportWorkflow({ api, onClose, onImported }: { api: WorkflowApi; onClose: () => void; onImported: (saved: Saved) => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<{ bundle: WorkflowBundle; result: Awaited<ReturnType<WorkflowApi['previewImport']>> } | null>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  useEffect(() => { dialog.current?.showModal(); }, []);
  const inspect = async () => {
    if (!file) return;
    setBusy(true); setError(''); setPreview(null);
    try {
      const bundle = JSON.parse(await file.text()) as WorkflowBundle;
      setPreview({ bundle, result: await api.previewImport(bundle) });
    } catch (e) { setError(reason(e)); }
    finally { setBusy(false); }
  };
  const apply = async () => {
    if (!preview) return;
    setBusy(true); setError('');
    try { onImported(await api.importBundle(preview.bundle, preview.result.digest)); }
    catch (e) { setError(reason(e)); }
    finally { setBusy(false); }
  };
  return <dialog ref={dialog} aria-label="导入 Workflow" onClose={onClose}>
    <div className="row"><h2>导入 Workflow</h2><span className="push"/><button type="button" onClick={() => dialog.current?.close()}>关闭</button></div>
    <label className="label">Workflow 文件<input type="file" accept=".json" disabled={busy} onChange={e => { setFile(e.target.files?.[0] ?? null); setPreview(null); setError(''); }}/></label>
    {preview && <div>
      <p>{preview.result.root}</p>
      <ul>{preview.result.versions.map(v => <li key={v.ref}>{v.ref} {v.match ? `复用 v${v.match}` : v.builtin ? '使用本机内置版本' : v.ref === preview.result.root ? '保存草稿' : '发布依赖版本'}</li>)}</ul>
      {preview.result.blockers.map(blocker => <p key={blocker} role="alert">{blocker}</p>)}
    </div>}
    {error && <p role="alert">{error}</p>}
    <div className="row"><button type="button" disabled={!file || busy} onClick={() => void inspect()}>预览</button>
      {preview && <button type="button" className="primary" disabled={busy || preview.result.blockers.length > 0} onClick={() => void apply()}>确认导入</button>}</div>
  </dialog>;
}
