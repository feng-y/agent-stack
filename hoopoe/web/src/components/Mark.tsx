import { Check, Circle, CircleDot, Minus, X } from 'lucide-react';

const SOLID = { ok: Check, no: X, stop: X, check: Minus };
const OPEN = { run: CircleDot, todo: Circle };
export type MarkKind = keyof typeof SOLID | keyof typeof OPEN;

/** One sign per result, the same in tables, criteria and stages. */
export function Mark({ kind, label }: { kind: MarkKind; label?: string }) {
  const solid = kind in SOLID, Icon = { ...SOLID, ...OPEN }[kind];
  return <i className="ct-mark" data-kind={kind} {...(label ? { role: 'img', 'aria-label': label } : { 'aria-hidden': true })}><Icon size={solid ? 11 : 16} strokeWidth={solid ? 3 : 2}/></i>;
}
