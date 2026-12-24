import { useEffect, useState, type KeyboardEvent, type PointerEvent } from 'react';
import type { Keep } from './host.ts';

const KEY = 'side-width', usual = () => innerWidth >= 2000 ? 320 : 264, clamp = (n: number) => Math.round(Math.min(440, Math.max(200, n)));
const show = (width: number) => document.documentElement.style.setProperty('--side-width', width + 'px');

/** The edge of a page's side column. Every page shares one width; dragging, the arrow keys or a double click changes it. */
export function SideHandle({ keep }: { keep: Keep }) {
  const [width, setWidth] = useState(() => clamp(Number(keep.get(KEY)) || usual())), [from, setFrom] = useState<{ x: number; width: number } | null>(null);
  useEffect(() => show(width), [width]);
  const set = (next: number, done = true) => { const to = clamp(next); setWidth(to); if (done) keep.set(KEY, String(to)); };
  const move = (e: PointerEvent) => { if (from) set(from.width + e.clientX - from.x, false); }, end = () => { if (from) { setFrom(null); keep.set(KEY, String(width)); } };
  const press = (e: KeyboardEvent) => { const by = { ArrowLeft: -16, ArrowRight: 16 }[e.key]; if (by) { e.preventDefault(); set(width + by); } };
  return <div className="side-handle" role="separator" tabIndex={0} aria-orientation="vertical" aria-label="调整侧栏宽度" title="拖动调整宽度，双击恢复" aria-valuemin={200} aria-valuemax={440} aria-valuenow={width} data-on={from ? '' : undefined}
    onPointerDown={e => { e.currentTarget.setPointerCapture(e.pointerId); e.preventDefault(); setFrom({ x: e.clientX, width }); }} onPointerMove={move} onPointerUp={end} onPointerCancel={end} onKeyDown={press} onDoubleClick={() => set(usual())}/>;
}
