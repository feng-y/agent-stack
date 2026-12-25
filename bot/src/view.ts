/** What a page sees of Bots. No imports, so a browser can use it. */

/** A drawn face: colour, outline, eyes, one thing it wears, and how far the outline is turned. */
export type BotFace = { c: number; s: number; e: number; w: number; r: number };
export const FACE = { c: 8, s: 6, e: 4, w: 5 } as const;
/** Another colour than the ones in `taken`, as long as there is one. */
export const newFace = (taken: number[] = []): BotFace => {
  const pick = (n: number) => Math.floor(Math.random() * n), free = Array.from({ length: FACE.c }, (_, c) => c).filter(c => !taken.includes(c));
  return { c: free.length ? free[pick(free.length)]! : pick(FACE.c), s: pick(FACE.s), e: pick(FACE.e), w: pick(FACE.w), r: Math.round(Math.random() * 60) / 10 };
};

/** `days`: 0 is Sunday. `at`: "HH:MM" on the person's clock. */
export type BotWhen = { days: number[]; at: string[] };
export type BotRoutine = { id: string; title: string; when: BotWhen; prompt: string; on: boolean; last?: { at: number; quiet: boolean } };

export const GITHUB_READS = {
  reviews: '等你评审的 PR 和它们的改动', open: '未合入的 PR、检查结果和阻塞项', merged: '最近 7 天合入的 PR', diffs: '最近 7 天合入的改动内容',
  unreleased: '上次发布之后合入的 PR', checks: '最近失败的检查和日志', issues: '最近 7 天的新 Issue', mine: '你自己最近的 PR',
} as const;
export type GithubRead = keyof typeof GITHUB_READS;
/** What the host reads for a Bot. The model only ever sees the text. An empty `repo` is still to be filled in. */
export type BotSource = { kind: 'github'; repo: string; read: GithubRead } | { kind: 'web'; url: string; name: string } | { kind: 'files'; path: string } | { kind: 'bots' };
export const sourceLabel = (s: BotSource) => s.kind === 'github' ? `${s.repo || '待填仓库'}：${GITHUB_READS[s.read]}` : s.kind === 'web' ? s.name || s.url : s.kind === 'files' ? s.path : '这里每个 Bot 的职责和定时';

/** Everything about a Bot that a person agrees to. `choice` is a Runtime of this machine, '' the first one. */
export type BotDraft = { name: string; job: string; duty: string; face: BotFace; routines: BotRoutine[]; sources: BotSource[]; choice: string; model: string };
export type BotState = 'need' | 'work' | 'off' | '';
export type BotSummary = { id: string; name: string; job: string; face: BotFace; agent: string; paused: boolean; builtin: boolean; state: BotState; line: string; at: number; dormant?: true };
/** `everyone`: every Bot knows it. `from`: said in a conversation, or typed on the page. */
export type BotNote = { id: string; text: string; createdAt: number; everyone: boolean; from: 'talk' | 'page' };
/** One change to what a Bot remembers. `by` is where it came from: the page, a talk, or an undo of an earlier change. */
export type BotMemoryChange = { id: string; at: number; everyone: boolean; by: 'talk' | 'page' | 'undo'; added: string[]; removed: string[] };
/** `dormant`: not in use. Built in, it waits for a Runtime; otherwise it is a template to create a Bot from.
 * `editable` false: its duty came from code or a package. `talks` false: it is talked to elsewhere. */
export type BotView = BotDraft & { id: string; agent: string; paused: boolean; builtin: boolean; editable: boolean; talks: boolean; notes: BotNote[]; dormant?: true;
  /** The host keeps its name, role and files, in versions of its own. */ given?: true };

export type BotCard = { draft: BotDraft; /** '' makes a new Bot. */ bot: string; changed: (keyof BotDraft)[]; /** The built-in Bot it starts from. */ template?: string; state: 'open' | 'made' | 'gone' | 'old'; made?: string };
/** Work a Bot proposes to hand down as a Task in one project of the host. Agreeing starts it: it gets a working copy and an Agent that may change code there. */
export type BotTask = { channel: string; title: string; goal: string; acceptance: string };
/** `sent`: the person agreed and the host has not made it yet. `made` names the Task; `failed` says why there is none. */
export type BotTaskCard = BotTask & { state: 'open' | 'sent' | 'made' | 'failed' | 'gone' | 'old'; thread?: string; error?: string };
export type BotStep = { text: string; ok: boolean };
export type BotEntry = {
  /** `task`: what the host reports of a Task this Bot handed down. It is data, never the person speaking. */
  id: string; at: number; from: 'me' | 'bot' | 'error' | 'task'; text: string;
  task?: BotTaskCard; report?: { thread: string; state: string };
  why?: string; steps?: BotStep[]; kept?: BotNote[]; card?: BotCard; hello?: true;
  ask?: { question: string; options: { label: string; hint: string }[]; done?: string };
  /** A new fact against an old one. Nothing changes until the person says which holds. */
  clash?: { old: BotNote; text: string; everyone: boolean; done?: 'new' | 'old' };
};
export type BotTalk = { entries: BotEntry[]; busy: string };
