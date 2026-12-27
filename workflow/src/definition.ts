/**
 * What a workflow is and when it is valid. No imports: the service and the browser run this same code.
 *
 * A definition is a graph with one entry. Only a gate branches, so a run is always at one node.
 */
export type Edge = { from: string; to: string; when: 'next' | 'pass' | 'fail' | 'unknown' | 'skipped' };
export type Node = { id: string; call: string; title: string; config?: Record<string, unknown>; bindings?: Record<string, string> };
export type Field = { type: string; default?: string };
export type Definition = {
  id: string; title: string; description: string; entry: string; nodes: Node[]; edges: Edge[];
  inputs: Record<string, Field>; outputs: Record<string, { type: string; from: string }>;
};
/** What a node may call: an op, or a published workflow. A type is a name; only equal names fit together. */
export type Contract = {
  title: string; does: string; required: string[]; config: Record<string, unknown>;
  in: Record<string, string>; out: Record<string, string>;
  /** Inputs that the approval bound to `approvalReceipt` must have shown to the person. */
  approved?: string[];
  workflow?: true;
};
export type Catalog = Record<string, Contract>;

export const GATE = 'control.gate@1', STOP = 'control.stop@1', REPORT = 'tool.report@1', OBSERVE = 'monitor.read@1';
export const APPROVALS = ['control.approval@1', 'control.confirm@1'];
const WHEN = ['next', 'pass', 'fail', 'unknown', 'skipped'];

const op = (title: string, does: string, input: Record<string, string>, out: Record<string, string>, config: Record<string, unknown> = {}, required: string[] = [], approved?: string[]): Contract =>
  ({ title, does, in: input, out, config, required, ...(approved ? { approved } : {}) });

export const OPS: Catalog = {
  'git.checkout@1': op('选择候选分支', '把分支固定为一个提交', { repo: 'string', branch: 'string' }, { candidateSha: 'CommitSha' }, { branch: 'main' }),
  'container.build@1': op('Docker 镜像构建', '编译、打包并推送镜像', { candidateSha: 'CommitSha' }, { imageDigest: 'ImageDigest', receipt: 'Receipt' }, { registry: 'demo-registry' }, ['registry']),
  'git.tag@1': op('创建制品版本', '把版本和镜像绑定', { candidateSha: 'CommitSha', imageDigest: 'ImageDigest', version: 'string' }, { tag: 'ImageTag', receipt: 'Receipt' }, { version: 'v1.2.0' }),
  'env.deploy@1': op('部署到测试环境', '把镜像部署到测试环境，不需要审批', { imageDigest: 'ImageDigest' }, { observedRevision: 'DeployedRevision' }, { target: 'canary' }, ['target']),
  'release.order@1': op('创建上线单', '通过发布平台创建工单', { imageDigest: 'ImageDigest', environment: 'string' }, { orderId: 'OrderId', orderRevision: 'OrderRevision' }, { environment: 'production' }),
  'release.deploy@1': op('执行发布', '按目标和批次发布已审批的镜像', { orderId: 'OrderId', imageDigest: 'ImageDigest', approvalReceipt: 'Approval' },
    { observedRevision: 'DeployedRevision', deploymentReceipt: 'Receipt' }, { target: 'X', batch: '单机', strategy: 'serial' }, ['target', 'batch'], ['orderId', 'imageDigest']),
  [OBSERVE]: op('观察指标', '等满窗口后读取指标', { revision: 'DeployedRevision' }, { measurements: 'Measurements' }, { metric: 'error_rate', window: '5m', enabled: true }, ['metric', 'window']),
  [GATE]: op('指标门禁', '按阈值判断；证据不足不算通过', { measurements: 'Measurements' }, { decision: 'GateDecision' }, { threshold: 'error_rate ≤ 0.1%', minSamples: 1 }, ['threshold']),
  'control.approval@1': op('等待审批', '把工单和镜像交给人批准', { orderId: 'OrderId', orderRevision: 'OrderRevision', imageDigest: 'ImageDigest' }, { approvalReceipt: 'Approval' }, { timeout: '24h' }),
  'control.confirm@1': op('用户确认', '等人明确确认；可以绑定任何上游结果给人看', {}, { approvalReceipt: 'Approval' }, { timeout: '24h' }),
  [STOP]: op('停止并升级', '保留证据，不再继续', {}, {}),
  'agent.task@1': op('Agent 开放任务', '交给 Agent 执行，只得到报告', {}, { report: 'AgentReport' }, { instruction: '完成指定工作并提供证据' }, ['instruction']),
  'agent.review@1': op('独立 Review', '由另一个 Agent 审查', {}, { report: 'AgentReport' }, { instruction: '根据当前候选独立审查' }, ['instruction']),
  'tool.check@1': op('检查 / 回测', '运行检查并返回证据', {}, { evidence: 'CheckEvidence' }, { check: 'build + tests + replay' }, ['check']),
  'tool.merge@1': op('合入候选', '调用 Git 平台合入', { approvalReceipt: 'Approval' }, { commit: 'CommitSha' }),
  [REPORT]: op('输出结果', '汇总结果并结束', {}, { receipt: 'Receipt' }),
};

/** A published workflow seen by its callers. */
export const contractOf = (d: Definition): Contract => ({ title: d.title, does: d.description, required: [], config: {}, workflow: true,
  in: Object.fromEntries(Object.entries(d.inputs).map(([k, v]) => [k, v.type])), out: Object.fromEntries(Object.entries(d.outputs).map(([k, v]) => [k, v.type])) });

export type Rule = { metric: string; compare: '≤' | '<' | '≥' | '>'; limit: number };
/** `error_rate ≤ 0.1%`. A percentage is a fraction: the measurement 0.001 meets it. */
export function parseThreshold(text: unknown): Rule | null {
  const m = typeof text === 'string' ? /^\s*([A-Za-z][\w.]*)\s*(≤|<=|<|≥|>=|>)\s*(\d+(?:\.\d+)?)\s*(%?)\s*$/.exec(text) : null;
  return m && { metric: m[1]!, compare: ({ '<=': '≤', '>=': '≥' } as Record<string, Rule['compare']>)[m[2]!] ?? m[2] as Rule['compare'], limit: Number(m[3]) / (m[4] ? 100 : 1) };
}

export function minimumSamples(value: unknown = 1): number | null {
  const count = typeof value === 'string' && /^\d+$/.test(value.trim()) ? Number(value) : value;
  return typeof count === 'number' && Number.isSafeInteger(count) && count > 0 ? count : null;
}

/** `30s`, `5m`, `24h`, `7d` in milliseconds. */
export function parseDuration(text: unknown): number | null {
  const m = typeof text === 'string' ? /^\s*(\d{1,5})\s*(s|m|h|d)\s*$/.exec(text) : null;
  const ms = m && Number(m[1]) * { s: 1e3, m: 6e4, h: 36e5, d: 864e5 }[m[2] as 's' | 'm' | 'h' | 'd'];
  return ms && ms <= 30 * 864e5 ? ms : null;
}

const FORMAT: Record<string, RegExp> = { ImageDigest: /^sha256:[0-9a-f]{64}$/, CommitSha: /^[0-9a-f]{40}([0-9a-f]{24})?$/ };
const isObject = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);
/** Does a real value fit its type? A tag can never pass for a digest, whoever says so. */
export function fits(type: string, value: unknown): boolean {
  if (type === 'Measurements') return isObject(value) && (value.value === null || Number.isFinite(value.value)) && Number.isFinite(value.samples);
  if (['Receipt', 'Approval'].includes(type)) return isObject(value);
  return typeof value === 'string' && value.length > 0 && value.length <= 20000 && (FORMAT[type]?.test(value) ?? true);
}

function shape(d: unknown): string[] {
  if (!isObject(d)) return ['定义必须是对象'];
  const errors: string[] = [], text = (v: unknown, max: number) => typeof v === 'string' && !!v.trim() && v.length <= max;
  if (!text(d.id, 80) || !/^[a-z0-9][a-z0-9._-]*$/.test(d.id as string)) errors.push('id 只能用小写字母、数字、点、横线和下划线');
  for (const k of ['title', 'description', 'entry']) if (!text(d[k], 2000)) errors.push('缺少 ' + k);
  if (!Array.isArray(d.nodes) || !d.nodes.length || d.nodes.length > 60) errors.push('需要 1 到 60 个节点');
  else for (const n of d.nodes) {
    if (!isObject(n) || !text(n.id, 64) || !/^[A-Za-z0-9_-]+$/.test(n.id as string) || !text(n.call, 100) || !text(n.title, 200)) errors.push('节点缺少有效的 id、call 或 title');
    else if (n.config !== undefined && !isObject(n.config) || n.bindings !== undefined && (!isObject(n.bindings) || Object.values(n.bindings).some(v => typeof v !== 'string'))) errors.push(n.id + ': config 或 bindings 的结构不正确');
  }
  if (!Array.isArray(d.edges) || d.edges.some(e => !isObject(e))) errors.push('edges 必须是数组');
  if (!isObject(d.inputs) || Object.values(d.inputs).some(f => !isObject(f) || !text(f.type, 40) || f.default !== undefined && typeof f.default !== 'string')) errors.push('inputs 的结构不正确');
  if (!isObject(d.outputs) || Object.values(d.outputs).some(f => !isObject(f) || !text(f.type, 40) || typeof f.from !== 'string')) errors.push('outputs 的结构不正确');
  return errors;
}

/** Every reason the definition cannot be published or run. Empty means valid. */
export function check(raw: unknown, catalog: Catalog): string[] {
  const errors = shape(raw);
  if (errors.length) return errors;
  const d = raw as Definition, byId = new Map(d.nodes.map(n => [n.id, n]));
  if (byId.size !== d.nodes.length || byId.has('inputs')) return ['节点 ID 必须唯一，且不能叫 inputs'];
  if (!byId.has(d.entry)) errors.push('entry 不存在');
  for (const e of d.edges) if (!byId.has(e.from) || !byId.has(e.to) || !WHEN.includes(e.when)) errors.push(`连接 ${e.from} → ${e.to}: 节点或条件不存在`);
  const known = (key: string) => Object.hasOwn(catalog, key) ? catalog[key] : undefined;
  for (const n of d.nodes) if (!known(n.call)) errors.push(`${n.id}: 没有 ${n.call}`);
  if (errors.length) return errors;

  const next = (id: string) => d.edges.filter(e => e.from === id);
  const reach = (without?: string) => {
    const seen = new Set<string>(), todo = d.entry === without ? [] : [d.entry];
    for (let id = todo.pop(); id !== undefined; id = todo.pop()) if (!seen.has(id)) { seen.add(id); todo.push(...next(id).map(e => e.to).filter(to => to !== without)); }
    return seen;
  };
  const reached = reach(), left = new Map(d.nodes.map(n => [n.id, d.edges.filter(e => e.to === n.id).length])), ready = d.nodes.filter(n => !left.get(n.id)).map(n => n.id);
  let ordered = 0;
  for (let id = ready.pop(); id !== undefined; id = ready.pop()) { ordered++; for (const e of next(id)) { left.set(e.to, left.get(e.to)! - 1); if (!left.get(e.to)) ready.push(e.to); } }
  if (ordered < d.nodes.length) return ['存在循环'];

  /** The producer ran on every path to the consumer, so its output is always there. */
  const always = (producer: string, consumer: string) => producer !== consumer && !reach(producer).has(consumer);
  const typeOf = (ref: string, at: string | null): string | null => {
    const input = /^\$inputs\.(.+)$/.exec(ref), step = /^\$step\.([^.]+)\.(.+)$/.exec(ref);
    if (input) return d.inputs[input[1]!]?.type ?? null;
    const producer = step && byId.get(step[1]!);
    return producer && (at === null || always(producer.id, at)) ? known(producer.call)!.out[step[2]!] ?? null : null;
  };
  for (const n of d.nodes) {
    const c = known(n.call)!, bindings = n.bindings ?? {}, edges = next(n.id), config = n.config ?? {};
    if (!reached.has(n.id)) errors.push(n.id + ': 从入口不可达');
    for (const k of c.required) if (config[k] === undefined || config[k] === '') errors.push(`${n.id}.${k}: 缺少必需参数`);
    for (const [k, want] of Object.entries(c.in)) if (!bindings[k]) errors.push(`${n.id}.${k}: 缺少输入，需要 ${want}`);
    for (const [k, ref] of Object.entries(bindings)) {
      const want = c.in[k], got = typeOf(ref, n.id);
      if (!want && n.call !== 'control.confirm@1') errors.push(`${n.id}.${k}: 未知输入`);
      else if (!got) errors.push(`${n.id}.${k}: ${ref} 不存在，或不是每条路径都会产生`);
      else if (want && got !== want) errors.push(`${n.id}.${k}: 需要 ${want}，得到 ${got}`);
    }
    const receipt = /^\$step\.([^.]+)\.approvalReceipt$/.exec(bindings.approvalReceipt ?? ''), approval = receipt && byId.get(receipt[1]!);
    // An approval from anywhere else says nothing about this run.
    for (const [k, type] of Object.entries(c.in)) if (type === 'Approval' && bindings[k] && !(approval && APPROVALS.includes(approval.call))) errors.push(`${n.id}.${k}: 审批必须来自本流程里的审批节点`);
    for (const k of c.approved ?? []) if (approval && approval.bindings?.[k] !== bindings[k]) errors.push(`${n.id}.${k}: 和审批「${approval.title}」的内容不同`);
    if (n.call === GATE) {
      const rule = parseThreshold(config.threshold), source = byId.get(/^\$step\.([^.]+)\./.exec(bindings.measurements ?? '')?.[1] ?? '');
      if (!rule) errors.push(`${n.id}.threshold: 写成「指标 ≤ 数值」，例如 error_rate ≤ 0.1%`);
      else if (source?.call === OBSERVE && source.config?.metric !== rule.metric) errors.push(`${n.id}.threshold: 指标 ${rule.metric} 和「${source.title}」读取的 ${source.config?.metric} 不同`);
      if (minimumSamples(config.minSamples) === null) errors.push(`${n.id}.minSamples: 需要正整数`);
      for (const k of ['pass', 'fail', 'unknown', ...(config.onSkipped === 'bypass' ? ['skipped'] : [])]) if (edges.filter(e => e.when === k).length !== 1) errors.push(`${n.id}: 需要一条 ${k} 分支`);
      if (edges.some(e => e.when === 'next' || e.when === 'skipped' && config.onSkipped !== 'bypass')) errors.push(n.id + ': 有多余的分支');
      for (const e of edges) if (['fail', 'unknown'].includes(e.when) && byId.get(e.to)!.call !== STOP) errors.push(`${n.id}: ${e.when} 必须连到停止节点`);
    } else if (edges.length > 1 || edges.some(e => e.when !== 'next')) errors.push(n.id + ': 只有门禁可以分支');
    else if (!edges.length && ![REPORT, STOP].includes(n.call)) errors.push(n.id + ': 流程必须以输出结果或停止结束');
    if (edges.length && [REPORT, STOP].includes(n.call)) errors.push(n.id + ': 结束节点后面不能再有节点');
    // Each round is a run of its own, so an approval of one round never covers the next.
    if (config.repeat !== undefined && !(c.workflow && typeof config.repeat === 'string' && Object.hasOwn(c.out, config.repeat) && c.out[config.repeat] === 'string')) errors.push(n.id + '.repeat: 只能写在引用 Workflow 的节点上，值是它的一个 string 输出；这个输出是 yes 就再运行一轮');
    if (n.call === OBSERVE && !parseDuration(config.window)) errors.push(n.id + '.window: 写成 30s、5m 或 1h');
    if (APPROVALS.includes(n.call) && config.timeout !== undefined && !parseDuration(config.timeout)) errors.push(n.id + '.timeout: 写成 30m 或 24h');
  }
  for (const [k, o] of Object.entries(d.outputs)) {
    const [node, name] = [o.from.slice(0, o.from.indexOf('.')), o.from.slice(o.from.indexOf('.') + 1)], got = typeOf(`$step.${node}.${name}`, null);
    if (!got) errors.push(`输出 ${k}: ${o.from} 不存在`);
    else if (got !== o.type) errors.push(`输出 ${k}: 声明为 ${o.type}，实际是 ${got}`);
    else for (const end of d.nodes.filter(n => n.call === REPORT)) if (end.id !== node && !always(node, end.id)) errors.push(`输出 ${k}: 不是每条成功路径都会产生 ${o.from}`);
  }
  return [...new Set(errors)];
}
