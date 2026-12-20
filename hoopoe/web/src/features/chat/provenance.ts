import type { MessageDto, StateDto } from '../../api/types.ts';

// The decision envelope belongs to the core, not to the authored message.
export function decisionText(body: string) {
  return body.replace(/^[ \t]*<!-- chief:decision=[a-z][a-z0-9_-]* -->[ \t]*$/gm,'').trim();
}

// The main Chat holds only what the user and the Chief said to each other; raw runtime evidence is not conversation.
export type Row =
  | { kind: 'user'; m: MessageDto; answerTo?: string }
  | { kind: 'chief'; m: MessageDto }
  | { kind: 'ask'; m: MessageDto; decisionId: string };

// A status dump from the core, not a Chief sentence that happens to contain JSON. A Chief may paste it
// whole or wrap it in a fenced block after a sentence of tool-talk; both are management evidence.
function statusDump(value: unknown): boolean {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const record = value as Record<string, unknown>;
  const chief = record.chief;
  if (chief && typeof chief === 'object' && !Array.isArray(chief)) {
    const c = chief as Record<string, unknown>;
    if ('native_session' in c || 'binding' in c || 'observed_at' in c) return true;
  }
  return 'todos' in record && 'outbox' in record;
}

function statusJson(text: string): boolean {
  const trimmed = text.trim();
  const open = trimmed.indexOf('{');
  const close = trimmed.lastIndexOf('}');
  const candidates = open >= 0 && close > open ? [trimmed, trimmed.slice(open, close + 1)] : [trimmed];
  for (const candidate of candidates) {
    try { if (statusDump(JSON.parse(candidate))) return true; } catch { /* not JSON */ }
  }
  return false;
}

export function looksLikeStatus(body: string): boolean {
  if (body.length > 200_000) return false;
  if (statusJson(body)) return true;
  return [...body.matchAll(/```[^\n]*\n([\s\S]*?)```/g)].some(match => {
    const fenced = match[1]!;
    return statusJson(fenced) || (fenced.includes('"chief"') && fenced.includes('"native_session"')
      && /"(binding|observed_at|todos|outbox)"/.test(fenced));
  });
}

function isManagement(m: MessageDto): boolean {
  if (m.kind === 'native_input' || m.kind === 'terminal_output' || m.kind === 'management_record') return true;
  if (m.kind === 'dispatch' || m.kind === 'worker_post') return true;
  if (m.id.startsWith('joined:')) return true;
  if (m.body.trimStart().startsWith('<hc ')) return true;
  return m.kind === 'native_reply' && looksLikeStatus(m.body);
}

export function rows(state: StateDto): Row[] {
  const replied = new Set(state.messages.flatMap(m => m.kind === 'native_reply' && m.relation?.startsWith('chief-wake:') ? [m.relation.slice(11)] : []));
  const questions = new Map(state.messages.filter(m => m.id.startsWith('outbox:decision:')).map(m => [m.id.slice(16), m.body.split('\n')[0]!]));
  const out: Row[] = [];
  for (const m of state.messages) {
    if (m.id.startsWith('outbox:decision:')) { out.push({ kind: 'ask', m, decisionId: m.id.slice(16) }); continue; }
    // An answer is a management_record in the wire kind but is the user's own message in this Chat.
    if (m.id.startsWith('outbox:answer:')) { out.push({ kind: 'user', m, answerTo: questions.get(m.id.slice(14)) ?? '' }); continue; }
    // A wake is a Chief conclusion; a native reply to it carries the same content, so keep only one.
    if (m.id.startsWith('outbox:wake:')) {
      if (!replied.has(m.id.slice(12))) out.push({ kind: 'chief', m });
      continue;
    }
    if (isManagement(m)) continue;
    if (m.kind === 'human_input') out.push({ kind: 'user', m });
    else if (m.kind === 'native_reply' && m.speaker === 'Chief') out.push({ kind: 'chief', m });
  }
  return out;
}

// Everything not shown in the main Chat, newest first. Nothing is deleted; each record is expandable and copyable.
export function managementRows(state: StateDto): MessageDto[] {
  const chat = new Set(rows(state).map(r => r.m.id));
  return state.messages.filter(m => !chat.has(m.id)).sort((a, b) => b.created - a.created);
}
