import { ListChecks, Workflow } from 'lucide-react';

/** workflow.html draws the same rail as plain markup; keep the two alike. */
export function PrimaryNav() {
  return <nav className="primary-nav" aria-label="主导航">
    <a aria-current="page" aria-label="任务" title="任务"><ListChecks size={18} aria-hidden="true"/></a>
    <a href="./workflow.html" aria-label="Workflow" title="Workflow"><Workflow size={18} aria-hidden="true"/></a>
  </nav>;
}
