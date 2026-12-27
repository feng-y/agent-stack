import { containsMemorySecret } from '@superagent/core';
import { check, contractOf, type Catalog, type Definition } from './definition.js';
import { hash } from './engine.js';

type Entry = { definition: Definition; digest: string };
export type WorkflowBundle = {
  format: 'workflow/v1';
  root: string;
  source: { by: string; publishedAt: number };
  workflows: Record<string, Entry>;
  ops: Catalog;
};

const canonical = (value: unknown): unknown => {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === 'object')
    return Object.fromEntries(Object.entries(value).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0).map(([k, v]) => [k, canonical(v)]));
  return value;
};
export const contentDigest = (value: unknown) => hash(canonical(value));
const has = (object: object, key: string) => Object.hasOwn(object, key);

export function makeBundle(root: string, definition: Definition, children: Record<string, Definition>, catalog: Catalog, source: WorkflowBundle['source']): WorkflowBundle {
  const workflows: WorkflowBundle['workflows'] = {}, ops: Catalog = {}, visiting = new Set<string>();
  const visit = (ref: string, d: Definition): Entry => {
    if (has(workflows, ref)) return workflows[ref]!;
    if (visiting.has(ref)) throw new Error('Workflow 引用形成循环');
    visiting.add(ref);
    const nodes = d.nodes.map(node => {
      if (has(children, node.call)) return { ...node, call: 'workflow:' + visit(node.call, children[node.call]!).digest };
      if (!has(catalog, node.call)) throw new Error('缺少 OP：' + node.call);
      ops[node.call] = catalog[node.call]!;
      return { ...node, call: node.call + ':' + contentDigest(ops[node.call]) };
    });
    visiting.delete(ref);
    return workflows[ref] = { definition: d, digest: contentDigest({ ...d, nodes }) };
  };
  visit(root, definition);
  const bundle = { format: 'workflow/v1' as const, root, source, workflows, ops };
  // Use the Memory secret detector at this export boundary too. Connector bindings are host state.
  if (containsMemorySecret(JSON.stringify(bundle))) throw new Error('Workflow 文件包含凭证');
  return bundle;
}

/** A host policy can review a draft or a Run using the same digest as a published bundle. */
export function workflowDigest(definition: Definition, workflows: Record<string, Definition>, catalog: Catalog): string {
  return makeBundle('draft', definition, workflows, catalog, { by: 'policy', publishedAt: 0 }).workflows.draft!.digest;
}

export function verifyBundle(raw: WorkflowBundle): WorkflowBundle {
  const text = JSON.stringify(raw);
  if (!text || text.length > 600_000 || containsMemorySecret(text) || raw?.format !== 'workflow/v1' ||
      typeof raw.root !== 'string' || !raw.workflows || !raw.ops || !has(raw.workflows, raw.root) ||
      typeof raw.source?.by !== 'string' || !Number.isSafeInteger(raw.source?.publishedAt)) throw new Error('Workflow 文件格式无效');
  const definitions = Object.fromEntries(Object.entries(raw.workflows).map(([ref, entry]) => [ref, entry.definition]));
  const catalog = { ...raw.ops, ...Object.fromEntries(Object.entries(definitions).map(([ref, definition]) => [ref, contractOf(definition)])) };
  for (const [ref, d] of Object.entries(definitions)) {
    if (ref !== 'workflow.build@1' && (!ref.startsWith(d.id + '@v') || !/^\d+$/.test(ref.slice(d.id.length + 2)))) throw new Error('Workflow 版本标识无效');
    const errors = check(d, catalog);
    if (errors.length) throw new Error(errors.join('；'));
  }
  const actual = makeBundle(raw.root, definitions[raw.root]!, definitions, raw.ops, raw.source);
  if (contentDigest(actual) !== contentDigest(raw)) throw new Error('Workflow 文件内容与摘要不一致');
  return actual;
}
