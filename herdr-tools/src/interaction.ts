import { mkdir, open, readFile, rename, unlink } from 'node:fs/promises';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { arr, digest, int, obj, str, HerdrError } from './types.js';
import type { NativeEvent, RecordValue, BlockerInfo, ToolOutcome } from './types.js';

export interface Choice {
  index: number; label: string; description: string;
}
export interface Question {
  id: string; header: string; text: string; options: Choice[]; multi_select: boolean;
}
export type Prompt =
  | {kind: 'approval'; title: string; tool: string; command: string; display: string;
     actions: ['allow_once', 'deny']; native_call_id: string | null}
  | {kind: 'question'; agent: 'claude' | 'codex'; questions: Question[]; native_call_id: string | null; display: string;
     supports_other: boolean; current: number; stage: 'question' | 'review'};
export type InteractionCard = (
  | {state: 'none' | 'unresolved' | 'unsupported'; reason: string}
  | {state: 'ready'; request_id: string; binding: string; prompt: Prompt}
) & {blocker?: BlockerInfo};

/** Adapter coverage only. The live Card, not this reference catalog,
 * determines which action is currently available. */
export interface InteractionCapabilities {
  adapter: 'claude' | 'codex' | null;
  source: 'adapter_contract';
  current_card_required: true;
  question_variants: ('single_select' | 'multi_select' | 'multiple_questions' | 'free_text' | 'choice_with_note')[];
  approval_tools: string[];
  approval_actions: ('allow_once' | 'deny')[];
}
export function interactionCapabilities(app: string | null): InteractionCapabilities {
  const adapter = app === 'claude' || app === 'claude-code' ? 'claude' : app === 'codex' ? 'codex' : null;
  return {adapter, source: 'adapter_contract', current_card_required: true,
    question_variants: adapter === 'claude' ? ['single_select', 'multi_select', 'multiple_questions', 'free_text']
      : adapter === 'codex' ? ['single_select', 'multiple_questions', 'free_text', 'choice_with_note'] : [],
    approval_tools: adapter === 'claude' ? ['Bash','Write','Edit','WebFetch','WebSearch']
      : adapter === 'codex' ? ['exec'] : [],
    approval_actions: adapter ? ['allow_once', 'deny'] : []};
}
export interface Answer {
  question_id: string; picks: number[]; other?: string;
}
export type InteractionAction =
  | {kind: 'approval'; decision: 'allow_once' | 'deny'}
  | {kind: 'question'; answers: Answer[]};
export type StepExpect =
  | {stage: 'question'; current: number}
  | {stage: 'review'}
  | {stage: 'same'}
  | {stage: 'gone'};
/** One gated native input. Committing keys (Enter/Tab) never share a step with text. */
export type InputStep =
  | {kind: 'keys'; keys: string[]; expect: StepExpect}
  | {kind: 'text'; text: string; expect: StepExpect};
export type NativeResult = 'confirmed' | 'declined' | 'pending' | 'unknown';
export interface InteractionReceipt {
  request_id: string; action: InteractionAction['kind'];
  submission: 'hc_returned' | 'unconfirmed' | 'already_claimed';
  native_delivery: 'unconfirmed'; atomic_session_check: false;
  prompt_state: 'unknown' | 'still_pending' | 'changed';
  duplicate: boolean;
  steps_sent: number; steps_total: number;
  stopped: 'changed' | 'stuck' | 'unconfirmed' | null;
  native_result: NativeResult;
  /** What the bound native call's result proves; null means no result observed. */
  native_outcome: ToolOutcome | null;
  /** Exact labels the runtime recorded for the bound call, keyed by question id. */
  native_answer: Record<string, string[]> | null;
  native_answer_match: boolean | null;
}
/** Recovery projects evidence only; native answer text and prompt/key material never leave this lookup. */
export type InteractionLookupReceipt = Pick<InteractionReceipt, 'request_id' | 'action' | 'submission' |
  'native_result' | 'native_outcome' | 'native_answer_match'> & {binding: string};

export function parseInteractionLookupReceipt(raw: unknown, binding: string, request: string): InteractionLookupReceipt {
  const r = obj(raw);
  if (r.binding !== binding || r.request_id !== request ||
      (r.action !== 'approval' && r.action !== 'question') ||
      (r.submission !== 'hc_returned' && r.submission !== 'unconfirmed') ||
      (r.native_result !== 'confirmed' && r.native_result !== 'declined' &&
       r.native_result !== 'pending' && r.native_result !== 'unknown') ||
      (r.native_outcome !== null && r.native_outcome !== 'ran' && r.native_outcome !== 'rejected' &&
       r.native_outcome !== 'aborted' && r.native_outcome !== 'unknown') ||
      (r.native_answer_match !== null && typeof r.native_answer_match !== 'boolean') ||
      (r.action === 'approval' && r.native_answer_match !== null) ||
      (r.action === 'approval' && r.native_result === 'confirmed' && r.native_outcome !== 'ran') ||
      (r.native_result === 'declined' && (r.action !== 'approval' || r.native_outcome !== 'rejected')) ||
      (r.action === 'question' && r.native_result === 'confirmed' && (r.native_answer_match !== true || r.native_outcome !== 'ran')))
    throw new HerdrError('unavailable', 'interaction receipt malformed');
  return {binding, request_id: request, action:r.action, submission:r.submission,
    native_result:r.native_result, native_outcome:r.native_outcome, native_answer_match:r.native_answer_match};
}
export type Parsed = {prompt: Prompt; stable: unknown};

const textLines = (screen: string) => screen.replace(/\r\n/g, '\n').split('\n').map(x => x.trimEnd());
const flat = (s: string) => s.trim().replace(/\s+/g, ' ');
const solid = (s: string) => /^─{8,}$/.test(s.trim());
const dashed = (s: string) => /^╌{8,}$/.test(s.trim());
const last = (ls: string[]) => ls.findLastIndex(x => x.trim() !== '');
const isClaude = (app: string) => app === 'claude' || app === 'claude-code';
const checkbox = /^\[( |✔|✓|x|X)\]$/;

/** Claude permission footers carry extra hints; the last segment is the gate. */
function permissionFooter(line: string | undefined): boolean {
  return /^[^\n]*esc to cancel$/i.test(flat(line ?? ''));
}
function questionMode(line: string | undefined): {ok: boolean; submit: boolean} {
  const f = flat(line ?? '');
  return {ok: /esc to cancel$/i.test(f), submit: f.includes('enter to confirm')};
}
function outstanding(events: NativeEvent[], tools: string[]): {call_id: string; text: string; tool: string}[] {
  const results = new Set(events.filter(x => x.kind === 'tool_result').map(x => x.call_id));
  return events.filter(x => x.kind === 'tool_call' && !!x.tool && tools.includes(x.tool) &&
    !!x.call_id && !x.truncated && !results.has(x.call_id))
    .map(x => ({call_id: x.call_id!, text: x.text, tool: x.tool!}));
}
function inputOf(text: string): RecordValue | null {
  try { return obj(JSON.parse(text)); } catch { return null; }
}

// ---- Claude permission box -------------------------------------------------

const PERMISSION_TOOLS: Record<string, string> = {'Bash command': 'Bash', 'Create file': 'Write', 'Edit file': 'Edit'};

function approvalRows(ls: string[], ask: number, foot: number): {mark: string | null; label: string}[] | null {
  const rows: {mark: string | null; label: string}[] = [];
  for (const raw of ls.slice(ask + 1, foot)) {
    if (!raw.trim()) continue;
    const m = /^\s*(?:(❯|›)\s*)?(\d+)\.\s+(.+)$/.exec(raw);
    if (m) {
      if (Number(m[2]) !== rows.length + 1) return null;
      rows.push({mark: m[1] ?? null, label: m[3]!.trim()});
    } else {
      const row = rows.at(-1);
      if (!row || !/^\s{2,}\S/.test(raw)) return null;
      row.label = flat(row.label + ' ' + raw.trim());
    }
  }
  return rows.length >= 2 && rows.length <= 6 && rows.filter(x => x.mark).length === 1 ? rows : null;
}

function claudeOptions(rows: {label: string}[]): boolean {
  const labels = rows.map(x => x.label);
  return labels[0] === 'Yes' && /^No(?:,.*)?(?: \(esc\))?$/.test(labels.at(-1)!) &&
    labels.slice(1, -1).every(x => x.startsWith('Yes, and '));
}

function claudeFetch(ls: string[], ask: number, events: NativeEvent[]): Parsed | null {
  const header = ls.findLastIndex((x, i) => i < ask && /^\s*Fetch(?:\s{2,}.+)?\s*$/.test(x));
  if (header < 0) return null;
  const body = ls.slice(header + 1, ask);
  const rules = body.map((x, i) => dashed(x) ? i : -1).filter(i => i >= 0);
  if (rules.length !== 2) return null;
  const inner = body.slice(rules[0]! + 1, rules[1]!).map(x => x.trim()).filter(Boolean);
  const urlLine = /^url:\s*(\S+)$/.exec(inner[0] ?? '');
  const promptLine = /^prompt:\s*(.+)$/.exec(inner[1] ?? '');
  if (!urlLine || !promptLine || inner.length !== 2) return null;
  const url = urlLine[1]!, prompt = promptLine[1]!.trim();
  const candidates = outstanding(events, ['WebFetch']).filter(c => {
    const input = inputOf(c.text);
    return !!input && str(input.url)?.replace(/\/$/, '') === url.replace(/\/$/, '') &&
      flat(str(input.prompt) ?? '') === flat(prompt);
  });
  return {prompt: {kind: 'approval', title: 'Fetch', tool: 'WebFetch', command: `url: ${url}\nprompt: ${prompt}`,
    display: ls.slice(header, last(ls) + 1).join('\n'), actions: ['allow_once', 'deny'],
    native_call_id: candidates.length === 1 ? candidates[0]!.call_id : null},
  stable: {kind: 'approval', title: 'Fetch', url, prompt}};
}

function claudeWebSearch(ls: string[], ask: number, events: NativeEvent[]): Parsed | null {
  const header = ls.findLastIndex((x, i) => i < ask && /^\s*Tool use\s*$/.test(x));
  if (header < 0) return null;
  const body = ls.slice(header + 1, ask);
  const wanted = body.map(x => /^\s*│\s*Claude wants to search the web for:\s*(.+?)\s*$/.exec(x)).find(Boolean);
  const query = wanted?.[1]?.trim();
  if (!query) return null;
  const shown = body.map(x => /^\s*Web Search\("(.+)"\)\s*$/.exec(x)).find(Boolean);
  if (!shown || flat(shown[1]!) !== flat(query)) return null;
  const candidates = outstanding(events, ['WebSearch']).filter(c => {
    const input = inputOf(c.text);
    return !!input && flat(str(input.query) ?? '') === flat(query);
  });
  return {prompt: {kind: 'approval', title: 'Tool use', tool: 'WebSearch', command: `Web Search("${query}")`,
    display: ls.slice(header, last(ls) + 1).join('\n'), actions: ['allow_once', 'deny'],
    native_call_id: candidates.length === 1 ? candidates[0]!.call_id : null},
  stable: {kind: 'approval', title: 'Tool use', query}};
}

function claudeApproval(screen: string, events: NativeEvent[]): Parsed | null {
  const raw = textLines(screen), projected = projectFixedSidebar(raw);
  // The observed 2.1.329 Bash permission pane reverses the footer hints.
  // Only the evidenced stats projection may opt into this legacy layout.
  const legacy = projected !== null && /^esc to cancel · tab to amend$/i.test(flat(projected[last(projected)] ?? ''));
  const ls = legacy ? projected! : raw, foot = last(ls);
  if (!legacy && !permissionFooter(ls[foot])) return null;
  const ask = ls.findLastIndex((x, i) => i < foot && /^Do you want to .+\?$/.test(x.trim()));
  if (ask < 0) return null;
  const rows = approvalRows(ls, ask, foot);
  if (!rows || !claudeOptions(rows)) return null;
  if (!legacy) {
    const fetch = claudeFetch(ls, ask, events);
    if (fetch) return fetch;
    const search = claudeWebSearch(ls, ask, events);
    if (search) return search;
  }
  const top = ls.findLastIndex((x, i) => i < ask && solid(x));
  if (top < 0) return null;
  const body = ls.slice(top + 1, ask).map(x => x.trim()).filter(x => x && !x.startsWith('Tip:') && !x.startsWith('⚠'));
  const title = body[0];
  const tool = title ? PERMISSION_TOOLS[title] : undefined;
  if (!title || !tool || (legacy && tool !== 'Bash')) return null; // unverified layout stays unsupported
  const rules = body.map((x, i) => dashed(x) ? i : -1).filter(i => i >= 0);
  if (rules.length !== 2) return null;
  const target = body[1] ?? '';
  const guttered = body.slice(rules[0]! + 1, rules[1]!).map(x => x.replace(/^│\s?/, ''));
  if (!guttered.length || guttered.some(x => x.includes('\x1b'))) return null;
  // Bash shows a human description above the box; the rules hold the command.
  const command = tool === 'Bash' ? guttered.join('\n') : [target, ...guttered].join('\n');
  if (tool !== 'Bash' && !target) return null;
  const display = ls.slice(top, foot + 1).join('\n');
  // The one outstanding call this box shows, when the log still names it exactly.
  const candidates = outstanding(events, ['Bash', 'Write', 'Edit']).filter(c => {
    if (c.tool !== tool) return false;
    const input = inputOf(c.text);
    if (!input) return false;
    if (tool === 'Bash') return legacy
      ? guttered.length === 1 && str(input.command) === command
      : flat(str(input.command) ?? '') === flat(guttered.join('\n'));
    const path = str(input.file_path) ?? str(input.path) ?? '';
    const name = path.split('/').filter(Boolean).at(-1) ?? '';
    return !!name && flat(command).includes(flat(name));
  });
  if (legacy && candidates.length !== 1) return null;
  return {prompt: {kind: 'approval', title, tool, command, display, actions: ['allow_once', 'deny'],
    native_call_id: candidates.length === 1 ? candidates[0]!.call_id : null},
  stable: {kind: 'approval', title, command, body, labels: rows.map(x => x.label)}};
}

// ---- Claude question picker -----------------------------------------------

function optionRow(line: string): {mark: string | null; number: number; boxed: boolean; checked: boolean; label: string} | null {
  const m = /^\s*(?:(❯|›)\s*)?(\d+)\.\s+(?:(\[.\])?\s*)?(.+)$/.exec(line);
  if (!m) return null;
  const box = m[3] ?? '';
  if (box && !checkbox.test(box)) return null;
  const label = m[4]!.trim();
  if (!label) return null;
  return {mark: m[1] ?? null, number: Number(m[2]), boxed: box !== '', checked: box !== '' && box !== '[ ]', label};
}

function claudeLog(events: NativeEvent[]): {call_id: string; questions: Question[]}[] {
  const out: {call_id: string; questions: Question[]}[] = [];
  for (const call of outstanding(events, ['AskUserQuestion'])) {
    const input = inputOf(call.text);
    if (!input) continue;
    const raw = arr(input.questions);
    if (!raw.length || raw.length > 12) continue;
    const questions: Question[] = [];
    for (let i = 0; i < raw.length; i++) {
      const q = obj(raw[i]), text = str(q.question), header = str(q.header);
      const options = arr(q.options).map((o, k) => {
        const row = obj(o), label = str(row.label);
        return label ? {index: k, label, description: str(row.description) ?? ''} : null;
      });
      if (!text || !header || options.some(o => !o) || !options.length || options.length > 8) { questions.length = 0; break; }
      questions.push({id: 'q' + i, header, text, options: options as Choice[],
        multi_select: q.multiSelect === true || q.multi_select === true});
    }
    if (questions.length === raw.length) out.push({call_id: call.call_id, questions});
  }
  return out;
}

/** Claude Code 2.1.329 renders a fixed right stats panel. Strip that panel
 * only when one column is a shared `│` border on a long contiguous run and
 * its right side carries the stats headers; never strip pipes globally. */
function projectFixedSidebar(ls: string[]): string[] | null {
  let found: {col: number} | null = null;
  for (let col = 1; col < 240; col++) {
    let run = -1, best = -1, to = -1;
    for (let i = 0; i <= ls.length; i++) {
      if (i < ls.length && ls[i]![col] === '│') {
        if (run < 0) run = i;
        if (i - run > best) { best = i - run; to = i; }
      } else run = -1;
    }
    if (best < 7) continue;
    const from = to - best;
    const right = ls.slice(from, to + 1).map(x => flat(x.slice(col + 1)));
    const left = ls.slice(from, to + 1).map(x => x.slice(0, col));
    if (!right.some(x => /^agent\s+steps\s+hit\b/.test(x)) ||
        !right.some(x => /^turn\s+steps\s+hit\b/.test(x)) ||
        right.filter(Boolean).length < 3 || left.filter(x => x.trim()).length < 5 ||
        left.some(x => x.includes('│'))) continue;
    found = {col};
    break;
  }
  if (!found) return null;
  return ls.map(line => line[found!.col] === '│' ? line.slice(0, found!.col).trimEnd() : line);
}

function claudePicker(screen: string, events: NativeEvent[]): Parsed | null {
  const raw = textLines(screen), ls = projectFixedSidebar(raw) ?? raw;
  const foot = last(ls), mode = questionMode(ls[foot]);
  if (!mode.ok) return null;
  // Picker head: "Ask · <header>" or a multi-question tab bar "Ask  <h1>  <h2>  Submit".
  // 2.1.329 uses a plain "☐ <header>" line instead.
  let bar = -1, headers: string[] = [], legacy = false;
  for (let i = foot - 1; i >= 0; i--) {
    const line = ls[i]!;
    const s = /^\s*Ask\s+·\s+(.+?)\s*$/.exec(line);
    if (s) { bar = i; headers = [s[1]!.trim()]; break; }
    const m = /^\s*Ask\s{2,}(.+?)\s*$/.exec(line);
    if (m) {
      bar = i;
      headers = m[1]!.split(/\s{2,}/).map(x => x.replace(/\s*[✔✓]\s*$/, '').trim()).filter(x => x && x !== 'Submit');
      break;
    }
    const h = /^\s*[☐☑]\s+(.+?)\s*$/.exec(line);
    if (h && !optionRow(line)) { bar = i; headers = [h[1]!.trim()]; legacy = true; break; }
  }
  if (bar < 0 || !headers.length) return null;
  if (legacy && mode.submit) return null;
  const review = ls.slice(bar + 1, foot).some(x => /^\s*(?:❯|›)?\s*1\.\s+Submit answers\s*$/.test(x));
  const first = ls.findIndex((x, i) => i > bar && i < foot && !!optionRow(x));
  if (first < 0) return null;
  const text = flat(ls.slice(bar + 1, first).join(' '));
  if (!text) return null;
  const rows: {mark: string | null; boxed: boolean; checked: boolean; label: string; description: string}[] = [];
  let submit = false, submitFocus = false, meta = foot;
  for (let i = first; i < foot; i++) {
    const raw = ls[i]!;
    if (legacy && solid(raw)) { meta = i; break; }
    if (!raw.trim()) continue;
    const row = optionRow(raw);
    if (row) {
      if (row.number !== rows.length + 1) return null;
      if (row.mark) { if (rows.some(x => x.mark)) return null; }
      rows.push({mark: row.mark, boxed: row.boxed, checked: row.checked, label: row.label, description: ''});
      continue;
    }
    if (/^\s*(?:❯|›)?\s*Submit\s*$/.test(raw)) { submit = true; submitFocus = /^\s*(?:❯|›)/.test(raw.trim()); continue; }
    const prev = rows.at(-1);
    if (!prev || !/^\s{3,}\S/.test(raw) || /^[❯›]/.test(raw.trim())) return null;
    prev.description = flat(prev.description + ' ' + raw.trim());
  }
  if (legacy) {
    // After the rule, only the numbered non-option "Chat about this" row.
    const tail = ls.slice(meta, foot).map(x => x.trim()).filter(Boolean);
    const chat = /^(\d+)\. Chat about this$/.exec(tail[1] ?? '');
    if (!solid(tail[0] ?? '') || tail.length !== 2 || !chat || Number(chat[1]) !== rows.length + 1) return null;
  }
  if (!rows.length || rows.filter(x => x.mark).length + (submitFocus ? 1 : 0) !== 1 || mode.submit !== submitFocus) {
    // The Other editor keeps its row focused and shows Submit unfocused.
    const editing = flat(ls[foot] ?? '').includes('ctrl+g to edit in Vim');
    if (!(editing && submit && !submitFocus && rows.filter(x => x.mark).length === 1)) return null;
  }
  if (submit && !rows.some(x => x.boxed)) return null; // Submit only belongs to a multi-select picker
  const display = ls.slice(bar, foot + 1).join('\n');
  const logs = claudeLog(events);
  if (logs.length > 1) return null;
  const bound = logs[0];
  // Screen-only is for a transcript that has no AskUserQuestion call. A log
  // that answered or names another request must never fall back to the screen.
  const sawQuestionCall = events.some(e => e.kind === 'tool_call' && e.tool === 'AskUserQuestion' && !!e.call_id);
  if (!bound && sawQuestionCall) return null;
  if (review) {
    if (!bound) return null;
    if (headers.length !== bound.questions.length ||
        bound.questions.some((q, i) => flat(q.header) !== flat(headers[i] ?? ''))) return null;
    return {prompt: {kind: 'question', agent: 'claude', questions: bound.questions, native_call_id: bound.call_id, display,
      supports_other: true, current: bound.questions.length - 1, stage: 'review'},
    stable: {kind: 'question', native_call_id: bound.call_id, questions: bound.questions}};
  }
  // The last numbered row is Claude's Other row (placeholder or the typed text).
  if (rows.length < 2) return null;
  const options = rows.slice(0, -1);
  const isMulti = rows.some(x => x.boxed) || (bound?.questions.length === 1 ? bound.questions[0]!.multi_select : false);
  // 2.1.329 single-select only: no boxes, no Submit, exact Other placeholder.
  if (legacy && (isMulti || submit || !/^Type something\.?$/.test(rows.at(-1)!.label))) return null;
  if (bound) {
    if (bound.questions.length !== headers.length ||
        bound.questions.some((q, i) => flat(q.header) !== flat(headers[i] ?? ''))) return null;
    const matches = bound.questions.map((q, k) => ({q, k})).filter(({q}) =>
      flat(q.text) === text && q.options.length === options.length && q.multi_select === isMulti &&
      q.options.every((o, i) => flat(o.label) === flat(options[i]!.label)));
    if (matches.length !== 1) return null;
    const {q, k} = matches[0]!;
    return {prompt: {kind: 'question', agent: 'claude', questions: bound.questions, native_call_id: bound.call_id, display,
      supports_other: !legacy, current: k, stage: 'question'},
    stable: {kind: 'question', native_call_id: bound.call_id, questions: bound.questions}};
  }
  // Screen-only: one question is all this screen can prove.
  if (headers.length !== 1 || submitFocus) return null;
  const q: Question = {id: 'q0', header: headers[0]!, text,
    options: options.map((o, i) => ({index: i, label: o.label, description: o.description})), multi_select: isMulti};
  return {prompt: {kind: 'question', agent: 'claude', questions: [q], native_call_id: null, display,
    supports_other: !legacy, current: 0, stage: 'question'},
  stable: {kind: 'question', questions: [q]}};
}

// ---- Codex command approval ------------------------------------------------

function codexCommandOf(text: string): string | null {
  const m = /(?:^|[^A-Za-z0-9_])cmd:\s*"((?:[^"\\]|\\.)*)"/.exec(text);
  if (!m) return null;
  try { const value = JSON.parse('"' + m[1]! + '"'); return typeof value === 'string' ? value : null; }
  catch { return null; }
}

function codexApproval(screen: string, events: NativeEvent[]): Parsed | null {
  const ls = textLines(screen), foot = last(ls);
  if (flat(ls[foot] ?? '') !== 'Press enter to confirm or esc to cancel') return null;
  const head = ls.findLastIndex(x => x.trim() === 'Would you like to run the following command?');
  if (head < 0 || head >= foot) return null;
  const dollar = ls.findIndex((x, i) => i > head && i < foot && /^\s*\$\s+\S/.test(x));
  if (dollar < 0) return null;
  const command = ls[dollar]!.replace(/^\s*\$\s+/, '').trim();
  const rows = approvalRows(ls, dollar, foot);
  if (!rows) return null;
  if (!/^Yes, proceed(?: \(y\))?$/.test(rows[0]!.label) ||
      rows.slice(1, -1).some(x => !/^Yes, and don't ask again\b/.test(x.label)) ||
      !/^No, and tell Codex what to do differently(?: \(esc\))?$/.test(rows.at(-1)!.label)) return null;
  const candidates = outstanding(events, ['exec']).filter(c => flat(codexCommandOf(c.text) ?? '') === flat(command));
  return {prompt: {kind: 'approval', title: 'Command', tool: 'exec', command,
    display: ls.slice(head, foot + 1).join('\n'), actions: ['allow_once', 'deny'],
    native_call_id: candidates.length === 1 ? candidates[0]!.call_id : null},
  stable: {kind: 'approval', title: 'Command', command, labels: rows.map(x => x.label)}};
}

// ---- Codex request_user_input picker ---------------------------------------

function codexPicker(screen: string, events: NativeEvent[]): Parsed | null {
  const ls = textLines(screen), foot = last(ls);
  const keyLine = flat(ls[foot] ?? '');
  // Exact key lines captured live from Codex 0.173 (spacing aside).
  const closed = [
    'tab to add notes | enter to submit answer | esc to interrupt',
    'tab to add notes | enter to submit answer | ←/→ to navigate questions | esc to interrupt',
    'tab to add notes | enter to submit all | ←/→ to navigate questions | esc to interrupt',
  ].includes(keyLine);
  const open = ['tab or esc to clear notes | enter to submit answer',
    'tab or esc to clear notes | enter to submit all'].includes(keyLine);
  if (!closed && !open) return null;
  let head = -1, current = 0, total = 0;
  for (let i = foot - 1; i >= 0; i--) {
    const m = /^\s*Question (\d+)\/(\d+)(?: \(\d+ unanswered\))?\s*$/.exec(ls[i]!);
    if (m) { head = i; current = Number(m[1]) - 1; total = Number(m[2]); break; }
  }
  if (head < 0 || current < 0 || total < 1) return null;
  const first = ls.findIndex((x, i) => i > head && i < foot && !!optionRow(x));
  if (first < 0) return null;
  const text = flat(ls.slice(head + 1, first).join(' '));
  const rows: {mark: string | null; line: string}[] = [];
  let notes: string | null = null;
  for (const raw of ls.slice(first, foot)) {
    if (!raw.trim()) continue;
    const row = optionRow(raw);
    if (row) {
      if (row.number !== rows.length + 1) return null;
      if (row.mark) { if (rows.some(x => x.mark)) return null; }
      rows.push({mark: row.mark, line: row.label});
      continue;
    }
    const note = /^\s*(?:❯|›)\s*(.+)$/.exec(raw);
    if (note && rows.length) { notes = flat(note[1]!); continue; }
    const prev = rows.at(-1);
    if (!prev || !/^\s{3,}\S/.test(raw) || /^[❯›]/.test(raw.trim())) return null;
    prev.line = flat(prev.line + ' ' + raw.trim());
  }
  if (!text || rows.length < 2 || rows.filter(x => x.mark).length !== 1) return null;
  const other = rows.at(-1)!;
  if (flat(other.line) !== flat('None of the above Optionally, add details in notes (tab)')) return null;
  if (open !== (notes !== null)) return null;
  const logs = codexLog(events);
  if (logs.length !== 1) return null;
  const {call_id, questions} = logs[0]!;
  if (questions.length !== total) return null;
  const q = questions[current];
  if (!q || flat(q.text) !== text || q.multi_select || q.options.length !== rows.length - 1 ||
      q.options.some((o, i) => flat(o.label + ' ' + o.description) !== flat(rows[i]!.line))) return null;
  const display = ls.slice(head, foot + 1).join('\n');
  return {prompt: {kind: 'question', agent: 'codex', questions, native_call_id: call_id, display,
    supports_other: true, current, stage: 'question'},
  stable: {kind: 'question', native_call_id: call_id, questions}};
}

function codexLog(events: NativeEvent[]): {call_id: string; questions: Question[]}[] {
  const out: {call_id: string; questions: Question[]}[] = [];
  for (const call of outstanding(events, ['request_user_input'])) {
    const input = inputOf(call.text);
    if (!input) continue;
    const raw = arr(input.questions);
    if (!raw.length || raw.length > 12) continue;
    const questions: Question[] = [];
    for (let i = 0; i < raw.length; i++) {
      const q = obj(raw[i]), text = str(q.question) ?? str(q.title);
      const id = str(q.id) ?? 'q' + i, header = str(q.header) ?? '';
      const options = arr(q.options).map((o, k) => {
        if (typeof o === 'string') return {index: k, label: o, description: ''};
        const row = obj(o), label = str(row.label);
        return label ? {index: k, label, description: str(row.description) ?? ''} : null;
      });
      if (!text || !id || options.some(o => !o) || !options.length || options.length > 8) { questions.length = 0; break; }
      questions.push({id, header, text, options: options as Choice[],
        multi_select: q.multiSelect === true || q.multi_select === true});
    }
    if (questions.length === raw.length) out.push({call_id: call.call_id, questions});
  }
  return out;
}

/** Recognize only exact, currently implemented native layouts. Reading never sends keys. */
export function parsePrompt(app: string, screen: string, events: NativeEvent[], statusKind?: string): Parsed | null {
  if (statusKind !== 'permission' && statusKind !== 'question') return null;
  if (!screen || Buffer.byteLength(screen) > 64 * 1024 || screen.includes('\x1b')) return null;
  if (isClaude(app)) return statusKind === 'permission' ? claudeApproval(screen, events) : claudePicker(screen, events);
  if (app === 'codex') return statusKind === 'permission' ? codexApproval(screen, events) : codexPicker(screen, events);
  return null;
}
export function requestId(binding: string, turn: number, statusMs: number, parsed: Parsed): string {
  const p = parsed.prompt;
  // A log-bound question keeps its identity across its questions and review screen.
  return digest(p.kind === 'question' && p.native_call_id
    ? {binding, native: p.native_call_id, prompt: parsed.stable}
    : {binding, turn, statusMs, prompt: parsed.stable});
}
export function claimKey(binding: string, turn: number, statusMs: number, parsed: Parsed): string {
  const p = parsed.prompt;
  return digest(p.kind === 'question' && p.native_call_id
    ? {binding, native: p.native_call_id}
    : {binding, turn, statusMs, kind: p.kind});
}

/** Keys for text the picker's editor accepts; control keys never ride with text. */
export function textKeys(text: string): string[] {
  if (!/^[\x20-\x7e]+$/.test(text)) throw new HerdrError('unsupported', 'free text must be printable ASCII');
  return [...text].map(c => c === ' ' ? 'space' : c);
}

function answerFor(questions: Question[], answers: Answer[], k: number): Answer {
  const q = questions[k]!, a = answers[k];
  if (!a || a.question_id !== q.id) throw new HerdrError('invalid', 'answer/question mismatch at question ' + (k + 1));
  if (!Array.isArray(a.picks) || !a.picks.every(i => Number.isInteger(i) && i >= 0 && i < q.options.length))
    throw new HerdrError('invalid', 'answer option outside current request at question ' + (k + 1));
  if (new Set(a.picks).size !== a.picks.length) throw new HerdrError('invalid', 'duplicate pick at question ' + (k + 1));
  const other = a.other === undefined ? '' : a.other.trim();
  if (other) {
    if (!/^[\x20-\x7e]+$/.test(other)) throw new HerdrError('unsupported', 'free text must be printable ASCII');
    if (['Type something.', 'Type something', 'Add notes', 'Type something else'].includes(other))
      throw new HerdrError('unsupported', 'this text is the field placeholder');
  }
  if (!q.multi_select && a.picks.length > 1) throw new HerdrError('unsupported', 'one choice only at question ' + (k + 1));
  if (!a.picks.length && !other) throw new HerdrError('unsupported', 'no answer at question ' + (k + 1));
  return {...a, other: other || undefined};
}

function claudeSteps(prompt: Extract<Prompt, {kind: 'question'}>, answers: Answer[]): InputStep[] {
  const qs = prompt.questions;
  if (answers.length !== qs.length) throw new HerdrError('invalid', 'one answer per question required');
  const review = qs.length > 1;
  const steps: InputStep[] = [];
  for (let k = 0; k < qs.length; k++) {
    const q = qs[k]!, a = answerFor(qs, answers, k);
    // `expect` is checked before the step is sent; the next question's step
    // (or the review step) proves that this one advanced the picker.
    const here: StepExpect = {stage: 'question', current: k};
    if (q.multi_select) {
      // Digits toggle picks; the Other row is the last numbered row. Typing
      // opens its editor; Enter confirms it and moves focus to Submit/Next.
      const keys = a.picks.map(i => String(i + 1));
      if (a.other) keys.push(String(q.options.length + 1));
      steps.push({kind: 'keys', keys, expect: here});
      if (a.other) {
        steps.push({kind: 'text', text: a.other, expect: here});
        steps.push({kind: 'keys', keys: ['enter'], expect: here});
        steps.push({kind: 'keys', keys: ['enter'], expect: here});
      } else {
        steps.push({kind: 'keys', keys: ['tab'], expect: here});
        if (k === qs.length - 1) steps.push({kind: 'keys', keys: ['enter'], expect: here});
      }
    } else if (a.other) {
      if (a.picks.length) throw new HerdrError('unsupported', 'a pick together with Other has no verified key sequence');
      steps.push({kind: 'keys', keys: [String(q.options.length + 1)], expect: here});
      steps.push({kind: 'text', text: a.other, expect: here});
      steps.push({kind: 'keys', keys: ['enter'], expect: here});
    } else {
      steps.push({kind: 'keys', keys: [String(a.picks[0]! + 1)], expect: here});
    }
  }
  if (review) steps.push({kind: 'keys', keys: ['1'], expect: {stage: 'review'}});
  return steps;
}

function codexSteps(prompt: Extract<Prompt, {kind: 'question'}>, answers: Answer[]): InputStep[] {
  const qs = prompt.questions;
  if (answers.length !== qs.length) throw new HerdrError('invalid', 'one answer per question required');
  const steps: InputStep[] = [];
  for (let k = 0; k < qs.length; k++) {
    const q = qs[k]!, a = answerFor(qs, answers, k);
    if (q.multi_select) throw new HerdrError('unsupported', 'Codex has no multi-select picker');
    const here: StepExpect = {stage: 'question', current: k};
    if (a.other) {
      // Notes open on the highlighted row: the picked option, or Codex's own
      // "None of the above" row when there is no pick. Enter submits both.
      const row = a.picks.length ? a.picks[0]! : q.options.length;
      if (row > 0) steps.push({kind: 'keys', keys: Array(row).fill('down') as string[], expect: here});
      steps.push({kind: 'keys', keys: ['tab'], expect: here});
      steps.push({kind: 'text', text: a.other, expect: here});
      steps.push({kind: 'keys', keys: ['enter'], expect: here});
    } else {
      steps.push({kind: 'keys', keys: [String(a.picks[0]! + 1)], expect: here});
    }
  }
  return steps;
}

/** The gated key sequence for one action. Nothing is sent until every step's screen matches. */
export function inputSteps(prompt: Prompt, action: InteractionAction): InputStep[] {
  if (prompt.kind !== action.kind) throw new HerdrError('invalid', 'action does not match the current request');
  if (prompt.kind === 'approval' && action.kind === 'approval') {
    if (action.decision === 'allow_once') return [{kind: 'keys', keys: ['1'], expect: {stage: 'same'}}];
    if (action.decision === 'deny') return [{kind: 'keys', keys: ['esc'], expect: {stage: 'same'}}];
  }
  if (prompt.kind === 'question' && action.kind === 'question') {
    if (prompt.stage === 'review') throw new HerdrError('changed', 'the request is on its review screen');
    if (!prompt.supports_other && action.answers.some(a => a.other?.trim()))
      throw new HerdrError('unsupported', 'this question layout has no verified free-text input');
    return prompt.agent === 'codex' ? codexSteps(prompt, action.answers) : claudeSteps(prompt, action.answers);
  }
  throw new HerdrError('invalid', 'invalid interaction action');
}
/** Single-key compatibility helper; only for actions that are one key. */
export function inputKey(prompt: Prompt, action: InteractionAction): string {
  const steps = inputSteps(prompt, action);
  if (steps.length !== 1 || steps[0]!.kind !== 'keys' || steps[0]!.keys.length !== 1)
    throw new HerdrError('unsupported', 'this action needs a multi-step input sequence');
  return steps[0]!.keys[0]!;
}

function jsonString(raw: string): string | null {
  try { const v = JSON.parse('"' + raw + '"'); return typeof v === 'string' ? v : null; }
  catch { return null; }
}

/** Exact answer labels from the runtime's own tool result, or null when the
 * bounded text does not carry a recognizable answer map. */
export function nativeAnswers(prompt: Prompt, text: string): Record<string, string[]> | null {
  if (prompt.kind !== 'question') return null;
  const out: Record<string, string[]> = {};
  if (prompt.agent === 'codex') {
    const body = inputOf(text), raw = obj(obj(body).answers);
    for (const k of Object.keys(raw)) {
      const values = arr(obj(raw[k]).answers).filter((x): x is string => typeof x === 'string');
      if (prompt.questions.some(q => q.id === k) && values.length) out[k] = values;
    }
  } else {
    // "The user answered: "Q"="A", "Q2"="B". …" and the multi-question form.
    const pairs = /"((?:[^"\\]|\\.)*)"="((?:[^"\\]|\\.)*)"/g;
    for (let m = pairs.exec(text); m; m = pairs.exec(text)) {
      const question = jsonString(m[1]!), value = jsonString(m[2]!);
      const q = question === null ? undefined : prompt.questions.find(x => flat(x.text) === flat(question));
      if (q && value !== null) out[q.id] = [value];
    }
  }
  return Object.keys(out).length ? out : null;
}

/** Compare the requested labels with the runtime's recorded labels. Null when
 * the runtime did not record an answer map. */
export function expectedNativeAnswers(prompt: Extract<Prompt,{kind:'question'}>, answers: Answer[]): Record<string,string[]> {
  const expected: Record<string, string[]> = {};
  for (let k = 0; k < prompt.questions.length; k++) {
    const q = prompt.questions[k]!, a = answerFor(prompt.questions, answers, k);
    const labels = a.picks.map(i => q.options[i]!.label);
    if (prompt.agent === 'codex') {
      const row = a.picks.length ? labels : ['None of the above'];
      expected[q.id] = a.other ? [...row, 'user_note: ' + a.other] : labels;
    } else {
      expected[q.id] = [[...labels, ...(a.other ? [a.other] : [])].join(', ')];
    }
  }
  return expected;
}

export function answersMatch(prompt: Prompt, answers: Answer[], native: Record<string, string[]> | null): boolean | null {
  if (prompt.kind !== 'question' || !native) return null;
  return digest(expectedNativeAnswers(prompt,answers))===digest(native);
}

/** A tiny host-local per-request claim, shared across Library/CLI processes.
 * Created before any key. Unknown delivery never frees a claim automatically.
 * No native transcript or command is stored. */
export type InteractionCheckpoint = {
  kind:InteractionAction['kind']; call_id:string;
  question?:Extract<Prompt,{kind:'question'}>; expected?:string;
};

export class InteractionClaims {
  constructor(private readonly dir: string) {}
  private path(id: string) {
    if (!/^[0-9a-f]{64}$/.test(id)) throw new HerdrError('invalid', 'invalid request id');
    return join(this.dir, id + '.json');
  }
  async claim(id: string, request: string, binding: string, action: InteractionAction): Promise<boolean> {
    await mkdir(this.dir, {recursive: true, mode: 0o700});
    let f;
    try { f = await open(this.path(id), 'wx', 0o600); }
    catch (e) { if ((e as NodeJS.ErrnoException).code === 'EEXIST') return false; throw e; }
    try {
      await f.writeFile(JSON.stringify({request_id: request, binding, action: digest(action), state: 'claimed'}));
      await f.sync();
    } finally { await f.close(); }
    return true;
  }
  async release(id: string): Promise<void> { await unlink(this.path(id)); }
  private lookupPath(local: string, binding: string, request: string): string {
    return join(this.dir, 'receipt-' + digest({local, binding, request}) + '.json');
  }
  private checkpointPath(local:string,binding:string,request:string):string {
    return join(this.dir,'pending-'+digest({local,binding,request})+'.json');
  }
  async beforeDispatch(local:string,binding:string,request:string,proof:InteractionCheckpoint):Promise<void> {
    await this.write(this.checkpointPath(local,binding,request),proof);
  }
  async clearCheckpoint(local:string,binding:string,request:string):Promise<void> {
    await unlink(this.checkpointPath(local,binding,request)).catch(() => {});
  }
  async checkpoint(local:string,binding:string,request:string):Promise<InteractionCheckpoint|null> {
    try {
      const r=obj(JSON.parse(await readFile(this.checkpointPath(local,binding,request),'utf8')));
      if(typeof r.call_id!=='string'||!r.call_id||
        (r.kind!=='approval'&&(r.kind!=='question'||obj(r.question).kind!=='question'||
          typeof r.expected!=='string'||!/^[0-9a-f]{64}$/.test(r.expected)))) return null;
      return r as InteractionCheckpoint;
    }catch(e){
      if((e as NodeJS.ErrnoException).code==='ENOENT')return null;
      throw new HerdrError('unavailable','interaction checkpoint unavailable or malformed');
    }
  }
  async recordLookup(local: string, binding: string, receipt: InteractionReceipt|InteractionLookupReceipt): Promise<void> {
    const r = parseInteractionLookupReceipt({ ...receipt, binding,
      native_result: receipt.action === 'question' && receipt.native_result === 'confirmed' &&
        receipt.native_answer_match !== true ? 'unknown' : receipt.native_result
    }, binding, receipt.request_id);
    await this.write(this.lookupPath(local, binding, receipt.request_id), r);
  }
  async recordRecovery(local:string,binding:string,receipt:InteractionLookupReceipt):Promise<void>{
    await this.write(this.lookupPath(local,binding,receipt.request_id)+'.verified',receipt);
  }
  async lookup(local: string, binding: string, request: string): Promise<InteractionLookupReceipt|null> {
    const path=this.lookupPath(local,binding,request);
    for(const candidate of [path+'.verified',path]){
      try{return parseInteractionLookupReceipt(JSON.parse(await readFile(candidate,'utf8')),binding,request);}
      catch(e){if((e as NodeJS.ErrnoException).code!=='ENOENT')
        throw new HerdrError('unavailable','interaction receipt unavailable or malformed');}
    }
    return null;
  }
  async finish(id: string, receipt: InteractionReceipt): Promise<void> {
    await this.write(this.path(id), receipt);
  }
  private async write(path: string, receipt: InteractionReceipt|InteractionLookupReceipt|InteractionCheckpoint): Promise<void> {
    const temp = path + '.' + randomUUID();
    try {
      const f = await open(temp, 'wx', 0o600);
      try { await f.writeFile(JSON.stringify(receipt)); await f.sync(); } finally { await f.close(); }
      await rename(temp, path);
    } finally { await unlink(temp).catch(() => {}); }
  }
  async receipt(id: string): Promise<unknown> {
    try { return JSON.parse(await readFile(this.path(id), 'utf8')); }
    catch (e) { if ((e as NodeJS.ErrnoException).code === 'ENOENT') return null; throw e; }
  }
}

export interface SendLookupReceipt {
  terminal: string;
  binding: string;
  request_id: string;
  delivery_stage: 'accepted'|'queued'|'unknown';
}

export type SendWaitReceipt = SendLookupReceipt & {state:'accepted'|'queued'|'unproven'; observed_stage?:'accepted'|'queued'};
type SendScope = Omit<SendLookupReceipt,'delivery_stage'>;

export function parseSendLookupReceipt(raw: unknown, terminal: string, binding: string,
  request: string): SendLookupReceipt|null {
  const r=obj(raw);
  if(r.terminal!==terminal || r.binding!==binding || r.request_id!==request ||
    (r.delivery_stage!=='accepted' && r.delivery_stage!=='queued' && r.delivery_stage!=='unknown'))return null;
  return {terminal,binding,request_id:request,delivery_stage:r.delivery_stage};
}

/** A request is claimed before dispatch. Neither a crash, an unreadable claim,
 * a timeout nor elapsed wall time authorizes another send. Retain the final
 * delivery fact so a retry cannot turn a confirmed input into a second input. */
export class SendClaims {
  constructor(private readonly dir:string){}
  private path(id:string){
    if(!/^[0-9a-f]{64}$/.test(id))throw new HerdrError('invalid','invalid send id');
    return join(this.dir,id+'.json');
  }
  async checkpoint(ids:string[],terminal:string,binding:string,request:string):Promise<RecordValue|null>{
    for(const id of ids){
      try{
        const raw=obj(JSON.parse(await readFile(this.path(id),'utf8')));
        if(parseSendLookupReceipt(raw,terminal,binding,request))return raw;
      }catch(e){
        if((e as NodeJS.ErrnoException).code!=='ENOENT' && !(e instanceof SyntaxError))
          throw new HerdrError('unavailable','send receipt unavailable');
      }
    }
    return null; // Legacy, absent or interrupted claim is not proof of absence.
  }
  private async recovered(terminal:string,binding:string,request:string):Promise<SendLookupReceipt|null>{
    const key='recovered-'+digest({terminal,binding,request});
    try {
      const r=parseSendLookupReceipt(JSON.parse(await readFile(join(this.dir,key+'.json'),'utf8')),terminal,binding,request);
      return r?.delivery_stage==='accepted'?r:null;
    }catch(e){if((e as NodeJS.ErrnoException).code==='ENOENT')return null;throw e;}
  }
  async recordRecovery(receipt:SendLookupReceipt):Promise<void>{
    if(receipt.delivery_stage!=='accepted')return;
    const {terminal,binding,request_id:request}=receipt;
    await this.writeAt(join(this.dir,'recovered-'+digest({terminal,binding,request})+'.json'),{...receipt});
  }
  async lookup(ids:string[],terminal:string,binding:string,request:string):Promise<SendLookupReceipt|null>{
    return await this.recovered(terminal,binding,request) ?? parseSendLookupReceipt(await this.checkpoint(ids,terminal,binding,request),terminal,binding,request);
  }
  async claim(id:string,payload:string,receipt:SendScope):
    Promise<{claimed:boolean;stage:'accepted'|'queued'|'unknown'}>{
    await mkdir(this.dir,{recursive:true,mode:0o700});
    let f;
    try{f=await open(this.path(id),'wx',0o600);}
    catch(e){
      if((e as NodeJS.ErrnoException).code!=='EEXIST')throw e;
      let state:RecordValue={};
      try{state=obj(JSON.parse(await readFile(this.path(id),'utf8')));}catch{/* in-flight or crashed owner: refuse */}
      if(typeof state.payload==='string'&&state.payload!==payload)
        throw new HerdrError('changed','send request id reused with different input');
      const stage=state.stage==='accepted'||state.stage==='queued'?state.stage:'unknown';
      return {claimed:false,stage};
    }
    try{await f.writeFile(JSON.stringify({state:'sending',payload,...receipt,delivery_stage:'unknown',at:Date.now()}));await f.sync();}
    finally{await f.close();}
    return {claimed:true,stage:'unknown'};
  }
  async beforeDispatch(id:string,payload:string,receipt:SendScope,proof:RecordValue):Promise<void>{
    await this.writeSend(id,{state:'dispatching',payload,...receipt,delivery_stage:'unknown',...proof,at:Date.now()});
  }
  async finish(id:string,payload:string,receipt:SendLookupReceipt,proof:RecordValue={}):Promise<void>{
    // Keep the outstanding message private until native acceptance is observed.
    const keep=receipt.delivery_stage==='accepted'?{}:proof;
    await this.writeSend(id,{state:'finished',payload,...receipt,...keep,stage:receipt.delivery_stage,at:Date.now()});
  }
  private async writeSend(id:string,row:RecordValue):Promise<void>{
    return this.writeAt(this.path(id),row);
  }
  private async writeAt(path:string,row:RecordValue):Promise<void>{
    const temp=path+'.'+randomUUID();
    try{
      const f=await open(temp,'wx',0o600);
      try{await f.writeFile(JSON.stringify(row));await f.sync();}finally{await f.close();}
      await rename(temp,path);
    }finally{await unlink(temp).catch(()=>{});}
  }
  async release(id:string):Promise<void>{await unlink(this.path(id));}
}
