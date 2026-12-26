import type { Call } from '../../ui/host.ts';
import { newKey } from '../../ui/host.ts';
import type { BotDraft, BotMemoryChange, BotSummary, BotTalk, BotView } from '../src/view.ts';

const at = (id: string, verb = '') => 'bots/' + encodeURIComponent(id) + verb;
/** Schedules follow the clock of the person, so every change says which one that is. */
export const botsApi = (call: Call) => {
  const post = <T>(path: string, body: object) => call<T>(path, { ...body, zone: Intl.DateTimeFormat().resolvedOptions().timeZone });
  return {
    readPlan: (url: string, signal: AbortSignal) => call<{ body: string; html: boolean }>('bots/chief/import', { url }, signal),
    list: (signal?: AbortSignal) => call<BotSummary[]>('bots', undefined, signal),
    read: (id: string, signal?: AbortSignal) => call<BotView>(at(id), undefined, signal),
    talk: (id: string, signal?: AbortSignal) => call<BotTalk>(at(id, '/talk'), undefined, signal),
    save: (id: string, change: Partial<BotDraft> & { paused?: boolean }) => post<BotView>(at(id), change),
    say: (id: string, text: string) => post<BotTalk>(at(id, '/say'), { request: newKey(), text }),
    run: (id: string, routine: string) => post<BotTalk>(at(id, '/run'), { request: newKey(), routine }),
    card: (id: string, entry: string, act: 'make' | 'look' | 'drop', repo = '') => post<BotTalk>(at(id, '/card'), { entry, act, repo }),
    task: (id: string, entry: string, act: 'send' | 'record' | 'drop', messages: string[] = []) => post<BotTalk>(at(id, '/task'), { entry, act, messages }),
    settle: (id: string, entry: string, keep: 'new' | 'old') => post<BotTalk>(at(id, '/settle'), { entry, keep }),
    activate: (id: string, ask: { choice: string; model: string; repo: string }) => post<BotView>(at(id, '/activate'), ask),
    remember: (id: string, text: string, everyone: boolean) => post<BotView>(at(id, '/remember'), { request: newKey(), text, everyone }),
    remove: (id: string) => post<{ removed: true }>(at(id, '/remove'), {}),
    forget: (id: string, note: string) => post<BotView>(at(id, '/forget'), { note }),
    memoryHistory: (id: string) => call<BotMemoryChange[]>(at(id, '/memory-history')),
    undo: (id: string, row: string) => post<BotView>(at(id, '/undo'), { row }),
  };
};
export type BotsApi = ReturnType<typeof botsApi>;
