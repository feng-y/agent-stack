import type { RefObject } from 'react';
import { ArrowUpRight, MessagesSquare, Folder, FolderOpen, Inbox, ListTodo, Pin, Plus, Search } from 'lucide-react';
import type { SidebarModel, TaskFilter } from '../model/sidebar.ts';

export function Sidebar({ onChief, model, open, fresh, notice, projectNotice, filter, query, searchBox, canLink, canCreate, onQuery, onFilter, onCreate, onLink, onExpand, onAll, onPin, onProject, onThread }: {
  onChief: () => void; model: SidebarModel; open: boolean; fresh: boolean; notice: string; projectNotice: string; filter: TaskFilter | null; query: string;
  searchBox: RefObject<HTMLInputElement | null>; canLink: boolean; canCreate: boolean;
  onQuery: (value: string) => void; onFilter: (filter: TaskFilter) => void; onCreate: () => void; onLink: () => void;
  onExpand: (project: string, expanded: boolean) => void; onAll: (project: string) => void; onPin: (project: string, pinned: boolean) => void;
  onProject: (project: string) => void; onThread: (id: string, channel: string | null) => void;
}) {
  const { projects, attention } = model;
  return <nav id="peer-workspace-sidebar" className="peer-tasks" data-mobile-open={open || undefined} aria-label="项目与任务">
    <div className="peer-entries">
      <button type="button" className="peer-entry" onClick={onChief}><MessagesSquare size={16} aria-hidden="true"/><span>找总管</span></button>
      <button type="button" className="peer-entry" disabled={!canCreate} title={canCreate ? undefined : '先关联一个项目'} onClick={onCreate}><Plus size={16} aria-hidden="true"/><span>交办一件事</span></button>
      <label className="peer-entry peer-search"><Search size={16} aria-hidden="true"/>
        <input ref={searchBox} type="search" aria-label="搜索任务" placeholder="搜索" value={query} onChange={e => onQuery(e.target.value)}/>
        {!query && <kbd>⌘K</kbd>}</label>
      <button type="button" className="peer-entry" aria-current={filter === 'attention' ? 'page' : undefined} onClick={() => onFilter('attention')}>
        <Inbox size={16} aria-hidden="true"/><span>待我处理</span>{fresh && attention > 0 && <b className="peer-count">{attention}</b>}</button>
      <button type="button" className="peer-entry" aria-current={filter && filter !== 'attention' ? 'page' : undefined} onClick={() => onFilter('all')}>
        <ListTodo size={16} aria-hidden="true"/><span>全部任务</span></button>
      {notice && <small role="status">{notice}</small>}
    </div>
    <div className="peer-task-list">
      {projectNotice && <p className="peer-muted" role="status">{projectNotice}</p>}
      {!query.trim() && <div className="peer-project-heading"><small>项目</small>
        <button type="button" className="peer-project-action" aria-haspopup="dialog" aria-label="关联已有 repo 目录" title="关联已有 repo 目录" disabled={!canLink} onClick={onLink}><Plus size={16}/></button></div>}
      {projects.map(p => {
        const unfolded = p.expanded && p.threads.length > 0;
        const Icon = unfolded ? FolderOpen : Folder;
        return <div className="peer-project" key={p.name}>
          <div className="peer-project-header">
            {/* A project without Threads has nothing to unfold: its name opens the project. */}
            <button type="button" className="peer-project-row" aria-label={p.title} aria-expanded={p.threads.length ? unfolded : undefined}
              onClick={() => p.threads.length ? onExpand(p.name, !p.expanded) : onProject(p.name)}>
              <Icon size={16} aria-hidden="true"/><span>{p.title}</span>{fresh && p.waiting > 0 && !unfolded && <b className="peer-count">{p.waiting}</b>}</button>
            <button type="button" className="peer-project-action" aria-label={`置顶 ${p.title}`} aria-pressed={p.pinned} title={p.pinned ? '取消置顶' : '置顶'} onClick={() => onPin(p.name, !p.pinned)}><Pin size={14}/></button>
            <button type="button" className="peer-project-action" aria-label={`打开 ${p.title} 项目`} title="打开项目" onClick={() => onProject(p.name)}><ArrowUpRight size={16}/></button>
          </div>
          {unfolded && <div className="peer-project-threads" role="group" aria-label={`${p.title} 的任务`}>
            {p.threads.map(t => <button type="button" className="peer-thread-tree-row" key={t.id} aria-current={t.current ? 'page' : undefined} aria-label={t.name} aria-description={t.text} title={`${t.name}\n${t.text}`} onClick={() => onThread(t.id, t.channel)}>
              <span>{t.name}</span>{['wait', 'stop', 'run'].includes(t.state) && <i className="peer-nav-dot" data-state={t.state} aria-hidden="true"/>}</button>)}
            {p.hidden > 0 && <button type="button" className="peer-thread-tree-row peer-thread-more" onClick={() => onAll(p.name)}>展开其余 {p.hidden} 个</button>}
          </div>}
        </div>;
      })}
      {model.unmatched && <p className="peer-muted">没有匹配的任务</p>}
      {model.unreadable > 0 && <p className="peer-muted">{model.unreadable} 个任务暂不可读</p>}
    </div>
  </nav>;
}
