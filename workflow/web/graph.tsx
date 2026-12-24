import { Fragment, useLayoutEffect, useRef, useState } from 'react';
import { GATE, type Catalog, type Definition, type Node } from '../src/definition.ts';

type Look = [kind: string, icon: string, type: string];
const LOOK: Record<string, Look> = { 'git.checkout@1': ['tool', '⌘', 'Tool'], 'container.build@1': ['tool', '▣', 'Tool'], 'git.tag@1': ['tool', '#', 'Tool'], 'env.deploy@1': ['tool', '▷', 'Tool'],
  'release.order@1': ['tool', '↗', 'Tool'], 'release.deploy@1': ['tool', '▷', 'Tool'], 'monitor.read@1': ['tool', '⌇', 'Observe'], 'control.gate@1': ['control', '◇', 'Gate'],
  'control.approval@1': ['control', '◷', 'Control'], 'control.confirm@1': ['control', '◉', 'Approval'], 'control.stop@1': ['control', '!', 'Control'], 'agent.task@1': ['agent', '✳', 'Agent'],
  'agent.review@1': ['agent', 'R', 'Agent'], 'tool.check@1': ['tool', '✓', 'Check'], 'tool.merge@1': ['tool', '⇄', 'Tool'], 'tool.report@1': ['tool', '▤', 'Output'] };
const lookOf = (call: string, ops: Catalog): Look => !ops[call] ? ['control', '?', '未知'] : ops[call].workflow ? ['wf', '▣', 'Workflow'] : LOOK[call] ?? ['tool', '•', 'Tool'];

/** Nodes by their longest distance from the entry. */
export function layersOf(d: Definition): Node[][] {
  const most = d.nodes.length, level = new Map([[d.entry, 0]]);
  for (let i = 0; i < most; i++) {
    let changed = false;
    for (const e of d.edges) {
      const from = level.get(e.from);
      if (from !== undefined && Math.min(most, from + 1) > (level.get(e.to) ?? -1)) { level.set(e.to, Math.min(most, from + 1)); changed = true; }
    }
    if (!changed) break;
  }
  const layers: Node[][] = [];
  for (const n of d.nodes) (layers[level.get(n.id) ?? most] ??= []).push(n);
  return layers.filter(Boolean);
}

const detailOf = ({ config: c = {} }: Node, does: string) => String(c.target ? c.target + (c.batch ? ' · ' + c.batch : c.window ? ' · ' + c.window : '') : c.branch ? 'branch: ' + c.branch : c.threshold || does) + (c.enabled === false ? ' · 观察关闭' : '');
type Line = { key: string; d: string; color: string; dashed: boolean; label: string; x: number; y: number };

/** The definition as a picture. It never edits. */
export function Graph({ definition, ops, selected, onSelect }: { definition: Definition; ops: Catalog; selected: string; onSelect: (id: string) => void }) {
  const box = useRef<HTMLDivElement>(null), [size, setSize] = useState({ width: 0, height: 0 }), [lines, setLines] = useState<Line[]>([]);
  useLayoutEffect(() => {
    const graph = box.current!;
    const draw = () => {
      const at = graph.getBoundingClientRect(), pairs = new Map<string, { from: string; to: string; when: string[] }>();
      if (!at.width) return;
      for (const e of definition.edges) { const key = e.from + '|' + e.to, pair = pairs.get(key) ?? { from: e.from, to: e.to, when: [] }; pair.when.push(e.when); pairs.set(key, pair); }
      setSize({ width: at.width, height: at.height });
      setLines([...pairs].flatMap(([key, { from, to, when }]) => {
        const a = graph.querySelector(`[data-node="${CSS.escape(from)}"]`)?.getBoundingClientRect(), b = graph.querySelector(`[data-node="${CSS.escape(to)}"]`)?.getBoundingClientRect();
        if (!a || !b) return [];
        const x1 = a.left + a.width / 2 - at.left, y1 = a.bottom - at.top, x2 = b.left + b.width / 2 - at.left, y2 = b.top - at.top;
        return [{ key, color: when.some(w => w === 'fail' || w === 'unknown') ? '#ba7d7d' : '#97a7c4', dashed: when.includes('fail'), label: when.includes('next') ? '' : when.join('/'), x: (x1 + x2) / 2, y: y1 + 13,
          d: y2 - y1 > 70 ? `M ${x1} ${y1} C ${x1 + 80} ${y1 + 25} ${x2 + 80} ${y2 - 25} ${x2} ${y2}` : `M ${x1} ${y1} C ${x1} ${y1 + 12} ${x2} ${y2 - 12} ${x2} ${y2}` }];
      }));
    };
    draw();
    const watch = new ResizeObserver(draw);
    watch.observe(graph);
    return () => watch.disconnect();
  }, [definition, ops, selected]);
  return <div className="graph" ref={box}>
    <svg className="connections" viewBox={`0 0 ${size.width} ${size.height}`} aria-hidden="true">{lines.map(l => <Fragment key={l.key}><path d={l.d} stroke={l.color} strokeWidth="1.4" fill="none" strokeDasharray={l.dashed ? '4 4' : undefined}/>{l.label && <text x={l.x} y={l.y} fontSize="10" fill={l.color}>{l.label}</text>}</Fragment>)}</svg>
    {layersOf(definition).map((layer, i) => <Fragment key={layer[0]!.id}>
      {i > 0 && <div className="edge"/>}
      <div className={'layer' + (layer.length > 1 ? ' multi' : '')}>{layer.map(n => {
        const [kind, icon, type] = lookOf(n.call, ops), incoming = definition.edges.filter(e => e.to === n.id && e.when !== 'next').map(e => e.when).join(' / ');
        return <button type="button" key={n.id} className={'node' + (n.id === selected ? ' selected' : '')} data-node={n.id} onClick={() => onSelect(n.id)}><span className={'nicon ' + kind}>{icon}</span>
          <span className="nt"><b>{n.title}</b><span>{detailOf(n, ops[n.call]?.does ?? '未绑定 Action')}</span></span><span className={'pill ' + (/fail|unknown/.test(incoming) ? 'red' : 'muted')}>{incoming || type}</span></button>;
      })}</div>
      {layer.some(n => n.call === GATE) && <div className="branchtext">pass → 下一发布阶段 · fail / unknown → 停止</div>}
    </Fragment>)}
  </div>;
}

const list = (o: Record<string, string>) => Object.entries(o).map(([k, t]) => `${k}: ${t}`).join('，') || '无';
export const inputsOf = (call: string, ops: Catalog) => ops[call] ? list(ops[call].in) : '-';
export const outputsOf = (call: string, ops: Catalog) => ops[call] ? list(ops[call].out) : '-';
