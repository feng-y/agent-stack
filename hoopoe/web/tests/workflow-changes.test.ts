import assert from 'node:assert/strict';
import test from 'node:test';
import { changesOf } from '../../../workflow/web/changes.ts';
import { templates } from '../../../workflow/web/templates.ts';
import { check, contractOf, OPS } from '../../../workflow/src/definition.ts';

test('a change says every part that differs, and nothing when nothing does', () => {
  const old = templates.release, next = structuredClone(old);
  assert.deepEqual(changesOf(old, structuredClone(old)), []);
  next.nodes.find(n => n.id === 'observe')!.config!.window = '10m';
  next.nodes.find(n => n.id === 'order')!.bindings!.environment = '$inputs.branch';
  next.nodes = next.nodes.filter(n => n.id !== 'observeX'); next.edges = next.edges.filter(e => e.from !== 'observeX');
  next.inputs.branch = { type: 'string', default: 'dev' }; next.title = '新名字';
  assert.deepEqual(changesOf(old, next), ['创建上线单 · 输入映射变更', '单机观察 · window：5m → 10m', '删除 读取 X 全量指标', '输入 branch：main → dev', '连接变更', '名称：渐进式发布 → 新名字']);
});

test('every template can be published', () => {
  const ops = { ...OPS, 'workflow.build@1': contractOf(templates.build) };
  for (const [key, t] of Object.entries(templates)) assert.deepEqual(check(t, ops), [], key);
});

test('a skipped cluster approval cannot supply a later deployment receipt', () => {
  const definition = structuredClone(templates.release);
  definition.nodes.find(n => n.id === 'deployZ')!.bindings!.approvalReceipt = '$step.approveY.approvalReceipt';
  const ops = { ...OPS, 'workflow.build@1': contractOf(templates.build) };
  assert.ok(check(definition, ops).some(error => error.startsWith('deployZ.approvalReceipt:')));
});
