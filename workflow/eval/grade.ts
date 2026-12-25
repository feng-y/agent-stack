import { isDeepStrictEqual } from 'node:util';

/** What one proposal must look like. Every check is deterministic; `chat` has already run the compiler. */
export type Expect = {
  /** `some`: a definition that compiles. `none`: no proposal. `same`: no proposal, or the draft unchanged. */
  workflow: 'some' | 'none' | 'same';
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
type Node = { id: string; call: string; config?: Record<string, unknown> };
export type Definition = { nodes: Node[] };
export type Out = { message: string; workflow: Definition | null; errors: string[] };
export type Results = Record<string, { out: Out; failures: string[] }[]>;

export function grade(expect: Expect, out: Out, draft: Definition | null): string[] {
  const failures: string[] = [], proposed = out.workflow;
  if (out.errors.length) failures.push(`提案没有通过编译：${out.errors.join('；')}`);
  if (expect.workflow === 'some' && !proposed && !out.errors.length) failures.push('没有给出提案');
  if (expect.workflow === 'none' && proposed) failures.push('不该给出提案');
  if (expect.workflow === 'same' && proposed && !isDeepStrictEqual(proposed, draft)) failures.push('不该改动草稿');
  if (expect.messageForbids && new RegExp(expect.messageForbids).test(out.message)) failures.push(`回复里出现了不该有的说法：${expect.messageForbids}`);
  if (!proposed) return failures;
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
