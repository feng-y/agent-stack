import { Check, Copy } from 'lucide-react';
import { useState, type ReactNode } from 'react';
import { copyText } from '../../../../ui/host.ts';
import type { ApiErrorCode, StalledDto } from '../api/types.ts';

export const ERROR_TEXT: Record<ApiErrorCode, string> = {
  invalid: '服务拒绝了这项输入。',
  unauthenticated: '浏览器会话已失效。请在本机执行 hoopoe-core open。',
  forbidden: '此 Profile 不允许该操作。',
  not_found: '该记录已不存在。',
  conflict: '记录在你读取后已改变。视图已重新读取，请核对后再操作。',
  ended: '原生终端会话已结束，不能再观察。',
  identity_changed: '原生终端身份已变化，不能再观察；请重新关联后再试。',
  unavailable: 'Chief 服务不可达。',
  unknown: '结果待核对。视图会先重新读取，不会自动再次提交。',
};

// The words Herdr (herdr/main.js) shows for the same core states; unknown values pass through verbatim.
const LABELS: Record<string, string> = {
  auto: '自动', manual: '人工', paused: '暂停', stopped: '停止',
  pending: '待推进', active: '推进中', reviewing: '验收中', blocked: '阻塞', completed: '已完成', cancelled: '已取消',
  working: '执行中', done: '已完成本轮', idle: '就绪', error: '错误', unavailable: '不可达', identity_changed: '等待关联',
  unobserved: '未观测', received: '已入箱', recorded: '已记录（观测）', submitted: '已交执行', processing: '处理中', waiting: '等待答复', not_dispatched: '未派发', queued: '排队', processed: '已处理', delivered: '已送达', replied: '已回复', unknown: '待核对',
  absent: '未送达', prepared: '待发送', unbound: '未启动', started: '已启动', running: '运行中', failed: '失败',
  feedback_no_route: '已入账 · 暂无执行入口', feedback_stale: '原候选或阶段已变更',
  feedback_waiting: '已入账 · 等待当前阶段安全点', feedback_repair_queued: '返修待派发', feedback_dispatch_pending: '等待接手回执',
  feedback_chief_waiting: '已入账 · 等待主控可处理', feedback_chief_queued: '已入账 · 等待监督', feedback_chief_claimed: '监督已接手 · 轮次处理中',
  feedback_chief_settled: '监督轮次已结算', feedback_chief_blocked: '需要处理 · 反馈已保留',
  feedback_chief_retry: '监督遇到问题 · 等待重试', feedback_chief_deferred: '监督等待答复',
  feedback_input_received: '已接手', feedback_verified: '新候选已验证',
  waiting_for_native_readiness: '等待原生就绪', not_queued: '未入队',
};
export const label = (value: string) => LABELS[value] ?? value;

const timeFormat = new Intl.DateTimeFormat(undefined, { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' });
export const formatTime = (epoch: number | null | undefined) => (epoch ? timeFormat.format(epoch * 1000) : '尚未观测');
export function stalledText(x: StalledDto): string {
  if (x.due) return `等待已到期 ${formatTime(x.due)}（最后推进 ${formatTime(x.lastProgress)}）`;
  return `最后推进 ${formatTime(x.lastProgress)}`;
}
const clockFormat = new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit', hour12: false });
export const formatClock = (epoch: number) => clockFormat.format(epoch * 1000);
export const formatDay = (epoch: number) => { const d = new Date(epoch * 1000); return `${d.getMonth() + 1} 月 ${d.getDate()} 日`; };

// Compact, honest recency for the summary card; the exact timestamp stays in the title tooltip.
export function relativeTime(epoch: number | null | undefined, now = Date.now()): string {
  if (!epoch) return '尚未观测';
  const ms = Math.max(0, now - epoch * 1000);
  if (ms < 60_000) return '刚刚';
  if (ms < 3_600_000) return `${Math.floor(ms / 60_000)} 分钟前`;
  if (ms < 86_400_000) return `${Math.floor(ms / 3_600_000)} 小时前`;
  if (ms < 7 * 86_400_000) return `${Math.floor(ms / 86_400_000)} 天前`;
  return formatTime(epoch);
}

export type Tone = 'input' | 'model' | 'tool' | 'neutral' | 'danger' | 'warn' | 'success';

export function Tag({ tone = 'neutral', children }: { tone?: Tone; children: ReactNode }) {
  return <span className="ct-tag" data-tone={tone}>{children}</span>;
}

export function CopyButton({ text, label = '复制' }: { text: string; label?: string }) {
  const [result, setResult] = useState<'idle' | 'copied' | 'failed'>('idle');
  async function copy() {
    setResult(await copyText(text) ? 'copied' : 'failed');
  }
  return (
    <button type="button" className="ct-icon-button" onClick={copy} onBlur={() => setResult('idle')}
      aria-label={`${label}${result === 'copied' ? '（已复制）' : result === 'failed' ? '（复制失败，请手动选择文本）' : ''}`}
      title={result === 'failed' ? '复制失败，请手动选择文本' : label}>
      {result === 'copied' ? <Check size={14} aria-hidden /> : <Copy size={14} aria-hidden />}
      <span className="ct-icon-label">{result === 'copied' ? '已复制' : result === 'failed' ? '复制失败' : label}</span>
    </button>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="ct-empty">{children}</p>;
}

export function ErrorNote({ code, message }: { code: ApiErrorCode; message?: string }) {
  return (
    <p className="ct-error" role="alert" data-code={code}>
      <strong>{code === 'conflict' ? '冲突' : code === 'unknown' ? '待核对' : '错误'}：</strong>{ERROR_TEXT[code]}
      {message ? <span className="ct-meta">（{message}）</span> : null}
    </p>
  );
}

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return <div className="ct-field"><dt>{label}</dt><dd>{children}</dd></div>;
}
