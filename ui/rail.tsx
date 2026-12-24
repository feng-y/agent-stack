import type { LucideIcon } from 'lucide-react';
import { plainClick } from './host.ts';
import './rail.css';

/** `last`: at the foot of the rail, apart from the applications. */
export type RailEntry = { id: string; label: string; icon: LucideIcon; href: string; last?: boolean };

/** The first-level entries. It stays while the application beside it changes. */
export function Rail({ entries, current, onOpen }: { entries: RailEntry[]; current: string; onOpen: (id: string) => void }) {
  return <nav className="primary-nav" aria-label="主导航">{entries.map(({ id, label, icon: Icon, href, last }) =>
    <a key={id} href={href} data-last={last} aria-current={current === id ? 'page' : undefined} aria-label={label} title={label} onClick={plainClick(() => { if (current !== id) onOpen(id); })}><Icon size={18} aria-hidden="true"/></a>)}</nav>;
}
