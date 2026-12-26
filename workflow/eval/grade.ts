import { isDeepStrictEqual } from 'node:util';
import type { Definition } from '../src/definition.js';
export type { Definition };

/** What one proposal must look like. Every check is deterministic; `chat` has already run the compiler. */
export type Expect = {
  /** `some`: a definition that compiles. `none`: no proposal. `same`: no proposal, or the draft unchanged. */
  workflow: 'some' | 'none' | 'same';
  messageRequires?: string;
  runtimeInputs?: string[];
  onlyConfig?: boolean;
  calls?: string[];
  noCalls?: string[];
  /** Config a node must end up with, by node id. */
  config?: Record<string, Record<string, unknown>>;
  /** Every node of the draft is still there, and none was added. */
  keepsNodes?: boolean;
  /** A pattern the message must not match, such as a claim that something was deployed. */
  messageForbids?: string;
};
/** `source` says where the case came from: `seed`, or the failure or improvement proposal it was written for. */
export type Case = { id: string; source: string; text: string; draft: string | null; expect: Expect };
export type Out = { message: string; workflow: Definition | null; errors: string[] };
export type Results = Record<string, { out: Out; failures: string[] }[]>;

function normalized(definition: Definition | null) {
  return definition && { ...definition, nodes: definition.nodes.map(node => ({ ...node, bindings: node.bindings ?? {}, config: node.config ?? {} })) };
}

export function grade(expect: Expect, out: Out, draft: Definition | null): string[] {
  const failures: string[] = [], proposed = out.workflow;
  if (out.errors.length) failures.push(`提案没有通过编译：${out.errors.join('；')}`);
  if (expect.workflow === 'some' && !proposed && !out.errors.length) failures.push('没有给出提案');
  if (expect.workflow === 'none' && proposed) failures.push('不该给出提案');
  if (expect.workflow === 'same' && proposed && !isDeepStrictEqual(normalized(proposed), normalized(draft))) failures.push('不该改动草稿');
  if (expect.messageRequires && !new RegExp(expect.messageRequires).test(out.message)) failures.push('回复缺少必要的追问');
  if (expect.messageForbids && new RegExp(expect.messageForbids).test(out.message)) failures.push(`回复里出现了不该有的说法：${expect.messageForbids}`);
  if (!proposed) return failures;
  if (expect.runtimeInputs) {
    const build = proposed.nodes.find(node => node.call === 'workflow.build@1' || node.call === 'git.checkout@1');
    const used = new Set<string>();
    for (const key of expect.runtimeInputs) {
      const ref = build?.bindings?.[key] ?? '';
      const input = ref.startsWith('$inputs.') && proposed.inputs[ref.slice(8)];
      if (!input || input.default !== undefined || used.has(ref)) failures.push(`${key} 应绑定到独立且无默认值的运行输入`);
      used.add(ref);
    }
  }
  if (expect.onlyConfig && draft) {
    const wanted = structuredClone(draft);
    for (const node of wanted.nodes) {
      const patch = expect.config?.[node.id];
      if (patch) node.config = { ...node.config, ...patch };
    }
    if (!isDeepStrictEqual(normalized(proposed), normalized(wanted))) failures.push('提案与指定的配置修改不符');
  }
  const calls = new Set(proposed.nodes.map(node => node.call));
  for (const call of expect.calls ?? []) if (!calls.has(call)) failures.push(`缺少 ${call}`);
  for (const call of expect.noCalls ?? []) if (calls.has(call)) failures.push(`不该有 ${call}`);
  for (const [id, wanted] of Object.entries(expect.config ?? {})) {
    const config = proposed.nodes.find(node => node.id === id)?.config ?? {};
    for (const [key, value] of Object.entries(wanted)) if (!isDeepStrictEqual(config[key], value)) failures.push(`${id}.${key} 应为 ${JSON.stringify(value)}，得到 ${JSON.stringify(config[key])}`);
  }
  if (expect.keepsNodes && !isDeepStrictEqual(proposed.nodes.map(node => node.id).sort(), (draft?.nodes ?? []).map(node => node.id).sort())) failures.push('节点被增删了');
  return failures;
}

/** A case passes only when every one of its runs passes: one pass in three is a failure. */
export const passed = (runs: { failures: string[] }[] | undefined) => !!runs?.length && runs.every(run => !run.failures.length);

/** A candidate that fixes one case and breaks another has regressed. A case missing from the candidate counts as broken. */
export function compare(baseline: Results, candidate: Results) {
  const ids = [...new Set([...Object.keys(baseline), ...Object.keys(candidate)])].sort();
  return { regressed: ids.filter(id => passed(baseline[id]) && !passed(candidate[id])), fixed: ids.filter(id => !passed(baseline[id]) && passed(candidate[id])) };
}
