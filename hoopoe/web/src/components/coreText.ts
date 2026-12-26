import type { MessageDto, WorkStatus } from '../api/types.ts';

// Chinese for text the core itself writes in English: fixed next_action values, record speakers and templated
// management records (store.py, retirement.py). Exact rules only; user, Chief and Agent text is shown as written,
// and the original body stays in the message for the expanded view.
const NEXT_ACTION: Record<string, string> = {
  'inspect current facts': '核对当前事实',
  'await user decision': '等待用户决定',
  'apply user decision': '执行用户决定',
};
// Fixed archive reasons (retirement.py, store.py, deployment.py) shown as an ended Agent's conclusion.
const ARCHIVE: Record<string, string> = {
  'normal exit': '正常退出',
  'explicit release': '已显式释放',
  'explicit rebind': '已显式改绑',
  'explicit replacement': '已显式替换',
  'profile transfer': '随 Profile 迁移',
};
const SPEAKER: Record<string, string> = { 'Chief record': 'Chief 记录', 'Human decision': '我的决定' };
const RECORDS: [RegExp, (m: RegExpMatchArray) => string][] = [
  [/^Worker exited normally and was archived: (\S+)$/, m => `Worker ${m[1]} 已正常退出并归档`],
  [/^Decision superseded by a user change: ([\s\S]+)$/, m => `Todo 已被用户修改，原决策失效：${m[1]}`],
  [/^From (\S+) \/ (\S+): ([\s\S]+)$/, m => `来自 ${m[1]} / ${m[2]}：${m[3]}`],
];

// Display names for the known Threads. The raw id stays the route, tooltip and a small header label;
// unknown Threads keep whatever human title the core stored, or the raw id.
const THREAD_NAMES: Record<string, string> = {
  'rook-work': 'Rook Work 交付',
  'chief-local-web': 'Chief 管理能力建设',
  'rook-bot': 'Rook Bot',
  'rook-skill': 'Rook Skill',
  'chatgpt-rdc': 'ChatGPT RDC',
  'direction': 'Direction',
  'one': 'One',
};

export function threadName(id: string, title?: string | null): string {
  const key = (id || '').trim();
  if (THREAD_NAMES[key]) return THREAD_NAMES[key];
  const stored = (title || '').trim();
  return stored && stored !== key ? stored : key || '未命名 Thread';
}

const WORK_STATUS: Record<WorkStatus, string> = {
  blocked: "已阻塞",
  completed: '已完成', paused: '已暂停', active: '进行中', waiting: '待处理', not_started: '未开始',
};
export const workStatusText = (status: WorkStatus) => WORK_STATUS[status] ?? status;

export const nextActionText = (raw: string) => NEXT_ACTION[raw] ?? raw;
export const conclusionText = (raw: string) => ARCHIVE[raw] ?? raw;
export const speakerText = (raw: string) => SPEAKER[raw] ?? raw;

export function recordText(m: Pick<MessageDto, 'id' | 'body'>): string {
  if (!m.id.startsWith('outbox:')) return m.body;
  for (const [re, zh] of RECORDS) {
    const hit = m.body.match(re);
    if (hit) return zh(hit);
  }
  return m.body;
}

// One line for a Thread header, overview row or Agent event: readable prose without markdown or native ids.
// The full text stays available as a tooltip / in the raw records.
export function summaryText(raw: string): string {
  const clean = (raw || '')
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/https?:\/\/\S+/g, ' ')
    .replace(/(^|\s)\/(?:[^\s/]+\/)+[^\s]*/g, '$1该路径')
    .replace(/在\s+该路径\s+里/g, '在该路径里')
    .replace(/\b(?:PID|created_ms)\s*[=:]?\s*\S+/gi, ' ')
    .replace(/\bt1[a-z0-9]{2}\b/g, ' ')
    .replace(/Session\s+[0-9a-f-]{8,}/gi, ' ')
    .replace(/\b[A-Z]{3,}(?:-[A-Z0-9]+){2,}\b/g, ' ')
    .replace(/[*_`#>|]+/g, ' ')
    .replace(/^(?:timer\b[^：:]{0,80})[：:]\s*/, '')
    .replace(/^(?:timer\s+)?[A-Za-z][\w.-]*[：:]\s+/, '')
    .replace(/([一-鿿])\s+([的了吗呢，。；：])/g, '$1$2')
    .replace(/\s{2,}/g, ' ')
    .trim();
  const first = (clean.split(/[\n。]/)[0] ?? '').replace(/[；;，,·\s]+$/, '').trim();
  return first.slice(0, 120) || '与 Chief 的协作记录';
}

/** A verification command that runs now. It may take hours, so it says where it is and for how long. */
export const checkingText = ({ index, total, since }: { index: number; total: number; since: number }, now = Date.now() / 1000) => {
  const minutes = Math.floor(Math.max(0, now - since) / 60);
  return `正在跑检查${total > 1 ? ` ${index}/${total}` : ''}${minutes ? `，已 ${minutes < 60 ? `${minutes} 分` : `${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分`}` : ''}`;
};
