import type { BotNote, BotView } from '../../bot/src/view.ts';
import type { Call } from '../../ui/host.ts';
import type { Catalog, Definition } from '../src/definition.ts';
import type { Run, RunProposal, RunRow, Saved, Scenario } from '../src/types.ts';

export type Reply = { message: string; workflow: Definition | null; errors: string[]; remembered: BotNote[]; start?: RunProposal };
export type Known = { ops: Catalog; ready: string[]; problem?: string };
const definition = (id: string) => 'workflow/definitions/' + encodeURIComponent(id), run = (id: string) => 'workflow/runs/' + id;

export const workflowApi = (call: Call) => ({
  catalog: () => call<Known>('workflow/catalog'),
  definitions: () => call<Saved[]>('workflow/definitions'),
  save: (draft: Definition, expect: number) => call<Saved>('workflow/definitions', { definition: draft, expect }),
  publish: (id: string, expect: number) => call<Saved>(definition(id) + '/publish', { expect }),
  remove: (id: string, expect: number) => call<{ removed: true }>(definition(id) + '/remove', { expect }),
  setDefault: (id: string, version: number) => call<Saved>(definition(id) + '/default', { version }),
  runs: () => call<RunRow[]>('workflow/runs'),
  run: (id: string) => call<Run>(run(id)),
  simulate: (draft: Definition, scenarios: Record<string, Scenario>, key: string) => call<Run>('workflow/runs', { definition: draft, mode: 'simulate', scenarios, key }),
  start: (workflow: string, inputs: Record<string, string>, key: string, thread?: string, versionHash?: string) => call<Run>('workflow/runs', { workflow, mode: 'real', inputs, key, versionHash, ...(thread ? { correlation: { workflowRoot: thread } } : {}) }),
  act: (id: string, verb: 'decide' | 'cancel' | 'retry' | 'resolve', body: object = {}) => call<Run>(run(id) + '/' + verb, body),
  chat: (ask: { runs?: string[]; request: string; text: string; draft: Definition | null; history: string[]; choice: string; model: string }) => call<Reply>('workflow/chat', ask),
  /** What the Workflow Bot keeps between Chats. */
  memory: () => call<BotView>('bots/workflow-bot').then(b => b.notes),
  forget: (note: string) => call<BotView>('bots/workflow-bot/forget', { note }).then(b => b.notes),
});
export type WorkflowApi = ReturnType<typeof workflowApi>;
