import { isDeepStrictEqual } from 'node:util';
import { randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { SuperAgent, type DocumentStore, type EffectRecord, type Scope, type TransactionContext } from '@superagent/core';
import { adapterDigest, execute, readAdapters, simulated, status, type Adapters, type Call } from './adapters.js';
import { check, contractOf, fits, OPS, type Catalog, type Definition } from './definition.js';
import { advance, childId, hash, mayExecute, unsettled, valueOf, type Input } from './engine.js';
import type { Mode, Run, RunRow, Saved, Scenario, Version } from './types.js';
import { BUILT_IN_WORKFLOWS } from './templates.js';

function threadOf(correlation: unknown) {
  const id = (correlation as { workflowRoot?: unknown } | null)?.workflowRoot;
  return typeof id === 'string' && /^[a-f0-9]{32}$/.test(id) ? id : undefined;
}

type Index = { active: string[]; runs: string[] };

/** A refusal the caller can act on. Nothing was changed. */
export class Refused extends Error {
  constructor(readonly status: 400 | 404 | 409, message: string) { super(message); }
}
const OWNER = 'workspace', DEFINITIONS = 'workflow-definition', NAMES = 'workflow-names', RUNS = 'workflow-run', INDEX = 'workflow-runs', LANE = 'workflow';
const keptRuns = 500;
const scopeOf = (run: string): Scope => ({ module: 'workflow', owner: OWNER, workRef: run });

export class WorkflowService {
  private readonly agent: SuperAgent;
  private readonly now: () => number;
  private stopped = false;
  private wanted = false;
  private working: Promise<void> | undefined;

  constructor(private readonly store: DocumentStore, private readonly directory: string, options: { clock?: () => number; pollMs?: number; leaseMs?: number } = {}) {
    this.now = options.clock ?? (() => Date.now());
    const every = options.pollMs ?? 3000;
    const authorize = async (effect: EffectRecord) => {
      const call = effect.input as Call, run = await this.find(effect.scope.workRef!);
      if (!mayExecute(run, call.node, call.attempt, call.args)) return 'deny' as const;
      return run!.mode === 'simulate' || (await this.adapterOf(run!, call.op)).same ? 'allow' as const : 'deny' as const;
    };
    this.agent = new SuperAgent({
      store, instanceId: randomUUID(), clock: this.now, scopes: async () => (await this.index()).value.active.map(scopeOf),
      timerIntervalMs: Math.min(1000, every), runIntervalMs: Math.min(1000, every), effectIntervalMs: every, effectRetryDelayMs: every,
      // An adapter answers within 100 s; the lease has to outlast that call.
      effectLeaseMs: options.leaseMs ?? 120_000,
      definition: {
        instructions: () => '',
        runtime: () => { throw new Error('a workflow run never starts a model'); },
        control: async (scope, event) => {
          await this.apply(scope.workRef!, toInput(event.kind, event.payload));
          return { state: 'handled' };
        },
      },
      effects: {
        op: { idempotent: false, authorize, execute: async e => execute(e, (await this.adapterOf(await this.run(e.scope.workRef!), (e.input as Call).op)).command),
          status: async e => { const a = await this.adapterOf(await this.run(e.scope.workRef!), (e.input as Call).op); return a.same ? status(e, a.command) : { status: 'unknown' }; } },
        simulate: { idempotent: true, authorize, execute: async e => simulated(e, (await this.run(e.scope.workRef!)).catalog[(e.input as Call).op]!) },
      },
    });
  }

  start() { this.agent.start(); void this.agent.dispatchEffects(); }
  async stop() { this.stopped = true; await this.working; await this.agent.stop(); }
  /** One explicit cycle, for tests. */
  async tick() { await this.agent.tick(); await this.agent.drain(); }

  // --- what can be called

  private adapters(): Promise<Adapters> { return readAdapters(join(this.directory, 'ops.json')); }
  private async adapterOf(run: Run, op: string) {
    const command = (await this.adapters()).commands[op];
    return { command, same: run.adapters[op] !== undefined && run.adapters[op] === adapterDigest(op, command, run.catalog[op]!) };
  }

  private async published(): Promise<Record<string, Definition>> {
    const all: Record<string, Definition> = { ...BUILT_IN_WORKFLOWS };
    for (const saved of await this.definitions()) for (const v of saved.versions) all[`${saved.id}@v${v.n}`] = v.definition;
    return all;
  }

  /** Every op and published version, and which ops this machine can really execute. */
  async catalog() {
    const { catalog, commands, problem } = await this.adapters(), workflows = await this.published();
    const all: Catalog = { ...OPS, ...catalog, ...Object.fromEntries(Object.entries(workflows).map(([k, d]) => [k, contractOf(d)])) };
    const ready = Object.keys(all).filter(k => !all[k]!.workflow && (/^(control\.|tool\.report@)/.test(k) || adapterDigest(k, commands[k], all[k]!)));
    return { ops: all, ready, ...(problem ? { problem } : {}) };
  }

  /** The definition with everything it reaches. Published versions only name published versions, so this ends. */
  private async lock(definition: Definition) {
    const { ops, problem } = await this.catalog(), { commands } = await this.adapters(), workflows = await this.published();
    const errors = check(definition, ops);
    if (errors.length) throw new Refused(400, '没有通过编译：' + errors.join('；'));
    const catalog: Catalog = {}, reached: Record<string, Definition> = {}, adapters: Record<string, string> = {}, missing = new Set<string>(), seen = new Set<string>();
    const visit = (d: Definition) => { for (const n of d.nodes) {
      if (seen.has(n.call)) continue;
      seen.add(n.call); catalog[n.call] = ops[n.call]!;
      if (workflows[n.call]) visit(reached[n.call] = workflows[n.call]!);
      else if (!/^(control\.|tool\.report@)/.test(n.call)) { adapters[n.call] = adapterDigest(n.call, commands[n.call], ops[n.call]!); if (!adapters[n.call]) missing.add(n.call); }
    } };
    visit(definition);
    return { catalog, workflows: reached, adapters, missing: [...missing], problem };
  }

  // --- drafts and versions

  private saved(id: string, db?: TransactionContext) {
    const none = (): Saved | null => null;
    return db ? this.store.readForUpdate<Saved | null>(DEFINITIONS, id, OWNER, none, db) : this.store.read<Saved | null>(DEFINITIONS, id, OWNER, none);
  }
  async definitions(): Promise<Saved[]> {
    const names = (await this.store.read<string[]>(NAMES, 'all', OWNER, () => [])).value;
    return (await Promise.all(names.map(id => this.saved(id)))).flatMap(r => r.value ? [r.value] : []).sort((a, b) => b.updatedAt - a.updatedAt);
  }
  async definition(id: string): Promise<Saved> {
    const { value } = await this.saved(id);
    if (!value) throw new Refused(404, '没有这个 Workflow');
    return value;
  }
  async compile(definition: unknown) { return { errors: check(definition, (await this.catalog()).ops) }; }

  /** A draft may be incomplete, but not unreadable. `expect` is the revision the person was editing; 0 creates it. */
  async save(definition: Definition, expect: number): Promise<Saved> {
    if (!definition || typeof definition.id !== 'string' || !/^[a-z0-9][a-z0-9._-]{0,79}$/.test(definition.id) || JSON.stringify(definition).length > 60_000) throw new Refused(400, '草稿需要有效的 id，且不能太大');
    if (Object.values(BUILT_IN_WORKFLOWS).some(d => d.id === definition.id && JSON.stringify(d) !== JSON.stringify(definition))) throw new Refused(400, `${definition.id} 是内置 Workflow，请换一个 id`);
    return this.store.transaction(async db => {
      const row = await this.saved(definition.id, db), old = row.value;
      if ((old?.revision ?? 0) !== expect) throw new Refused(409, old ? '草稿已在别处改过，请重新打开' : '草稿不存在，请重新保存');
      if (old && JSON.stringify(old.draft) === JSON.stringify(definition)) return old;
      const next: Saved = { ...(old ?? { id: definition.id, versions: [], default: null }), draft: definition, revision: expect + 1, updatedAt: this.now() };
      await this.store.write(DEFINITIONS, definition.id, OWNER, row.revision, next, db);
      if (!old) {
        const names = await this.store.readForUpdate<string[]>(NAMES, 'all', OWNER, () => [], db);
        await this.store.write(NAMES, 'all', OWNER, names.revision, [...names.value, definition.id], db);
      }
      return next;
    });
  }

  /** Freezes the draft as the next version. The same content twice is the same version. */
  async publish(id: string, expect: number, by: string): Promise<Saved> {
    const { ops } = await this.catalog();
    return this.store.transaction(async db => {
      const row = await this.saved(id, db), old = row.value;
      if (!old) throw new Refused(404, '先保存草稿再发布');
      if (old.revision !== expect) throw new Refused(409, '草稿已在别处改过，请重新打开');
      const errors = check(old.draft, ops), digest = hash(old.draft), last = old.versions.at(-1);
      if (errors.length) throw new Refused(400, '没有通过编译：' + errors.join('；'));
      if (last?.hash === digest) return old;
      const version: Version = { n: (last?.n ?? 0) + 1, hash: digest, definition: old.draft, publishedAt: this.now(), by };
      const next: Saved = { ...old, versions: [...old.versions, version], default: version.n, updatedAt: this.now() };
      await this.store.write(DEFINITIONS, id, OWNER, row.revision, next, db);
      return next;
    });
  }

  /** Runs keep the definition they started with, so only other workflows can need this one. */
  async remove(id: string, expect: number): Promise<{ removed: true }> {
    const users = (await this.definitions()).filter(s => s.id !== id && [s.draft, ...s.versions.map(v => v.definition)].some(d => d.nodes.some(n => n.call.startsWith(id + '@v')))).map(s => s.draft.title);
    if (users.length) throw new Refused(409, `「${users.join('」「')}」在调用它，先改掉那里再删除`);
    return this.store.transaction(async db => {
      const row = await this.saved(id, db);
      if (!row.value) throw new Refused(404, '没有这个流程');
      if (row.value.revision !== expect) throw new Refused(409, '它已在别处改过，请刷新后再删除');
      const names = await this.store.readForUpdate<string[]>(NAMES, 'all', OWNER, () => [], db);
      await this.store.write(NAMES, 'all', OWNER, names.revision, names.value.filter(n => n !== id), db);
      await this.store.write(DEFINITIONS, id, OWNER, row.revision, null, db);
      return { removed: true as const };
    });
  }

  async setDefault(id: string, n: number): Promise<Saved> {
    return this.store.transaction(async db => {
      const row = await this.saved(id, db);
      if (!row.value?.versions.some(v => v.n === n)) throw new Refused(404, '没有这个版本');
      const next = { ...row.value, default: n };
      await this.store.write(DEFINITIONS, id, OWNER, row.revision, next, db);
      return next;
    });
  }

  // --- runs

  private index(db?: TransactionContext) {
    const none = (): Index => ({ active: [], runs: [] });
    return db ? this.store.readForUpdate<Index>(INDEX, 'all', OWNER, none, db) : this.store.read<Index>(INDEX, 'all', OWNER, none);
  }
  private async find(id: string): Promise<Run | null> { return (await this.store.read<Run | null>(RUNS, id, OWNER, () => null)).value; }
  async run(id: string): Promise<Run> {
    const run = await this.find(id);
    if (!run) throw new Refused(404, '没有这个运行');
    return run;
  }
  async runs(): Promise<RunRow[]> {
    const found = await Promise.all((await this.index()).value.runs.slice(-100).reverse().map(id => this.find(id)));
    const waits = async (r: Run): Promise<string | null> => {
      const s = r.status === 'running' ? r.nodes[r.at] : undefined, child = s?.waits === 'child' ? await this.find(s.childRun!) : null;
      return child ? await waits(child) ?? 'child' : s?.waits ?? (s?.status === 'unknown' ? 'unknown' : null);
    };
    return Promise.all(found.flatMap(r => r && !r.parent ? [r] : []).map(async r => ({ id: r.id, workflow: r.workflow, title: r.title, mode: r.mode, status: r.status, note: r.note, at: r.at, by: r.by,
      thread: threadOf(r.correlation), waiting: await waits(r), createdAt: r.createdAt, updatedAt: r.updatedAt })));
  }

  /** `workflow` is `<id>@vN` for a real run; a simulation may take a draft. The same key is the same run. */
  async startRun(ask: { workflow?: string; definition?: Definition; versionHash?: string; mode: Mode; inputs?: Record<string, string>; scenarios?: Record<string, Scenario>; key: string; correlation?: unknown }, by: string): Promise<Run> {
    if (typeof ask.key !== 'string' || !/^[\w.:-]{8,128}$/.test(ask.key) || !['real', 'simulate'].includes(ask.mode)) throw new Refused(400, '需要 key 和运行方式');
    if (ask.mode === 'real' && !ask.workflow) throw new Refused(400, '真实运行只能使用已发布的版本');
    const id = hash('run', ask.key).slice(0, 32), definition = ask.workflow ? (await this.published())[ask.workflow] : ask.definition, name = ask.workflow ?? `${ask.definition?.id}（草稿）`;
    if (!definition) throw new Refused(404, '没有这个已发布的版本');
    if (ask.versionHash !== undefined && (ask.mode !== 'real' || ask.versionHash !== hash(definition)))
      throw new Refused(409, '这个已发布版本已改变，请重新核对后再运行');
    const root = threadOf(ask.correlation);
    if (!root && ask.correlation && typeof ask.correlation === 'object' && Object.hasOwn(ask.correlation, 'workflowRoot'))
      throw new Refused(400, '运行对话标识无效');
    const inputs = this.inputsFor(definition, ask.inputs ?? {});
    const matches = (r: Run) => r.workflow === name && r.mode === ask.mode && isDeepStrictEqual(r.definition, definition)
      && isDeepStrictEqual(r.inputs, inputs) && isDeepStrictEqual(r.correlation, ask.correlation);
    const old = await this.find(id);
    if (old) { if (!matches(old)) throw new Refused(409, '这个 key 已经启动过另一个运行'); return old; }
    if (root) {
      const first = await this.find(root);
      if (!first || first.parent || threadOf(first.correlation) || first.mode !== ask.mode) throw new Refused(409, '需要同一运行方式的对话起始运行');
      const { workflowRoot: _root, ...host } = ask.correlation as Record<string, unknown>;
      if (!isDeepStrictEqual(first.correlation ?? {}, host)) throw new Refused(409, '运行不属于同一条宿主对话');
    }
    const { catalog, workflows, adapters, missing, problem } = await this.lock(definition);
    if (ask.mode === 'real' && missing.length) throw new Refused(400, (problem ? problem + '。' : '') + '这些 op 还没有适配器，不能真实运行：' + missing.join('、'));
    const run = this.fresh({ id, workflow: name, definition, workflows, catalog, adapters, inputs, mode: ask.mode, scenarios: ask.scenarios ?? {}, by, ...(ask.correlation !== undefined ? { correlation: ask.correlation } : {}) });
    await this.store.transaction(async db => { if (!(await this.store.readForUpdate<Run | null>(RUNS, id, OWNER, () => null, db)).value) await this.create(run, db); });
    await this.settle();
    const started = await this.run(id);
    if (!matches(started)) throw new Refused(409, '这个 key 已经启动过另一个运行');
    return started;
  }

  private inputsFor(definition: Definition, given: Record<string, unknown>) {
    const extra = Object.keys(given).filter(k => !Object.hasOwn(definition.inputs, k));
    if (extra.length) throw new Refused(400, '没有这些输入：' + extra.join('、'));
    return Object.fromEntries(Object.entries(definition.inputs).map(([k, f]) => {
      const v = given[k] ?? f.default;
      if (!fits(f.type, v)) throw new Refused(400, `输入 ${k} 需要 ${f.type}`);
      return [k, v as string];
    }));
  }
  private fresh(part: Pick<Run, 'id' | 'workflow' | 'definition' | 'workflows' | 'catalog' | 'adapters' | 'inputs' | 'mode' | 'scenarios' | 'by'> & Partial<Run>): Run {
    const now = this.now();
    return { title: part.definition.title, status: 'running', note: '', at: part.definition.entry, createdAt: now, updatedAt: now, trail: [],
      nodes: Object.fromEntries(part.definition.nodes.map(n => [n.id, { status: 'pending' as const, attempt: 0 }])), ...part };
  }
  private async create(run: Run, db: TransactionContext) {
    await this.store.write(RUNS, run.id, OWNER, 0, run, db);
    const index = await this.index(db);
    await this.store.write(INDEX, 'all', OWNER, index.revision, { active: [...index.value.active, run.id], runs: [...index.value.runs, run.id].slice(-keptRuns) }, db);
    await this.tell(run.id, 'start', { type: 'start' }, db);
  }
  /** An ended run is no longer looked at, so whoever has news for it puts it back first. */
  private async tell(run: string, id: string, input: Input, db: TransactionContext) {
    const index = await this.index(db);
    if (!index.value.active.includes(run)) await this.store.write(INDEX, 'all', OWNER, index.revision, { ...index.value, active: [...index.value.active, run] }, db);
    return this.agent.events.submitControlWithin(db, scopeOf(run), { eventId: 'run:' + id, source: 'workflow', kind: 'workflow.input', occurredAt: this.now(), payload: input }, LANE);
  }

  /** One fact in, and the new state with everything it asks for, in one transaction. */
  private async apply(id: string, input: Input | null) {
    if (!input) return;
    let acted = false;
    await this.store.transaction(async db => {
      const row = await this.store.readForUpdate<Run | null>(RUNS, id, OWNER, () => null, db);
      if (!row.value) return;
      const { run, actions } = advance(row.value, input, this.now()), scope = scopeOf(id);
      await this.store.write(RUNS, id, OWNER, row.revision, run, db);
      for (const a of actions) {
        if (a.do === 'effect') await this.agent.effects.record(scope, { operationId: a.operationId, kind: run.mode === 'real' ? 'op' : 'simulate', target: a.op, control: LANE,
          input: { op: a.op, node: a.node, attempt: a.attempt, args: a.args } satisfies Call, authorization: { run: id, by: run.by }, maxAttempts: 2 }, undefined, db);
        else if (a.do === 'timer') await this.agent.timers.put(scope, { scheduleId: hash(a.node, a.attempt).slice(0, 40), dueAt: a.dueAt, control: LANE, payload: { node: a.node, attempt: a.attempt } }, db);
        else if (a.do === 'child') {
          await this.create(this.fresh({ id: a.run, workflow: a.call, definition: run.workflows[a.call]!, workflows: run.workflows, catalog: run.catalog, adapters: run.adapters, inputs: a.inputs, mode: run.mode, scenarios: {}, by: run.by, parent: { run: id, node: a.node, attempt: a.attempt } }), db);
        } else if (a.do === 'cancel-child') await this.tell(a.run, 'cancel', { type: 'cancel', by: '父运行' }, db);
        else if (run.parent) await this.tell(run.parent.run, `child:${run.id}:${run.trail.length}`, { type: 'child', node: run.parent.node, attempt: run.parent.attempt, state: a.state, note: run.note, ...(run.outputs ? { outputs: run.outputs } : {}) }, db);
      }
      const index = await this.index(db), active = index.value.active.filter(x => x !== id);
      if (unsettled(run)) active.push(id);
      if (active.length !== index.value.active.length) await this.store.write(INDEX, 'all', OWNER, index.revision, { ...index.value, active }, db);
      acted = actions.length > 0;
    });
    if (acted) this.kick();
  }

  /** Carries out what a step just asked for, until nothing is left. The intervals are only the fallback. */
  private kick() {
    if (this.stopped) return;
    this.wanted = true;
    this.working ??= (async () => {
      while (this.wanted && !this.stopped) { this.wanted = false; await this.agent.drain(); await this.agent.dispatchEffects(); await this.agent.drain(); }
    })().catch(error => console.error('workflow_step_failed', error)).finally(() => { this.working = undefined; });
  }
  /** The caller sees its own request taken in; outside calls go on behind it. */
  private async settle() { await this.agent.drain(); this.kick(); }
  private async act(id: string, key: string, input: Input) {
    const run = await this.run(id);
    await this.store.transaction(async db => { await this.tell(id, key, input, db); });
    await this.settle();
    return this.run(run.id);
  }

  /** The caller has authenticated `by`. The attempt names exactly what was on the screen. */
  async decide(id: string, node: string, attempt: number, decision: 'approve' | 'reject', by: string): Promise<Run> {
    const s = (await this.run(id)).nodes[node];
    if (!['approve', 'reject'].includes(decision)) throw new Refused(400, '只能批准或拒绝');
    if (s?.status !== 'waiting' || s.waits !== 'approval' || s.attempt !== attempt) throw new Refused(409, '这个审批已经处理过，或已过期');
    return this.act(id, `decision:${node}:${attempt}`, { type: 'decision', node, attempt, decision, by });
  }
  async cancel(id: string, by: string): Promise<Run> {
    const run = await this.run(id);
    if (run.parent) throw new Refused(409, '请在父运行里取消');
    return run.status === 'running' ? this.act(id, 'cancel', { type: 'cancel', by }) : run;
  }
  async retry(id: string, by: string): Promise<Run> {
    const run = await this.run(id);
    if (run.status !== 'failed' || !run.retry) throw new Refused(409, '这个运行不能重试，请启动新的运行');
    return this.act(id, `retry:${run.trail.length}`, { type: 'retry', by });
  }
  /** A person looked at the platform and says whether an unknown call took effect. */
  async resolve(id: string, node: string, took: boolean, evidence: string, outputs: Record<string, unknown> | undefined, by: string): Promise<Run> {
    const run = await this.run(id), s = run.nodes[node], contract = run.catalog[run.definition.nodes.find(n => n.id === node)?.call ?? ''];
    if (s?.status !== 'unknown' || !s.operationId || !contract) throw new Refused(409, '这个节点没有等待核实的结果');
    if (typeof evidence !== 'string' || !evidence.trim() || evidence.length > 2000) throw new Refused(400, '写明你核实到了什么');
    const wrong = took ? Object.entries(contract.out).filter(([k, type]) => !fits(type, outputs?.[k])).map(([k, type]) => `${k}（${type}）`) : [];
    if (wrong.length) throw new Refused(400, '已生效时需要填写结果：' + wrong.join('、'));
    const operationId = s.operationId, note = `${by}：${evidence}`;
    await this.store.transaction(async db => {
      const settled = await this.agent.effects.resolve(scopeOf(id), operationId, took ? { status: 'confirmed', receipt: { outputs }, evidence: note } : { status: 'absent', evidence: note }, 'person', db);
      if (!settled) throw new Refused(409, '结果刚刚已经核实');
      await this.tell(id, 'resolved:' + operationId.slice(33), { type: 'effect', operationId, state: settled.state, by: 'person', ...(took ? { receipt: settled.receipt } : { error: '经人核实没有生效' }) }, db);
    });
    await this.settle();
    return this.run(id);
  }
}

/** Events of the control lane: our own inputs, timers and effect receipts. */
function toInput(kind: string, payload: unknown): Input | null {
  const p = payload as Record<string, unknown>;
  if (kind === 'workflow.input') return p as Input;
  if (kind === 'timer.due') return { type: 'timer', ...(p.payload as { node: string; attempt: number }) };
  if (kind.startsWith('effect.')) return { type: 'effect', operationId: String(p.operationId), state: String(p.state), receipt: p.receipt, ...(p.error ? { error: String(p.error) } : {}) };
  return null;
}
export { childId, valueOf };
