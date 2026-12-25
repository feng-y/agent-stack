import type { BotDefinitionDto, BotTemplateDto, FoundBotDto } from '../api/http.ts';
import { BOT_FILES_BYTES, fitsBot } from '../api/http.ts';

/** A Bot's files in the order a person reads them. A note is named by its topic alone. */
export type Note = { topic: string; text: string };
export type Draft = { name: string; soul: string; memory: string; notes: Note[] };
export const EMPTY: Draft = { name: '', soul: '', memory: '', notes: [] };

const topicOf = (path: string) => path.slice('memory/'.length, -'.md'.length);
const notesOf = (files: Record<string, string>): Note[] => Object.entries(files).map(([path, text]) => ({ topic: topicOf(path), text }));
export const draftOf = ({ name, job, files }: BotDefinitionDto): Draft => { const { 'MEMORY.md': memory = '', ...notes } = files ?? {}; return { name, soul: job, memory, notes: notesOf(notes) }; };
export const draftOfFound = (bot: FoundBotDto): Draft => ({ name: bot.name, soul: bot.soul, memory: bot.memory, notes: notesOf(bot.notes ?? {}) });
const kept = (draft: Draft) => draft.notes.filter(n => n.topic.trim() || n.text.trim());
export function definitionOf(draft: Draft): BotDefinitionDto {
  const files = Object.fromEntries([...(draft.memory.trim() ? [['MEMORY.md', draft.memory]] : []), ...kept(draft).map(n => [`memory/${n.topic.trim()}.md`, n.text])]);
  return { name: draft.name.trim(), job: draft.soul.trim(), ...(Object.keys(files).length ? { files } : {}) };
}
/** What still keeps it from being saved, or nothing. The Core checks everything again. */
export function lacks(draft: Draft): string {
  const notes = kept(draft), topics = notes.map(n => n.topic.trim());
  if (!draft.name.trim()) return '给它起个名字。';
  if (Array.from(draft.name.trim()).length > 100) return '名字最多 100 个字。';
  if (!draft.soul.trim()) return '写下它的职责。';
  if (notes.some(n => !n.topic.trim() || !n.text.trim())) return '每条笔记都需要主题和内容。';
  if (topics.some(t => /[\\/:]/.test(t) || t.startsWith('.'))) return '笔记主题不能包含 / \\ :，也不能以点开头。';
  if (new Set(topics.map(t => t.toLowerCase())).size !== topics.length) return '有两条笔记的主题相同。';
  if (![draft.soul, draft.memory, ...notes.map(n => n.text)].every(fitsBot)) return '每个文件最多 128 KB。';
  return new TextEncoder().encode(JSON.stringify(JSON.stringify(definitionOf(draft)))).length > BOT_FILES_BYTES ? '所有文件加起来最多 500 KB。' : '';
}
/** The identifier nobody should have to think of. */
export function slugFor(name: string, taken: readonly string[]): string {
  const word = name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^[^a-z]+|-+$/g, '').slice(0, 28).replace(/-+$/, '') || 'bot';
  for (let n = word === 'bot' ? 1 : 0; ; n++) { const slug = n ? `${word}-${n + (word === 'bot' ? 0 : 1)}` : word; if (!taken.includes(slug)) return slug; }
}
export const versionNumber = (id: string) => Number(id.slice(id.lastIndexOf('@') + 1));
export const latest = (bot: BotTemplateDto) => bot.versions.filter(v => v.state === 'published').at(-1);

/** A Bot's folder as Orca keeps it. What is no part of a Bot is left out, and named. */
export async function readFolder(list: Iterable<File>): Promise<{ draft: Draft | null; left: string[] }> {
  const draft: Draft = { ...EMPTY, notes: [] }, left: string[] = [];
  for (const file of list) {
    const [folder = '', ...rest] = file.webkitRelativePath.split('/'), path = rest.join('/'), topic = /^memory\/([^/.][^/]*)\.md$/.exec(path)?.[1];
    draft.name = folder;
    if (path !== 'SOUL.md' && path !== 'MEMORY.md' && !topic) { if (!rest.some(part => part.startsWith('.'))) left.push(path); continue; }
    const text = (await file.text()).replace(/^\uFEFF/, '');
    if (path === 'SOUL.md') draft.soul = text; else if (path === 'MEMORY.md') draft.memory = text; else if (text.trim()) draft.notes.push({ topic: topic!, text });
  }
  return { draft: draft.soul.trim() ? draft : null, left };
}
