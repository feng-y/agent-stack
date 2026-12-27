import assert from 'node:assert/strict';
import { test } from 'node:test';
import { check, contractOf, fits, OPS, parseDuration, parseThreshold } from '../dist/index.js';
import { BUILT_IN_WORKFLOWS } from '../dist/templates.js';
import { D1, release } from './fixture.mjs';

const catalog = { ...OPS, 'workflow.build@1': contractOf(BUILT_IN_WORKFLOWS['workflow.build@1']) };
const broken = edit => { const d = release(); edit(Object.fromEntries(d.nodes.map(n => [n.id, n])), d); return check(d, catalog); };

test('the release and the built-in build are valid', () => { assert.deepEqual(check(release(), catalog), []); assert.deepEqual(check(BUILT_IN_WORKFLOWS['workflow.build@1'], catalog), []); });

test('what must never be published is refused with the place and the reason', () => {
  const cases = [
    [n => { n.order.bindings.imageDigest = '$step.build.tag'; }, 'order.imageDigest: 需要 ImageDigest，得到 ImageTag'],
    [n => { n.order.bindings.imageDigest = '$inputs.version'; }, 'order.imageDigest: 需要 ImageDigest，得到 string'],
    [n => { delete n.single.bindings; }, 'single.approvalReceipt: 缺少输入，需要 Approval'],
    [n => { n.approve.bindings.imageDigest = '$inputs.other'; }, 'approve.imageDigest: $inputs.other 不存在，或不是每条路径都会产生'],
    [(n, d) => { d.inputs.other = { type: 'ImageDigest' }; n.all.bindings.imageDigest = '$inputs.other'; }, 'all.imageDigest: 和审批「approve」的内容不同'],
    [(n, d) => { d.inputs.ok = { type: 'Approval' }; n.all.bindings.approvalReceipt = '$inputs.ok'; }, 'all.approvalReceipt: 审批必须来自本流程里的审批节点'],
    [(n, d) => { d.edges.find(e => e.when === 'unknown').to = 'all'; }, 'gate: unknown 必须连到停止节点'],
    [(n, d) => { d.edges = d.edges.filter(e => e.when !== 'unknown'); }, 'gate: 需要一条 unknown 分支'],
    [n => { n.gate.config.threshold = 'low'; }, 'gate.threshold: 写成「指标 ≤ 数值」，例如 error_rate ≤ 0.1%'],
    [n => { n.gate.config.threshold = 'latency ≤ 5'; }, 'gate.threshold: 指标 latency 和「observe」读取的 error_rate 不同'],
    [n => { n.gate.config.minSamples = 'missing'; }, 'gate.minSamples: 需要正整数'],
    [n => { n.gate.config.minSamples = 0; }, 'gate.minSamples: 需要正整数'],
    [n => { n.build.call = 'workflow.build@9'; }, 'build: 没有 workflow.build@9'],
    [n => { n.build.call = 'constructor'; }, 'build: 没有 constructor'],
    [(n, d) => { d.edges.find(e => e.from === 'all').to = 'order'; }, '存在循环'],
    [(n, d) => { d.outputs.x = { type: 'DeployedRevision', from: 'stop.nothing' }; }, '输出 x: stop.nothing 不存在'],
    [n => { n.observe.config.window = 'soon'; }, 'observe.window: 写成 30s、5m 或 1h'],
  ];
  for (const [edit, reason] of cases) { const errors = broken(edit); assert.ok(errors.includes(reason), reason + '\n got ' + JSON.stringify(errors)); }
  for (const junk of [null, [], {}, { ...release(), nodes: [null] }, { ...release(), edges: [1] }, { ...release(), inputs: { a: null } }]) assert.ok(check(junk, catalog).length);
});

test('an output that only one branch produces cannot be used after the branches meet', () => {
  const errors = broken((n, d) => { d.nodes.push({ id: 'merge', call: 'tool.merge@1', title: 'merge', bindings: { approvalReceipt: '$step.approve.approvalReceipt' } }); n.gate.config.onSkipped = 'bypass';
    d.edges.push({ from: 'gate', to: 'merge', when: 'skipped' }, { from: 'merge', to: 'report', when: 'next' }); d.outputs.commit = { type: 'CommitSha', from: 'merge.commit' }; });
  assert.deepEqual(errors, ['输出 commit: 不是每条成功路径都会产生 merge.commit']);
});

test('values are read as people write them', () => {
  assert.deepEqual(parseThreshold('error_rate <= 0.1%'), { metric: 'error_rate', compare: '≤', limit: 0.001 }); assert.equal(parseThreshold('error_rate ≤ 0.1% 或人工'), null);
  assert.deepEqual([parseDuration('5m'), parseDuration('24h'), parseDuration('0m'), parseDuration('99999d'), parseDuration(5)], [300000, 86400000, null, null, null]);
  assert.deepEqual([fits('ImageDigest', D1), fits('ImageDigest', 'v1.2.0'), fits('Measurements', { value: null, samples: 0 }), fits('Measurements', { value: 'x', samples: 1 })], [true, false, true, false]);
});
