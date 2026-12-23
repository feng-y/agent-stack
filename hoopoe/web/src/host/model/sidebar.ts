import type { ChannelDto } from '../../api/types.ts';
import type { ProjectPreferences } from '../store/browser.ts';
import { channelTasks, goalName, taskBuckets, threadLine, UNOWNED } from '../workbench.ts';
import { dayTime } from './time.ts';

type Tasks = Parameters<typeof taskBuckets>[0];
export type TaskFilter = 'all' | 'attention' | 'active' | 'follow' | 'rest' | 'history';
export const TASK_FILTERS = [['all', '全部任务'], ['attention', '待我处理'], ['active', '正在推进'], ['follow', '需跟进'], ['rest', '等待中'], ['history', '历史任务']] as const satisfies readonly (readonly [TaskFilter, string])[];

/** Every open Thread falls in exactly one of the first four, so the counts add up to the open total. */
export function sortTasks(tasks: Tasks) {
  const { all, attention, active, follow, history } = taskBuckets(tasks);
  const placed = new Set([...attention, ...active, ...follow, ...history]);
  return { all, attention, active, follow, history, rest: tasks.filter(t => !placed.has(t)) } satisfies Record<TaskFilter, Tasks>;
}

const ORDER = ['wait', 'stop', 'run', 'idle', 'done'];
const HUES = ['#b0557f', '#7463ab', '#44707f', '#5f6bbd', '#8a6a3b', '#4f7a55'];
const hue = (name: string) => HUES[[...name].reduce((sum, c) => sum + c.codePointAt(0)!, 0) % HUES.length]!;

export interface SidebarThread { id: string; channel: string | null; name: string; state: string; text: string; current: boolean }
export interface SidebarProject { name: string; title: string; letter: string; hue: string; pinned: boolean; expanded: boolean; waiting: number; threads: SidebarThread[] }
export interface SidebarModel { projects: SidebarProject[]; counts: Record<TaskFilter, number>; open: number; unmatched: boolean; unreadable: number }

export function sidebarModel({ tasks, unreadable, channels, preferences, goal, project, query }: {
  tasks: Tasks; unreadable: number; channels: ChannelDto[]; preferences: ProjectPreferences; goal: string | null; project: string | null; query: string;
}): SidebarModel {
  const q = query.trim().toLocaleLowerCase();
  const matches = (values: (string | null | undefined)[]) => values.some(v => v?.toLocaleLowerCase().includes(q));
  const names = [...channels.map(c => ({ name: c.name, title: c.name })),
    ...(channelTasks(tasks, UNOWNED).length ? [{ name: UNOWNED, title: '未归属' }] : [])]
    .sort((a, b) => Number(!!preferences[b.name]?.pinned) - Number(!!preferences[a.name]?.pinned));
  const projects = names.flatMap(({ name, title }): SidebarProject[] => {
    const own = channelTasks(tasks, name);
    const threads = own.map(task => ({ task, line: threadLine(task), called: goalName(task.thread, task.title, task.goal) }))
      // Unused unnamed Threads and finished work stay out of the way until searched for or opened.
      .filter(({ task, line, called }) => q ? matches([task.title, task.goal, task.thread, name])
        : goal === task.thread || !task.ended && line.state !== 'done' && !(called === '未命名任务' && !task.progress.total))
      .sort((a, b) => ORDER.indexOf(a.line.state) - ORDER.indexOf(b.line.state) || b.task.updated - a.task.updated)
      .map(({ task, line, called }) => ({ id: task.thread, channel: task.channel ?? null, name: called, state: line.state,
        text: [line.text, task.updated ? dayTime(task.updated) : ''].filter(Boolean).join(' · '), current: goal === task.thread }));
    if (q && !threads.length) return [];
    return [{ name, title, letter: (Array.from(title)[0] ?? '?').toLocaleUpperCase(), hue: hue(title), pinned: preferences[name]?.pinned === true,
      expanded: !!q || (preferences[name]?.expanded ?? project === name), waiting: taskBuckets(own).attention.length, threads }];
  });
  const sorted = sortTasks(tasks);
  const counts = Object.fromEntries(Object.entries(sorted).map(([k, v]) => [k, v.length])) as Record<TaskFilter, number>;
  return { projects, counts, open: counts.all - counts.history,
    unmatched: Boolean(q) && !tasks.some(t => matches([t.title, t.goal, t.thread, t.channel])), unreadable };
}
