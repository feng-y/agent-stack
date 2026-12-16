import { randomUUID } from 'node:crypto';
import { SuperAgent, checkedScope, scopeId, type DocumentStore, type RuntimeOutcome,
  type RuntimeInput, type Scope } from '@superagent/core';
import { digest, validId, versionOf, type BotBundle, type OrcaBot } from './orca.js';
import { readSkillSnapshot, selectBoundSkills, type SkillSnapshot } from './skills.js';
import { makeMcpBinding, type McpBinding } from './mcp.js';

export type BotTurn = { instructions: string; data: unknown; signal: AbortSignal;
  key: string; thread?: string; bot: OrcaBot; skillSnapshot?: SkillSnapshot; mcpBindings?: McpBinding[] };
export type McpToolReceipt = { server: string; tool: string };
export type BotTurnResult = { thread: string; kind: 'reply' | 'ask'; text: string; discoveredSkills?: string[]; discoveredMcp?: McpToolReceipt[]; mcpCalls?: McpToolReceipt[] };
export interface BotRuntime {
  check(bot: OrcaBot): Promise<void> | void;
  supportsNativeSkills?: boolean;
  checkMcp?(bindings: McpBinding[]): Promise<void>;
  turn(input: BotTurn): Promise<BotTurnResult>;
}
type Installed = { version: string; bundle: BotBundle };
type Work = Installed & { session: string };
type Native = { thread?: string; pending?: string; blocked?: string };
type TurnRecord = Pick<BotTurnResult, 'discoveredSkills' | 'discoveredMcp' | 'mcpCalls'> & { outcome: RuntimeOutcome };
const localOwner = 'local-bot-host';
const registry = 'bot-configuration';
const works = 'bot-work';
const native = 'bot-native-session';
const turns = 'bot-native-turn';
function inputText(text: unknown): string {
  if (typeof text !== 'string' || !text.trim() || Buffer.byteLength(text) > 32_768) throw new Error('invalid_bot_text');
  return text;
}

/** Exposes durable Bot identity and work; delegates events, Wait and results to SuperAgent. */
export class BotHost {
  constructor(private readonly store: DocumentStore, private readonly runtime: BotRuntime) {}

  /** Installation is explicit. Updating an existing ID requires its exact current version. */
  async install(bundle: BotBundle, replaceVersion?: string) {
    if (!validId(bundle.bot.id)) throw new Error('invalid_bot_id');
    if (bundle.profile?.kind === 'read-only' && (bundle.mcpBindings?.length ||
        bundle.dependencies?.inactiveAutomations.length ||
        bundle.dependencies?.required.some(dep => !dep.startsWith('skill:')))) {
      throw new Error('bot_readonly_profile_invalid');
    }
    const version = versionOf(bundle);
    return await this.store.transaction(async db => {
      const row = await this.store.readForUpdate<Installed | null>(registry, digest(bundle.bot.id), localOwner, () => null, db);
      if (row.value?.version === version) return { version, duplicate: true };
      if (row.value ? row.value.version !== replaceVersion : replaceVersion !== undefined) throw new Error('bot_version_conflict');
      await this.store.write(registry, digest(bundle.bot.id), localOwner, row.revision, { version, bundle }, db);
      return { version, duplicate: false };
    });
  }

  async installed(botId: string) {
    if (!validId(botId)) throw new Error('invalid_bot_id');
    const installed = (await this.store.read<Installed | null>(registry, digest(botId), localOwner, () => null)).value;
    if (!installed) throw new Error('bot_not_installed');
    return installed;
  }

  async setPaused(botId: string, paused: boolean) {
    const current = await this.installed(botId);
    if (!paused) await this.checkRunnable(current.bundle);
    return this.install({ ...current.bundle, bot: { ...current.bundle.bot, paused } }, current.version);
  }

  async bindSkills(botId: string, checkout: string, revision: string, referenceRoots?: string[]) {
    const current = await this.installed(botId);
    if (current.bundle.profile?.kind === 'read-only') throw new Error('bot_readonly_source_pinned');
    const names = (current.bundle.dependencies?.required ?? [])
      .filter(item => item.startsWith('skill:') && item !== 'skill:bundled').map(item => item.slice(6));
    const skillSnapshot = await readSkillSnapshot(checkout, revision, names, referenceRoots);
    const bundle = { ...current.bundle, skillSnapshot };
    return { ...(await this.install(bundle, current.version)), sourceRevision: skillSnapshot.revision,
      skills: skillSnapshot.names };
  }

  async bindMcp(botId: string, catalog: string | undefined, alias: string, tools: string[]) {
    const current = await this.installed(botId);
    if (!this.runtime.checkMcp) throw new Error('bot_mcp_runtime_unsupported');
    await this.runtime.check(current.bundle.bot);
    if (current.bundle.profile?.kind === 'read-only') throw new Error('bot_readonly_mcp_disabled');
    const binding = await makeMcpBinding(catalog, alias, tools);
    const mcpBindings = [...(current.bundle.mcpBindings ?? []).filter(b => b.alias !== alias), binding]
      .sort((a, b) => a.alias.localeCompare(b.alias));
    if (mcpBindings.length > 8) throw new Error('too_many_bot_mcp_servers');
    await this.runtime.checkMcp(mcpBindings);
    return { ...(await this.install({ ...current.bundle, mcpBindings }, current.version)), alias, tools: binding.tools };
  }

  /**
   * An explicit, separately named offline use of already-loaded Skills, never
   * an override of a production Bot's missing capabilities.
   */
  async deriveReadOnly(sourceId: string, newId: string, selected: string[]) {
    if (sourceId === newId || !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(newId) || newId.length > 80) {
      throw new Error('invalid_bot_readonly_id');
    }
    const source = await this.installed(sourceId);
    if (!source.bundle.skillSnapshot) throw new Error('bot_readonly_skill_not_bound');
    const skillSnapshot = selectBoundSkills(source.bundle.skillSnapshot, selected);
    const profile = { kind: 'read-only' as const, sourceBotId: sourceId, sourceVersion: source.version };
    const bundle: BotBundle = {
      bot: { id: newId, name: newId, folder: newId, agent: source.bundle.bot.agent, avatar: null, paused: true },
      files: { 'SOUL.md': [
        'Use the selected Skills only for read-only analysis and draft output.',
        'Do not post messages, write tickets, invoke external tools, launch workers, or change files.',
        'If a step requires an unavailable capability, say exactly what is missing. Never claim that it ran.',
        'Use only supplied inputs and the pinned Skill and reference files.'
      ].join('\n') },
      review: [], dependencies: { required: skillSnapshot.names.map(name => 'skill:' + name), inactiveAutomations: [] },
      skillSnapshot, profile
    };
    await this.runtime.check(bundle.bot);
    return { ...(await this.install(bundle)), botId: newId, profile, skills: skillSnapshot.names };
  }

  private missingDependencies(bundle: BotBundle) {
    const names = new Set(this.runtime.supportsNativeSkills ? bundle.skillSnapshot?.names : []);
    const bindings = bundle.mcpBindings ?? [];
    const mcpTools = new Set(bindings.flatMap(b => b.tools));
    return (bundle.dependencies?.required ?? []).filter(item =>
      item.startsWith('skill:') ? !names.has(item.slice(6)) :
      item.startsWith('tool:') ? !mcpTools.has(item.slice(5)) :
      item !== 'mcp:config' || !bindings.length);
  }

  async readiness(botId: string) {
    const { bundle, version } = await this.installed(botId);
    const missing = this.missingDependencies(bundle);
    const blockers = missing.map(dependency => ({
      dependency, code: dependency.startsWith('toolkit:') ? 'toolkit_not_supported' :
        dependency === 'mcp:host' ? 'host_mcp_inheritance_disabled' :
        dependency.startsWith('tool:') || dependency === 'mcp:config' ? 'explicit_mcp_binding_required' :
        dependency === 'skill:bundled' ? 'explicit_skill_names_required' :
        dependency.startsWith('skill:') ? (this.runtime.supportsNativeSkills ? 'skill_not_bound' : 'native_skills_not_supported') :
        'dependency_not_supported'
    }));
    let runtimeIssue: string | undefined;
    try { await this.runtime.check(bundle.bot); } catch (error) {
      runtimeIssue = error instanceof Error && /^(?:bot_runtime_unsupported:|bot_launch_option_unsupported:|codex_unavailable$)/.test(error.message)
        ? error.message : 'runtime_check_failed';
    }
    let mcpIssue: string | undefined;
    if (bundle.mcpBindings?.length) {
      if (!this.runtime.checkMcp) mcpIssue = 'bot_mcp_runtime_unsupported';
      else try { await this.runtime.checkMcp(bundle.mcpBindings); } catch (error) {
        mcpIssue = error instanceof Error && /^(bot_mcp_|invalid_bot_mcp_)/.test(error.message)
          ? error.message : 'bot_mcp_catalog_unavailable';
      }
    }
    return { botId, version, paused: bundle.bot.paused, canEnable: !blockers.length && !runtimeIssue && !mcpIssue,
      blockers, runtimeIssue, mcpIssue, profile: bundle.profile,
      loadedSkills: bundle.skillSnapshot?.names ?? [],
      inactiveAutomations: bundle.dependencies?.inactiveAutomations ?? [],
      nativeDiscovery: 'checked_at_drain' };
  }

  private async checkRunnable(bundle: BotBundle) {
    const bindings = bundle.mcpBindings ?? [];
    if (bindings.length) {
      if (!this.runtime.checkMcp) throw new Error('bot_mcp_runtime_unsupported');
      await this.runtime.checkMcp(bindings);
    }
    const missing = this.missingDependencies(bundle);
    if (missing.length) throw new Error('bot_dependencies_missing:' + JSON.stringify(missing));
    await this.runtime.check(bundle.bot);
  }

  private scope(botId: string, workRef: string): Scope {
    if (!validId(botId) || !workRef) throw new Error('invalid_bot_work');
    return checkedScope({ module: 'bot', owner: botId, workRef });
  }

  private async work(scope: Scope) {
    const work = (await this.store.read<Work | null>(works, scopeId(scope), scope.owner, () => null)).value;
    if (!work) throw new Error('bot_work_not_found');
    return work;
  }

  async submit(botId: string, workRef: string, eventId: string, text: string) {
    const scope = this.scope(botId, workRef);
    const value = inputText(text);
    if (typeof eventId !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}$/.test(eventId) ||
        eventId.startsWith('deferred-answer:')) throw new Error('invalid_bot_event_id');
    const key = scopeId(scope);
    const agent = this.agent(scope);
    try {
      // Capability check before admitting a new event, outside the DB transaction.
      const previous = await agent.events.get(scope, eventId);
      if (!previous) {
        const current = await this.installed(botId);
        if (current.bundle.bot.paused) throw new Error('bot_paused');
        const pinned = (await this.store.read<Work | null>(works, key, scope.owner, () => null)).value;
        const checked = pinned ?? current;
        await this.checkRunnable(checked.bundle);
        return await this.store.transaction(async db => {
          // Use the same version we checked; if an update raced, let the caller try again.
          const row = await this.store.readForUpdate<Work | null>(works, key, scope.owner, () => null, db);
          const currentRow = await this.store.readForUpdate<Installed | null>(registry, digest(botId), localOwner, () => null, db);
          if (currentRow.value?.bundle.bot.paused) throw new Error('bot_paused');
          if (!currentRow.value || (row.value ?? currentRow.value).version !== checked.version) throw new Error('bot_version_changed');
          const work = row.value ?? { ...checked, session: randomUUID() };
          if (!row.value) await this.store.write(works, key, scope.owner, row.revision, work, db);
          return await agent.events.submitWithin(db, scope, { eventId, source: 'bot', kind: 'message',
            occurredAt: Date.now(), payload: { text: value }, workRef, sessionId: work.session });
        });
      }
      return await agent.events.submit(scope, { eventId, source: 'bot', kind: 'message',
        occurredAt: Date.now(), payload: { text: value }, workRef, sessionId: (await this.work(scope)).session });
    } finally { await agent.stop(); }
  }

  async answer(botId: string, workRef: string, waitId: string, text: string) {
    const scope = this.scope(botId, workRef);
    const agent = this.agent(scope);
    try {
      const request = await agent.deferred.get(scope, waitId);
      if (request?.kind !== 'input') throw new Error('bot_input_wait_not_found');
      return await agent.answer(scope, waitId, inputText(text));
    } finally { await agent.stop(); }
  }

  async drain(botId: string, workRef: string) {
    const scope = this.scope(botId, workRef);
    const work = await this.work(scope);
    await this.checkRunnable(work.bundle);
    const agent = this.agent(scope);
    try { return await agent.drain(scope); } finally { await agent.stop(); }
  }

  async status(botId: string, workRef: string, eventId: string) {
    const scope = this.scope(botId, workRef);
    const work = await this.work(scope);
    const agent = this.agent(scope);
    try {
      const event = await agent.events.get(scope, eventId);
      const waits = (await agent.deferred.list(scope, eventId)).map(w =>
        ({ id: w.waitId, question: w.question, state: w.state }));
      const messageId = 'bot-reply:' + digest(eventId);
      const reply = (await agent.outbox.list(scope)).find(m => m.messageId === messageId);
      const turn = (await this.store.read<TurnRecord | null>(turns,
        digest([scopeId(scope), eventId]), scope.owner, () => null)).value;
      const binding = (await this.store.read<Native>(native, scopeId(scope), scope.owner, () => ({}))).value;
      return { version: work.version, session: work.session, thread: binding.thread,
        event: event ? { state: event.state, ack: event.ack } : null, waits,
        reply: reply ? { id: reply.messageId, text: reply.body } : null,
        discoveredSkills: turn?.discoveredSkills, discoveredMcp: turn?.discoveredMcp, mcpCalls: turn?.mcpCalls,
        blocked: binding.blocked ?? (binding.pending ? 'native_outcome_unknown' : undefined) };
    } finally { await agent.stop(); }
  }

  private agent(scope: Scope) {
    const agent: SuperAgent = new SuperAgent({
      store: this.store, instanceId: randomUUID(), scopes: [scope],
      definition: { instructions: async () => (await this.work(scope)).bundle.files['SOUL.md'] ?? '',
        runtime: () => ({ run: input => this.turn(input, agent) }) }
    });
    return agent;
  }

  private async turn(input: RuntimeInput, agent: SuperAgent): Promise<RuntimeOutcome> {
    const { scope, event } = input;
    const key = scopeId(scope);
    const turnId = digest([key, event.eventId]);
    const work = await this.work(scope);
    const reserved = await this.store.transaction(async db => {
      const row = await this.store.readForUpdate<Native>(native, key, scope.owner, () => ({}), db);
      const completed = (await this.store.read<TurnRecord | null>(turns, turnId, scope.owner, () => null, db)).value;
      if (completed) return { completed };
      if (row.value.blocked || row.value.pending) return { blocked: row.value.blocked ?? 'native_outcome_unknown' };
      await this.store.write(native, key, scope.owner, row.revision, { ...row.value, pending: turnId }, db);
      return { thread: row.value.thread };
    });
    if ('completed' in reserved && reserved.completed) return reserved.completed.outcome;
    if ('blocked' in reserved && reserved.blocked) return { state: 'failed', error: reserved.blocked };
    let result: BotTurnResult | undefined;
    let failure: string | undefined;
    try {
      if (input.sessionId !== work.session) throw new Error('work_session_mismatch');
      const payload = event.payload as { text?: unknown; waitId?: string };
      const answer = event.kind === 'deferred.answer';
      const original = answer && payload.waitId ? await agent.deferred.get(scope, payload.waitId) : undefined;
      if (answer && (!original || original.sourceSessionId !== work.session)) throw new Error('answer_session_mismatch');
      result = await this.runtime.turn({ bot: work.bundle.bot, key, thread: reserved.thread, signal: input.signal,
        skillSnapshot: work.bundle.skillSnapshot, mcpBindings: work.bundle.mcpBindings,
        instructions: input.instructions, data: {
          work: { kind: answer ? 'answer' : 'message', text: inputText(payload.text),
            ...(original ? { question: original.question } : {}) },
          memory: Object.entries(work.bundle.files).filter(([name]) => name !== 'SOUL.md')
            .map(([file, text]) => ({ file, text }))
        } });
      if (!validId(result.thread) || (reserved.thread && result.thread !== reserved.thread)) throw new Error('native_session_mismatch');
      if (result.kind !== 'reply' && result.kind !== 'ask') throw new Error('invalid_native_result');
      inputText(result.text);
      if (work.bundle.skillSnapshot?.names.some(name => !result?.discoveredSkills?.includes(name))) {
        throw new Error('native_skill_discovery_unconfirmed');
      }
      for (const b of work.bundle.mcpBindings ?? []) {
        if (b.tools.some(tool => !result?.discoveredMcp?.some(r => r.server === b.alias && r.tool === tool))) {
          throw new Error('native_mcp_discovery_unconfirmed');
        }
      }
    } catch (error) {
      // Input may have reached the provider. Do not pretend failure is proof of non-delivery.
      result = undefined;
      failure = error instanceof Error && /^(native_skills_unavailable|native_mcp_unavailable)/.test(error.message)
        ? error.message : 'native_outcome_unknown';
    }
    const outcome: RuntimeOutcome = !result ? { state: 'failed', error: failure } : result.kind === 'ask'
      ? { state: 'deferred', kind: 'input', question: result.text }
      : { state: 'completed', reply: { recipient: 'local-caller', body: result.text,
        messageId: 'bot-reply:' + digest(event.eventId), workRef: scope.workRef } };
    await this.store.transaction(async db => {
      const row = await this.store.readForUpdate<Native>(native, key, scope.owner, () => ({}), db);
      if (row.value.pending !== turnId) throw new Error('native_turn_binding_lost');
      await this.store.write(turns, turnId, scope.owner, 0,
        { outcome, discoveredSkills: result?.discoveredSkills, discoveredMcp: result?.discoveredMcp, mcpCalls: result?.mcpCalls }, db);
      await this.store.write(native, key, scope.owner, row.revision, {
        thread: result?.thread ?? row.value.thread, ...(failure ? { blocked: failure } : {})
      }, db);
    });
    return outcome;
  }
}
