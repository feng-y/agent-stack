import { Bot, ListChecks, Settings, Workflow } from 'lucide-react';
import { botsApi } from '../../../../bot/web/api.ts';
import type { BotsHost, HostBot } from '../../../../bot/web/bots-page.tsx';
import type { RuntimeOption } from '../../../../ui/host.ts';
import type { RailEntry } from '../../../../ui/rail.tsx';
import { workflowApi } from '../../../../workflow/web/api.ts';
import type { WorkflowHost } from '../../../../workflow/web/workflow-page.tsx';
import { APPS, appsCall, peers } from '../api/http.ts';
import { Markdown } from '../components/Markdown.tsx';
import type { DraftStore } from '../module/index.ts';
import { BotSettings } from './WorkspaceTemplates.tsx';

/** How Hoopoe hosts the pages of Bots and Workflow. The pages themselves know nothing of Hoopoe. */
export const RAIL: RailEntry[] = [
  { id: 'peer', label: '任务', icon: ListChecks, href: './' },
  { id: 'bots', label: 'Bots', icon: Bot, href: './?view=bots' },
  { id: 'workflow', label: 'Workflow', icon: Workflow, href: './?view=workflow' },
  { id: 'settings', label: '设置', icon: Settings, href: './?machine=local&settings=workspace', last: true },
];
const AGENT: Record<string, string> = { 'native:claude-code': 'claude', 'native:codex': 'codex' };
const runtimes = async (signal: AbortSignal): Promise<RuntimeOption[]> => (await peers.choices('local', signal)).choices.flatMap(c => AGENT[c.id] ? [{ id: c.id, agent: AGENT[c.id]!, name: c.name, ready: c.ready, models: c.models }] : []);

export const botsHost = (keep: DraftStore, openWorkflow: () => void, openRuntimes: () => void): BotsHost => ({ api: botsApi(appsCall), keep, runtimes, message: text => <Markdown text={text}/>,
  homes: { 'workflow-bot': { label: 'Workflow', href: './?view=workflow', open: openWorkflow } },
  configure: { label: '模型与默认执行', href: './?machine=local&settings=execution', open: openRuntimes } });
export const workflowHost = (keep: DraftStore): WorkflowHost => ({ api: workflowApi(appsCall), keep, runtimes, apiPrefix: APPS + 'workflow/' });

/** Hoopoe's own Bot, configured with its Tasks. */
export const developmentBot = (onRuntimeSettings: () => void): HostBot => ({ id: 'development', name: '开发 Bot', job: 'Hoopoe 的开发任务由它执行', face: { c: 4, s: 0, e: 0, w: 3, r: 0 }, page:
  <div data-chief-time="" className="ct-root peer-root peer-v3 peer-apple hosted-settings"><div className="peer-settings-v4"><BotSettings machine="local" titled={false} onRuntimeSettings={onRuntimeSettings}/></div></div> });
