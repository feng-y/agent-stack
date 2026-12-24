import { Bot, ListChecks, Workflow } from 'lucide-react';

/** workflow.html draws the same rail as plain markup; keep the two alike. */
export function PrimaryNav({ current, onTasks, onBots }: { current: 'tasks' | 'bots'; onTasks: () => void; onBots: () => void }) {
  const go = (act: () => void) => (event: React.MouseEvent) => { if (!event.metaKey && !event.ctrlKey && !event.shiftKey) { event.preventDefault(); act(); } };
  return <nav className="primary-nav" aria-label="主导航">
    <a href="./" aria-current={current === 'tasks' ? 'page' : undefined} aria-label="任务" title="任务" onClick={go(onTasks)}><ListChecks size={18} aria-hidden="true"/></a>
    <a href="./?view=bots" aria-current={current === 'bots' ? 'page' : undefined} aria-label="Bots" title="Bots" onClick={go(onBots)}><Bot size={18} aria-hidden="true"/></a>
    <a href="./workflow.html" aria-label="Workflow" title="Workflow"><Workflow size={18} aria-hidden="true"/></a>
  </nav>;
}
