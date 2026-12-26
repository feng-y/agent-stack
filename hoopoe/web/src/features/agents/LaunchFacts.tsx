import type { AgentDto } from '../../api/types.ts';

function policy(value?: string, source?: string) {
  if (source === 'workspace') return '沿用工作区';
  return [value, source === 'argv' && '启动参数'].filter(Boolean).join(' · ') || '未记录';
}

export function LaunchFacts({ launch }: Pick<AgentDto, 'launch'>) {
  if (!launch) return null;
  return <>
    <dt>启动模型</dt><dd>{launch.model || '未记录'}{launch.modelSource && ` · 覆盖来源 ${launch.modelSource}`}</dd>
    <dt>启动入口</dt><dd>{launch.entryPoint}</dd>
    <dt>工作目录</dt><dd>{launch.cwd || '未记录'}</dd>
    <dt>沙箱</dt><dd>{policy(launch.sandbox, launch.sandboxProvenance)}</dd>
    <dt>审批</dt><dd>{policy(launch.approval, launch.approvalProvenance)}</dd>
    <dt>配置来源</dt><dd>{launch.configurationSource || '未记录'}</dd>
  </>;
}
