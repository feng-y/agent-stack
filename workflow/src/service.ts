import { isDeepStrictEqual } from 'node:util';
import { randomUUID } from 'node:crypto';
import { readFile, readdir } from 'node:fs/promises';
import { join } from 'node:path';
import { OutboxDispatcher, SuperAgent, checkedScope, containsMemorySecret, type DocumentStore, type EffectRecord, type Scope, type TransactionContext } from '@superagent/core';
import { adapterDigest, execute, readAdapters, simulated, status, type AdapterAnswer, type AdapterRequest, type Adapters, type Call } from './adapters.js';
import { check, contractOf, fits, OPS, type Catalog, type Definition } from './definition.js';
import { advance, childId, hash, mayExecute, unsettled, valueOf, type Input } from './engine.js';
import type { ImportOrigin, Mode, Run, RunRow, Saved, Scenario, Version } from './types.js';
import { contentDigest, makeBundle, verifyBundle, type WorkflowBundle } from './bundle.js';
import { type WorkflowReceipt, type WorkflowReceiptSink } from './receipts.js';
import { BUILT_IN_WORKFLOWS } from './templates.js';

function threadOf(correlation: unknown) {
  const id = (correlation as { workflowRoot?: unknown } | null)?.workflowRoot;
  return typeof id === 'string' && /^[a-f0-9]{32}$/.test(id) ? id : undefined;
}

type Index = { active: string[]; runs: string[]; prepared?: string[] };
type Thread = { by: string; roots: string[] };

/** A refusal the caller can act on. Nothing was changed. */
export class Refused extends Error {
  constructor(readonly status: 400 | 404 | 409, message: string) { super(message); }
}
const DEFINITIONS = 'workflow-definition', NAMES = 'workflow-names', BUNDLES = 'workflow-bundle', RUNS = 'workflow-run', STARTS = 'workflow-start', THREADS = 'workflow-thread', INDEX = 'workflow-runs', LANE = 'workflow';
const keptRuns = 500;
type Snapshot = { definition: Definition; workflows: Record<string, Definition>; catalog: Catalog };
/** Host policy owns platform permissions and evidence requirements. A definition cannot grant either. */
export type WorkflowProtection = {
  protected(op: string): boolean;
  publish(snapshot: Snapshot, by: string): Promise<void>;
  authorize(run: Run, call: Call): Promise<boolean>;
};
export type WorkflowHostedAdapter = (call: {
  command: readonly string[]; revision: string; run: Run; verb: 'execute' | 'status'; request: AdapterRequest;
}) => Promise<AdapterAnswer>;

export class WorkflowService {
  private readonly agent: SuperAgent;
  private readonly now: () => number;
  private readonly owner: string;
  private readonly outbox?: OutboxDispatcher;
  private readonly receiptScope: Scope;
  private readonly protection?: WorkflowProtection;
  private readonly hostedAdapter?: WorkflowHostedAdapter;
  private readonly every: number;
  private receiptTimer?: ReturnType<typeof setInterval>;
  private sending?: Promise<void>;
  private stopped = false;
  private wanted = false;
  private working: Promise<void> | undefined;

  constructor(private readonly store: DocumentStore, private readonly directory: string, options: { clock?: () => number; pollMs?: number; leaseMs?: number; owner?: string; receipts?: WorkflowReceiptSink; protection?: WorkflowProtection; hostedAdapter?: WorkflowHostedAdapter } = {}) {
    this.owner = checkedScope({ module: 'workflow', owner: options.owner ?? 'workspace' }).owner;
    this.receiptScope = { module: 'workflow', owner: this.owner };
    this.protection = options.protection;
    this.hostedAdapter = options.hostedAdapter;
    this.now = options.clock ?? (() => Date.now());
    const every = this.every = options.pollMs ?? 3000;
    const authorize = async (effect: EffectRecord) => {
      const call = effect.input as Call, run = await this.find(effect.scope.workRef!);
      if (!mayExecute(run, call)) return 'deny' as const;
      if (run!.mode === 'simulate') return 'allow' as const;
      if (!(await this.adapterOf(run!, call.op)).same) return 'deny' as const;
      return await this.platformAllowed(run!, call) ? 'allow' as const : 'deny' as const;
    };
    this.agent = new SuperAgent({
      store, instanceId: randomUUID(), clock: this.now, scopes: async () => {
        await this.recoverStarts();
        return (await this.index()).value.active.map(id => this.scopeOf(id));
      },
      timerIntervalMs: Math.min(1000, every), runIntervalMs: Math.min(1000, every), effectIntervalMs: every, effectRetryDelayMs: every,
      // An adapter answers within 100 s; the lease has to outlast that call.
      effectLeaseMs: options.leaseMs ?? 120_000,
      definition: {
        instructions: () => '',
        runtime: () => { throw new Error('a workflow run never starts a model'); },
        control: async (scope, event) => {
          await this.apply(scope.workRef!, toInput(event.kind, event.payload, event.occurredAt));
          return { state: 'handled' };
        },
      },
      effects: {
        op: { idempotent: false, authorize, execute: async e => {
          const call = e.input as Call, run = await this.run(e.scope.workRef!);
          const adapter = await this.adapterOf(run, call.op);
          if (!adapter.same) return { status: 'failed', retryable: false, error: '固定的适配器修订不可用' };
          const current = await this.run(run.id);
          if (!mayExecute(current, call) || !await this.platformAllowed(current, call))
            return { status: 'failed', retryable: false, error: '当前授权或运行状态不允许执行' };
          return execute(e, adapter.command, adapter.invoke);
        },
          status: async e => { const a = await this.adapterOf(await this.run(e.scope.workRef!), (e.input as Call).op); return a.same ? status(e, a.command, a.invoke) : { status: 'unknown' }; } },
        simulate: { idempotent: true, authorize, execute: async e => simulated(e, (await this.run(e.scope.workRef!)).catalog[(e.input as Call).op]!) },
      },
    });
    if (options.receipts) {
      const sink = options.receipts;
      this.outbox = new OutboxDispatcher({
        outbox: this.agent.outbox, scopes: async () => [this.receiptScope], clock: this.now,
        instance: randomUUID(), retryDelayMs: every, durable: true,
        transport: {
          send: async message => {
            await sink.record(JSON.parse(message.body) as WorkflowReceipt);
            return { status: 'sent' };
          },
          status: message => sink.status(message.messageId),
        },
      });
    }
  }

  start() {
    this.agent.start();
    void this.agent.dispatchEffects();
    if (this.outbox && !this.receiptTimer) {
      this.receiptTimer = setInterval(() => void this.deliver(), this.every);
      this.receiptTimer.unref();
      void this.deliver();
    }
  }
  async stop() {
    this.stopped = true;
    clearInterval(this.receiptTimer);
    await this.working;
    await this.agent.stop();
    await this.sending;
  }
  /** One explicit cycle, for tests. */
  async tick() { await this.agent.tick(); await this.agent.drain(); await this.deliver(); }

  private deliver() {
    if (!this.outbox || this.stopped) return;
    return this.sending ??= (async () => {
      await this.outbox!.dispatch();
      await this.outbox!.reconcile();
    })().catch(error => console.error('workflow_receipt_delivery_failed', error)).finally(() => { this.sending = undefined; });
  }

  private documentId(id: string) { return this.owner === 'workspace' ? id : hash(this.owner, id); }

  private scopeOf(run: string): Scope { return { module: 'workflow', owner: this.owner, workRef: run }; }

  // --- what can be called

  private adapters(): Promise<Adapters> { return readAdapters(join(this.directory, 'ops.json')); }
  private async platformAllowed(run: Run, call: Call) {
    if (this.protection) return this.protection.authorize(run, call);
    return !run.protectedOps?.includes(call.op) && !(await this.adapters()).protected?.includes(call.op);
  }

  private async adapterOf(run: Run, op: string): Promise<{ same: boolean; command?: string[] | undefined;
    invoke?: ((verb: 'execute' | 'status', request: AdapterRequest) => Promise<AdapterAnswer>) | undefined }> {
    const revision = run.adapters[op], contract = run.catalog[op]!;
    if (!revision) return { same: false };
    const active = await this.adapters(), command = active.commands[op];
    const match = async (adapters: Adapters) => {
      const configured = adapters.catalog[op] ?? OPS[op];
      const path = adapters.commands[op], hosted = adapters.hosted?.includes(op) ?? false;
      if (!configured || !isDeepStrictEqual(configured, contract) ||
          revision !== await adapterDigest(op, path, configured, adapters.files?.[op], hosted) ||
          hosted && (!path || !this.hostedAdapter)) return;
      const invoke = hosted && path && this.hostedAdapter
        ? (verb: 'execute' | 'status', request: AdapterRequest) => this.hostedAdapter!({ command: path, revision, run, verb, request })
        : undefined;
      return { same: true, command: path, invoke };
    };
    const current = await match(active);
    if (current) return current;
    // Old runs did not record program bytes. Keep the original command rule for those runs.
    if (!run.threadId && command && !active.hosted?.includes(op) && revision === hash(command, contract)) return { same: true, command };
    if (/^[a-f0-9]{64}$/.test(revision)) {
      const archived = await readAdapters(join(this.directory, 'revisions', revision + '.json'));
      const pinned = await match(archived);
      if (pinned) return pinned;
    }
    return { same: false };
  }

  private async published(): Promise<Record<string, Definition>> {
    const all: Record<string, Definition> = { ...BUILT_IN_WORKFLOWS };
    for (const saved of await this.definitions()) for (const v of saved.versions) all[`${saved.id}@v${v.n}`] = v.definition;
    return all;
  }

  /** Hosts can install read-only templates alongside their OP configuration. */
  async templates() {
    const { ops } = await this.catalog();
    const names = await readdir(this.directory);
    const found: Definition[] = [];
    for (const name of names.filter(name => name.endsWith('.workflow.json')).sort()) {
      try {
        const source = await readFile(join(this.directory, name), 'utf8');
        if (source.length > 60_000 || containsMemorySecret(source)) continue;
        const draft = JSON.parse(source) as Definition;
        if (!check(draft, ops).length) found.push(draft);
      } catch { /* An unreadable template is unavailable. */ }
    }
    return found;
  }

  /** Every op and published version, and which ops this machine can really execute. */
  async catalog() {
    const { catalog, commands, files, hosted, problem } = await this.adapters(), workflows = await this.published();
    const ops: Catalog = { ...OPS, ...catalog, ...Object.fromEntries(Object.entries(workflows).map(([k, d]) => [k, contractOf(d)])) };
    const ready = (await Promise.all(Object.entries(ops).map(async ([key, contract]) =>
      !contract.workflow && (/^(control\.|tool\.report@)/.test(key) || (!hosted?.includes(key) || this.hostedAdapter) &&
        await adapterDigest(key, commands[key], contract, files?.[key], hosted?.includes(key))) ? key : null)))
      .flatMap(key => key ? [key] : []);
    return { ops, ready, ...(problem ? { problem } : {}) };
  }

  /** The definition with everything it reaches. Published versions only name published versions, so this ends. */
  private async lock(definition: Definition) {
    const { catalog: configured, commands, files, hosted, problem, protected: guarded } = await this.adapters(), workflows = await this.published();
    const ops: Catalog = { ...OPS, ...configured, ...Object.fromEntries(Object.entries(workflows).map(([k, d]) => [k, contractOf(d)])) };
    const errors = check(definition, ops);
    if (errors.length) throw new Refused(400, '没有通过编译：' + errors.join('；'));
    const catalog: Catalog = {}, reached: Record<string, Definition> = {}, adapters: Record<string, string> = {}, missing = new Set<string>();
    const visit = async (d: Definition) => { for (const n of d.nodes) {
      if (Object.hasOwn(catalog, n.call)) continue;
      catalog[n.call] = ops[n.call]!;
      if (workflows[n.call]) await visit(reached[n.call] = workflows[n.call]!);
      else if (!/^(control\.|tool\.report@)/.test(n.call)) {
        const hostedOp = hosted?.includes(n.call);
        adapters[n.call] = hostedOp && !this.hostedAdapter ? '' : await adapterDigest(n.call, commands[n.call], ops[n.call]!, files?.[n.call], hostedOp);
        if (!adapters[n.call]) missing.add(n.call);
      }
    } };
    await visit(definition);
    const protectedOps = Object.keys(catalog).filter(op => !catalog[op]!.workflow && (guarded?.includes(op) || this.protection?.protected(op)));
    return { catalog, workflows: reached, adapters, protectedOps, missing: [...missing], problem };
  }

  // --- drafts and versions

  private saved(id: string, db?: TransactionContext) {
    const none = (): Saved | null => null;
    return db ? this.store.readForUpdate<Saved | null>(DEFINITIONS, this.documentId(id), this.owner, none, db) : this.store.read<Saved | null>(DEFINITIONS, this.documentId(id), this.owner, none);
  }
  async definitions(): Promise<Saved[]> {
    const names = (await this.store.read<string[]>(NAMES, this.documentId('all'), this.owner, () => [])).value;
    return (await Promise.all(names.map(id => this.saved(id)))).flatMap(r => r.value ? [r.value] : []).sort((a, b) => b.updatedAt - a.updatedAt);
  }
  async definition(id: string): Promise<Saved> {
    const { value } = await this.saved(id);
    if (!value) throw new Refused(404, '没有这个 Workflow');
    return value;
  }
  async compile(definition: unknown) { return { errors: check(definition, (await this.catalog()).ops) }; }

  /** A draft may be incomplete, but not unreadable. `expect` is the revision the person was editing; 0 creates it. */
  async save(definition: Definition, expect: number, origin?: ImportOrigin): Promise<Saved> {
    if (!definition || typeof definition.id !== 'string' || !/^[a-z0-9][a-z0-9._-]{0,79}$/.test(definition.id) || JSON.stringify(definition).length > 60_000) throw new Refused(400, '草稿需要有效的 id，且不能太大');
    if (containsMemorySecret(JSON.stringify(definition))) throw new Refused(400, '草稿包含凭证');
    if (Object.values(BUILT_IN_WORKFLOWS).some(d => d.id === definition.id && JSON.stringify(d) !== JSON.stringify(definition))) throw new Refused(400, `${definition.id} 是内置 Workflow，请换一个 id`);
    return this.store.transaction(async db => {
      const row = await this.saved(definition.id, db), old = row.value;
      if ((old?.revision ?? 0) !== expect) throw new Refused(409, old ? '草稿已在别处改过，请重新打开' : '草稿不存在，请重新保存');
      if (old && isDeepStrictEqual(old.draft, definition) && (!origin || isDeepStrictEqual(old.origin, origin))) return old;
      const next: Saved = { ...(old ?? { id: definition.id, versions: [], default: null }), draft: definition, origin, revision: expect + 1, updatedAt: this.now() };
      await this.store.write(DEFINITIONS, this.documentId(definition.id), this.owner, row.revision, next, db);
      if (!old) {
        const names = await this.store.readForUpdate<string[]>(NAMES, this.documentId('all'), this.owner, () => [], db);
        await this.store.write(NAMES, this.documentId('all'), this.owner, names.revision, [...names.value, definition.id], db);
      }
      return next;
    });
  }

  /** Freezes the draft as the next version. The same content twice is the same version. */
  async publish(id: string, expect: number, by: string): Promise<Saved> {
    const oldDraft = await this.definition(id);
    const snapshot = await this.lock(oldDraft.draft);
    await this.checkVersionContracts(snapshot);
    if (!this.protection && snapshot.protectedOps.length) throw new Refused(409, '宿主未提供受保护操作的授权策略');
    await this.protection?.publish({ ...snapshot, definition: oldDraft.draft }, by);
    return this.store.transaction(async db => {
      const row = await this.saved(id, db), old = row.value;
      if (!old) throw new Refused(404, '先保存草稿再发布');
      if (old.revision !== expect || old.revision !== oldDraft.revision) throw new Refused(409, '草稿已在别处改过，请重新打开');
      const digest = hash(old.draft), last = old.versions.at(-1);
      const n = (last?.n ?? 0) + 1, publishedAt = this.now();
      const bundle = this.bundle(`${id}@v${n}`, old.draft, snapshot, { by, publishedAt });
      const bundleDigest = bundle.workflows[bundle.root]!.digest;
      if (old.origin && old.origin.digest !== bundleDigest) throw new Refused(409, '本机依赖与导入版本不一致');
      if (last?.hash === digest && (!last.bundleDigest || last.bundleDigest === bundleDigest)) return old;
      const version: Version = { n, hash: digest, definition: old.draft, publishedAt, by, bundleDigest, ...(old.origin && { origin: old.origin }) };
      const bundleId = this.bundleId(id, version);
      await this.store.write(BUNDLES, bundleId, this.owner, 0, bundle, db);
      const next: Saved = { ...old, versions: [...old.versions, version], default: version.n, updatedAt: this.now() };
      await this.store.write(DEFINITIONS, this.documentId(id), this.owner, row.revision, next, db);
      return next;
    });
  }

  private bundle(ref: string, definition: Definition, snapshot: Pick<Snapshot, 'workflows' | 'catalog'>, source: WorkflowBundle['source']) {
    try { return makeBundle(ref, definition, snapshot.workflows, snapshot.catalog, source); }
    catch (error) { throw new Refused(400, (error as Error).message); }
  }

  private bundleId(id: string, version: Version) {
    return hash(this.owner, id, version.n, version.bundleDigest, version.by, version.publishedAt);
  }

  private async checkVersionContracts(snapshot: Pick<Snapshot, 'workflows' | 'catalog'>) {
    for (const saved of await this.definitions()) for (const v of saved.versions) {
      const ref = `${saved.id}@v${v.n}`, definition = snapshot.workflows[ref];
      if (!definition || !v.bundleDigest) continue;
      const bundle = this.bundle(ref, definition, snapshot, { by: v.by, publishedAt: v.publishedAt });
      if (bundle.workflows[ref]?.digest !== v.bundleDigest)
        throw new Refused(409, '本机 Workflow 或 OP 契约已变，请重新绑定和发布');
    }
  }

  async exportVersion(id: string, n: number) {
    const version = (await this.definition(id)).versions.find(v => v.n === n);
    if (!version) throw new Refused(404, '没有这个已发布的版本');
    const saved = (await this.store.read<WorkflowBundle | null>(BUNDLES, this.bundleId(id, version), this.owner, () => null)).value;
    if (saved) return saved;
    const snapshot = await this.lock(version.definition);
    const bundle = this.bundle(`${id}@v${n}`, version.definition, snapshot, { by: version.by, publishedAt: version.publishedAt });
    if (version.bundleDigest && version.bundleDigest !== bundle.workflows[bundle.root]!.digest)
      throw new Refused(409, '本机 Workflow 或 OP 契约已变，请重新绑定和发布');
    return bundle;
  }

  private async importPlan(raw: WorkflowBundle) {
    let bundle: WorkflowBundle;
    try { bundle = verifyBundle(raw); }
    catch (error) { throw new Refused(400, (error as Error).message); }
    const { ops, ready } = await this.catalog(), existing = await this.definitions();
    const blockers = Object.entries(bundle.ops).flatMap(([name, contract]) =>
      !Object.hasOwn(ops, name) ? [`本机缺少 OP：${name}`] :
      contentDigest(contract) !== contentDigest(ops[name]) ? [`本机 OP 契约不同：${name}`] :
      !ready.includes(name) ? [`本机 OP 未绑定：${name}`] : []);
    const entries = [];
    for (const [ref, entry] of Object.entries(bundle.workflows)) {
      const prior = existing.find(d => d.id === entry.definition.id);
      const builtin = BUILT_IN_WORKFLOWS[ref];
      let match: number | undefined;
      const resuming = prior?.origin?.digest === entry.digest;
      if (prior) {
        for (const version of prior.versions) {
          const local = await this.exportVersion(prior.id, version.n).catch(() => null);
          if (local?.workflows[local.root]?.digest === entry.digest) { match = version.n; break; }
        }
        if (match === undefined && !resuming) blockers.push(`本机有同名 Workflow：${entry.definition.id}`);
      }
      if (builtin && (!isDeepStrictEqual(builtin, entry.definition) || !Object.hasOwn(ops, ref))) blockers.push(`内置 Workflow 内容不同：${ref}`);
      entries.push({ ref, definition: entry.definition, match, revision: resuming ? prior!.revision : 0, builtin: !!builtin });
    }
    return { bundle, entries, blockers };
  }

  async previewImport(raw: WorkflowBundle) {
    const { bundle, entries, blockers } = await this.importPlan(raw);
    return { source: bundle.source, root: bundle.root, digest: bundle.workflows[bundle.root]!.digest, blockers,
      versions: entries.map(({ ref, match, builtin }) => ({ ref, match, builtin })),
      ops: Object.keys(bundle.ops) };
  }

  /** Preview never writes. The confirmed import publishes missing dependencies and saves the root as a draft. */
  async importBundle(raw: WorkflowBundle, digest: string, by: string): Promise<Saved> {
    const { bundle, entries, blockers } = await this.importPlan(raw);
    if (bundle.workflows[bundle.root]!.digest !== digest) throw new Refused(409, '文件已变，请重新预览');
    if (blockers.length) throw new Refused(409, blockers.join('；'));
    const mapping = new Map<string, string>();
    for (const { ref, definition, match, revision, builtin } of entries) {
      if (match !== undefined) {
        if (ref === bundle.root) return this.definition(definition.id);
        mapping.set(ref, `${definition.id}@v${match}`);
        continue;
      }
      if (builtin) { mapping.set(ref, ref); continue; }
      const draft = { ...definition, nodes: definition.nodes.map(node => ({ ...node, call: mapping.get(node.call) ?? node.call })) };
      const saved = await this.save(draft, revision, { ref, digest: bundle.workflows[ref]!.digest, ...bundle.source });
      if (ref === bundle.root) return saved;
      const published = await this.publish(saved.id, saved.revision, by);
      mapping.set(ref, `${published.id}@v${published.default}`);
    }
    throw new Refused(400, '没有可导入的 Workflow');
  }

  /** Runs keep the definition they started with, so only other workflows can need this one. */
  async remove(id: string, expect: number): Promise<{ removed: true }> {
    const users = (await this.definitions()).filter(s => s.id !== id && [s.draft, ...s.versions.map(v => v.definition)].some(d => d.nodes.some(n => n.call.startsWith(id + '@v')))).map(s => s.draft.title);
    if (users.length) throw new Refused(409, `「${users.join('」「')}」在调用它，先改掉那里再删除`);
    return this.store.transaction(async db => {
      const row = await this.saved(id, db);
      if (!row.value) throw new Refused(404, '没有这个流程');
      if (row.value.revision !== expect) throw new Refused(409, '它已在别处改过，请刷新后再删除');
      const names = await this.store.readForUpdate<string[]>(NAMES, this.documentId('all'), this.owner, () => [], db);
      await this.store.write(NAMES, this.documentId('all'), this.owner, names.revision, names.value.filter(n => n !== id), db);
      await this.store.write(DEFINITIONS, this.documentId(id), this.owner, row.revision, null, db);
      return { removed: true as const };
    });
  }

  async setDefault(id: string, n: number): Promise<Saved> {
    return this.store.transaction(async db => {
      const row = await this.saved(id, db);
      if (!row.value?.versions.some(v => v.n === n)) throw new Refused(404, '没有这个版本');
      const next = { ...row.value, default: n };
      await this.store.write(DEFINITIONS, this.documentId(id), this.owner, row.revision, next, db);
      return next;
    });
  }

  // --- runs

  private index(db?: TransactionContext) {
    const none = (): Index => ({ active: [], runs: [] });
    return db ? this.store.readForUpdate<Index>(INDEX, this.documentId('all'), this.owner, none, db) : this.store.read<Index>(INDEX, this.documentId('all'), this.owner, none);
  }
  private async find(id: string, db?: TransactionContext): Promise<Run | null> { return (await this.store.read<Run | null>(RUNS, id, this.owner, () => null, db)).value; }
  private prepared(id: string, db?: TransactionContext) {
    return this.store.read<Run | null>(STARTS, id, this.owner, () => null, db);
  }
  async run(id: string): Promise<Run> {
    const run = await this.find(id);
    if (!run) throw new Refused(404, '没有这个运行');
    return run;
  }

  private runId(key: string, by: string) {
    return (this.owner === 'workspace' ? hash('run', key) : hash('run', this.owner, by, key)).slice(0, 32);
  }

  async runForKey(key: string, by: string) {
    const run = await this.find(this.runId(key, by));
    return run?.by === by ? run : null;
  }
  async runs(): Promise<RunRow[]> {
    const found = await Promise.all((await this.index()).value.runs.slice(-100).reverse().map(id => this.find(id)));
    const waits = async (r: Run): Promise<string | null> => {
      const s = r.status === 'running' ? r.nodes[r.at] : undefined, child = s?.waits === 'child' ? await this.find(s.childRun!) : null;
      return child ? await waits(child) ?? 'child' : s?.waits ?? (s?.status === 'unknown' ? 'unknown' : null);
    };
    return Promise.all(found.flatMap(r => r && !r.parent ? [r] : []).map(async r => ({ id: r.id, workflow: r.workflow, title: r.title, mode: r.mode, status: r.status, note: r.note, at: r.at, by: r.by,
      thread: r.threadId ?? threadOf(r.correlation), waiting: await waits(r), createdAt: r.createdAt, updatedAt: r.updatedAt })));
  }

  /** `workflow` is `<id>@vN` for a real run; a simulation may take a draft. The same key is the same run. */
  async startRun(ask: { workflow?: string; definition?: Definition; mode: Mode; inputs?: Record<string, string>; scenarios?: Record<string, Scenario>; key: string; correlation?: unknown; bundleDigest?: string }, by: string): Promise<Run> {
    if (typeof ask.key !== 'string' || !/^[\w.:-]{8,128}$/.test(ask.key) || !['real', 'simulate'].includes(ask.mode)) throw new Refused(400, '需要 key 和运行方式');
    if (ask.mode === 'real' && !ask.workflow) throw new Refused(400, '真实运行只能使用已发布的版本');
    const id = this.runId(ask.key, by);
    const requestedThread = threadOf(ask.correlation);
    if (ask.correlation && (typeof ask.correlation !== 'object' || Array.isArray(ask.correlation) ||
        Object.hasOwn(ask.correlation, 'threadId') || (Object.hasOwn(ask.correlation, 'workflowRoot') && !requestedThread)))
      throw new Refused(400, '运行对话标识无效');
    const threadId = requestedThread ?? id, correlation = { ...ask.correlation as object, threadId };
    const name = ask.workflow ?? `${ask.definition?.id}（草稿）`;
    const scenarios = ask.scenarios ?? {};
    const old = await this.find(id) ?? (await this.prepared(id)).value;
    const definition = old?.definition ?? (ask.workflow ? (await this.published())[ask.workflow] : ask.definition);
    if (!definition) throw new Refused(404, '没有这个已发布的版本');
    const inputs = this.inputsFor(definition, ask.inputs ?? {});
    if (containsMemorySecret(JSON.stringify([inputs, correlation])) || containsMemorySecret(JSON.stringify(definition)))
      throw new Refused(400, 'Workflow 需要通过宿主绑定凭证');
    const matches = (r: Run) => r.workflow === name && r.mode === ask.mode && r.by === by && r.bundleDigest === ask.bundleDigest
      && (ask.workflow !== undefined || isDeepStrictEqual(r.definition, ask.definition))
      && isDeepStrictEqual(r.inputs, inputs) && isDeepStrictEqual(r.scenarios, scenarios)
      && isDeepStrictEqual(r.correlation, r.threadId ? correlation : ask.correlation);
    if (old) {
      if (!matches(old)) throw new Refused(409, '这个 key 已经启动过另一个运行');
      await this.activate(id);
      await this.settle();
      return this.run(id);
    }
    if (requestedThread) {
      const first = await this.find(requestedThread);
      if (!first || first.parent || threadOf(first.correlation) || first.mode !== ask.mode || first.by !== by) throw new Refused(409, '需要同一运行方式的对话起始运行');
      const { workflowRoot: _root, threadId: _thread, ...host } = correlation as Record<string, unknown>;
      const { threadId: _firstThread, ...firstHost } = (first.correlation ?? {}) as Record<string, unknown>;
      if (!isDeepStrictEqual(firstHost, host)) throw new Refused(409, '运行不属于同一条宿主对话');
    }
    const { catalog, workflows, adapters, protectedOps, missing, problem } = await this.lock(definition);
    if (ask.mode === 'real' && !this.protection && protectedOps.length)
      throw new Refused(409, '宿主未提供受保护操作的授权策略');
    if (ask.mode === 'real' && ask.workflow)
      await this.checkVersionContracts({ workflows: { ...workflows, [ask.workflow]: definition }, catalog });
    if (ask.bundleDigest !== undefined) {
      if (!ask.workflow || ask.mode !== 'real') throw new Refused(400, '需要固定的已发布 Workflow');
      const bundle = this.bundle(ask.workflow, definition, { workflows, catalog }, { by, publishedAt: 0 });
      if (bundle.workflows[ask.workflow]!.digest !== ask.bundleDigest) throw new Refused(409, 'Workflow 内容与已确认的版本不同');
    }
    if (ask.mode === 'real' && missing.length) throw new Refused(400, (problem ? problem + '。' : '') + '这些 op 还没有适配器，不能真实运行：' + missing.join('、'));
    const run = this.fresh({ id, workflow: name, definition, workflows, catalog, adapters, inputs, mode: ask.mode, scenarios, by,
      threadId: correlation.threadId, correlation, protectedOps, bundleDigest: ask.bundleDigest });
    const prepared = await this.store.transaction(async db => {
      const index = await this.index(db), existing = await this.find(id, db);
      if (existing) return existing;
      const row = await this.prepared(id, db);
      if (row.value) return row.value;
      const thread = await this.store.readForUpdate<Thread | null>(THREADS, threadId, this.owner, () => null, db);
      const members = thread.value ?? { by, roots: requestedThread ? [requestedThread] : [] };
      if (members.by !== by) throw new Refused(404, '没有这条运行对话');
      await this.store.write(THREADS, threadId, this.owner, thread.revision, { by, roots: [...members.roots, id] }, db, { clearPrevious: true });
      await this.store.write(STARTS, id, this.owner, row.revision, run, db, { clearPrevious: true });
      await this.store.write(INDEX, this.documentId('all'), this.owner, index.revision, { ...index.value, prepared: [...index.value.prepared ?? [], id] }, db);
      return run;
    });
    if (!matches(prepared)) throw new Refused(409, '这个 key 已经启动过另一个运行');
    await this.activate(id);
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
  private async recoverStarts() {
    for (const id of (await this.index()).value.prepared ?? []) await this.activate(id);
  }

  private async activate(id: string) {
    if (!(await this.index()).value.prepared?.includes(id)) return;
    await this.store.transaction(async db => {
      const index = await this.index(db);
      if (!index.value.prepared?.includes(id)) return;
      const pending = await this.prepared(id, db);
      if (!pending.value) throw new Error('workflow_start_missing');
      await this.store.write(RUNS, id, this.owner, 0, pending.value, db);
      await this.store.write(STARTS, id, this.owner, pending.revision, null, db, { clearPrevious: true });
      await this.queueStart(id, index, db);
    });
  }

  private async create(run: Run, db: TransactionContext) {
    await this.store.write(RUNS, run.id, this.owner, 0, run, db);
    await this.queueStart(run.id, await this.index(db), db);
  }

  private async queueStart(id: string, index: Awaited<ReturnType<WorkflowService['index']>>, db: TransactionContext) {
    await this.store.write(INDEX, this.documentId('all'), this.owner, index.revision, { ...index.value,
      prepared: index.value.prepared?.filter(prepared => prepared !== id),
      active: [...index.value.active, id], runs: [...index.value.runs, id].slice(-keptRuns) }, db);
    await this.tell(id, 'start', { type: 'start' }, db);
  }

  private async rootWithin(run: Run, db: TransactionContext) {
    while (run.parent) {
      const parent: Run | null = (await this.store.read<Run | null>(RUNS, run.parent.run, this.owner, () => null, db)).value;
      if (!parent) throw new Refused(404, '没有这个父运行');
      run = parent;
    }
    return run;
  }

  async threadRun(threadId: string, id: string): Promise<Run> {
    const run = await this.run(id);
    let root = run;
    while (root.parent) root = await this.run(root.parent.run);
    if ((root.threadId ?? threadOf(root.correlation) ?? root.id) !== threadId) throw new Refused(404, '运行不属于这条对话');
    return run;
  }

  async threadRuns(threadId: string, by: string): Promise<Run[]> {
    const first = await this.threadRun(threadId, threadId);
    if (first.parent || first.by !== by) throw new Refused(404, '没有这条运行对话');
    const actor = first.by;
    const saved = (await this.store.read<Thread | null>(THREADS, threadId, this.owner, () => null)).value;
    if (saved && saved.by !== actor) throw new Refused(404, '没有这条运行对话');
    const ids = saved?.roots ?? (await this.index()).value.runs;
    const roots = (await Promise.all(ids.filter(id => id !== first.id).map(id => this.find(id))))
      .filter((run): run is Run => !!run && !run.parent && (run.threadId ?? threadOf(run.correlation)) === threadId);
    const runs = [first, ...roots];
    const seen = new Set(runs.map(run => run.id));
    for (const run of runs) {
      if (run.by !== actor) throw new Refused(404, '没有这条运行对话');
      for (const step of Object.values(run.nodes)) {
        const children = [...step.rounds ?? []];
        if (step.childRun) children.push(step.childRun);
        for (const id of children) {
          if (seen.has(id)) continue;
          seen.add(id);
          runs.push(await this.threadRun(threadId, id));
        }
      }
    }
    return runs;
  }
  /** An ended run is no longer looked at, so whoever has news for it puts it back first. */
  private async tell(run: string, id: string, input: Input, db: TransactionContext) {
    const index = await this.index(db);
    if (!index.value.active.includes(run)) await this.store.write(INDEX, this.documentId('all'), this.owner, index.revision, { ...index.value, active: [...index.value.active, run] }, db);
    return this.agent.events.submitControlWithin(db, this.scopeOf(run), { eventId: 'run:' + id, source: 'workflow', kind: 'workflow.input', occurredAt: this.now(), payload: input }, LANE);
  }

  /** One fact in, and the new state with everything it asks for, in one transaction. */
  private async apply(id: string, input: Input | null) {
    if (!input) return;
    let acted = false;
    await this.store.transaction(async db => {
      const row = await this.store.readForUpdate<Run | null>(RUNS, id, this.owner, () => null, db);
      if (!row.value) return;
      const { run, actions } = advance(row.value, input, this.now()), scope = this.scopeOf(id);
      const before = row.value;
      if (this.outbox && (run.trail.length !== before.trail.length || run.status !== before.status ||
          run.nodes[run.at]?.status !== before.nodes[before.at]?.status)) {
        const root = run.parent && !run.threadId ? await this.rootWithin(run, db) : run;
        const sequence = run.receiptSequence = (row.value.receiptSequence ?? 0) + 1;
        const receipt: WorkflowReceipt = {
          id: `${run.id}:${sequence}`, runId: run.id, threadId: root.threadId ?? threadOf(root.correlation) ?? root.id,
          sequence, status: run.status, step: run.at, stepStatus: run.nodes[run.at]!.status, occurredAt: this.now(),
          evidence: Object.values(run.nodes).flatMap(node => node.operationId ? [node.operationId] : []),
        };
        await this.agent.outbox.enqueue(this.receiptScope, { messageId: receipt.id, recipient: receipt.threadId, body: JSON.stringify(receipt), workRef: id }, db);
      }
      await this.store.write(RUNS, id, this.owner, row.revision, run, db);
      for (const a of actions) {
        if (a.do === 'effect') await this.agent.effects.record(scope, { operationId: a.operationId, kind: run.mode === 'real' ? 'op' : 'simulate', target: a.op, control: LANE,
          input: { op: a.op, node: a.node, attempt: a.attempt, args: a.args } satisfies Call, authorization: { run: id, by: run.by }, maxAttempts: 2 }, undefined, db);
        else if (a.do === 'timer') await this.agent.timers.put(scope, { scheduleId: hash(a.node, a.attempt).slice(0, 40), dueAt: a.dueAt, control: LANE, payload: { node: a.node, attempt: a.attempt } }, db);
        else if (a.do === 'child') {
          await this.create(this.fresh({ id: a.run, workflow: a.call, definition: run.workflows[a.call]!, workflows: run.workflows, catalog: run.catalog, adapters: run.adapters, inputs: a.inputs, mode: run.mode, scenarios: {}, by: run.by, threadId: run.threadId, correlation: run.correlation, protectedOps: run.protectedOps, parent: { run: id, node: a.node, attempt: a.attempt } }), db);
        } else if (a.do === 'cancel-child') await this.tell(a.run, 'cancel', { type: 'cancel', by: '父运行' }, db);
        else if (run.parent) await this.tell(run.parent.run, `child:${run.id}:${run.trail.length}`, { type: 'child', node: run.parent.node, attempt: run.parent.attempt, state: a.state, note: run.note, ...(run.outputs ? { outputs: run.outputs } : {}) }, db);
      }
      const index = await this.index(db), active = index.value.active.filter(x => x !== id);
      if (unsettled(run)) active.push(id);
      if (active.length !== index.value.active.length) await this.store.write(INDEX, this.documentId('all'), this.owner, index.revision, { ...index.value, active }, db);
      acted = actions.length > 0;
    });
    if (acted) this.kick();
    void this.deliver();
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
    const run = await this.run(id), s = run.nodes[node];
    if (!['approve', 'reject'].includes(decision)) throw new Refused(400, '只能批准或拒绝');
    if (run.status !== 'running' || s?.status !== 'waiting' || s.waits !== 'approval' || s.attempt !== attempt ||
        (s.until !== undefined && this.now() >= s.until)) throw new Refused(409, '这个审批已经处理过，或已过期');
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
    const op = run.definition.nodes.find(n => n.id === node)!.call;
    if (run.mode === 'real' && (op === 'release.deploy@1' || run.protectedOps?.includes(op) || this.protection?.protected(op) || (await this.adapters()).protected?.includes(op)))
      throw new Refused(409, '这个操作只能由平台回执核实');
    if (typeof evidence !== 'string' || !evidence.trim() || evidence.length > 2000) throw new Refused(400, '写明你核实到了什么');
    const wrong = took ? Object.entries(contract.out).filter(([k, type]) => !fits(type, outputs?.[k])).map(([k, type]) => `${k}（${type}）`) : [];
    if (wrong.length) throw new Refused(400, '已生效时需要填写结果：' + wrong.join('、'));
    const operationId = s.operationId, note = `${by}：${evidence}`;
    await this.store.transaction(async db => {
      const settled = await this.agent.effects.resolve(this.scopeOf(id), operationId, took ? { status: 'confirmed', receipt: { outputs }, evidence: note } : { status: 'absent', evidence: note }, 'person', db);
      if (!settled) throw new Refused(409, '结果刚刚已经核实');
      await this.tell(id, 'resolved:' + operationId.slice(33), { type: 'effect', operationId, state: settled.state, by: 'person', ...(took ? { receipt: settled.receipt } : { error: '经人核实没有生效' }) }, db);
    });
    await this.settle();
    return this.run(id);
  }
}

/** Events of the control lane: our own inputs, timers and effect receipts. */
function toInput(kind: string, payload: unknown, occurredAt: number): Input | null {
  const p = payload as Record<string, unknown>;
  if (kind === 'workflow.input') {
    const input = p as Input;
    return input.type === 'decision' ? { ...input, occurredAt } : input;
  }
  if (kind === 'timer.due') return { type: 'timer', ...(p.payload as { node: string; attempt: number }) };
  if (kind.startsWith('effect.')) return { type: 'effect', operationId: String(p.operationId), state: String(p.state), receipt: p.receipt, ...(p.error ? { error: String(p.error) } : {}) };
  return null;
}
export { childId, valueOf };
