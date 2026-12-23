import type { ReactNode, RefObject } from 'react';
import { ChevronRight, FolderOpen, Inbox, Pin, Plus, Search, Settings } from 'lucide-react';
import { TASK_FILTERS, type SidebarModel, type TaskFilter } from '../model/sidebar.ts';

const FILTER_LABEL = Object.fromEntries(TASK_FILTERS) as Record<TaskFilter, string>;

export function Sidebar({ model, open, fresh, notice, projectNotice, filter, query, searchBox, canLink, canCreate, workspace, onQuery, onFilter, onCreate, onLink, onExpand, onPin, onProject, onThread, onSettings }: {
  model: SidebarModel; open: boolean; fresh: boolean; notice: string; projectNotice: string; filter: TaskFilter | null; query: string;
  searchBox: RefObject<HTMLInputElement | null>; canLink: boolean; canCreate: boolean; workspace: ReactNode;
  onQuery: (value: string) => void; onFilter: (filter: TaskFilter) => void; onCreate: () => void; onLink: () => void;
  onExpand: (project: string, expanded: boolean) => void; onPin: (project: string, pinned: boolean) => void;
  onProject: (project: string) => void; onThread: (id: string, channel: string | null) => void; onSettings: () => void;
}) {
  const { projects, counts } = model;
  const figure = (value: number) => fresh ? value : '—';
  const count = (key: TaskFilter, dot = '') => <button key={key} type="button" aria-pressed={filter === key} data-status={key} onClick={() => onFilter(key)}>
    <span>{dot && <i className="peer-nav-dot" data-state={dot} aria-hidden="true"/>}{FILTER_LABEL[key]}</span><b>{figure(counts[key])}</b></button>;
  return <nav id="peer-workspace-sidebar" className="peer-tasks" data-mobile-open={open || undefined} aria-label="项目与任务">
    <div className="peer-entries">
      <button type="button" className="peer-entry" disabled={!canCreate} title={canCreate ? undefined : '先关联一个项目'} onClick={onCreate}><Plus size={16} aria-hidden="true"/><span>交办一件事</span></button>
      <label className="peer-entry peer-search"><Search size={16} aria-hidden="true"/>
        <input ref={searchBox} type="search" aria-label="搜索任务" placeholder="搜索" value={query} onChange={e => onQuery(e.target.value)}/>
        {!query && <kbd>⌘K</kbd>}</label>
      <button type="button" className="peer-entry" aria-current={filter === 'attention' ? 'page' : undefined} onClick={() => onFilter('attention')}>
        <Inbox size={16} aria-hidden="true"/><span>{FILTER_LABEL.attention}</span>{fresh && counts.attention > 0 && <b className="peer-count">{counts.attention}</b>}</button>
    </div>
    <section className="peer-workspace-overview" aria-label="工作区任务概览">
      <div><b>{figure(model.open)} 个未完成</b><button type="button" className="peer-plain" aria-current={filter === 'all' ? 'page' : undefined} onClick={() => onFilter('all')}>全部任务</button></div>
      <div className="peer-workspace-counters">{count('attention', 'wait')}{count('active', 'run')}{count('follow', 'stop')}</div>
      <div className="peer-workspace-rest">{count('rest')}{count('history')}</div>
      {notice && <small role="status">{notice}</small>}
    </section>
    <div className="peer-task-list">
      {projectNotice && <p className="peer-muted" role="status">{projectNotice}</p>}
      {!query.trim() && <div className="peer-project-heading"><small>项目</small>
        <button type="button" className="peer-project-action" aria-haspopup="dialog" aria-label="关联已有 repo 目录" title="关联已有 repo 目录" disabled={!canLink} onClick={onLink}><Plus size={15}/></button></div>}
      {projects.map(p => <div className="peer-project" key={p.name}>
        <div className="peer-project-header">
          <button type="button" className="peer-project-row" aria-label={p.title} aria-expanded={p.expanded} onClick={() => onExpand(p.name, !p.expanded)}>
            <em className="peer-letter" style={{ background: p.hue }} aria-hidden="true">{p.letter}</em><span>{p.title}</span>
            {fresh && p.waiting > 0 && <b className="peer-count">{p.waiting}</b>}<ChevronRight size={14} aria-hidden="true"/></button>
          <button type="button" className="peer-project-action" aria-label={`置顶 ${p.title}`} aria-pressed={p.pinned} title={p.pinned ? '取消置顶' : '置顶'} onClick={() => onPin(p.name, !p.pinned)}><Pin size={14}/></button>
          <button type="button" className="peer-project-action" aria-label={`打开 ${p.title} 项目`} title="打开项目" onClick={() => onProject(p.name)}><FolderOpen size={14}/></button>
        </div>
        {p.expanded && <div className="peer-project-threads" role="group" aria-label={`${p.title} 的任务`}>
          {p.threads.map(t => <button type="button" className="peer-thread-tree-row" key={t.id} aria-current={t.current ? 'page' : undefined} aria-label={t.name} aria-description={t.text} title={t.name} onClick={() => onThread(t.id, t.channel)}>
            <i className="peer-nav-dot" data-state={t.state} aria-hidden="true"/><span>{t.name}<small>{t.text}</small></span></button>)}
          {!p.threads.length && <p className="peer-muted">{fresh ? '暂无任务' : '任务暂不可读'}</p>}
        </div>}
      </div>)}
      {model.unmatched && <p className="peer-muted">没有匹配的任务</p>}
      {model.unreadable > 0 && <p className="peer-muted">{model.unreadable} 个任务暂不可读</p>}
    </div>
    <footer className="peer-sidebar-settings" aria-label="设置入口">
      <button type="button" className="peer-sidebar-setting" aria-label="设置" title="设置" onClick={onSettings}><Settings size={16} aria-hidden="true"/></button>
      {workspace}
    </footer>
  </nav>;
}
