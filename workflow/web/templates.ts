import { OPS, type Definition, type Edge, type Node } from '../src/definition.ts';
import { BUILD } from '../src/templates.ts';

const node = (id: string, call: string, title: string, bindings?: Record<string, string>, config: Record<string, unknown> = {}): Node => ({ id, call, title, config: { ...OPS[call]?.config, ...config }, ...(bindings ? { bindings } : {}) });
const chain = (ids: string[]): Edge[] => ids.slice(1).map((to, i) => ({ from: ids[i]!, to, when: 'next' }));
const text = (value: string) => ({ type: 'string', default: value });
const source = { repo: text('demo/service'), branch: text('main'), version: text('v1.2.0') };
const build = (title: string) => node('build', 'workflow.build@1', title, { repo: '$inputs.repo', branch: '$inputs.branch', version: '$inputs.version' });
const digest = '$step.build.imageDigest';
const order = node('order', 'release.order@1', '创建上线单', { imageDigest: digest, environment: '$inputs.environment' });
const approve = node('approve', 'control.approval@1', '等待审批', { orderId: '$step.order.orderId', orderRevision: '$step.order.orderRevision', imageDigest: digest });
const deploy = (id: string, title: string, target: string, batch: string, approval = 'approve') => node(id, 'release.deploy@1', title, { orderId: '$step.order.orderId', imageDigest: digest, approvalReceipt: `$step.${approval}.approvalReceipt` }, { target, batch });
const approveTarget = (id: string, target: string) => node(id, 'control.approval@1', `是否更新 ${target} 集群`, approve.bindings);
const report = (title = '输出结果') => node('report', 'tool.report@1', title);

export type TemplateKey = 'release' | 'build' | 'delivery' | 'support';
export const templates: Record<TemplateKey, Definition> = {
  release: { id: 'release.progressive', title: '渐进式发布', description: '构建 → 工单 → 审批 → 单机 → 观察 → 扩量 → 其他集群', entry: 'build',
    inputs: { ...source, environment: text('production') },
    nodes: [build('构建镜像'), order, approve, deploy('single', 'X 集群 · 单机', 'X', '1 instance'),
      node('observe', 'monitor.read@1', '单机观察', { revision: '$step.single.observedRevision' }),
      node('gate', 'control.gate@1', '检查 X 单机结果', { measurements: '$step.observe.measurements' }),
      deploy('expand', 'X 集群 · 全量', 'X', '100%'),
      node('observeX', 'monitor.read@1', '读取 X 全量指标', { revision: '$step.expand.observedRevision' }, { window: '10m' }),
      node('gateX', 'control.gate@1', '检查 X 全量结果', { measurements: '$step.observeX.measurements' }),
      approveTarget('approveY', 'Y'), deploy('deployY', '更新 Y 集群', 'Y', '100%', 'approveY'),
      approveTarget('approveZ', 'Z'), deploy('deployZ', '更新 Z 集群', 'Z', '100%', 'approveZ'), report('发布结果'), node('stop', 'control.stop@1', '停止并升级')],
    edges: [...chain(['build', 'order', 'approve', 'single', 'observe', 'gate']), { from: 'gate', to: 'expand', when: 'pass' }, { from: 'gate', to: 'stop', when: 'fail' }, { from: 'gate', to: 'stop', when: 'unknown' },
      ...chain(['expand', 'observeX', 'gateX']), { from: 'gateX', to: 'approveY', when: 'pass' }, { from: 'gateX', to: 'stop', when: 'fail' }, { from: 'gateX', to: 'stop', when: 'unknown' }, ...chain(['approveY', 'deployY', 'approveZ', 'deployZ', 'report']),
      { from: 'approveY', to: 'approveZ', when: 'skipped' }, { from: 'approveZ', to: 'report', when: 'skipped' }],
    outputs: { imageDigest: { type: 'ImageDigest', from: 'build.imageDigest' }, orderId: { type: 'OrderId', from: 'order.orderId' } } },
  build: BUILD,
  delivery: { id: 'engineering.delivery', title: '研发交付', description: '开发、独立审核、测试环境回测、合入及发布', entry: 'dev',
    inputs: { ...source, environment: text('production') },
    nodes: [node('dev', 'agent.task@1', '开发实现'), node('review', 'agent.review@1', '独立 Review'), build('构建候选镜像'),
      node('canary', 'env.deploy@1', '部署测试环境', { imageDigest: digest }), node('replay', 'tool.check@1', '回测'),
      node('confirm', 'control.confirm@1', '合入确认', { review: '$step.review.report', evidence: '$step.replay.evidence', imageDigest: digest }),
      node('merge', 'tool.merge@1', '合入候选', { approvalReceipt: '$step.confirm.approvalReceipt' }), order, approve, deploy('deploy', '集群发布', 'production', '按策略'), report()],
    edges: chain(['dev', 'review', 'build', 'canary', 'replay', 'confirm', 'merge', 'order', 'approve', 'deploy', 'report']),
    outputs: { commit: { type: 'CommitSha', from: 'merge.commit' }, imageDigest: { type: 'ImageDigest', from: 'build.imageDigest' } } },
  support: { id: 'support.resolve', title: '客户支持', description: '接收诉求、调查、审核、输出答复', entry: 'triage', inputs: {},
    nodes: [node('triage', 'agent.task@1', '分类和收集信息', undefined, { instruction: '识别问题和有效上下文' }), node('investigate', 'agent.task@1', '调查与建议', undefined, { instruction: '查询授权来源，提供依据' }),
      node('approve', 'control.confirm@1', '人工确认', { report: '$step.investigate.report' }), report('交付答复')],
    edges: chain(['triage', 'investigate', 'approve', 'report']), outputs: { report: { type: 'AgentReport', from: 'investigate.report' } } },
};
