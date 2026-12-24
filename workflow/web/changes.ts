import type { Definition } from '../src/definition.ts';

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/** What differs, one line each, in the words of the graph. Empty only when nothing differs. */
export function changesOf(old: Definition, next: Definition): string[] {
  const was = new Map(old.nodes.map(n => [n.id, n])), now = new Map(next.nodes.map(n => [n.id, n])), out: string[] = [];
  for (const id of new Set([...was.keys(), ...now.keys()])) {
    const a = was.get(id), b = now.get(id);
    if (!a) out.push('新增 ' + b!.title);
    else if (!b) out.push('删除 ' + a.title);
    else if (!same(a, b)) {
      const keys = [...new Set([...Object.keys(a.config ?? {}), ...Object.keys(b.config ?? {})])].filter(k => !same(a.config?.[k], b.config?.[k]));
      out.push(...keys.map(k => `${b.title} · ${k}：${String(a.config?.[k] ?? '无')} → ${String(b.config?.[k] ?? '无')}`));
      if (a.title !== b.title) out.push(`改名 ${a.title} → ${b.title}`);
      if (a.call !== b.call) out.push(`${b.title} · 调用：${a.call} → ${b.call}`);
      if (!same(a.bindings, b.bindings)) out.push(b.title + ' · 输入映射变更');
    }
  }
  for (const k of new Set([...Object.keys(old.inputs), ...Object.keys(next.inputs)])) if (!same(old.inputs[k], next.inputs[k])) out.push(`输入 ${k}：${old.inputs[k]?.default ?? '无'} → ${next.inputs[k]?.default ?? '无'}`);
  if (!same(old.edges, next.edges)) out.push('连接变更');
  if (!same(old.outputs, next.outputs)) out.push('输出变更');
  for (const [k, name] of [['id', 'ID'], ['title', '名称'], ['description', '说明'], ['entry', '入口']] as const) if (old[k] !== next[k]) out.push(`${name}：${old[k]} → ${next[k]}`);
  return out;
}
