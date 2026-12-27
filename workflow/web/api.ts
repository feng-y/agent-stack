import type { BotNote, BotView } from '../../bot/src/view.ts';
import type { Call } from '../../ui/host.ts';
import type { WorkflowBundle } from '../src/bundle.ts';
import type { Catalog, Definition } from '../src/definition.ts';
import type { Run, RunRow, Saved, Scenario } from '../src/types.ts';

export type Reply = { message: string; workflow: Definition | null; errors: string[]; remembered: BotNote[] };
export type Known = { ops: Catalog; ready: string[]; problem?: string };
const definition = (id: string) => 'workflow/definitions/' + encodeURIComponent(id), run = (id: string, thread?: string) => (thread ? 'workflow/threads/' + thread : 'workflow') + '/runs/' + id;

export const workflowApi = (call: Call) => ({
  templates: () => call<Definition[]>('workflow/templates'),
  catalog: () => call<Known>('workflow/catalog'),
  exportVersion: (id: string, version: number) => call<WorkflowBundle>('workflow/bundles/' + encodeURIComponent(id), { version }),
  previewImport: (bundle: WorkflowBundle) => call<{ root: string; digest: string; blockers: string[]; versions: { ref: string; match?: number; builtin: boolean }[]; ops: string[] }>('workflow/import/preview', { bundle }),
  importBundle: (bundle: WorkflowBundle, digest: string) => call<Saved>('workflow/import', { bundle, digest }),
  definitions: () => call<Saved[]>('workflow/definitions'),
  save: (draft: Definition, expect: number) => call<Saved>('workflow/definitions', { definition: draft, expect }),
  publish: (id: string, expect: number) => call<Saved>(definition(id) + '/publish', { expect }),
  remove: (id: string, expect: number) => call<{ removed: true }>(definition(id) + '/remove', { expect }),
  setDefault: (id: string, version: number) => call<Saved>(definition(id) + '/default', { version }),
  runs: () => call<RunRow[]>('workflow/runs'),
  run: (id: string, thread?: string) => call<Run>(run(id, thread)),
  simulate: (draft: Definition, scenarios: Record<string, Scenario>, key: string) => call<Run>('workflow/runs', { definition: draft, mode: 'simulate', scenarios, key }),
  start: (workflow: string, inputs: Record<string, string>, key: string, thread?: string) => call<Run>('workflow/runs', { workflow, mode: 'real', inputs, key, ...(thread ? { correlation: { workflowRoot: thread } } : {}) }),
  act: (id: string, verb: 'decide' | 'cancel' | 'retry' | 'resolve', body: object = {}, thread?: string) => call<Run>(run(id, thread) + '/' + verb, body),
  threadMessages: (threadId: string) => call<{ id: string; question: string; answer: string }[]>('workflow/threads/' + threadId + '/chat'),
  chat: (ask: { threadId?: string; request: string; text: string; draft: Definition | null; history: string[]; choice: string; model: string }) => call<Reply>('workflow/chat', ask),
  /** What the Workflow Bot keeps between Chats. */
  memory: () => call<BotView>('bots/workflow-bot').then(b => b.notes),
  forget: (note: string) => call<BotView>('bots/workflow-bot/forget', { note }).then(b => b.notes),
});
export type WorkflowApi = ReturnType<typeof workflowApi>;
