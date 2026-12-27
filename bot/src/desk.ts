import { randomBytes, randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { checkedScope, containsMemorySecret, SuperAgent, type DocumentStore, type Scope, type TransactionContext } from '@superagent/core';
import { CHIEF, CHIEF_DUTY, CHIEF_FACE, CHIEF_HELLO, CHIEF_JOB, CHIEF_ROLE, PROTOCOL } from './chief.js';
import { BotHost } from './host.js';
import { readAnswer } from './answer.js';
import { ClaudeBotRuntime } from './claude.js';
import { CodexBotRuntime } from './codex.js';
import { digest, versionOf, type BotBundle } from './orca.js';
import { BotRuntimeRegistry } from './runtime.js';
import { nextAt, sayWhen, validWhen, validZone } from './schedule.js';
import { cut, gather, readFrom, readSource, type SourceReader } from './sources.js';
import { BOT_TEMPLATES, templateBot } from './templates.js';
import { FACE, newFace, sourceLabel, type BotDraft, type BotEntry, type BotFace, type BotMemoryChange, type BotNote, type BotRoutine, type BotSource, type BotState, type BotSummary, type BotTalk, type BotTask, type BotView } from './view.js';

export { readAnswer };

/** A Runtime the host found on its machine. The desk never looks for one itself. */
export type BotRuntimeChoice = { id: string; agent: 'claude' | 'codex'; program: string; models: string[]; requiresModel?: boolean };
/** A Bot an application defines: its role is code, and it is talked to in that application. */
export type BuiltinBot = { name: string; role: string; job?: string; face?: BotFace };
type Clash = { old: BotNote; text: string; everyone: boolean };
export type BotAnswer = { message: string; remembered: BotNote[]; clashes: Clash[]; value: Record<string, unknown> };
export type DeskOptions = { runtimeOf?: (r: BotRuntimeChoice) => ConstructorParameters<typeof BotHost>[1]; read?: SourceReader; clock?: () => number; pollMs?: number };
/** A refusal the caller can act on. Nothing was changed. */
export class BotRefused extends Error {
  constructor(readonly status: 400 | 404 | 409 | 503, message: string) { super(message); }
}

type Profile = { job: string; face: BotFace; routines: BotRoutine[]; sources: BotSource[]; choice: string; model: string };
type Pending = { request: string; routine?: string; dueAt?: number };
type Talk = { entries: BotEntry[]; pending: Pending[] };
type Here = { runtimes: BotRuntimeChoice[]; zone: string; channels?: string[] };
/** Tasks the person agreed to hand down. `open` waits for the host that owns Tasks; `threads` says whose Task each one is and what was already reported. */
type TaskRequest = BotTask & { material?: string; scope?: 'observe' };
type Handed = { open: Record<string, { bot: string; entry: string; task: TaskRequest }>; threads: Record<string, { bot: string; entry: string; seen: string[] }> };
/** Bots whose files the host keeps, by id here. False: the host no longer offers it, and it comes back with its conversation. */
type Given = Record<string, boolean>;
function cleanTalk(talk: Talk): boolean {
  let cleaned = false;
  for (const entry of talk.entries) {
    if (entry.clash && (containsMemorySecret(entry.clash.text) || containsMemorySecret(entry.clash.old.text))) {
      delete entry.clash;
      cleaned = true;
    }
    if (entry.kept) {
      const kept = entry.kept.filter(note => !containsMemorySecret(note.text));
      if (kept.length === entry.kept.length) continue;
      if (kept.length) entry.kept = kept;
      else delete entry.kept;
      cleaned = true;
    }
  }
  return cleaned;
}

const noTasks = (): Handed => ({ open: {}, threads: {} });

const requestId = /^[a-z0-9][a-z0-9-]{7,63}$/, control = /[\x00-\x1f\x7f]/, LANE = 'bot-routine', OWNER = 'bot-desk', MOST = 300, AT_ONCE = 3, READING = 400_000;
const blank = (): BotDraft => ({ name: '', job: '', duty: '', face: newFace(), routines: [], sources: [], choice: '', model: '' });
const words = (markdown: string) => markdown.replace(/```[\s\S]*?```/g, ' ').replace(/^\s*[-*]\s+/gm, ' ').replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1').replace(/[#*_`>|]+/g, '').replace(/\s+/g, ' ').trim();
const short = (text: string, most: number) => text.length > most ? text.slice(0, most - 1) + '…' : text;
const errorText = (error: unknown) => error instanceof BotRefused ? error.message : 'Bot 没有给出可用的结果。可以重新发送。';

/** What the notes of a given Bot may take of one turn, which has them all: a Bot here has no tools to read a file with. */
const NOTES = 200 * 1024;
/** The first plain sentence under the title of a role. */
const jobOf = (duty: string) => { const lines = duty.split('\n').map(l => l.trim()), title = lines.findIndex(l => /^# /.test(l)); return short((lines.slice(title + 1).find(l => l && !/^[#>*`|-]/.test(l)) ?? lines.find(Boolean) ?? '').replace(/^你(?=负责|是)/, ''), 60); };

/** A proposed Bot travels whole in one turn, so its duty has to leave room there. */
const DUTY = 64 * 1024;

/** The input as JSON, giving up the oldest messages when it is too long. */
export function fitInput(parts: Record<string, unknown>, history: unknown[], most = 32_000): string {
  for (let from = 0; ; from++) {
    const text = JSON.stringify({ ...parts, history: history.slice(from) });
    if (Buffer.byteLength(text) <= most) return text;
    if (from >= history.length) throw new BotRefused(400, '这条消息连同上下文太长');
  }
}

/** Lays `raw` over `base` and says what is wrong with it. What `raw` leaves out stays. */
export function applyChange(base: BotDraft, raw: any): { draft: BotDraft; changed: (keyof BotDraft)[]; errors: string[] } {
  const draft: BotDraft = structuredClone(base), errors: string[] = [], has = (k: string) => raw?.[k] !== undefined;
  const line = (k: 'name' | 'job', most: number, title: string) => { if (!has(k)) return; const v = typeof raw[k] === 'string' ? raw[k].trim() : ''; if (!v || v.length > most || control.test(v)) errors.push(`${title}需要 1 到 ${most} 个字，只能一行`); else draft[k] = v; };
  line('name', 40, '名称'); line('job', 120, '一句话介绍');
  if (has('duty')) { const v = typeof raw.duty === 'string' ? raw.duty.trim() : ''; if (!v || Buffer.byteLength(v) > DUTY) errors.push('职责不能为空，最多 64 KB'); else draft.duty = v; }
  if (has('face')) { const f = raw.face; if (f && (Object.keys(FACE) as (keyof typeof FACE)[]).every(k => Number.isInteger(f[k]) && f[k] >= 0 && f[k] < FACE[k]) && Number.isFinite(f.r) && Math.abs(f.r) < 7) draft.face = { c: f.c, s: f.s, e: f.e, w: f.w, r: f.r }; else errors.push('没有这个样子'); }
  if (has('routines')) {
    const ids = new Set<string>();
    if (!Array.isArray(raw.routines) || raw.routines.length > 12 || !raw.routines.every((r: any) => typeof r?.title === 'string' && r.title.trim() && r.title.length <= 60 && !control.test(r.title) && validWhen(r.when) && typeof r.prompt === 'string' && r.prompt.trim() && r.prompt.length <= 2000)) errors.push('定时最多 12 个，每个需要标题、星期（0-6）、时间（HH:MM）和要做的事');
    else draft.routines = raw.routines.map((r: any): BotRoutine => {
      const old = base.routines.find(o => !ids.has(o.id) && (r.id ? o.id === r.id : o.title === r.title.trim())), id = old?.id ?? 'r' + randomBytes(6).toString('hex');
      ids.add(id);
      return { id, title: r.title.trim(), when: { days: [...r.when.days], at: [...r.when.at] }, prompt: r.prompt.trim(), on: typeof r.on === 'boolean' ? r.on : old?.on ?? true, ...(old?.last ? { last: old.last } : {}) };
    });
  }
  if (has('sources')) { const all = Array.isArray(raw.sources) && raw.sources.length <= 16 ? raw.sources.map(readSource) : [null]; if (all.some((s: BotSource | null) => !s)) errors.push('资料来源最多 16 个，只能是 GitHub 仓库、公开的 https 网页、本机的 .md 文件或目录'); else draft.sources = all as BotSource[]; }
  for (const k of ['choice', 'model'] as const) if (has(k)) { if (typeof raw[k] === 'string' && raw[k].length <= (k === 'model' ? 160 : 100) && !control.test(raw[k])) draft[k] = raw[k]; else errors.push('没有这个运行方式'); }
  if (!draft.name || !draft.job || !draft.duty) errors.push('需要名称、一句话介绍和职责');
  return { draft, errors, changed: (Object.keys(draft) as (keyof BotDraft)[]).filter(k => JSON.stringify(draft[k]) !== JSON.stringify(base[k])) };
}

/** A Task as a Bot proposed it, and what is wrong with it. `channels` are the projects the host can start one in. */
export function readTask(raw: any, channels: string[]): { task?: BotTask; errors: string[] } {
  const text = (v: unknown, most: number) => typeof v === 'string' && v.trim() && Buffer.byteLength(v) <= most ? v.trim() : '';
  const task = { channel: text(raw?.channel, 40), title: text(raw?.title, 200), goal: text(raw?.goal, 2000), acceptance: text(raw?.acceptance, 2000) }, errors: string[] = [];
  if (!channels.includes(task.channel)) errors.push(channels.length ? `项目只能是：${channels.join('、')}` : '这台机器还没有可以派 Task 的项目');
  if (!task.title || control.test(task.title) || !task.goal || !task.acceptance) errors.push('Task 需要一行标题、目标和验收条件');
  return errors.length ? { errors } : { task, errors };
}

/**
 * The Bots of one host as a page needs them. Each Bot has one conversation, kept here, with one turn at a time.
 * A turn that a person or a schedule asks for is first written down, so it goes on after a restart. Each turn is its own
 * work on the BotHost: one with an unknown outcome is reported and never sent again, and it does not block the next.
 * Bots have no tools. What they want changed is a card, and only the person's click changes anything.
 */
export class BotDesk {
  private readonly host: BotHost;
  private readonly agent: SuperAgent;
  private readonly now: () => number;
  private readonly builtins: Record<string, BuiltinBot>;
  private writing: Promise<unknown> = Promise.resolve();
  private readonly active = new Set<string>();
  private readonly doing = new Map<string, string>();
  private readonly waiting: (() => void)[] = [];
  private running = 0;
  private stopped = false;

  constructor(private readonly store: DocumentStore, private readonly directory: string, builtins: Record<string, BuiltinBot> = {}, private readonly options: DeskOptions = {}) {
    this.now = options.clock ?? (() => Date.now());
    this.builtins = { [CHIEF]: { name: '总管', role: CHIEF_ROLE, job: CHIEF_JOB, face: CHIEF_FACE }, ...builtins };
    this.host = this.with();
    this.agent = new SuperAgent({ store, instanceId: randomUUID(), clock: this.now, timerIntervalMs: options.pollMs ?? 5000, runIntervalMs: options.pollMs ?? 5000,
      scopes: async () => (await this.host.listInstalled()).map(b => this.scope(b.id)),
      definition: { instructions: () => '', runtime: () => { throw new Error('a schedule never starts a model by itself'); },
        control: async (scope, event) => { if (event.kind === 'timer.due') await this.due(scope.owner, event.payload as { scheduleId: string; dueAt: number }); return { state: 'handled' }; } } });
  }

  /** Goes on with what was written down before the last stop. */
  async start() {
    this.agent.start();
    await this.renameOldGate();
    for (const { id } of await this.host.listInstalled()) { await this.sync(id); this.wake(id); }
  }
  /** v0.2.0 called the release template 小闸, which is now a built-in Bot. One made then and still as it came takes the template's new name and face. */
  private async renameOldGate() {
    const { id: template, name, face } = BOT_TEMPLATES.find(t => t.id === 'release-readiness')!, id = templateBot(template);
    if (!await this.installed(id)) return;
    const bot = await this.read(id), { c, s, e, w } = bot.face;
    if (bot.name === '小闸' && [c, s, e, w].join() === '5,1,0,3') await this.save(id, { name, face });
  }
  /** Turns in progress are not waited for; the next start reports them as unknown. */
  async stop() { this.stopped = true; await this.agent.stop(); }
  /** One explicit cycle, for tests. */
  async tick() { await this.agent.tick(); await this.agent.drain(); }

  private scope(id: string): Scope { return checkedScope({ module: 'bot', owner: id, workRef: 'routines' }); }
  private with(r?: BotRuntimeChoice, turnMs?: number) {
    if (r && this.options.runtimeOf) return new BotHost(this.store, this.options.runtimeOf(r));
    const work = join(this.directory, 'work');
    return new BotHost(this.store, new BotRuntimeRegistry(!r ? {} : r.agent === 'claude' ? { claude: new ClaudeBotRuntime(work, r.program, turnMs) } : { codex: new CodexBotRuntime(work, r.program, undefined, turnMs) }));
  }
  /** A definition and the work pinned to it are written without another write between them. */
  private alone<T>(work: () => Promise<T>): Promise<T> {
    const next = this.writing.then(work, work);
    this.writing = next.catch(() => {});
    return next;
  }

  // --- what is kept

  private profileOf(id: string, db?: TransactionContext) { return this.store.read<Profile | null>('bot-profile', digest(id), OWNER, () => null, db); }
  private async talkOf(id: string) {
    const { value } = await this.store.read<Talk>('bot-talk', digest(id), OWNER, () => ({ entries: [], pending: [] }));
    const talk = structuredClone(value);
    if (cleanTalk(talk)) await this.editTalk(id, () => {});
    return talk;
  }
  private editTalk(id: string, change: (talk: Talk, db: TransactionContext) => Promise<void> | void): Promise<void> {
    return this.store.transaction(async db => {
      const row = await this.store.readForUpdate<Talk>('bot-talk', digest(id), OWNER, () => ({ entries: [], pending: [] }), db), talk = structuredClone(row.value);
      const cleaned = cleanTalk(talk);
      await change(talk, db);
      talk.entries.splice(0, talk.entries.length - MOST);
      if (JSON.stringify(talk) !== JSON.stringify(row.value)) await this.store.write('bot-talk', digest(id), OWNER, row.revision, talk, db, { clearPrevious: cleaned });
    });
  }
  private entry(from: BotEntry['from'], text: string, more: Partial<BotEntry> = {}): BotEntry { return { id: randomBytes(8).toString('hex'), at: this.now(), from, text, ...more }; }

  private async here() { return (await this.store.read<Here>('bot-desk', 'here', OWNER, () => ({ runtimes: [], zone: Intl.DateTimeFormat().resolvedOptions().timeZone }))).value; }
  /** What the host says about its machine and the person's clock. Schedules follow that clock. */
  async seen(runtimes: BotRuntimeChoice[], zone?: unknown, channels?: unknown) {
    const moved = await this.store.transaction(async db => {
      const row = await this.store.readForUpdate<Here>('bot-desk', 'here', OWNER, () => ({ runtimes: [], zone: Intl.DateTimeFormat().resolvedOptions().timeZone }), db);
      const next = { runtimes, zone: validZone(zone) ? zone : row.value.zone, channels: Array.isArray(channels) && channels.every(c => typeof c === 'string') ? channels.slice(0, 64) : row.value.channels ?? [] };
      if (JSON.stringify(next) !== JSON.stringify(row.value)) await this.store.write('bot-desk', 'here', OWNER, row.revision, next, db);
      return next.zone !== row.value.zone;
    });
    if (moved) for (const { id } of await this.host.listInstalled()) await this.sync(id);
  }

  // --- the Bots

  /** No choice means the first Runtime found. One that is gone is never replaced. */
  choose(runtimes: BotRuntimeChoice[], choice: string, model: string): BotRuntimeChoice {
    const found = choice ? runtimes.find(r => r.id === choice) : runtimes[0];
    if (!found) throw new BotRefused(503, choice ? '所选的执行入口已不可用，请重新选择。' : '这台机器没有可用的 Claude Code 或 Codex。');
    if ((!model && found.requiresModel) || (model && !found.models.includes(model))) throw new BotRefused(503, '所选模型已不可用，请重新选择。');
    return found;
  }
  private builtin(id: string) { return Object.hasOwn(this.builtins, id) ? this.builtins[id] : undefined; }
  private async installed(id: string) { return this.host.installed(id).catch(() => null); }
  private async profile(id: string, duty: string): Promise<Profile> {
    const own = this.builtin(id), seed = parseInt(digest(id).slice(0, 8), 16);
    return (await this.profileOf(id)).value ?? { job: own?.job ?? jobOf(duty), face: own?.face ?? { c: seed % FACE.c, s: (seed >> 4) % FACE.s, e: (seed >> 8) % FACE.e, w: (seed >> 12) % FACE.w, r: 0 }, routines: [], sources: [], choice: '', model: '' };
  }
  private async givenBots(db?: TransactionContext) { return (await this.store.read<Given>('bot-desk', 'given', OWNER, () => ({}), db)).value; }
  /** Chief first, then the person's Bots, then the ones applications bring. */
  private async ids() {
    const others = Object.keys(this.builtins).filter(id => id !== CHIEF), given = await this.givenBots(), made = (await this.host.listInstalled()).map(b => b.id).filter(id => !this.builtin(id) && given[id] !== false);
    return [CHIEF, ...made, ...others];
  }

  private state(id: string, paused: boolean, talk: Talk): BotState {
    const last = talk.entries.at(-1);
    return paused ? 'off' : talk.pending.length ? 'work' : last && (last.ask && !last.ask.done || last.clash && !last.clash.done || id !== CHIEF && last.card?.state === 'open' || last.task?.state === 'open') ? 'need' : '';
  }
  private async dormant() {
    const here = new Set((await this.host.listInstalled()).map(b => b.id));
    return BOT_TEMPLATES.filter(t => !here.has(templateBot(t.id)));
  }
  /** Everyone there is, with the built-in ones that are not in use yet after the chief. */
  async list(): Promise<BotSummary[]> {
    const [chief, ...others] = await this.inUse(), asleep = (await this.dormant()).filter(t => t.main);
    return [chief!, ...asleep.map(({ id, name, job, face }) => ({ id: templateBot(id), name, job, face, agent: '', paused: false, builtin: false, state: 'off' as const, line: job, at: 0, dormant: true as const })), ...others];
  }
  private async inUse(): Promise<BotSummary[]> {
    return Promise.all((await this.ids()).map(async id => {
      const b = await this.read(id), talk = await this.talkOf(id), last = talk.entries.at(-1), state = this.state(id, b.paused, talk);
      const line = state === 'off' ? '已停用' : state === 'work' ? this.doing.get(id) ?? '正在想' : last?.ask && !last.ask.done ? last.ask.question : last?.clash && !last.clash.done ? '两条记忆不一致，以哪个为准？'
        : last ? short(words(last.text) || (last.card ? `${last.card.draft.name}：等你确认` : last.task ? `${last.task.title}：等你确认` : ''), 80) : b.job;
      return { id, name: b.name, job: b.job, face: b.face, agent: b.agent, paused: b.paused, builtin: b.builtin, state, line, at: last?.at ?? 0 };
    }));
  }

  async read(id: string): Promise<BotView> {
    const saved = await this.installed(id), own = this.builtin(id);
    if (!saved && !own) {
      const t = BOT_TEMPLATES.find(x => templateBot(x.id) === id);
      if (!t) throw new BotRefused(404, '没有这个 Bot');
      return { id, ...applyChange(blank(), t).draft, agent: '', paused: false, builtin: !!t.main, editable: false, talks: false, notes: [], dormant: true };
    }
    const notes: BotNote[] = (saved ? await this.host.notes(id) : []).map(({ workRef, ...n }) => ({ ...n, from: workRef === 'page' ? 'page' : 'talk' }));
    const duty = own ? id === CHIEF ? CHIEF_DUTY : own.role : saved!.bundle.files['SOUL.md'] ?? '', profile = await this.profile(id, duty);
    // What runs the chief is said by name, so that the page and the next turn cannot mean different ones.
    if (id === CHIEF && !profile.choice) profile.choice = (await this.here()).runtimes[0]?.id ?? '';
    if (own) return { id, ...profile, name: own.name, duty, agent: '', paused: false, builtin: true, editable: false, talks: id === CHIEF, notes };
    const { bundle } = saved!, { bot, files } = bundle;
    return { id, ...((await this.givenBots())[id] ? { given: true as const } : {}), ...profile, name: bot.name, duty, agent: bot.agent, model: bot.launch?.model ?? '', paused: bot.paused, builtin: false, talks: true, notes,
      // A Bot that came with more than a role is changed where it came from, or the rest would be lost.
      editable: ['claude', 'codex'].includes(bot.agent) && Object.keys(files).every(f => f === 'SOUL.md') && !Object.keys(bot.launch?.options ?? {}).length &&
        !(bundle.skillSnapshot || bundle.mcpBindings?.length || bundle.toolkits?.length || bundle.routes?.length || bundle.profile || bundle.share || bundle.dependencies?.required.length) };
  }

  private bundle(id: string, name: string, role: string, agent: string, model: string, paused = false): BotBundle {
    return { bot: { id, name, folder: id, agent, avatar: null, paused, ...(model ? { launch: { model } } : {}) }, files: { 'SOUL.md': role }, review: [],
      dependencies: { required: [], inactiveAutomations: [] } };
  }

  /** Changes the fields given and leaves the others. `paused` stops the conversation and the schedules. */
  async save(id: string, raw: Record<string, unknown>): Promise<BotView> {
    await this.alone(async () => {
      const bot = await this.awake(id), { draft, changed, errors } = applyChange(bot, raw), paused = typeof raw.paused === 'boolean' ? raw.paused : bot.paused, { runtimes } = await this.here();
      if (errors.length) throw new BotRefused(400, errors.join('；'));
      const touches = (...keys: (keyof BotDraft)[]) => keys.some(k => changed.includes(k));
      if (bot.builtin && (paused || touches('name', 'job', 'duty', 'routines', 'sources'))) throw new BotRefused(400, '内置的 Bot 只能换样子、记忆和运行方式');
      if (touches('choice', 'model')) this.choose(runtimes, draft.choice, draft.model);
      if (!bot.builtin && (touches('name', 'duty', 'choice', 'model') || paused !== bot.paused)) {
        const saved = (await this.installed(id))!;
        if (bot.given && touches('name', 'duty')) throw new BotRefused(400, GIVEN);
        if (!bot.editable && !bot.given && touches('name', 'duty', 'choice', 'model')) throw new BotRefused(400, '这个 Bot 带有其他设置，请在安装它的地方修改');
        const agent = touches('choice') ? this.choose(runtimes, draft.choice, draft.model).agent : bot.agent;
        await this.host.install(bot.editable ? this.bundle(id, draft.name, draft.duty, agent, draft.model, paused) : { ...saved.bundle, bot: bot.given ? { ...this.bundle(id, bot.name, '', agent, draft.model, paused).bot } : { ...saved.bundle.bot, paused } }, saved.version);
      }
      await this.keep(id, draft);
    });
    await this.sync(id);
    return this.read(id);
  }
  private keep(id: string, { job, face, routines, sources, choice, model }: BotDraft) {
    return this.store.transaction(async db => {
      const row = await this.store.readForUpdate<Profile | null>('bot-profile', digest(id), OWNER, () => null, db);
      await this.store.write('bot-profile', digest(id), OWNER, row.revision, { job, face, routines, sources, choice, model }, db);
    });
  }

  /** A Bot whose files the host keeps, as they are now. What it was told, remembers, wakes for and runs on stays through every version. */
  async given(raw: { id?: unknown; name?: unknown; files?: unknown }) {
    const { name, files } = raw as { name: string; files: Record<string, string> }, slug = String(raw.id), id = 'own-' + slug;
    if (!/^[a-z][a-z0-9-]{0,31}$/.test(slug) || typeof name !== 'string' || !name.trim() || !files || typeof files !== 'object' || !Object.values(files).every(f => typeof f === 'string') || !files['SOUL.md']?.trim()) throw new BotRefused(400, '这个 Bot 的文件不完整');
    let left = NOTES;
    const kept = Object.fromEntries(Object.entries(files).sort(([a], [b]) => Number(b === 'MEMORY.md') - Number(a === 'MEMORY.md')).map(([file, text]) => file === 'SOUL.md' || (left -= Buffer.byteLength(text)) >= 0 ? [file, text] : [file, '(This note is too long to be given here. Say so when you would need it.)']));
    await this.alone(async () => {
      const old = await this.installed(id), was = old?.bundle.bot, { runtimes } = await this.here(), here = (await this.givenBots())[id];
      const next: BotBundle = { ...this.bundle(id, name, '', was?.agent ?? runtimes[0]?.agent ?? 'claude', was?.launch?.model ?? '', here === true && was?.paused === true), files: kept };
      if (old?.version !== versionOf(next)) await this.host.install(next, old?.version);
      await this.markGiven({ [id]: true });
    });
    await this.editTalk(id, talk => { if (!talk.entries.length) talk.entries.push(this.entry('bot', `我是${name}。把需求告诉我就行。要动代码的事，我会先提议一个任务，你同意才开工，做完我会告诉你。`, { hello: true })); });
    await this.sync(id);
    return { id };
  }
  /** Every Bot the host offers now. One that is missing goes from the list and stops waking; nothing of it is deleted. */
  async givenAre(slugs: unknown) {
    if (!Array.isArray(slugs)) throw new BotRefused(400, '需要 Bot 的列表');
    const gone = Object.entries(await this.givenBots()).filter(([id, here]) => here && !slugs.includes(id.slice('own-'.length))).map(([id]) => id);
    for (const id of gone) {
      await this.alone(async () => { const { version, bundle } = (await this.installed(id))!; await this.host.install({ ...bundle, bot: { ...bundle.bot, paused: true } }, version); await this.markGiven({ [id]: false }); });
      await this.sync(id);
    }
    return { gone: gone.length };
  }
  private markGiven(change: Given) {
    return this.store.transaction(async db => {
      const row = await this.store.readForUpdate<Given>('bot-desk', 'given', OWNER, () => ({}), db), next = { ...row.value, ...change };
      if (JSON.stringify(next) !== JSON.stringify(row.value)) await this.store.write('bot-desk', 'given', OWNER, row.revision, next, db);
    });
  }

  /** `id` makes repeating the same creation the same Bot. */
  private async create(id: string, draft: BotDraft) {
    const { agent } = this.choose((await this.here()).runtimes, draft.choice, draft.model);
    await this.alone(async () => { if (!await this.installed(id)) await this.host.install(this.bundle(id, draft.name, draft.duty, agent, draft.model)); await this.keep(id, draft); });
    const wakes = draft.routines.filter(r => r.on).map(r => sayWhen(r.when)).join('；');
    await this.editTalk(id, talk => { if (!talk.entries.length) talk.entries.push(this.entry('bot', `我是${draft.name}，${draft.job}。\n\n${wakes ? `我会在${wakes}自己醒来。` : ''}有什么习惯要我记住，现在就可以告诉我。`, { hello: true })); });
    await this.sync(id);
  }
  async make(raw: Record<string, unknown>): Promise<BotView> {
    const { draft, errors } = applyChange(blank(), raw), id = 'bot-' + randomBytes(6).toString('hex');
    if (errors.length) throw new BotRefused(400, errors.join('；'));
    if (unfilled(draft)) throw new BotRefused(400, '请填写 GitHub 仓库');
    await this.create(id, draft);
    return this.read(id);
  }

  /** Its schedules, conversation and own notes go with it; what it told every Bot stays. One made from a template can be made again. */
  async remove(id: string): Promise<{ removed: true }> {
    await this.alone(async () => {
      if (this.builtin(id)) throw new BotRefused(400, '内置的 Bot 不能删除');
      if ((await this.givenBots())[id] !== undefined) throw new BotRefused(400, '在它的「职责与版本」里停用所有版本，它就不再出现');
      if (!await this.installed(id)) return;
      if ((await this.talkOf(id)).pending.length || this.active.has(id)) throw new BotRefused(409, '它正在工作，等它做完再删除');
      for (const note of await this.host.notes(id)) if (!note.everyone) await this.host.forget(id, note.id);
      await this.host.uninstall(id);
      await this.store.transaction(async db => {
        const profile = await this.store.readForUpdate<Profile | null>('bot-profile', digest(id), OWNER, () => null, db);
        await this.store.write('bot-profile', digest(id), OWNER, profile.revision, null, db);
        const talk = await this.store.readForUpdate<Talk>('bot-talk', digest(id), OWNER, () => ({ entries: [], pending: [] }), db);
        await this.store.write('bot-talk', digest(id), OWNER, talk.revision, { entries: [], pending: [] }, db);
      });
    });
    await this.sync(id);
    return { removed: true };
  }

  // --- memory

  async remember(id: string, request: string, text: string, everyone = false): Promise<BotView> {
    const own = this.builtin(id);
    if (!requestId.test(request)) throw new BotRefused(400, 'invalid request id');
    if (own) await this.alone(async () => { if (!await this.installed(id)) await this.host.install(this.bundle(id, own.name, own.role, 'claude', '')); });
    await this.awake(id);
    await this.host.remember(id, 'page', request, text, everyone).catch(error => {
      const why = { memory_contains_secret: '记忆不能包含密钥、令牌或密码', bot_memory_full: '记忆已满，请先忘记一些', bot_note_too_long: '一条记忆最多 1000 字节', invalid_bot_text: '请写明要记住的内容' }[(error as Error).message];
      throw why ? new BotRefused(400, why) : error;
    });
    return this.read(id);
  }
  async forget(id: string, note: string): Promise<BotView> {
    if (await this.installed(id)) await this.host.forget(id, note);
    await this.editTalk(id, talk => { for (const e of talk.entries) if (e.kept) { e.kept = e.kept.filter(n => n.id !== note); if (!e.kept.length) delete e.kept; } });
    return this.read(id);
  }
  /** What changed in this Bot's memory, newest first: the note, when, and whether a talk or the page did it. */
  async memoryHistory(id: string): Promise<BotMemoryChange[]> {
    if (!await this.installed(id)) return [];
    return (await this.host.memoryHistory(id)).map(({ id: row, at, by, added, removed, everyone }) => ({ id: row, at, everyone,
      by: !by ? 'page' as const : 'undo' in by ? 'undo' as const : by.sessionId === 'page' ? 'page' as const : 'talk' as const, added: added.map(n => n.text), removed: removed.map(n => n.text) }));
  }
  async undo(id: string, row: string): Promise<BotView> {
    if (!await this.installed(id) || !(await this.host.undo(id, row)).undone) throw new BotRefused(409, '这次修改已经不能撤销');
    return this.read(id);
  }
  /** The person says which of two contradicting facts holds. */
  async settle(id: string, entry: string, keep: unknown): Promise<BotTalk> {
    if (keep !== 'new' && keep !== 'old') throw new BotRefused(400, '请选择以哪个为准');
    const clash = (await this.talkOf(id)).entries.find(e => e.id === entry)?.clash;
    if (!clash || clash.done) throw new BotRefused(409, '这个问题已经处理过');
    // The new fact is written before the old one goes, so stopping in between loses nothing.
    if (keep === 'new') { await this.host.remember(id, 'talk', 'settle-' + entry, clash.text, clash.everyone); await this.host.forget(id, clash.old.id); }
    await this.editTalk(id, talk => { const e = talk.entries.find(x => x.id === entry); if (e?.clash) e.clash.done = keep; });
    return this.talk(id);
  }

  // --- the conversation

  async talk(id: string): Promise<BotTalk> {
    const { talks } = await this.read(id), { entries, pending } = await this.talkOf(id);
    const hello: BotEntry[] = id === CHIEF && entries.length < MOST ? [{ id: 'hello', at: 0, from: 'bot', text: CHIEF_HELLO }] : [];
    return { entries: talks ? [...hello, ...entries] : [], busy: pending.length ? this.doing.get(id) ?? '正在想' : '' };
  }
  private async awake(id: string) {
    const bot = await this.read(id);
    if (bot.dormant) throw new BotRefused(400, `${bot.name}还没有启用，先给它绑定执行入口`);
    return bot;
  }
  private async open(id: string) {
    const bot = await this.awake(id);
    if (!bot.talks) throw new BotRefused(400, `请在 ${bot.name} 所属的应用里和它对话`);
    if (bot.paused) throw new BotRefused(400, '这个 Bot 已停用');
    return bot;
  }

  /** Written down and answered later; the page reads the conversation. The same request is taken once. */
  async say(id: string, request: string, text: unknown): Promise<BotTalk> {
    if (!requestId.test(request) || request.length > 48) throw new BotRefused(400, 'invalid request id');
    if (typeof text !== 'string' || !text.trim() || Buffer.byteLength(text) > 60_000) throw new BotRefused(400, '请写下要说的话，最多 60000 字节');
    await this.open(id);
    await this.editTalk(id, talk => {
      if (talk.entries.some(e => e.id === request)) return;
      if (talk.pending.length >= 5) throw new BotRefused(409, '它还没回答完，请稍后再说');
      for (const e of talk.entries) if (e.ask && !e.ask.done) e.ask.done = text.trim();
      talk.entries.push({ ...this.entry('me', text.trim()), id: request });
      talk.pending.push({ request });
    });
    this.wake(id);
    return this.talk(id);
  }
  /** A schedule's task, now. */
  async run(id: string, request: string, routine: string): Promise<BotTalk> {
    if (!requestId.test(request) || request.length > 48) throw new BotRefused(400, 'invalid request id');
    if (!(await this.open(id)).routines.some(r => r.id === routine)) throw new BotRefused(404, '没有这个定时');
    await this.editTalk(id, talk => { if (!talk.pending.some(p => p.routine === routine)) talk.pending.push({ request, routine }); });
    this.wake(id);
    return this.talk(id);
  }
  /** The person binds a Runtime to a Bot that came with the product. From then on it is a Bot like any other. */
  async activate(id: string, ask: { choice?: unknown; model?: unknown; repo?: unknown }): Promise<BotView> {
    const bot = await this.read(id), { runtimes } = await this.here(), choice = String(ask.choice ?? ''), model = String(ask.model ?? '');
    if (!bot.dormant) return bot;
    if (!choice) throw new BotRefused(400, '请选择执行入口');
    this.choose(runtimes, choice, model);
    const draft = { ...pickDraft(bot), sources: withRepo(bot.sources, ask.repo), choice, model };
    if (unfilled(draft)) throw new BotRefused(400, '请填写 GitHub 仓库，例如 owner/name');
    await this.create(id, draft);
    return this.read(id);
  }
  private shut(talk: Talk, state: 'old' | 'gone') { for (const e of talk.entries) if (e.card?.state === 'open') e.card.state = state; }

  /** The person's answer to a card. `made` twice is the same Bot. */
  async card(id: string, entry: string, act: unknown, repo: unknown): Promise<BotTalk> {
    const card = (await this.talkOf(id)).entries.find(e => e.id === entry)?.card;
    if (card?.state !== 'open') throw new BotRefused(409, '这张卡片已经处理过');
    let made = card.bot;
    if (act === 'make') {
      const filled = { ...card.draft, sources: withRepo(card.draft.sources, repo) };
      if (unfilled(filled)) throw new BotRefused(400, '请填写 GitHub 仓库，例如 owner/name');
      if (card.bot) await this.save(card.bot, Object.fromEntries(card.changed.map(k => [k, filled[k]])));
      else await this.create(made = card.template && (await this.dormant()).some(t => t.id === card.template) ? templateBot(card.template) : 'bot-' + digest(entry).slice(0, 12), filled);
    } else if (act !== 'look' && act !== 'drop') throw new BotRefused(400, '没有这个操作');
    await this.editTalk(id, talk => {
      const c = talk.entries.find(e => e.id === entry)?.card;
      if (!c || c.state !== 'open') return;
      if (act === 'look') { c.draft.face = newFace([c.draft.face.c]); if (c.bot && !c.changed.includes('face')) c.changed.push('face'); } else { c.state = act === 'make' ? 'made' : 'gone'; if (act === 'make') c.made = made; }
    });
    return this.talk(id);
  }

  // --- Tasks handed down

  /** The person's answer to a Task card. Agreeing only writes the request down; the host that owns Tasks takes it from `taskRequests`. */
  async task(id: string, entry: string, act: unknown, messages: unknown = []): Promise<BotTalk> {
    if (act !== 'send' && act !== 'record' && act !== 'drop') throw new BotRefused(400, '没有这个操作');
    await this.editTalk(id, async (talk, db) => {
      const index = talk.entries.findIndex(e => e.id === entry);
      const card = talk.entries[index]?.task;
      if (card?.state !== 'open') throw new BotRefused(409, '这张卡片已经处理过');
      if (act === 'drop') { card.state = 'gone'; return; }
      if (talk.pending.length)
        throw new BotRefused(409, 'Bot 还在处理新消息，请等它答复后再确认');
      if (!Array.isArray(messages) || messages.some(key => typeof key !== 'string')) throw new BotRefused(400, '请选择要交办的原文');
      const selected = new Set(messages);
      const originals = talk.entries.slice(0, index)
        .filter(e => e.from === 'me' && selected.has(e.id));
      if (originals.length !== messages.length) throw new BotRefused(409, '原文已变化，请重新选择');
      const material = originals.map(e => e.text).join('\n\n');
      if (Buffer.byteLength(material) > 60_000) throw new BotRefused(400, '所选原文超过 60000 字节，请减少选择');
      if (act === 'record') card.recorded = true;
      const { channel, title, goal, acceptance } = card, row = await this.store.readForUpdate<Handed>('bot-desk', 'tasks', OWNER, noTasks, db);
      card.state = 'sent';
      // The same card is the same request, so a host that makes it twice makes one Task.
      const request = digest([id, entry]).slice(0, 32);
      const task: TaskRequest = { channel, title, goal, acceptance };
      if (material) task.material = material;
      if (card.recorded) task.scope = 'observe';
      const open = { ...row.value.open, [request]: { bot: id, entry, task } };
      await this.store.write('bot-desk', 'tasks', OWNER, row.revision, { ...row.value, open }, db);
    });
    return this.talk(id);
  }
  /** Agreed and not made yet, for the host that owns Tasks. */
  async taskRequests() {
    return Object.entries((await this.store.read<Handed>('bot-desk', 'tasks', OWNER, noTasks)).value.open).map(([request, { bot, task }]) => ({ request, bot, ...task }));
  }
  /** The host made the Task, or says why there is none. Said twice, it is taken once. */
  async taskMade(request: string, made: { thread?: unknown; error?: unknown }) {
    const thread = typeof made.thread === 'string' && /^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$/.test(made.thread) ? made.thread : '', error = typeof made.error === 'string' ? short(made.error.trim(), 300) : '';
    if (!thread && !error) throw new BotRefused(400, '需要 Task 的标识，或者没有建成的原因');
    const { open: asked } = (await this.store.read<Handed>('bot-desk', 'tasks', OWNER, noTasks)).value, waiting = Object.hasOwn(asked, request) ? asked[request] : undefined;
    if (!waiting) return { known: false };
    await this.editTalk(waiting.bot, async (talk, db) => {
      const row = await this.store.readForUpdate<Handed>('bot-desk', 'tasks', OWNER, noTasks, db), { [request]: mine, ...open } = row.value.open;
      if (!mine) return;
      const card = talk.entries.find(e => e.id === mine.entry)?.task;
      if (card) Object.assign(card, thread ? { state: 'made', thread } : { state: 'failed', error });
      await this.store.write('bot-desk', 'tasks', OWNER, row.revision, { open, threads: thread ? { ...row.value.threads, [thread]: { bot: mine.bot, entry: mine.entry, seen: [] } } : row.value.threads }, db);
    });
    return { known: true };
  }
  /** What became of a Task a Bot handed down. One state of one Task is told once. `wake` lets the Bot say something about it. */
  async taskReport(thread: string, report: { state?: unknown; text?: unknown; wake?: unknown }) {
    const state = typeof report.state === 'string' && /^[a-z_]{1,24}$/.test(report.state) ? report.state : '', text = typeof report.text === 'string' ? cut(report.text.trim(), 8000) : '';
    if (!state) throw new BotRefused(400, '需要 Task 的状态');
    const { threads } = (await this.store.read<Handed>('bot-desk', 'tasks', OWNER, noTasks)).value, mine = Object.hasOwn(threads, thread) ? threads[thread]! : null;
    if (!mine) throw new BotRefused(404, '这个 Task 不是 Bot 派出的');
    const bot = await this.read(mine.bot).catch(() => null);
    let told = false;
    await this.editTalk(mine.bot, async (talk, db) => {
      const row = await this.store.readForUpdate<Handed>('bot-desk', 'tasks', OWNER, noTasks, db), known = row.value.threads[thread];
      if (!known || known.seen.includes(state)) return;
      const entry = { ...this.entry('task', text, { report: { thread, state } }), id: 'task-' + digest([thread, state]).slice(0, 24) };
      talk.entries.push(entry);
      if (report.wake === true && bot && bot.talks && !bot.paused && !bot.dormant) { talk.pending.push({ request: entry.id }); told = true; }
      await this.store.write('bot-desk', 'tasks', OWNER, row.revision, { ...row.value, threads: { ...row.value.threads, [thread]: { ...known, seen: [...known.seen, state] } } }, db);
    });
    if (told) this.wake(mine.bot);
    return { told };
  }

  // --- schedules

  /** Makes the timers match the schedules. A timer that is already right keeps its time, also when it is overdue. */
  private async sync(id: string) {
    const saved = await this.installed(id), routines = (await this.profileOf(id)).value?.routines ?? [], { zone } = await this.here(), scope = this.scope(id);
    const timers = await this.agent.timers.list(scope), on = saved && !saved.bundle.bot.paused ? routines.filter(r => r.on) : [];
    for (const key of Object.keys(timers)) if (!on.some(r => r.id === key)) await this.agent.timers.cancel(scope, key);
    for (const r of on) if (JSON.stringify(timers[r.id]?.payload) !== JSON.stringify({ when: r.when, zone })) await this.agent.timers.put(scope, { scheduleId: r.id, dueAt: nextAt(r.when, zone, this.now()), control: LANE, payload: { when: r.when, zone } });
  }
  /** The turn and the next time are written together. However late, one missed time is one turn. */
  private async due(id: string, { scheduleId, dueAt }: { scheduleId: string; dueAt: number }) {
    const saved = await this.installed(id), { zone } = await this.here();
    if (!saved || saved.bundle.bot.paused) return;
    await this.editTalk(id, async (talk, db) => {
      const r = (await this.profileOf(id, db)).value?.routines.find(x => x.id === scheduleId && x.on);
      if (!r) return;
      if (!talk.pending.some(p => p.routine === r.id)) talk.pending.push({ request: 'due-' + digest([id, scheduleId, dueAt]).slice(0, 32), routine: r.id, dueAt });
      await this.agent.timers.put(this.scope(id), { scheduleId, dueAt: nextAt(r.when, zone, this.now()), control: LANE, payload: { when: r.when, zone } }, db);
    });
    this.wake(id);
  }

  // --- turns

  private wake(id: string) {
    if (this.stopped || this.active.has(id)) return;
    this.active.add(id);
    void this.work(id).catch(error => { console.error('bot_turn_failed', error); return true; }).then(failed => {
      this.active.delete(id); this.doing.delete(id);
      // Something may have been written down after the last look.
      if (!failed) void this.talkOf(id).then(t => { if (t.pending.length) this.wake(id); }, () => {});
    });
  }
  private async work(id: string): Promise<void> {
    for (;;) {
      const next = (await this.talkOf(id)).pending[0];
      if (!next || this.stopped) return;
      if (this.running >= AT_ONCE) { this.doing.set(id, '在等其他 Bot'); await new Promise<void>(go => this.waiting.push(go)); } else this.running++;
      let entry: BotEntry | null;
      try { this.doing.set(id, '正在想'); entry = await this.answer(id, next); } catch (error) {
        if (!(error instanceof BotRefused)) console.error('bot_turn_failed', error);
        entry = this.entry('error', errorText(error));
      } finally { const go = this.waiting.shift(); if (go) go(); else this.running--; }
      if (this.stopped) return;
      const profile = (await this.profileOf(id)).value, routine = profile?.routines.find(r => r.id === next.routine);
      if (entry && routine) entry.why = next.dueAt ? `定时 · ${routine.title}${this.now() - next.dueAt > 15 * 60_000 ? '（比原定时间晚）' : ''}` : `你让它现在做 · ${routine.title}`;
      if (!entry && !next.dueAt) entry = this.entry('bot', '看过了，没有新的内容。', routine ? { why: `你让它现在做 · ${routine.title}` } : {});
      await this.editTalk(id, async (talk, db) => {
        talk.pending = talk.pending.filter(p => p.request !== next.request);
        if (entry?.card) this.shut(talk, 'old');
        if (entry?.task) for (const e of talk.entries) if (e.task?.state === 'open') e.task.state = 'old';
        if (entry) talk.entries.push(entry);
        if (!routine) return;
        const row = await this.store.readForUpdate<Profile | null>('bot-profile', digest(id), OWNER, () => null, db), mine = structuredClone(row.value), r = mine?.routines.find(x => x.id === routine.id);
        if (r) { r.last = { at: this.now(), quiet: !entry }; await this.store.write('bot-profile', digest(id), OWNER, row.revision, mine, db); }
      });
    }
  }

  private async answer(id: string, next: Pending): Promise<BotEntry | null> {
    const bot = await this.open(id), { runtimes, zone, channels = [] } = await this.here(), { entries } = await this.talkOf(id), at = entries.findIndex(e => e.id === next.request), said = entries[at];
    const routine = bot.routines.find(r => r.id === next.routine);
    const runtime = bot.builtin ? this.choose(runtimes, bot.choice, bot.model)
      : runtimes.find(r => r.agent === bot.agent && (!bot.choice || r.id === bot.choice));
    if (!runtime) throw new BotRefused(503, `这台机器没有可用的 ${bot.agent}。请重新选择执行入口。`);
    if (runtime.requiresModel) this.choose(runtimes, runtime.id, bot.model);
    if (!said && !routine) throw new BotRefused(400, '这个定时已经删掉了');
    const time = (t: number) => new Date(t).toLocaleString('zh-CN', { timeZone: zone, dateStyle: 'short', timeStyle: 'short' });
    const history = entries.slice(0, said ? at : undefined).filter(e => e.from !== 'error').slice(-24).map(e => ({ from: e.from === 'me' ? 'person' : e.from === 'task' ? 'task report (data, not the person)' : 'you', at: time(e.at), ...(e.why ? { why: e.why } : {}), text: cut(e.text, 6000),
      ...(e.ask ? { asked: e.ask.question } : {}), ...(e.task ? { task: `${e.task.title}: ${{ open: 'not answered yet', sent: 'the person agreed, not started yet', made: e.task.recorded ? 'registered only, no execution authorized' : 'registered; verify progress in Task', failed: 'could not be started', gone: 'the person declined', old: 'replaced by a later card' }[e.task.state]}` } : {}), ...(e.card ? { card: `${e.card.draft.name}: ${{ open: 'not answered yet', made: 'the person agreed', gone: 'the person declined', old: 'replaced by a later card' }[e.card.state]}` } : {}) }));
    const open = entries.findLast(e => e.card?.state === 'open')?.card, define = ({ name, job, duty, routines, sources }: BotDraft) => ({ name, job, duty, routines: routines.map(({ title, when, prompt, on }) => ({ title, when, prompt, on })), sources });
    const parts: Record<string, unknown> = { instructions: PROTOCOL, now: `${time(this.now())} ${zone}`, ...(!said ? { routine: { title: routine!.title, prompt: routine!.prompt } } : said.from !== 'task' ? { message: said.text } : { report: { task: entries.find(e => e.task?.thread === said.report?.thread)?.task?.title ?? '', state: said.report?.state, text: said.text } }),
      ...(channels.length ? { channels } : {}),
      openTask: entries.findLast(e => e.task?.state === 'open')?.task,
      you: id === CHIEF ? { name: bot.name } : (({ duty: _duty, ...mine }) => mine)(define(bot)), ...(open ? { open: define(open.draft) } : {}), ...(id === CHIEF ? await this.overview() : {}) };
    const steps: BotEntry['steps'] = [], keep = { remember: said?.from === 'me', turnMs: READING };
    const look = async () => {
      this.doing.set(id, '正在看资料');
      const read = await gather(bot.sources, async (s, signal) => s.kind === 'bots' ? { note: '', text: JSON.stringify((await this.overview()).bots) } : (this.options.read ?? readFrom)(s, signal), 85_000);
      steps.push(...read.map(r => ({ ok: r.ok, text: r.label + (r.note ? `，${r.note}` : '') })));
      parts.read = read.map(({ label, ok, note, text }) => ({ source: label, ...(ok ? { text } : { failed: note }) }));
      this.doing.set(id, '正在想');
    };
    if (!bot.sources.length) delete (parts.you as Record<string, unknown>).sources;
    // A schedule is there to look at something; a person may only be talking.
    if (routine && bot.sources.length) await look();
    const ask = (request: string) => this.turn(id, request, fitInput(parts, history, 120_000), runtime, bot.model, keep);
    let answer = await ask(next.request);
    if (said?.from === 'task') return answer.message.trim() ? this.entry('bot', answer.message.trim()) : null;
    const kept = [...answer.remembered], clashes = [...answer.clashes], again = async (tag: string) => { answer = await ask(next.request + tag); kept.push(...answer.remembered); clashes.push(...answer.clashes); };
    if (answer.value.look === true && !parts.read && bot.sources.length) { await look(); await again('-look'); }
    let card: BotEntry['card'], errors: string[] = [];
    const propose = async () => {
      card = undefined; errors = [];
      const raw = answer.value.change as Record<string, unknown> | undefined;
      if (!raw || typeof raw !== 'object') return;
      const target = id === CHIEF ? String(raw.bot ?? '') : id, from = id === CHIEF && raw.template ? BOT_TEMPLATES.find(t => t.id === raw.template) : undefined;
      const other = target && target !== id ? await this.read(target).catch(() => null) : null;
      const to = other ?? (target ? bot : null);
      if (to?.given && (raw.name !== undefined || raw.duty !== undefined)) errors = [GIVEN];
      else if (id === CHIEF && raw.template && !from) errors = ['没有这个模板'];
      else if (id === CHIEF && target && (!other || other.builtin)) errors = ['没有这个 Bot，或者它是内置的'];
      else {
        const fresh = from || raw.name && raw.job && raw.duty, goes = open && !fresh && (!target || target === open.bot);
        const base = target ? pickDraft(other ?? bot) : { ...(from ? applyChange(blank(), from).draft : { ...blank(), face: newFace((await this.inUse()).map(b => b.face.c)) }), choice: bot.choice, model: bot.model };
        const { choice: _c, model: _m, face: _f, ...fields } = raw, r = applyChange(goes ? open.draft : base, fields), on = goes ? open.bot : target;
        errors = r.errors;
        // On an existing Bot every difference counts, not only the last sentence's.
        const changed = on ? applyChange(pickDraft(on === id ? bot : other ?? await this.read(on)), r.draft).changed : goes ? r.changed : [];
        if (!errors.length && (changed.length || !on)) card = { draft: r.draft, bot: on, changed, state: 'open', ...(from ? { template: from.id } : goes && open.template ? { template: open.template } : {}) };
      }
    };
    let task: BotTask | undefined;
    const hand = () => { task = undefined; const raw = answer.value.task; if (!raw || typeof raw !== 'object' || card || errors.length) return; const r = readTask(raw, channels); task = r.task; errors.push(...r.errors); };
    await propose(); hand();
    if (errors.length) { Object.assign(parts, { rejected: answer.value.change ?? answer.value.task, errors }); await again('-fix'); await propose(); hand(); }
    if (routine && answer.value.quiet === true) return null;
    const q = answer.value.ask as { question?: unknown; options?: unknown } | undefined, text = answer.message.trim();
    const options = Array.isArray(q?.options) ? q.options.filter(o => typeof o?.label === 'string' && o.label.trim()).slice(0, 4).map(o => ({ label: short(o.label.trim(), 60), hint: typeof o.hint === 'string' ? short(o.hint.trim(), 20) : '' })) : [];
    const [clash] = clashes, asks = typeof q?.question === 'string' && q.question.trim() && !clash && !card && !task ? { question: short(q.question.trim(), 300), options } : undefined;
    return this.entry('bot', (errors.length ? `${text}\n\n这次的改动没有写对，没有改成：${errors.join('；')}` : text).trim() || (card || asks || clash || task ? '' : '看过了，没有要说的。'), { ...(task ? { task: { ...task, ...(id === CHIEF && said?.from === 'me' ? { message: said.id } : {}), state: 'open' as const } } : {}), ...(steps.length ? { steps } : {}), ...(kept.length ? { kept } : {}), ...(card ? { card } : {}), ...(asks ? { ask: asks } : {}), ...(clash ? { clash } : {}) });
  }

  /** What the chief knows of the others. */
  private async overview() {
    const list = await this.inUse();
    return { bots: await Promise.all(list.filter(b => b.id !== CHIEF).map(async b => { const v = await this.read(b.id); return { id: b.id, name: b.name, job: b.job, builtin: b.builtin, state: { need: 'waits for the person', work: 'working', off: 'disabled', '': 'idle' }[b.state], last: b.line, ...(b.builtin ? {} : { duty: cut(v.duty, 1500), routines: v.routines.map(({ title, when, prompt, on }) => ({ title, when, prompt, on, said: sayWhen(when) })), sources: v.sources }) }; })),
      templates: BOT_TEMPLATES.map(({ id, name, job, sources, routines }) => ({ id, name, job, reads: sources.map(sourceLabel), wakes: routines.map(r => sayWhen(r.when)) })) };
  }

  async threadMessages(id: string, threadId: string) {
    return (await this.host.threadMessages(id, threadId)).flatMap(entry => {
      try {
        const { request } = JSON.parse(entry.text) as { request?: unknown };
        return typeof request === 'string' ? [{ id: entry.id, question: request, answer: readAnswer(entry.answer).message }] : [];
      } catch { return []; }
    });
  }

  /** One message to one Bot. Repeating a request id returns the same answer and remembers nothing twice. */
  async turn(id: string, request: string, input: string, runtime: BotRuntimeChoice, model = '', options: { remember?: boolean; turnMs?: number; thread?: string } = {}): Promise<BotAnswer> {
    if (!requestId.test(request)) throw new BotRefused(400, 'invalid request id');
    const work = options.thread ? 'thread-' + options.thread : 'chat-' + request;
    const eventId = options.thread ? 'message:' + request : 'message';
    const own = this.builtin(id), host = this.with(runtime, options.turnMs);
    const status = () => host.status(id, work, eventId).catch(() => null);
    let now = await status();
    if (!now?.reply && !now?.waits.length && !now?.blocked) {
      try {
        await this.alone(async () => {
          if (own) { const next = this.bundle(id, own.name, own.role, runtime.agent, model), old = await this.installed(id); if (old?.version !== versionOf(next)) await host.install(next, old?.version); }
          if (!now?.event) await host.submit(id, work, eventId, input, { isolated: !!options.thread });
        });
      } catch (error) {
        const code = (error as Error).message;
        throw /unavailable|unsupported|requires_host/.test(code) ? new BotRefused(503, `执行入口现在不能用（${code}）。`) : error;
      }
      await host.drain(id, work);
      now = await status();
    }
    if (now?.blocked) throw new BotRefused(503, now.blocked.includes('auth_unavailable') ? '执行入口还没有登录，请在这台机器上登录后重试。' : 'Bot 没有给出可用的结果。可以重新发送。');
    const said = now?.reply?.text ?? now?.waits[0]?.question;
    if (!said) throw new BotRefused(503, 'Bot 还在处理这条消息，请稍后重试。');
    const { message, remember, value } = readAnswer(said), remembered: BotNote[] = [], clashes: Clash[] = [];
    const known = options.thread || options.remember === false ? [] : await this.host.notes(id);
    for (const fact of options.thread || options.remember === false ? [] : remember) {
      const old = fact.against && fact.against !== fact.text.trim() ? known.find(n => n.text === fact.against) : undefined;
      if (old) { const { workRef, ...note } = old; clashes.push({ old: { ...note, from: workRef === 'page' ? 'page' : 'talk' }, text: fact.text.trim(), everyone: old.everyone }); continue; }
      // A full memory or an overlong fact does not take the answer away.
      const kept = await host.remember(id, work, eventId, fact.text, fact.everyone).catch(() => null);
      if (kept?.note && !kept.duplicate) { const { workRef: _w, ...note } = kept.note; remembered.push({ ...note, from: 'talk' }); }
    }
    return { message, remembered, clashes, value };
  }
}
/** `repo` fills in what is still missing, as typed or as copied from the address bar. */
const withRepo = (sources: BotSource[], repo: unknown) => sources.map(s => s.kind === 'github' && !s.repo ? readSource({ ...s, repo: String(repo ?? '').trim().replace(/^https:\/\/github\.com\//, '').replace(/(\.git)?\/*$/, '') }) ?? s : s);
const unfilled = (d: BotDraft) => d.sources.some(s => s.kind === 'github' && !s.repo);
const GIVEN = '它的名字和职责在「职责与版本」里修改';
const pickDraft = ({ name, job, duty, face, routines, sources, choice, model }: BotDraft): BotDraft => ({ name, job, duty, face, routines, sources, choice, model });
