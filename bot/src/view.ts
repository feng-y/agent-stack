/** What a page sees of Bots. No imports, so a browser can use it. */
export type BotSummary = { id: string; name: string; agent: string; paused: boolean; builtin: boolean };
export type BotNote = { id: string; text: string; createdAt: number };
export type BotView = BotSummary & { role: string; model: string; editable: boolean; version: string; notes: BotNote[] };
export type BotDraft = { name: string; role: string; choice: string; model: string; paused: boolean; expect: string };
