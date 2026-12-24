import { createHash } from 'node:crypto';
import { APPROVALS, fits, GATE, OBSERVE, parseDuration, parseThreshold, REPORT, STOP, type Catalog, type Definition, type Node } from './definition.js';

export type Mode = 'real' | 'simulate';
export type Scenario = 'pass' | 'fail' | 'unknown';
export type NodeStatus = 'pending' | 'running' | 'waiting' | 'unknown' | 'succeeded' | 'skipped' | 'failed' | 'cancelled';
export type NodeRun = { status: NodeStatus; attempt: number; startedAt?: number; endedAt?: number; note?: string; outputs?: Record<string, unknown>;
  operationId?: string; childRun?: string; waits?: 'approval' | 'time' | 'child'; until?: number; subject?: Record<string, unknown> };
export type Run = {
  id: string; workflow: string; title: string; mode: Mode; by: string; correlation?: unknown;
  status: 'running' | 'succeeded' | 'failed' | 'cancelled'; note: string; at: string; createdAt: number; updatedAt: number; endedAt?: number;
  /** Everything the run may use, fixed at its start. A later version, tag or adapter does not reach it. */
  definition: Definition; workflows: Record<string, Definition>; catalog: Catalog; adapters: Record<string, string>;
  inputs: Record<string, string>; outputs?: Record<string, unknown>;
  /** What each gate says in a simulation; a gate that is not named passes. */
  scenarios: Record<string, Scenario>;
  nodes: Record<string, NodeRun>; trail: { at: number; node?: string; text: string }[];
  /** Where a failed run can go on. Absent when only a new run is honest. */
  retry?: string; parent?: { run: string; node: string; attempt: number };
};
export type Input =
  | { type: 'start' } | { type: 'cancel'; by: string } | { type: 'retry'; by: string }
  | { type: 'timer'; node: string; attempt: number }
  | { type: 'effect'; operationId: string; state: string; receipt?: unknown; error?: string; by?: string }
  | { type: 'decision'; node: string; attempt: number; decision: 'approve' | 'reject'; by: string }
  | { type: 'child'; node: string; attempt: number; state: 'succeeded' | 'failed' | 'cancelled' | 'running'; outputs?: Record<string, unknown>; note: string };
export type Action =
  | { do: 'effect'; operationId: string; op: string; node: string; attempt: number; args: Record<string, unknown> }
  | { do: 'timer'; node: string; attempt: number; dueAt: number }
  | { do: 'child'; run: string; call: string; node: string; attempt: number; inputs: Record<string, string> }
  | { do: 'cancel-child'; run: string }
  | { do: 'parent'; state: 'succeeded' | 'failed' | 'cancelled' | 'running' };

export const hash = (...parts: unknown[]) => createHash('sha256').update(JSON.stringify(parts)).digest('hex');
export const childId = (run: string, node: string, attempt: number) => hash('child', run, node, attempt).slice(0, 32);
const isObject = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);

export function valueOf(run: Run, ref: string): unknown {
  const [, kind, a, b] = /^\$(inputs|step)\.([^.]+)(?:\.(.+))?$/.exec(ref) ?? [];
  return kind === 'inputs' ? run.inputs[a!] : run.nodes[a!]?.outputs?.[b!];
}
const bound = (run: Run, node: Node) => Object.fromEntries(Object.entries(node.bindings ?? {}).map(([k, ref]) => [k, valueOf(run, ref)]));

/** One recorded fact moves the run as far as it can go without another. Facts about an older attempt change nothing. */
export function advance(before: Run, input: Input, now: number): { run: Run; actions: Action[] } {
  const run = structuredClone(before), actions: Action[] = [], d = run.definition;
  const node = (id: string) => d.nodes.find(n => n.id === id)!;
  const say = (text: string, id?: string) => { run.trail.push({ at: now, text, ...(id ? { node: id } : {}) }); };
  const end = (status: 'succeeded' | 'failed' | 'cancelled', note: string, retry?: string) => {
    run.status = status; run.note = note; run.endedAt = now;
    if (retry) run.retry = retry;
    say(note);
    if (run.parent) actions.push({ do: 'parent', state: status });
  };
  const failNode = (id: string, note: string, retry = true) => {
    Object.assign(run.nodes[id]!, { status: 'failed', note, endedAt: now });
    end('failed', `${node(id).title}：${note}`, retry ? id : undefined);
  };
  const follow = (id: string, when: string) => { enter(d.edges.find(e => e.from === id && e.when === when)!.to); };
  const succeed = (id: string, outputs: Record<string, unknown>, note = '') => {
    const s = run.nodes[id]!;
    Object.assign(s, { status: 'succeeded', outputs, endedAt: now, note });
    delete s.waits; delete s.until;
    say(`${node(id).title}：完成${note ? '，' + note : ''}`, id);
  };
  const request = (n: Node) => {
    const s = run.nodes[n.id]!, args = { ...n.config, ...bound(run, n) };
    s.status = 'running'; s.operationId = `${run.id}/${n.id}/${s.attempt}`; delete s.waits; delete s.until;
    actions.push({ do: 'effect', operationId: s.operationId, op: n.call, node: n.id, attempt: s.attempt, args });
  };

  function enter(id: string): void {
    const n = node(id), s: NodeRun = run.nodes[id] = { status: 'running', attempt: (run.nodes[id]?.attempt ?? 0) + 1, startedAt: now };
    run.at = id;
    if (n.call === STOP) {
      s.status = 'succeeded'; s.endedAt = now;
      const gate = d.edges.find(e => e.to === id && run.nodes[e.from]?.outputs?.decision && run.nodes[e.from]!.outputs!.decision !== 'pass');
      const unknown = gate && run.nodes[gate.from]!.outputs!.decision === 'unknown';
      const source = unknown ? /^\$step\.([^.]+)\./.exec(node(gate.from).bindings?.measurements ?? '')?.[1] : undefined;
      return end('failed', `已停止：${gate ? run.nodes[gate.from]!.note : '流程走到了停止节点'}`, source);
    }
    if (n.call === REPORT) {
      succeed(id, { receipt: { run: run.id, workflow: run.workflow, mode: run.mode, at: now } });
      run.outputs = Object.fromEntries(Object.entries(d.outputs).map(([k, o]) => [k, valueOf(run, '$step.' + o.from)]));
      return end('succeeded', '全部节点完成');
    }
    if (APPROVALS.includes(n.call)) {
      s.status = 'waiting'; s.waits = 'approval'; s.subject = bound(run, n);
      const limit = parseDuration(n.config?.timeout);
      if (limit) { s.until = now + limit; actions.push({ do: 'timer', node: id, attempt: s.attempt, dueAt: s.until }); }
      return say(n.title + '：等待审批', id);
    }
    if (n.call === GATE) return judge(n);
    if (n.call === OBSERVE && n.config?.enabled === false) {
      Object.assign(s, { status: 'skipped', endedAt: now, note: '定义里关闭了这次观察', outputs: { measurements: null } });
      say(n.title + '：跳过，定义里关闭了这次观察', id);
      return follow(id, 'next');
    }
    if (n.call === OBSERVE && run.mode === 'real') {
      s.status = 'waiting'; s.waits = 'time'; s.until = now + parseDuration(n.config!.window)!;
      actions.push({ do: 'timer', node: id, attempt: s.attempt, dueAt: s.until });
      return say(`${n.title}：等满 ${String(n.config!.window)} 再读取`, id);
    }
    if (run.catalog[n.call]!.workflow) {
      s.status = 'waiting'; s.waits = 'child'; s.childRun = childId(run.id, id, s.attempt);
      actions.push({ do: 'child', run: s.childRun, call: n.call, node: id, attempt: s.attempt, inputs: bound(run, n) as Record<string, string> });
      return say(n.title + '：已启动子运行', id);
    }
    request(n);
  }

  function judge(n: Node): void {
    const m = valueOf(run, n.bindings!.measurements!) as { value: number | null; samples: number } | null, rule = parseThreshold(n.config!.threshold)!;
    const least = Number(n.config!.minSamples ?? 1), shown = run.mode === 'simulate' ? '模拟' : `${rule.metric}=${m?.value ?? '无数据'}，样本 ${m?.samples ?? 0}`;
    const decision = m === null ? (n.config!.onSkipped === 'bypass' ? 'skipped' : 'unknown') : run.mode === 'simulate' ? run.scenarios[n.id] ?? 'pass' : m.value === null || m.samples < least ? 'unknown'
      : (rule.compare === '≤' ? m.value <= rule.limit : rule.compare === '<' ? m.value < rule.limit : rule.compare === '≥' ? m.value >= rule.limit : m.value > rule.limit) ? 'pass' : 'fail';
    succeed(n.id, { decision }, { pass: `通过（${shown}）`, fail: `未通过 ${n.config!.threshold}（${shown}）`, unknown: `证据不足，不算通过（${shown}）`, skipped: '没有观察，按定义跳过，不记作通过' }[decision]);
    follow(n.id, decision);
  }

  const settled = (s: NodeRun) => !['running', 'waiting', 'unknown'].includes(s.status);
  switch (input.type) {
    case 'start': if (run.trail.length) break; say(run.mode === 'real' ? '开始运行' : '开始模拟运行，不产生外部操作'); enter(d.entry); break;
    case 'cancel':
      if (run.status !== 'running') break;
      for (const [id, s] of Object.entries(run.nodes)) if (!settled(s)) {
        if (s.childRun) actions.push({ do: 'cancel-child', run: s.childRun });
        // An external call that was already asked for keeps its state until its receipt says what happened.
        if (s.operationId) say(node(id).title + '：外部操作可能已生效，继续核对', id); else s.status = 'cancelled';
      }
      end('cancelled', input.by + ' 取消了运行。已生效的外部操作不会撤销'); break;
    case 'retry': {
      if (run.status !== 'failed' || !run.retry) break;
      const id = run.retry;
      delete run.retry; delete run.endedAt; run.status = 'running'; run.note = '';
      say(`${input.by} 从「${node(id).title}」重试`, id);
      if (run.parent) actions.push({ do: 'parent', state: 'running' });
      enter(id); break;
    }
    case 'timer': {
      const s = run.nodes[input.node];
      if (run.status !== 'running' || !s || s.status !== 'waiting' || s.attempt !== input.attempt) break;
      if (s.waits === 'approval') failNode(input.node, '审批已过期，没有继续', false);
      else if (s.waits === 'time') request(node(input.node));
      break;
    }
    case 'decision': {
      const s = run.nodes[input.node];
      if (run.status !== 'running' || !s || s.status !== 'waiting' || s.waits !== 'approval' || s.attempt !== input.attempt) break;
      if (input.decision === 'reject') { failNode(input.node, `${input.by} 拒绝了审批`, false); break; }
      succeed(input.node, { approvalReceipt: { run: run.id, node: input.node, attempt: s.attempt, by: input.by, at: now, subject: s.subject } }, input.by + ' 已批准');
      follow(input.node, 'next'); break;
    }
    case 'child': {
      const s = run.nodes[input.node];
      if (!s || s.attempt !== input.attempt || !s.childRun) break;
      if (input.state === 'running') {
        if (run.status !== 'failed' || run.at !== input.node) break;
        Object.assign(s, { status: 'waiting', waits: 'child' }); delete s.endedAt; delete run.endedAt; run.status = 'running'; run.note = '';
        say(node(input.node).title + '：子运行已重试', input.node);
        if (run.parent) actions.push({ do: 'parent', state: 'running' });
        break;
      }
      if (run.status !== 'running' || s.status !== 'waiting') break;
      if (input.state !== 'succeeded') { failNode(input.node, '子运行' + (input.state === 'failed' ? '失败：' : '被取消：') + input.note, false); break; }
      succeed(input.node, input.outputs ?? {}); follow(input.node, 'next'); break;
    }
    case 'effect': {
      const [id, s] = Object.entries(run.nodes).find(([, x]) => x.operationId === input.operationId) ?? [];
      if (!id || !s || settled(s)) break;
      const receipt = isObject(input.receipt) ? input.receipt : {}, contract = run.catalog[node(id).call]!, live = run.status === 'running';
      if (input.state === 'unknown') {
        const busy = input.error === 'op_running';
        if (s.status !== (busy ? 'running' : 'unknown')) say(node(id).title + '：结果未知，正在核对，不会重复执行', id);
        Object.assign(s, busy ? { status: 'running', note: '外部平台正在执行' } : { status: 'unknown', note: '结果未知，正在核对' });
        break;
      }
      const wrong = Object.entries(contract.out).filter(([k, type]) => !fits(type, isObject(receipt.outputs) ? receipt.outputs[k] : undefined)).map(([k]) => k);
      const problem = input.state === 'denied' ? '执行前复核没有通过，没有执行' : input.state !== 'confirmed' ? input.error || '没有执行成功'
        : typeof receipt.failed === 'string' ? receipt.failed : wrong.length ? '已执行，但返回的 ' + wrong.join('、') + ' 不符合契约' : '';
      if (!live) {
        Object.assign(s, { status: problem ? 'failed' : 'succeeded', endedAt: now, note: problem || '取消之后确认已生效', ...(problem ? {} : { outputs: receipt.outputs }) });
        say(`${node(id).title}：${s.note}`, id); break;
      }
      if (problem) { failNode(id, problem, !(input.state === 'confirmed' && wrong.length && !receipt.failed)); break; }
      const outputs = Object.fromEntries(Object.keys(contract.out).map(k => [k, (receipt.outputs as Record<string, unknown>)[k]]));
      succeed(id, outputs, input.by === 'person' ? '由人核实已生效' : ''); follow(id, 'next'); break;
    }
  }
  run.updatedAt = now;
  return { run, actions };
}

/** Is an external call still unaccounted for? Such a run stays under reconciliation even after it ended. */
export const unsettled = (run: Run) => run.status === 'running' || Object.values(run.nodes).some(s => s.operationId && (s.status === 'running' || s.status === 'unknown'));

/** Checked again right before the call: the run still stands here, and the person approved exactly these values. */
export function mayExecute(run: Run | null, nodeId: string, attempt: number, args: Record<string, unknown>): boolean {
  if (!run || run.status !== 'running' || run.at !== nodeId || run.nodes[nodeId]?.attempt !== attempt) return false;
  const approved = run.catalog[run.definition.nodes.find(n => n.id === nodeId)!.call]!.approved;
  if (!approved) return true;
  const receipt = args.approvalReceipt as { run?: string; node?: string; subject?: Record<string, unknown> } | undefined;
  const recorded = receipt?.node ? run.nodes[receipt.node] : undefined;
  return receipt?.run === run.id && recorded?.status === 'succeeded' && approved.every(k => args[k] !== undefined && recorded.subject?.[k] === args[k]);
}
