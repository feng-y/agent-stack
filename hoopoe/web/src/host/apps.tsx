import type { ReactNode } from 'react';
import { Bot, ListChecks, Settings, Workflow } from 'lucide-react';
import { botsApi } from '../../../../bot/web/api.ts';
import type { BotsHost, HostBot } from '../../../../bot/web/bots-page.tsx';
import type { Keep, RuntimeOption } from '../../../../ui/host.ts';
import type { RailEntry } from '../../../../ui/rail.tsx';
import { workflowApi } from '../../../../workflow/web/api.ts';
import type { WorkflowHost } from '../../../../workflow/web/workflow-page.tsx';
import { appsCall, appsPrefix, peers } from '../api/http.ts';
import { Markdown } from '../components/Markdown.tsx';
import type { DraftStore } from '../module/index.ts';
import { DevelopmentBots } from './DevelopmentBots.tsx';

/** How Hoopoe hosts the pages of Bots and Workflow. The pages themselves know nothing of Hoopoe. */
export const RAIL: RailEntry[] = [
  { id: 'peer', label: '任务', icon: ListChecks, href: './' },
  { id: 'bots', label: 'Bots', icon: Bot, href: './?view=bots' },
  { id: 'workflow', label: 'Workflow', icon: Workflow, href: './?view=workflow' },
  { id: 'settings', label: '设置', icon: Settings, href: './?machine=local&settings=workspace', last: true },
];
const AGENT: Record<string, string> = { 'native:claude-code': 'claude', 'native:codex': 'codex' };
const own = (machine: string, key: string) => key === 'side-width' ? key : machine + '/' + key;
/** What a page keeps belongs to one workspace; how wide the person likes the side column does not. */
const keepOf = (keep: DraftStore, machine: string): Keep => machine === 'local' ? keep : { get: key => keep.get(own(machine, key)), set: (key, value) => keep.set(own(machine, key), value) };
const runtimes = (machine: string) => async (signal: AbortSignal): Promise<RuntimeOption[]> => (await peers.choices(machine, signal)).choices.flatMap(c => AGENT[c.id] ? [{ id: c.id, agent: AGENT[c.id]!, name: c.name, ready: c.ready, models: c.models }] : []);

export const botsHost = (machine: string, top: ReactNode, keep: DraftStore, openWorkflow: () => void, openRuntimes: () => void): BotsHost => ({ top, api: botsApi(appsCall(machine)), keep: keepOf(keep, machine), runtimes: runtimes(machine), message: text => <Markdown text={text}/>,
  homes: { 'workflow-bot': { label: 'Workflow', href: './?view=workflow&machine=' + encodeURIComponent(machine), open: openWorkflow } },
  configure: { label: '模型与默认执行', href: './?machine=' + encodeURIComponent(machine) + '&settings=execution', open: openRuntimes } });
export const workflowHost = (machine: string, top: ReactNode, keep: DraftStore): WorkflowHost => ({ top, api: workflowApi(appsCall(machine)), keep: keepOf(keep, machine), runtimes: runtimes(machine), apiPrefix: appsPrefix(machine) + 'workflow/' });

/** Hoopoe's own Bot, configured with its Tasks. */
export const developmentBot = (machine: string, onRuntimeSettings: () => void): HostBot => ({ id: 'development', name: '开发 Bot', job: 'Hoopoe 的开发任务由它执行', face: { c: 4, s: 0, e: 0, w: 3, r: 0 }, page:
  <div data-chief-time="" className="ct-root peer-root peer-v3 peer-apple hosted-settings"><div className="peer-settings-v4"><DevelopmentBots key={machine} machine={machine} onRuntimeSettings={onRuntimeSettings}/></div></div> });
