import type { ChannelDto, RuntimeDto, RuntimeBindingDto, RuntimeChoicesDto } from './types.ts';
import type { Call } from '../../../../ui/host.ts';
import { ChiefApiError } from './error.ts';
import type { AgentDetailDto, AnswerDecisionInput, ApiErrorCode, ArtifactReadDto, ChiefApi, GoalActionInput, PostMessageInput, PostMessageResult, StateDto, CreatedThread, StateQuery, ThreadSummary } from './types.ts';

/** Whether this browser is signed in, as the last answer said. Every request passes here, so no page has to ask by itself. */
export const signIn = (() => {
  let value = true;
  const listeners = new Set<() => void>();
  return { get: () => value, set(next: boolean) { if (next !== value) { value = next; listeners.forEach(f => f()); } },
    subscribe: (f: () => void) => { listeners.add(f); return () => { listeners.delete(f); }; } };
})();

const STATUS: Record<number, ApiErrorCode> = {
  400: 'invalid', 401: 'unauthenticated', 403: 'forbidden', 404: 'not_found', 409: 'conflict', 503: 'unavailable',
};

// A read that fails is simply unavailable. A mutation without a definite answer (no response, a 5xx, an unreadable
// body) may have taken effect, so it is unknown; the caller reads back and never replays it on its own.
function client(base: string) {
  async function call<T>(path: string, body?: object, signal?: AbortSignal): Promise<T> {
    const read = body === undefined;
    const indefinite = read ? 'unavailable' : 'unknown';
    let response: Response;
    try {
      response = await fetch(`${base}/${path}`, read
        ? { credentials: 'same-origin', headers: { Accept: 'application/json' }, signal }
        : { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    } catch (error) {
      if (signal?.aborted) throw error;
      throw new ChiefApiError(indefinite, 'no response from the Chief service');
    }
    let payload: unknown;
    try {
      payload = await response.json();
    } catch (error) {
      if (signal?.aborted) throw error;
      throw new ChiefApiError(response.ok ? indefinite : STATUS[response.status] ?? indefinite, `HTTP ${response.status} without a readable body`);
    }
    if (response.ok) {
      if (path !== 'session/open') signIn.set(true);
      return payload as T;
    }
    if (response.status === 401) signIn.set(false);
    const error = (payload as { error?: { code?: unknown; message?: unknown } } | null)?.error;
    const message = error?.message;
    // The native reader distinguishes ended/identity_changed inside 409; keep that precise state.
    const specific = error?.code === 'ended' || error?.code === 'identity_changed' ? error.code : null;
    throw new ChiefApiError(specific ?? STATUS[response.status] ?? indefinite, typeof message === 'string' ? message : `HTTP ${response.status}`);
  }

  return call;
}

export const API_BASE = '/api/chief/v1';
export const openLocalCore = () => client(API_BASE)<{ opened: true }>('session/open', {});
export const requestLogin = (code: string) => client(API_BASE)<{ authenticated: true }>("session/local", { code });

export function goalCatalog(base = API_BASE) {
  const call = client(base);
  return {
    list: (signal?: AbortSignal) => call<ThreadSummary[]>('goals', undefined, signal),
    create: (input: { project: string; title: string }) => call<CreatedThread>('goals', input),
    profile: (name: string) => createHttpApi(`${base}/goals/${encodeURIComponent(name)}`),
  };
}

export function createHttpApi(base: string): ChiefApi {
  const call = client(base);
  const item = (kind: string, id: string) => `${kind}/${encodeURIComponent(id)}`;
  return {
    getState: (query: StateQuery, signal) => {
      const params = new URLSearchParams();
      if (query.todo) params.set('todo', query.todo);
      if (query.thread) params.set('thread', query.thread);
      if (query.limit !== undefined) params.set('limit', String(query.limit));
      if (query.includePatrol !== undefined) params.set('includePatrol', String(query.includePatrol));
      const search = params.toString();
      return call(search ? `state?${search}` : 'state', undefined, signal);
    },
    getMemory: signal => call('memory', undefined, signal),
    getMemoryItem: (id, signal) => call(item('memory', id), undefined, signal),
    getTodo: (id, signal) => call(item('todos', id), undefined, signal),
    postMessage: input => call('messages', input),
    answerDecision: input => call('decisions', input),
    actOnGoal: input => call('goal', input),
    getAgent: (id, signal) => call(item('agents', id), undefined, signal),
    getNative: (id, signal) => call(`${item('agents', id)}/native`, undefined, signal),
    getArtifact: (ref, version, signal) =>
      call(item('artifacts', ref) + (version ? `?version=${encodeURIComponent(version)}` : ''), undefined, signal),
    addArtifact: input => call('artifacts', input),
    startChief: () => call('chief', {}),
  };
}

export interface MachineDto { key: string; label: string; local?: boolean; ssh?: string; node?: string }
export interface SshHostDto { ssh: string; host: string; user?: string }
export type SshProbeDto = { state: 'registered'; key: string; label: string }
  | { state: 'found' | 'local' | 'uninitialized' | 'missing' | 'hostkey' | 'auth' | 'unreachable' | 'unreadable' };
/** `notes`: memory/<topic>.md by path; an older Core does not send them. */
export interface FoundBotDto { name: string; soul: string; memory: string; notes?: Record<string, string>; problem?: string }
export interface DiscoveryDto {
  projects: ChannelDto[];
  magpie: { port: number; modelCount: number } | null;
  /** `problem`: a file that is there but cannot be used. */ bots: FoundBotDto[];
}
export interface TaskOptionsDto {
  pipelines: { id: string; name: string; chiefAccepts?: boolean; stages: { id: string; title: string; acceptance: string }[] }[];
  defaultPipeline: string;
  developmentBot: { id: string; name: string; version: string } | null;
  developmentBotVersions?: { id: string; name: string }[];
}
/** `job` is the Bot's SOUL.md; `files` holds its MEMORY.md and memory/<topic>.md, by path. */
export interface BotDefinitionDto { name: string; job: string; files?: Record<string, string> }
export interface BotTemplateDto {
  slug: string;
  revision: number;
  draft: BotDefinitionDto | null;
  versions: (BotDefinitionDto & { id: string; state: 'published' | 'retired' })[];
}
export type BotTemplateMutation =
  | { action: 'draft'; slug: string; expect: number; definition: BotDefinitionDto }
  | { action: 'publish'; slug: string; expect: number }
  | { action: 'retire'; slug: string; expect: number; version: number };
export type BotField = 'soul' | 'memory' | 'project';
export interface BotTextDto { text: string; version: string }
export interface BotSettingsDto {
  bot: NonNullable<TaskOptionsDto['developmentBot']>;
  defaultSoul: string;
  fields: Partial<Record<BotField, BotTextDto>>;
}
const machineCall = client(API_BASE);
/** The routes of the Bots and Workflow components, for the pages that come with them. */
/** `latest` is null when it could not be read. The rest is the last update of this machine that a page started. */
export interface UpdatesDto { latest: string | null; running: boolean; text: string; failed: boolean }
/** What the Core takes for one role or memory; far more than any Bot should need. */
export const BOT_TEXT_BYTES = 128 * 1024;
/** One request between machines, less what goes around the text. */
export const BOT_FILES_BYTES = 500 * 1024;
export const fitsBot = (text: string) => new TextEncoder().encode(text).length <= BOT_TEXT_BYTES;
const appsPath = (key: string) => key === 'local' ? 'apps/' : `machines/${encodeURIComponent(key)}/apps/`;
export const appsPrefix = (key: string) => `${API_BASE}/${appsPath(key)}`;
export const appsCall = (key: string): Call => (path, body, signal) => machineCall(appsPath(key) + path, body, signal);
const machinePath = (key: string) => `machines/${encodeURIComponent(key)}`;
const peerGoal = (key: string, goal: string) => `${machinePath(key)}/goals/${encodeURIComponent(goal)}`;
const botPath = (key: string, channel: string) =>
  machinePath(key) + (channel ? `/channels/${encodeURIComponent(channel)}` : '') + '/bot-settings';
export type DirectRuntimeRequest = {id:string; turn:string; kind:'approval'|'input'; actionable:boolean; state:string;
  detail?:string;questions?:Array<{prompt:string;secret?:boolean;options?:string[];multi?:boolean}>};
export type DirectQueueItem={id:string;body:string;revision:number};
export type DirectQueueRequest={profile:string;action:'enqueue'|'edit'|'cancel'|'resume';epoch:string;turn:string;revision:string;text:string};
export type DirectRuntimeState = { runtime:'claude'|'codex'; model:string|null; epoch:number; pending:boolean;
  cwd?:string; readOnly?:boolean|null; permissionMode?:'auto'|null;
  requests?:DirectRuntimeRequest[]; stop?:{turn:string;requested:boolean}|null;
  selection?:{runtime:'claude'|'codex'; model:string|null; error:string|null}|null;
  turns?:Array<{id:string;body:string;response:string;state:string;outcome:string|null}>; queue?:DirectQueueItem[];queueBlock?:string|null; pipelineStage?:string|null };
export const peers = {
  list: (signal?: AbortSignal) => machineCall<MachineDto[]>('machines', undefined, signal),
  addWorkspace: (data: {key:string;label:string;ssh:string;node:string;cli:string}) =>
    machineCall<Pick<MachineDto, 'key'|'label'>>('machines', data),
  sshHosts: (signal?: AbortSignal) => machineCall<SshHostDto[]>('machines/ssh-hosts', undefined, signal),
  sshProbe: (ssh: string) => machineCall<SshProbeDto>('machines/ssh-probe', { ssh }),
  renameMachine: (key: string, label: string) => machineCall<{ key: string }>('machines/rename', { key, label }),
  removeMachine: (key: string) => machineCall<{ key: string }>('machines/remove', { key }),
  checkUpdates: () => machineCall<UpdatesDto>('machines/check-update', {}),
  updates: (signal?: AbortSignal) => machineCall<UpdatesDto>('machines/update', undefined, signal),
  /** Another machine answers when it is done; this one only says that it started. */
  updateMachine: (key: string, version: string) => machineCall<{ started: true } | { ok: boolean; text: string; moved?: true }>('machines/update', { key, version }),
  /** Find the Hoopoe that machine runs now. */
  reconnectMachine: (key: string) => machineCall<{ ok: boolean; text: string; moved?: true }>('machines/reconnect', { key }),
  sshAdd: (ssh: string) => machineCall<SshProbeDto>('machines/ssh-add', { ssh }),
  discover: (key: string, signal?: AbortSignal) => machineCall<DiscoveryDto>(`${machinePath(key)}/discover`, undefined, signal),

  status: (key: string, signal?: AbortSignal) => machineCall<{ version: string }>(`${machinePath(key)}/status`, undefined, signal),
  runtimes: (key: string, signal?: AbortSignal) => machineCall<RuntimeDto[]>(`${machinePath(key)}/runtimes`, undefined, signal),
  choices: (key: string, signal?: AbortSignal) => machineCall<RuntimeChoicesDto>(`${machinePath(key)}/runtime-choices`, undefined, signal),
  editMagpie: (key: string, data: {action:'probe'|'save'|'remove'; port:number; expect:number}) =>
    machineCall<{saved:boolean; port:number; modelCount:number}>(`${machinePath(key)}/magpie-config`,data),
  setRuntimeDefault: (key: string, data:{role:'chief'|'development'; choice:string; model:string; expect:string}) =>
    machineCall<RuntimeChoicesDto['defaults']>(`${machinePath(key)}/runtime-default`,data),
  selectRuntime: (key: string, goal: string, data: { profile: string; role: string; choice: string; model: string; effort?: string; expect: string }) =>
    machineCall<RuntimeBindingDto>(`${peerGoal(key,goal)}/runtime-selection`,data),

  directRuntime: (key:string, goal:string, signal?:AbortSignal) =>
    machineCall<DirectRuntimeState>(`${peerGoal(key,goal)}/native-runtime`,undefined,signal),
  skills: (key: string, goal: string, signal?: AbortSignal) =>
    machineCall<{ skills: Array<{ name: string; description: string }>; prefix: '$' | '/' | '/skill:' }>(`${peerGoal(key, goal)}/skills`, undefined, signal),
  selectDirectRuntime: (key:string, goal:string, data:{profile:string;runtime:'claude'|'codex';model:string;epoch:string;expectModel:string}) =>
    machineCall<DirectRuntimeState>(`${peerGoal(key,goal)}/native-runtime`,data),
  directMessage: (key:string, goal:string, data:{profile:string;epoch:string;turn:string;text:string}) =>
    machineCall<{admitted:boolean}>(`${peerGoal(key,goal)}/native-runtime-message`,data),
  answerDirectRuntime: (key:string,goal:string,data:{profile:string;request:string;kind:'allow'|'deny'|'input';answers:string}) =>
    machineCall<{admitted:boolean}>(`${peerGoal(key,goal)}/native-runtime-answer`,data),
  interruptDirectRuntime: (key:string,goal:string,data:{profile:string;epoch:string;turn:string}) =>
    machineCall<{admitted:boolean}>(`${peerGoal(key,goal)}/native-runtime-interrupt`,data),
  directQueue: (key:string, goal:string, data:DirectQueueRequest) =>
    machineCall<{id:string;revision:number;state:string}>(`${peerGoal(key,goal)}/native-runtime-queue`,data),
  channels: (key: string, signal?: AbortSignal) => machineCall<ChannelDto[]>(`${machinePath(key)}/channels`, undefined, signal),
  taskOptions: (key: string, signal?: AbortSignal) => machineCall<TaskOptionsDto>(`${machinePath(key)}/task-options`, undefined, signal),
  linkChannel: (key: string, data: ChannelDto, expected?: ChannelDto) => machineCall<ChannelDto>(`${machinePath(key)}/channels`,
    expected ? { ...data, expectRepo: expected.repo, expectWorktreeRoot: expected.worktreeRoot } : data),
  /** The link goes; the directories and the Tasks stay. */
  unlinkChannel: (key: string, { name, repo }: ChannelDto) => machineCall<{ removed: string }>(`${machinePath(key)}/channels/remove`, { name, repo }),
  provider: (key: string, data: { action:string; expect?:string; admin?:string; name: string; url: string; protocol: string; token: string; models: string }) =>
    machineCall<{saved?:string;removed?:string;models?:string[];protocols?:string[];tested?:string}>(`${machinePath(key)}/providers`, data),
  removeRuntime: (key: string, ref: string) => machineCall<{ removed: string }>(`${machinePath(key)}/runtimes/remove`, { ref }),
  pipelineTemplates: (key: string, signal?: AbortSignal) =>
    machineCall<{templates:PipelineTemplateEntry[]}>(`${machinePath(key)}/pipeline-templates`, undefined, signal),
  writePipelineTemplate: (key: string, request: PipelineTemplateWrite) =>
    machineCall<PipelineTemplateEntry>(`${machinePath(key)}/pipeline-templates`, request),
  setPipelineDefault: (key: string, template: string, expect: string) =>
    machineCall<{ defaultPipeline: string }>(`${machinePath(key)}/pipeline-default`, { template, expect }),
  botTemplates: (key: string, signal?: AbortSignal) =>
    machineCall<{templates:BotTemplateDto[]}>(`${machinePath(key)}/bot-templates`, undefined, signal),
  mutateBotTemplate: (key: string, request: BotTemplateMutation) =>
    machineCall<BotTemplateDto>(`${machinePath(key)}/bot-templates`, request),
  botSettings: (key: string, channel: string, signal?: AbortSignal) =>
    machineCall<BotSettingsDto>(botPath(key, channel), undefined, signal),
  saveBotSetting: (key: string, channel: string, field: BotField, text: string, expect: string) =>
    machineCall<BotTextDto>(botPath(key, channel), { field, text, expect }),
  createTask: (key: string, data: {requestId:string;title:string;project:string;goal:string;acceptance:string;pipeline:string;scope:string;channel:string;bot?:string}) =>
    machineCall<{thread:string; title:string; started:false}>(`${machinePath(key)}/tasks`,data),
  startTask: (key: string, goal: string, profile: string) =>
    machineCall<{state:string;reason?:string}>(`${peerGoal(key,goal)}/start-chief`,{profile}),
  goals: (key: string, signal?: AbortSignal) => machineCall<ThreadSummary[]>(`${machinePath(key)}/goals`, undefined, signal),
  state: (key: string, goal: string, signal?: AbortSignal) => machineCall<StateDto>(`${peerGoal(key, goal)}/state`, undefined, signal),
  agent: (key: string, goal: string, id: string, signal?: AbortSignal) => machineCall<AgentDetailDto>(`${peerGoal(key, goal)}/agents/${encodeURIComponent(id)}`, undefined, signal),
  artifact: (key: string, goal: string, profile: string, id: string, version: string, signal?: AbortSignal) =>
    machineCall<ArtifactReadDto>(`${peerGoal(key, goal)}/artifacts/${[id, version, profile].map(encodeURIComponent).join('/')}`, undefined, signal),
  answer: (key: string, goal: string, profile: string, input: AnswerDecisionInput) =>
    machineCall(`${peerGoal(key, goal)}/decisions`, { ...input, profile }),
  actOnGoal: (key: string, goal: string, profile: string, input: GoalActionInput) =>
    machineCall(`${peerGoal(key, goal)}/goal`, { ...input, profile }),
  async message(key: string, goal: string, profile: string, { recipient, messageId, ...input }: PostMessageInput) {
    const ack = await machineCall<PostMessageResult>(`${peerGoal(key, goal)}/messages`, {
      profile, messageId, ...input, ...(recipient === '@task' ? { recipient } : {}),
    });
    if (ack?.messageId !== messageId || typeof ack.state !== 'string') throw new ChiefApiError('unknown', 'no matching remote receipt');
    return ack;
  },
};

export type PipelineStageDefinition = {id:string;title:string;acceptance:string};
export type PipelineDefinition = {name:string;stages:PipelineStageDefinition[];chiefAccepts?:boolean};
export type PipelineTemplateEntry = {slug:string;revision:number;draft:PipelineDefinition|null;
  versions:(PipelineDefinition & {id:string;state:'published'|'retired'})[]};
export type PipelineTemplateWrite = {slug:string;expect:number} & (
  {action:'draft';definition:PipelineDefinition} | {action:'publish'} | {action:'discard'} | {action:'retire';version:number}
);
