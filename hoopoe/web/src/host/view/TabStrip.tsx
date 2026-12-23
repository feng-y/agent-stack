import { Plus, X } from 'lucide-react';

export interface ThreadTab { id: string; name: string; current: boolean }

export function TabStrip({ tabs, page, onOpen, onClose, onNew }: {
  tabs: ThreadTab[]; page: string | null; onOpen: (id: string) => void; onClose: (id: string) => void; onNew: (() => void) | null;
}) {
  return <nav className="peer-tabs" aria-label="打开的任务">
    {tabs.map(t => <div className="peer-tab" key={t.id} data-current={t.current || undefined}>
      <button type="button" aria-current={t.current ? 'page' : undefined} aria-label={`切换到 ${t.name}`} title={t.name} onClick={() => onOpen(t.id)}>{t.name}</button>
      <button type="button" className="peer-tab-close" aria-label={`关闭标签 ${t.name}`} onClick={() => onClose(t.id)}><X size={14} aria-hidden="true"/></button>
    </div>)}
    {page && <div className="peer-tab" data-current=""><span aria-current="page">{page}</span></div>}
    {onNew && <button type="button" className="peer-ctl peer-panel-toggle" aria-label="新任务" title="新任务" onClick={onNew}><Plus size={16} aria-hidden="true"/></button>}
  </nav>;
}
