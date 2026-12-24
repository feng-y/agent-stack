import { randomBytes } from 'node:crypto';
import { join } from 'node:path';
import type { DocumentStore } from '@superagent/core';
import { BotHost } from './host.js';
import { ClaudeBotRuntime } from './claude.js';
import { CodexBotRuntime } from './codex.js';
import { versionOf, type BotBundle } from './orca.js';
import { BotRuntimeRegistry } from './runtime.js';

/** A Runtime the host found on its machine. The desk never looks for one itself. */
export type BotRuntimeChoice = { id: string; agent: 'claude' | 'codex'; program: string; models: string[] };
export type BotNote = { id: string; text: string; createdAt: number };
export type BotView = { id: string; name: string; role: string; agent: string; model: string; paused: boolean; builtin: boolean; editable: boolean; version: string; notes: BotNote[] };
export type BotAnswer = { message: string; remembered: BotNote[]; value: Record<string, unknown> };
/** A refusal the caller can act on. Nothing was changed. */
export class BotRefused extends Error {
  constructor(readonly status: 400 | 404 | 409 | 503, message: string) { super(message); }
}

const requestId = /^[a-z0-9][a-z0-9-]{7,63}$/, maxInput = 32_000, maxRole = 8000;
const protocol = 'Answer the last `message`; `history` holds the earlier ones, oldest first. Your `text` must be exactly one JSON object: ' +
  '{"message": string, "remember": [string]}. `message` is the answer in the person\'s language, Markdown allowed. ' +
  '`remember` is usually []. Add a short, self-contained fact only when the person states a lasting preference or rule, or asks ' +
  'you to remember it. Never keep secrets, one-off values, guesses, or what `notes` already holds. You have no tools here: never ' +
  'say that you ran, sent or changed anything.';

/** The input as JSON, giving up the oldest messages when it is too long. */
export function fitInput(parts: Record<string, unknown>, history: unknown[]): string {
  for (let from = 0; ; from++) {
    const text = JSON.stringify({ ...parts, history: history.slice(from) });
    if (Buffer.byteLength(text) <= maxInput) return text;
    if (from >= history.length) throw new BotRefused(400, '这条消息连同上下文太长');
  }
}

/** The agreed JSON. Anything else is only words: it changes and remembers nothing. */
export function readAnswer(text: string): { message: string; remember: string[]; value: Record<string, unknown> } {
  let value: any;
  try { value = JSON.parse(text.replace(/^\s*```(?:json)?\s*|\s*```\s*$/g, '')); } catch { /* words */ }
  if (!value || typeof value !== 'object' || typeof value.message !== 'string' || !value.message.trim()) return { message: text, remember: [], value: {} };
  return { message: value.message, value, remember: Array.isArray(value.remember) ? value.remember.filter((t: unknown) => typeof t === 'string' && t.trim()).slice(0, 3) : [] };
}

/**
 * The Bots of one host as a page needs them: list, define, talk, remember.
 *
 * Each message is its own work, so a turn with an unknown outcome never blocks a Chat. What lasts across Chats is the
 * Bot's memory. These turns have no tools.
 */
export class BotDesk {
  private readonly host: BotHost;
  private writing: Promise<unknown> = Promise.resolve();

  /** `builtins` are defined by the application: their role is code, and only their memory changes here. */
  constructor(private readonly store: DocumentStore, private readonly directory: string,
    private readonly builtins: Record<string, { name: string; role: string }> = {}, private readonly runtimeOf?: (r: BotRuntimeChoice) => ConstructorParameters<typeof BotHost>[1]) {
    this.host = this.with();
  }

  private with(r?: BotRuntimeChoice) {
    if (r && this.runtimeOf) return new BotHost(this.store, this.runtimeOf(r));
    const work = join(this.directory, 'work');
    return new BotHost(this.store, new BotRuntimeRegistry(!r ? {} : r.agent === 'claude' ? { claude: new ClaudeBotRuntime(work, r.program) } : { codex: new CodexBotRuntime(work, r.program) }));
  }
  /** A definition and the work pinned to it are written without another write between them. */
  private alone<T>(work: () => Promise<T>): Promise<T> {
    const next = this.writing.then(work, work);
    this.writing = next.catch(() => {});
    return next;
  }

  /** No choice means the first Runtime found. One that is gone is never replaced. */
  choose(runtimes: BotRuntimeChoice[], choice: string, model: string): BotRuntimeChoice {
    const found = choice ? runtimes.find(r => r.id === choice) : runtimes[0];
    if (!found) throw new BotRefused(503, choice ? '所选的执行入口已不可用，请重新选择。' : '这台机器没有可用的 Claude Code 或 Codex。');
    if (model && !found.models.includes(model)) throw new BotRefused(503, '所选模型已不可用，请重新选择。');
    return found;
  }

  private async installed(id: string) { return this.host.installed(id).catch(() => null); }

  async list() {
    const others = (await this.host.listInstalled()).filter(b => !Object.hasOwn(this.builtins, b.id));
    return [...Object.entries(this.builtins).map(([id, b]) => ({ id, name: b.name, agent: '', paused: false, builtin: true })),
      ...others.map(({ id, name, agent, paused }) => ({ id, name, agent, paused, builtin: false }))];
  }

  async read(id: string): Promise<BotView> {
    const saved = await this.installed(id), own = Object.hasOwn(this.builtins, id) ? this.builtins[id] : undefined;
    if (!saved && !own) throw new BotRefused(404, '没有这个 Bot');
    const notes = saved ? await this.host.notes(id) : [];
    if (own) return { id, ...own, agent: '', model: '', paused: false, builtin: true, editable: false, version: '', notes };
    const { bundle, version } = saved!, { bot, files } = bundle;
    return { id, name: bot.name, role: files['SOUL.md'] ?? '', agent: bot.agent, model: bot.launch?.model ?? '', paused: bot.paused, builtin: false, version, notes,
      // A Bot that came with more than a role is changed where it came from, or the rest would be lost.
      editable: ['claude', 'codex'].includes(bot.agent) && Object.keys(files).every(f => f === 'SOUL.md') && !Object.keys(bot.launch?.options ?? {}).length &&
        !(bundle.skillSnapshot || bundle.mcpBindings?.length || bundle.toolkits?.length || bundle.routes?.length || bundle.profile || bundle.share || bundle.dependencies?.required.length) };
  }

  private bundle(id: string, name: string, role: string, agent: string, model: string, paused = false): BotBundle {
    return { bot: { id, name, folder: id, agent, avatar: null, paused, ...(model ? { launch: { model } } : {}) }, files: { 'SOUL.md': role }, review: [],
      dependencies: { required: [], inactiveAutomations: [] } };
  }

  /** `id` empty creates. `expect` is the version the person was editing. */
  async save(ask: { id: string; name: string; role: string; choice: string; model: string; paused: boolean; expect: string }, runtimes: BotRuntimeChoice[]): Promise<BotView> {
    const name = String(ask.name ?? '').trim(), role = String(ask.role ?? '').trim();
    if (!name || name.length > 100 || /[\x00-\x1f\x7f]/.test(name) || !role || Buffer.byteLength(role) > maxRole) throw new BotRefused(400, `需要名称和职责，职责最多 ${maxRole} 字节`);
    if (!ask.choice) throw new BotRefused(400, '请选择执行入口');
    if (ask.id && !(await this.read(ask.id)).editable) throw new BotRefused(400, '这个 Bot 不能在这里修改');
    if (ask.id && !ask.expect) throw new BotRefused(400, '缺少要替换的版本');
    const { agent } = this.choose(runtimes, ask.choice, ask.model), id = ask.id || 'bot-' + randomBytes(6).toString('hex');
    await this.alone(() => this.host.install(this.bundle(id, name, role, agent, ask.model, ask.paused === true), ask.id ? ask.expect : undefined)).catch(error => {
      throw (error as Error).message === 'bot_version_conflict' ? new BotRefused(409, '这个 Bot 已在别处改过，请重新打开') : error;
    });
    return this.read(id);
  }

  /** One message to one Bot. Repeating a request id returns the same answer and remembers nothing twice. */
  async turn(id: string, request: string, input: string, runtime: BotRuntimeChoice, model = ''): Promise<BotAnswer> {
    if (!requestId.test(request)) throw new BotRefused(400, 'invalid request id');
    const work = 'chat-' + request, own = this.builtins[id], host = this.with(runtime);
    const status = () => host.status(id, work, 'message').catch(() => null);
    let now = await status();
    if (!now) {
      try {
        await this.alone(async () => {
          if (own) { const next = this.bundle(id, own.name, own.role, runtime.agent, model), old = await this.installed(id); if (old?.version !== versionOf(next)) await host.install(next, old?.version); }
          await host.submit(id, work, 'message', input);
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
    const { message, remember, value } = readAnswer(said), remembered: BotNote[] = [];
    // A full memory or an overlong fact does not take the answer away.
    for (const fact of remember) { const kept = await host.remember(id, work, 'message', fact).catch(() => null); if (kept?.note && !kept.duplicate) remembered.push(kept.note); }
    return { message, remembered, value };
  }

  async chat(id: string, ask: { request: string; text: string; history: unknown }, runtimes: BotRuntimeChoice[]): Promise<Omit<BotAnswer, 'value'>> {
    if (typeof ask.text !== 'string' || !ask.text.trim() || !Array.isArray(ask.history)) throw new BotRefused(400, '请写下要说的话');
    const bot = await this.read(id);
    if (bot.builtin) throw new BotRefused(400, `请在 ${bot.name} 所属的应用里和它对话`);
    if (bot.paused) throw new BotRefused(400, '这个 Bot 已停用');
    const runtime = runtimes.find(r => r.agent === bot.agent);
    if (!runtime) throw new BotRefused(503, `这台机器没有可用的 ${bot.agent}。`);
    const { message, remembered } = await this.turn(id, ask.request, fitInput({ instructions: protocol, message: ask.text }, ask.history), runtime);
    return { message, remembered };
  }

  async remember(id: string, request: string, text: string): Promise<BotView> {
    const own = this.builtins[id];
    if (!requestId.test(request)) throw new BotRefused(400, 'invalid request id');
    if (own) await this.alone(async () => { if (!await this.installed(id)) await this.host.install(this.bundle(id, own.name, own.role, 'claude', '')); });
    await this.read(id);
    await this.host.remember(id, 'page', request, text).catch(error => {
      const why = { bot_memory_full: '记忆已满，请先删除一些', bot_note_too_long: '一条记忆最多 1000 字节', invalid_bot_text: '请写明要记住的内容' }[(error as Error).message];
      throw why ? new BotRefused(400, why) : error;
    });
    return this.read(id);
  }

  async forget(id: string, note: string): Promise<BotView> {
    if (await this.installed(id)) await this.host.forget(id, note);
    return this.read(id);
  }
}
