const ZONE = { timeZone: 'Asia/Shanghai' } as const;
const CLOCK = new Intl.DateTimeFormat('zh-CN', { ...ZONE, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
const DATE = new Intl.DateTimeFormat('zh-CN', { ...ZONE, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
const DAY = new Intl.DateTimeFormat('zh-CN', { ...ZONE, month: '2-digit', day: '2-digit' });

export const clock = (value: number) => CLOCK.format(value * 1000);
export const date = (value?: number | null) => value && Number.isFinite(value) ? DATE.format(value * 1000) : '';
/** The time alone today, else the date. */
export const dayTime = (value: number) => DAY.format(value * 1000) === DAY.format(Date.now()) ? clock(value) : DAY.format(value * 1000);

export function elapsed(start: number, end: number) {
  if (end < start) return '';
  const minutes = Math.floor((end - start) / 60);
  if (minutes < 1) return '不足 1 分钟';
  const days = Math.floor(minutes / 1440), hours = Math.floor(minutes / 60) % 24;
  return days ? `${days} 天 ${hours} 小时` : hours ? `${hours} 小时 ${minutes % 60} 分钟` : `${minutes} 分钟`;
}
