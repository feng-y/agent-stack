import { Monitor, ArrowUp, Boxes, ChevronRight, Folder, LayoutDashboard, Menu, Paperclip, Plus, X } from 'lucide-react';
import { useEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from 'react';
import { errorCode } from '../api/error.ts';
import { goalCatalog, signIn } from '../api/http.ts';
import type { ApiErrorCode, StateDto, ThreadSummary } from '../api/types.ts';
import { ERROR_TEXT, label, stalledText } from '../components/ui.tsx';
import { summaryText, threadName, workStatusText } from '../components/coreText.ts';
import { ChiefModule, type ChiefTheme, type DraftStore, type ThreadRoute, type ThreadTab } from '../module/index.ts';
import { draftKey, newMessageId, startKey } from '../module/send.ts';
import { HerdrViewer } from '../features/agents/HerdrViewer.tsx';
import { DEFAULT_WORKSPACE_KEY, localDraftStore } from './store/browser.ts';
import { HoopoeBots } from './DevelopmentBots.tsx';
import { MachineSettings, PeerView, WorkspacePick, settingsRoute, type SettingsRoute } from './PeerView.tsx';
import { forWorkspace } from './workbench.ts';
import { SignIn } from './SignIn.tsx';
import { PushControl } from './PushControl.tsx';
import { Rail as EntryRail } from '../../../../ui/rail.tsx';
import { WorkflowPage } from '../../../../workflow/web/workflow-page.tsx';
import { botsHost, RAIL, workflowHost } from './apps.tsx';

const catalog = goalCatalog();
type Live = Extract<ThreadSummary, { unavailable?: false }>;
type Page = { view: 'peer'; machine: string; channel: string | null; goal: string | null; settings?: SettingsRoute | null } | { view: 'thread'; thread: string; route: ThreadRoute } | { view: 'overview' } | { view: 'bots'; machine: string; bot: string | null } | { view: 'workflow'; machine: string; page: string | null; run: string | null } | { view: 'herdr' } | { view: 'new'; project: string };

const wide = () => !window.matchMedia('(max-width: 900px)').matches;
const TABS = new Set<ThreadTab>(['chat', 'progress', 'artifacts', 'management']);

// Group only by the Channel the Core recorded at admission; never by project or path text.
const channelLabel = (t: Live) => t.channel || '未归属';

function readPage(draftStore: DraftStore): Page {
  const q = new URLSearchParams(location.search);
  const thread = q.get('thread');
  const machine = q.get('machine');
  const preferred = draftStore.get(DEFAULT_WORKSPACE_KEY) ?? 'local';
  if (q.get('view') === 'bots') return { view: 'bots', machine: machine ?? preferred, bot: q.get('bot') };
  if (q.get('view') === 'workflow') return { view: 'workflow', machine: machine ?? preferred, page: q.get('page'), run: q.get('run') };
  if (machine && q.get('settings') === 'bot') return { view: 'bots', machine, bot: 'development' }; // once a page of Settings
  if (machine) return { view: 'peer', machine, channel: q.get('channel'), goal: thread, settings: settingsRoute(q.get('settings')) };
  if (q.get('view') === 'herdr') return { view: 'herdr' };
  if (q.get('view') === 'new') return { view: 'new', project: q.get('project') ?? '' };
  if (q.get('view') === 'overview') return { view: 'overview' };
  if (!thread) return { view: 'peer', machine: preferred, channel: q.get('channel'), goal: null };
  const tab = q.get('tab') as ThreadTab;
  return { view: 'thread', thread, route: { tab: TABS.has(tab) ? tab : 'chat', agent: q.get('agent'), focus: null, agentsOpen: q.has('agents') ? q.get('agents') === '1' : wide() } };
}

function writePage(page: Page, push: boolean) {
  const q = new URLSearchParams();
  if (page.view === 'peer') { q.set('machine', page.machine); if (page.channel) q.set('channel', page.channel); if (page.goal) q.set('thread', page.goal); if (page.settings) q.set('settings', page.settings); }
  if (page.view === 'workflow') { q.set('view', 'workflow'); q.set('machine', page.machine); if (page.page) q.set('page', page.page); if (page.run) q.set('run', page.run); }
  if (page.view === 'bots') { q.set('view', 'bots'); q.set('machine', page.machine); if (page.bot) q.set('bot', page.bot); }
  if (page.view === 'herdr') q.set('view', 'herdr');
  if (page.view === 'overview') q.set('view', 'overview');
  if (page.view === 'new') { q.set('view', 'new'); if (page.project) q.set('project', page.project); }
  if (page.view === 'thread') {
    q.set('thread', page.thread);
    if (page.route.tab !== 'chat') q.set('tab', page.route.tab);
    if (page.route.agent) q.set('agent', page.route.agent);
    if (page.route.agentsOpen !== wide()) q.set('agents', page.route.agentsOpen ? '1' : '0');
  }
  const theme = new URLSearchParams(location.search).get('theme');
  if (theme) q.set('theme', theme);
  const url = location.pathname + (q.size ? '?' + q : '');
  if (url !== location.pathname + location.search) history[push ? 'pushState' : 'replaceState'](null, '', url);
}

export function StandaloneHost() {
  const signedIn = useSyncExternalStore(signIn.subscribe, signIn.get);
  const [draftStore] = useState(localDraftStore);
  const theme = (new URLSearchParams(location.search).get('theme') ?? 'system') as ChiefTheme;
  const [threads, setThreads] = useState<ThreadSummary[] | null>(null);
  const [error, setError] = useState<ApiErrorCode | null>(null);
  const [page, setPage] = useState(() => readPage(draftStore));
  const [live, setLive] = useState<{ thread: string; state: StateDto } | null>(null);
  const [railOpen, setRailOpen] = useState(false);
  const [revision, reload] = useState(0);
  const liveRef = useRef(live);
  const pageRef = useRef(page);
  liveRef.current = live;
  pageRef.current = page;

  const railed = page.view === 'peer' || page.view === 'bots' || page.view === 'workflow';
  const legacyPage = !railed;
  useEffect(() => {
    if (!legacyPage) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const abort = new AbortController();
    async function load() {
      try {
        const list = await catalog.list(abort.signal);
        if (active) {
          setThreads(list); setError(null);
          // The open Thread's snapshot keeps the overview immediate after an answer. Once a fresh
          // list includes that Thread and we have left it, drop the snapshot so external changes win.
          const snapshot = liveRef.current;
          const fresh = snapshot && list.find((t): t is Live => !t.unavailable && t.thread === snapshot.thread);
          if (snapshot && fresh && (pageRef.current.view !== 'thread' || pageRef.current.thread !== snapshot.thread)
              && fresh.updated >= snapshot.state.thread.updated) setLive(null);
        }
      } catch (failure) {
        if (active) setError(errorCode(failure));
      }
      if (active) timer = setTimeout(load, 4000);
    }
    void load();
    return () => { active = false; abort.abort(); clearTimeout(timer); };
  }, [revision, legacyPage]);

  useEffect(() => {
    const back = () => setPage(readPage(draftStore));
    addEventListener('popstate', back);
    return () => removeEventListener('popstate', back);
  }, [draftStore]);

  function go(next: Page, push = true) {
    writePage(next, push && (next.view !== page.view || (next.view === 'thread' && page.view === 'thread' && next.thread !== page.thread) || (next.view === 'peer' && page.view === 'peer' && (next.goal !== page.goal || next.channel !== page.channel || next.machine !== page.machine || next.settings !== page.settings)) || (next.view === 'bots' && page.view === 'bots' && (next.bot !== page.bot || next.machine !== page.machine)) || (next.view === 'workflow' && page.view === 'workflow' && (next.page !== page.page || next.run !== page.run || next.machine !== page.machine))));
    setPage(next);
    setRailOpen(false);
  }

  // The application pages keep their host for as long as this page lives; it always acts on the current address.
  const goRef = useRef(go);
  goRef.current = go;
  const machine = 'machine' in page ? page.machine : 'local';
  const apps = useMemo(() => {
    const go = (next: Page) => goRef.current(next), settings = () => go({ view: 'peer', machine, channel: null, goal: null, settings: 'execution' });
    const pick = (view: 'bots' | 'workflow') => <WorkspacePick machine={machine} onSelect={next => go(view === 'bots' ? { view, machine: next, bot: null } : { view, machine: next, page: null, run: null })}/>;
    return { bots: botsHost(machine, pick('bots'), draftStore, () => go({ view: 'workflow', machine, page: null, run: null }), settings), workflow: workflowHost(machine, pick('workflow'), draftStore) };
  }, [draftStore, machine]);
  const lastPages = useRef(new Map<string, Page>()); // an entry opens where the person left it
  const entry = page.view === 'peer' && page.settings ? 'settings' : page.view;
  lastPages.current.set(entry, page);
  const open = (id: string) => {
    // Every entry shows the workspace that is open now.
    const last = (view: string) => { const p = lastPages.current.get(view); return p && 'machine' in p && p.machine === machine ? p : undefined; };
    const tasks = last('peer') ?? { view: 'peer', machine, channel: null, goal: null };
    go(id === 'settings' ? { ...tasks, settings: 'workspace' } as Page : id === 'peer' ? tasks
      : last(id) ?? (id === 'bots' ? { view: 'bots', machine, bot: null } : { view: 'workflow', machine, page: null, run: null }));
  };

  // The open Thread's counts come from the module's own snapshot, so the tree, header and Agents panel never disagree.
  // Leaving a Thread keeps that last snapshot, so the overview row reflects an answer immediately, not after the next 4s list poll.
  const merged = useMemo(() => (threads ?? []).map(t => live && t.thread === live.thread && !t.unavailable
    ? { ...t, counts: live.state.thread.counts, conclusion: live.state.thread.conclusion || t.conclusion,
        progress: live.state.thread.progress, workStatus: live.state.thread.workStatus, stalled: live.state.thread.stalled,
        decision: { firstId: live.state.thread.asks[0]?.id ?? '', firstQuestion: live.state.thread.asks[0]?.question ?? '', threadAsks: live.state.thread.counts.threadAsks } }
    : t), [threads, live]);
  const selected = page.view === 'thread' ? merged.find(t => t.thread === page.thread) : undefined;
  const api = useMemo(() => page.view === 'thread' ? catalog.profile(page.thread) : null, [page.view === 'thread' ? page.thread : null]); // eslint-disable-line react-hooks/exhaustive-deps

  const openThread = (thread: string, patch: Partial<ThreadRoute> = {}) =>
    go({ view: 'thread', thread, route: { tab: 'chat', agent: null, focus: null, agentsOpen: wide(), ...patch } });

  let content: ReactNode;
  if (error === 'unauthenticated' && !threads) {
    content = <Notice onRail={() => setRailOpen(true)}>正在核对登录状态…</Notice>;
  } else if (page.view === 'peer') {
    const shown = () => pageRef.current.view === 'peer' ? pageRef.current.machine : null;
    const peer = page;
    content = <PeerView onChief={() => go({ view: 'bots', machine, bot: 'chief' })} key={page.machine} machine={page.machine} channel={page.channel} goal={page.goal} settings={page.settings ?? null}
      onMachine={(machine, settings) => go({ view: 'peer', machine, channel: null, goal: null, settings: settings ?? null })}
      onSettings={settings => go({ ...peer, settings })}
      onOpen={forWorkspace(page.machine, shown, (goal: string, channel: string | null) => go({ ...peer, goal, channel, settings: null }))}
      onChannel={forWorkspace(page.machine, shown, (channel: string | null) => go({ ...peer, channel, goal: null, settings: null }))} draftStore={draftStore} />;
  } else if (page.view === 'bots') {
    content = <HoopoeBots store={draftStore} key={machine} machine={machine} host={apps.bots} selected={page.bot} onSelect={bot => go({ view: 'bots', machine, bot })} />;
  } else if (page.view === 'workflow') {
    content = <WorkflowPage key={machine} host={apps.workflow} page={page.page} run={page.run} onOpen={(next, run = null) => go({ view: 'workflow', machine, page: next, run })} />;
  } else if (page.view === 'herdr') {
    content = <HerdrViewer onRail={() => setRailOpen(true)} />;
  } else if (page.view === 'overview') {
    content = <Overview threads={merged} loading={!threads} error={error} onRetry={() => reload(r => r + 1)} onOpen={openThread} onRail={() => setRailOpen(true)} />;
  } else if (page.view === 'new') {
    content = <NewThread project={page.project} draftStore={draftStore} onRail={() => setRailOpen(true)}
      onCreated={thread => { reload(r => r + 1); openThread(thread); }} />;
  } else if (selected?.unavailable) {
    content = <Notice onRail={() => setRailOpen(true)}>此 Thread 的 Profile 暂不可用。</Notice>;
  } else if (threads && !selected) {
    content = <Notice onRail={() => setRailOpen(true)}>找不到 Thread {page.thread}。它可能在另一台机器上，或尚未创建。</Notice>;
  } else {
    content = <ChiefModule key={page.thread} api={api!} draftStore={draftStore} theme={theme} title={selected && !selected.unavailable ? selected.title : page.thread}
      route={page.route} onRoute={route => go({ ...page, route }, false)} onOpenRail={() => setRailOpen(true)}
      onState={state => setLive({ thread: page.thread, state })} />;
  }

  if (!signedIn) return <SignIn/>;
  return (
    <div className="host" data-theme={theme} data-rail={railOpen || undefined} data-peer={railed || undefined}>
      {railed && <EntryRail entries={RAIL} current={entry} onOpen={open} />}
      {!railed && <Rail threads={merged} error={error} page={page} onOverview={() => go({ view: 'overview' })}
        onMachine={machine => go(machine === 'local' ? { view: 'overview' } : { view: 'peer', machine, channel: null, goal: null })}
        onHerdr={() => go({ view: 'herdr' })} onNew={project => go({ view: 'new', project })} onOpen={openThread} onClose={() => setRailOpen(false)} />}
      {railOpen ? <div className="host-scrim" onClick={() => setRailOpen(false)} aria-hidden /> : null}
      <div className="host-module">{content}</div>
    </div>
  );
}

function groups(threads: ThreadSummary[]) {
  // Most recently active project and Thread first.
  const live = threads.filter((t): t is Live => !t.unavailable).sort((a, b) => b.updated - a.updated);
  const projects = new Map<string, Live[]>();
  for (const t of live) { const label = channelLabel(t); projects.set(label, [...(projects.get(label) ?? []), t]); }
  return { projects, unavailable: threads.filter(t => t.unavailable) };
}

function Rail({ threads, error, page, onOverview, onHerdr, onMachine, onNew, onOpen, onClose }: {
  threads: ThreadSummary[]; error: ApiErrorCode | null; page: Page;
  onOverview: () => void; onMachine: (id: string) => void; onHerdr: () => void; onNew: (project: string) => void; onOpen: (thread: string, patch?: Partial<ThreadRoute>) => void; onClose: () => void;
}) {
  const { projects, unavailable } = groups(threads);
  const pending = [...projects.values()].flat().reduce((n, t) => n + t.counts.pending, 0);
  return (
    <nav className="host-rail" aria-label="项目与 Thread">
      <div className="host-brand">
        <span className="host-brand-name"><Boxes size={19} aria-hidden /> Hoopoe</span>
        <button type="button" className="host-icon host-narrow" aria-label="关闭项目列表" onClick={onClose}><X size={16} aria-hidden /></button>
      </div>
      <button type="button" className="host-nav" aria-current={page.view === 'overview' ? 'page' : undefined} onClick={onOverview}
        title="全局概览">
        <span className="host-nav-label"><LayoutDashboard size={16} aria-hidden /> 工作台</span>{pending ? <span className="host-small host-orange">{pending} 待处理</span> : null}
      </button>
      <button type="button" className="host-nav" aria-current={page.view === 'herdr' ? 'page' : undefined} onClick={onHerdr}>
        <span className="host-nav-label"><Monitor size={16} aria-hidden /> Herdr Agents</span>
      </button>
      <MachineSettings machine={page.view === 'peer' ? page.machine : 'local'} onSelect={onMachine} />
      <PushControl />
      <p className="host-section">Channel</p>
      {error && error !== 'unauthenticated' ? <p className="host-small" role="status">列表读取失败，正在重试。</p> : null}
      {[...projects].map(([project, list]) => {
        const ended = list.filter(t => t.ended);
        return (
          <details className="host-project" key={project} open>
            <summary className="host-folder">
              <ChevronRight className="host-chevron" size={14} aria-hidden />
              <Folder size={15} aria-hidden />
              <span className="host-folder-name">{project}</span>
              <span className="host-folder-count">{list.filter(t => !t.ended).length}</span>
            </summary>
            <button type="button" className="host-plus" aria-label={`在 ${project} 新建 Thread`} title="新建 Thread" onClick={() => onNew(list[0]?.channel ?? '')}><Plus size={15} aria-hidden /></button>
            {list.filter(t => !t.ended).map(t => <ThreadRow key={t.thread} t={t} page={page} onOpen={onOpen} />)}
            {ended.length ? (
              <details className="host-ended"><summary>已结束 {ended.length}</summary>
                {ended.map(t => <ThreadRow key={t.thread} t={t} page={page} onOpen={onOpen} />)}
              </details>
            ) : null}
          </details>
        );
      })}
      {!projects.size ? (
        <button type="button" className="host-nav" onClick={() => onNew('')}><span><Plus size={14} aria-hidden /> 新建 Thread</span></button>
      ) : null}
      {unavailable.length ? <p className="host-small">{unavailable.length} 个 Profile 暂不可用</p> : null}
    </nav>
  );
}

function ThreadRow({ t, page, onOpen }: { t: Live; page: Page; onOpen: (thread: string, patch?: Partial<ThreadRoute>) => void }) {
  const current = page.view === 'thread' && page.thread === t.thread;
  const tone = t.counts.pending || t.counts.threadAsks ? 'pending' : t.counts.active ? 'active' : 'idle';
  const state = t.ended ? '已结束' : t.chief.mode === 'stopped' ? '已停用' : '';
  const status = `${workStatusText(t.workStatus)} · ${t.counts.active} 个活跃 Agent · ${t.counts.pending} 个待处理 Agent`;
  return (
    <div className="host-thread" data-selected={current || undefined} data-thread={t.thread}>
      <button type="button" className="host-thread-open" aria-current={current ? 'page' : undefined}
        title={`${t.thread}\n${t.title}`} onClick={() => onOpen(t.thread)}>
        <span className="host-line"><i className="host-dot" data-tone={tone} aria-hidden /><b>{threadName(t.thread, t.title)}</b></span>
        <span className="host-small">{status}{state ? ` · ${state}` : t.chief.bound ? '' : ' · 主控 ' + label(t.chief.health)}</span>
        {t.stalled.length ? (
          <span className="host-small host-warn" title={t.stalled.map(x => `${x.todoId} · ${x.goal}`).join('\n')}>
            长时间未推进：{t.stalled.map(x => `${x.todoId}（${stalledText(x)}）`).join('；')}
          </span>
        ) : null}
      </button>
      {t.counts.pending ? (
        <button type="button" className="host-badge" aria-label={`${t.counts.pending} 个待处理 Agent，打开列表`} onClick={() => onOpen(t.thread, { agentsOpen: true })}>
          {t.counts.pending}
        </button>
      ) : null}
    </div>
  );
}

function PageHead({ title, sub, onRail }: { title: string; sub?: string; onRail: () => void }) {
  return (
    <header className="ct-head">
      <div className="ct-row">
        <button type="button" className="ct-icon-button ct-narrow-only" aria-label="打开项目列表" onClick={onRail}><Menu size={18} aria-hidden /></button>
        <h1 className="ct-title">{title}</h1>
      </div>
      {sub ? <p className="ct-summary">{sub}</p> : null}
    </header>
  );
}

function Notice({ children, onRail }: { children: ReactNode; onRail: () => void }) {
  return (
    <div data-chief-time="" className="ct-root"><main className="ct-main">
      <PageHead title="Hoopoe" onRail={onRail} />
      <p className="ct-scroll">{children}</p>
    </main></div>
  );
}

function Overview({ threads, loading, error, onRetry, onOpen, onRail }: {
  threads: ThreadSummary[]; loading: boolean; error: ApiErrorCode | null; onRetry: () => void;
  onOpen: (thread: string, patch?: Partial<ThreadRoute>) => void; onRail: () => void;
}) {
  const available = threads.filter((t): t is Live => !t.unavailable).sort((a, b) => b.updated - a.updated);
  const attention = available.filter(t => !t.ended && (t.counts.pending || t.counts.threadAsks));
  const inactive = available.filter(t => t.ended || t.chief.mode === 'stopped');
  const ongoing = available.filter(t => !attention.includes(t) && !inactive.includes(t));
  const active = available.filter(t => !t.ended).reduce((n, t) => n + t.counts.active, 0);
  const pending = available.filter(t => !t.ended).reduce((n, t) => n + t.counts.pending, 0);
  const rows = (list: Live[]) => list.map(t => {
    const state = t.ended ? '已结束' : t.chief.mode === 'stopped' ? '已停用' : '';
    const summary = t.conclusion ? summaryText(t.conclusion) : state || '等待首次协作';
    return (
      <button key={t.thread} type="button" className="ct-workrow" onClick={() => onOpen(t.thread, t.decision.firstId ? { tab: 'chat', focus: t.decision.firstId } : {})}
        title={`${t.thread}\n${t.conclusion || state}`}>
        <span className="ct-grow">
          <b>{threadName(t.thread, t.title)}</b>
          <span className="ct-meta ct-line">{channelLabel(t)} · {summary}</span>
          <span className="ct-work-metrics">
            <span className="ct-work-metric" title={t.progress.currentGoal || '尚未记录计划'}>
              <small>进度</small>
              <span className="ct-work-value">{t.progress.total ? `${t.progress.done}/${t.progress.total}${t.progress.currentGoal ? ` · ${t.progress.currentGoal}` : t.progress.done === t.progress.total ? ' · 已完成' : ' · 尚未开始'}` : '未记录计划'}</span>
            </span>
            <span className="ct-work-metric" data-tone={t.counts.asks ? 'pending' : undefined} title={t.decision.firstQuestion || '无待决策'}>
              <small>决策</small>
              <span className="ct-work-value">{t.counts.asks ? `${t.counts.asks} 个待决策 · ${t.decision.firstQuestion || '待加载'}` : '无待决策'}</span>
            </span>
          </span>
        </span>
        <span className="ct-meta">{t.counts.active} 活跃</span>
        <span className={t.counts.pending ? 'ct-pending' : 'ct-meta'}>{t.counts.pending} 待处理</span>
        <ChevronRight size={16} aria-hidden />
      </button>
    );
  });
  return (
    <div data-chief-time="" className="ct-root"><main className="ct-main">
      <PageHead title="全局概览" sub={`${active} 个活跃 Agent · ${pending} 个待处理 Agent`} onRail={onRail} />
      <section className="ct-scroll ct-overview" aria-label="全局概览">
        {error && error !== 'unauthenticated' ? (
          <div className="ct-notice" role="status">
            <span>{ERROR_TEXT[error]}，{threads.length ? '显示上次读取的列表' : '还没有可显示的列表'}。</span>
            <button type="button" className="ct-button" onClick={onRetry}>重试</button>
          </div>
        ) : null}
        {loading ? <p className="ct-meta">{error ? '连接中断，正在退避重试…' : '正在读取…'}</p> : null}
        {attention.length ? <><h2 className="ct-h2">需要你关注的 Thread</h2>{rows(attention)}</> : null}
        {ongoing.length ? <><h2 className="ct-h2">{attention.length ? '其他 Thread' : '正在进行的 Thread'}</h2>{rows(ongoing)}</> : null}
        {inactive.length ? <><h2 className="ct-h2">已停用或已结束</h2>{rows(inactive)}</> : null}
        {!loading && !available.length ? <p className="ct-meta">还没有 Thread。在左侧项目旁点 ＋ 开始。</p> : null}
      </section>
    </main></div>
  );
}

// A new Thread is just a blank conversation: the first message creates it, optional title and context ride along.
function NewThread({ project: initial, draftStore, onCreated, onRail }: {
  project: string; draftStore: DraftStore; onCreated: (thread: string) => void; onRail: () => void;
}) {
  const [project, setProject] = useState(initial || '其他');
  const [title, setTitle] = useState('');
  const [context, setContext] = useState<string | null>(null);
  const [body, setBody] = useState(() => draftStore.get('new:draft') ?? '');
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  useEffect(() => setProject(initial || '其他'), [initial]);

  async function send() {
    if (!body.trim() || busy) return;
    setBusy(true);
    setFailure(null);
    try {
      const created = await catalog.create({ project, title: title.trim() || body.trim().split('\n')[0]!.slice(0, 60) });
      const api = catalog.profile(created.thread);
      const ref = context?.trim();
      if (ref) await api.addArtifact(/^https?:\/\//.test(ref) ? { path: '', url: ref, title: '' } : { path: ref, url: '', title: '' });
      // The core takes input only from a bound Chief; otherwise the text waits in that Thread's composer beside the blocker.
      if (created.start.state === 'started' || created.start.state === 'running') {
        await api.postMessage({ recipient: '@chief', body, messageId: newMessageId() });
      } else {
        const profileId = (await api.getState({ limit: 1 })).served.profileId;
        draftStore.set(draftKey(profileId, '@chief'), body);
        draftStore.set(startKey(profileId), JSON.stringify(created.start));
      }
      draftStore.remove('new:draft');
      onCreated(created.thread);
    } catch (error) {
      setFailure(ERROR_TEXT[errorCode(error)] + (error instanceof Error ? `（${error.message}）` : ''));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div data-chief-time="" className="ct-root"><main className="ct-main">
      <header className="ct-head">
        <div className="ct-row">
          <button type="button" className="ct-icon-button ct-narrow-only" aria-label="打开项目列表" onClick={onRail}><Menu size={18} aria-hidden /></button>
          <input className="ct-title-input" value={title} onChange={e => setTitle(e.target.value)} placeholder="新建 Thread（标题可选）" aria-label="Thread 标题（可选）" />
        </div>
        <p className="ct-summary"><input className="ct-inline-input" value={project} onChange={e => setProject(e.target.value)} aria-label="项目" /></p>
      </header>
      <section className="ct-scroll ct-blank-page">
        <div>
          <h2 className="ct-h1">开始与 Hoopoe 协作</h2>
          <p className="ct-meta">从讨论开始，或关联已有方案、会话、Agent。</p>
          {context === null
            ? <button type="button" className="ct-button" onClick={() => setContext('')}><Plus size={14} aria-hidden /> 关联已有上下文（可选）</button>
            : <input className="ct-inline-input ct-wide" autoFocus value={context} onChange={e => setContext(e.target.value)} placeholder="本机文件绝对路径或 http(s) 链接" aria-label="关联上下文" />}
        </div>
      </section>
      <form className="ct-composer" onSubmit={e => { e.preventDefault(); void send(); }}>
        {failure ? <p className="ct-error" role="alert">{failure}</p> : null}
        <textarea className="ct-textarea" rows={2} value={body} placeholder="给 Hoopoe 发消息…" aria-label="发给 Hoopoe 的消息"
          onChange={e => { setBody(e.target.value); draftStore.set('new:draft', e.target.value); }}
          onKeyDown={e => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); void send(); } }} />
        <div className="ct-row">
          <button type="button" className="ct-icon-button" aria-label="关联文件或链接" title="关联文件或链接" onClick={() => setContext(context ?? '')}><Paperclip size={16} aria-hidden /></button>
          <span className="ct-meta ct-grow">{busy ? '正在创建任务并启动 Hoopoe 主控…' : 'Ctrl/⌘ + Enter 发送'}</span>
          <button type="submit" className="ct-send" aria-label="发送" disabled={!body.trim() || busy}><ArrowUp size={16} aria-hidden /></button>
        </div>
      </form>
    </main></div>
  );
}
