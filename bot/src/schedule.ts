import type { BotWhen } from './view.js';

const clock = /^([01]\d|2[0-3]):[0-5]\d$/;
export const validWhen = (w: unknown): w is BotWhen => {
  const { days, at } = (w ?? {}) as BotWhen;
  return Array.isArray(days) && days.length > 0 && days.length < 8 && days.every(d => Number.isInteger(d) && d >= 0 && d < 7) && new Set(days).size === days.length &&
    Array.isArray(at) && at.length > 0 && at.length <= 12 && at.every(t => typeof t === 'string' && clock.test(t)) && new Set(at).size === at.length;
};
export const validZone = (zone: unknown): zone is string => { try { return typeof zone === 'string' && zone.length < 64 && !!new Intl.DateTimeFormat('en', { timeZone: zone }); } catch { return false; } };

/** How far the wall clock of `zone` is ahead of UTC at `t`. */
function ahead(zone: string, t: number) {
  const p = Object.fromEntries(new Intl.DateTimeFormat('en-US', { timeZone: zone, hourCycle: 'h23', year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', minute: 'numeric', second: 'numeric' })
    .formatToParts(t).map(x => [x.type, Number(x.value)]));
  return Date.UTC(p.year!, p.month! - 1, p.day, p.hour, p.minute, p.second) - Math.floor(t / 1000) * 1000;
}

/** The first occurrence strictly after `after`, on the wall clock of `zone`. */
export function nextAt(when: BotWhen, zone: string, after: number): number {
  const wall = new Date(after + ahead(zone, after));
  for (let d = 0; d <= 8; d++) {
    const day = Date.UTC(wall.getUTCFullYear(), wall.getUTCMonth(), wall.getUTCDate() + d);
    if (!when.days.includes(new Date(day).getUTCDay())) continue;
    for (const at of [...when.at].sort()) {
      const local = day + (Number(at.slice(0, 2)) * 60 + Number(at.slice(3))) * 60_000, guess = local - ahead(zone, local), t = local - ahead(zone, guess);
      if (t > after) return t;
    }
  }
  throw new Error('no_occurrence');
}

export function sayWhen({ days, at }: BotWhen): string {
  const names = '日一二三四五六', key = [...days].sort().join('');
  const which = key === '0123456' ? '每天' : key === '12345' ? '工作日' : key === '06' ? '周末' : '每周' + [...days].sort((a, b) => (a || 7) - (b || 7)).map(d => names[d]).join('、');
  return which + ' ' + [...at].sort().map(t => t.replace(/^0/, '')).join('、');
}
