import type { Definition } from './definition.js';

/** The one workflow every catalog has, so a release can call a build before anything is published. */
export const BUILD: Definition = {
  id: 'artifact.build', title: '构建镜像', description: '选择分支、编译打包、创建不可变版本', entry: 'source',
  inputs: { repo: { type: 'string', default: 'demo/service' }, branch: { type: 'string', default: 'main' }, version: { type: 'string', default: 'v1.2.0' } },
  nodes: [
    { id: 'source', call: 'git.checkout@1', title: '选择候选分支', config: {}, bindings: { repo: '$inputs.repo', branch: '$inputs.branch' } },
    { id: 'image', call: 'container.build@1', title: 'Docker 镜像构建', config: { registry: 'demo-registry' }, bindings: { candidateSha: '$step.source.candidateSha' } },
    { id: 'tag', call: 'git.tag@1', title: '创建制品版本', config: {}, bindings: { candidateSha: '$step.source.candidateSha', imageDigest: '$step.image.imageDigest', version: '$inputs.version' } },
    { id: 'result', call: 'tool.report@1', title: '输出制品', config: {} },
  ],
  edges: [{ from: 'source', to: 'image', when: 'next' }, { from: 'image', to: 'tag', when: 'next' }, { from: 'tag', to: 'result', when: 'next' }],
  outputs: { imageDigest: { type: 'ImageDigest', from: 'image.imageDigest' }, tag: { type: 'ImageTag', from: 'tag.tag' } },
};
export const BUILT_IN_WORKFLOWS: Record<string, Definition> = { 'workflow.build@1': BUILD };
