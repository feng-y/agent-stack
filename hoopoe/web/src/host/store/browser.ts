// What this browser keeps for one reader: layout, open tabs, project folding and drafts.
// Nothing here is a task fact, so losing it loses no work. The only place in the workbench that touches localStorage.
import type { DraftStore } from '../../module/types.ts';

function safeStorage(): Storage | null {
  try { return window.localStorage; } catch { return null; } // private mode or blocked storage: this page only
}
function read(key: string): string | null { try { return safeStorage()?.getItem(key) ?? null; } catch { return null; } }
function write(key: string, value: string) { try { safeStorage()?.setItem(key, value); } catch { /* optional */ } }
function record(raw: string | null): Record<string, unknown> {
  try {
    const value: unknown = JSON.parse(raw ?? '{}');
    return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {};
  } catch { return {}; }
}

export const localDraftStore = (): DraftStore => ({
  get: key => read(`chief-time:${key}`),
  set: (key, value) => write(`chief-time:${key}`, value),
  remove: key => { try { safeStorage()?.removeItem(`chief-time:${key}`); } catch { /* nothing stored */ } },
});

export const DEFAULT_WORKSPACE_KEY = 'workbench:default-core';

const LAYOUT_KEY = 'hoopoe.workbench.layout.v3';
export type Folded = { catalog: boolean; context: boolean };
export function readFolded(): Folded {
  const saved = record(read(LAYOUT_KEY));
  return { catalog: saved.catalog === true, context: saved.context === true };
}
export const writeFolded = (folded: Folded) => write(LAYOUT_KEY, JSON.stringify(folded));

const WIDTH_KEY = 'hoopoe.workbench.widths.v1';
export const readWidths = () => read(WIDTH_KEY);
export const writeWidths = (value: object) => write(WIDTH_KEY, JSON.stringify(value));

export type ProjectPreference = { expanded?: boolean; pinned?: boolean; full?: boolean };
export type ProjectPreferences = Record<string, ProjectPreference>;
const projectsKey = (machine: string) => `hoopoe.project-navigation:${machine}`;
export const readProjects = (store: DraftStore, machine: string) => record(store.get(projectsKey(machine))) as ProjectPreferences;
export const writeProjects = (store: DraftStore, machine: string, value: ProjectPreferences) => store.set(projectsKey(machine), JSON.stringify(value));

export const TAB_LIMIT = 6;
const tabsKey = (machine: string) => `hoopoe.open-threads:${machine}`;
export function readTabs(store: DraftStore, machine: string): string[] {
  const saved = record(store.get(tabsKey(machine))).threads;
  return Array.isArray(saved) ? saved.filter((id): id is string => typeof id === 'string').slice(-TAB_LIMIT) : [];
}
export const writeTabs = (store: DraftStore, machine: string, threads: string[]) => store.set(tabsKey(machine), JSON.stringify({ threads }));

/** Opening a Thread adds it at the end and drops the oldest tab; one already open keeps its place. */
export const openTab = (tabs: string[], thread: string) => tabs.includes(thread) ? tabs : [...tabs, thread].slice(-TAB_LIMIT);
/** The tab to show after closing one: its left neighbour, else the one that takes its place. */
export function closeTab(tabs: string[], thread: string) {
  const at = tabs.indexOf(thread), rest = tabs.filter(id => id !== thread);
  return { tabs: rest, next: rest[Math.max(0, at - 1)] ?? null };
}
