import type { Call } from '../../ui/host.ts';
import type { BotDraft, BotNote, BotSummary, BotView } from '../src/view.ts';

const at = (id: string, verb = '') => 'bots/' + encodeURIComponent(id) + verb;
export const botsApi = (call: Call) => ({
  list: (signal?: AbortSignal) => call<BotSummary[]>('bots', undefined, signal),
  read: (id: string, signal?: AbortSignal) => call<BotView>(at(id), undefined, signal),
  save: (id: string, draft: BotDraft) => call<BotView>(id ? at(id) : 'bots', draft),
  chat: (id: string, ask: { request: string; text: string; history: string[] }) => call<{ message: string; remembered: BotNote[] }>(at(id, '/chat'), ask),
  remember: (id: string, ask: { request: string; text: string }) => call<BotView>(at(id, '/remember'), ask),
  forget: (id: string, note: string) => call<BotView>(at(id, '/forget'), { note }),
});
export type BotsApi = ReturnType<typeof botsApi>;
