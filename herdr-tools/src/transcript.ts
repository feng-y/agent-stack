import { open } from 'node:fs/promises';
import type { FileHandle } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { arr, obj, str, int, digest, HerdrError, MAX_READ, MAX_LINE, MAX_BODY, MAX_EVENTS, isTreeRuntime, structuredRuntime, inputDigest } from './types.js';
import type { RecordValue, Runtime, NativeEvent, EventPage, SessionRef, ToolOutcome } from './types.js';

import { imagesInRecord } from './media.js';
import { extendedRecord, extendedRows } from './extended-events.js';

// Bounded display/observation window. It is not an authoritative task ledger.
const MAX_PAGE_BYTES = 240_000;
export function bounded(value: unknown): {text: string; truncated: boolean} {
  const text = typeof value === 'string' ? value : JSON.stringify(value) ?? '';
  return {text: text.slice(0, MAX_BODY), truncated: text.length > MAX_BODY};
}
function textOf(value: unknown): string {
  if (typeof value === 'string') return value;
  return arr(value).map(obj).filter(x => ['text', 'input_text', 'output_text'].includes(str(x.type) ?? ''))
    .map(x => str(x.text) ?? '').join('\n');
}
function event(kind: NativeEvent['kind'], body: unknown, at: unknown, rid: unknown, extra: Partial<NativeEvent> = {}): NativeEvent {
  return {kind, ...bounded(body), timestamp: str(at) ?? null, native_id: str(rid) ?? '',
    ...((kind==='user'||kind==='queued')&&typeof body==='string'?{input_sha256:inputDigest(body)}:{}), ...extra};
}
function isError(v: unknown): boolean | null { return typeof v === 'boolean' ? v : null; }
const CLAUDE_REJECTED = "The user doesn't want to proceed with this tool use. The tool use was rejected";
function claudeOutcome(isErr: boolean | null, text: string): ToolOutcome {
  if (isErr === true && text.startsWith(CLAUDE_REJECTED)) return 'rejected';
  if (isErr === true && /^Exit code -?\d+(?:\n|$)/.test(text)) return 'ran';
  if (isErr === false) return 'ran';
  if (isErr !== true && text.startsWith('Your questions have been answered:')) return 'ran';
  return 'unknown';
}
function codexOutcome(text: string): ToolOutcome {
  const body = text.trim();
  if (/^aborted by user(?: after \d+(?:\.\d+)?s)?$/.test(body)) return 'aborted';
  if (/^(?:Process exited with code|Exit code:)\s*-?\d+(?:\n|$)/.test(body)) return 'ran';
  // Code mode returns the nested command's exit code under the bound `exec`
  // call. "Script running" is not a result and stays unknown.
  const start = body.indexOf('\nOutput:\n');
  if (start >= 0 && body.startsWith('Script completed\n')) {
    try {
      const result = obj(JSON.parse(body.slice(start + 9).trim()));
      if (Number.isInteger(result.exit_code)) return 'ran';
    } catch { /* incomplete or non-JSON output proves nothing */ }
  }
  if (body.startsWith('{')) {
    try {
      const result = obj(JSON.parse(body));
      if (Object.keys(obj(result.answers)).length) return 'ran';
    } catch { /* not a completed question result */ }
  }
  return 'unknown';
}
export function runningCell(text: string): string | null {
  const line = text.trim().split('\n', 1)[0];
  const m = /^Script running with cell ID (\S+)$/.exec(line ?? '');
  return m ? m[1]! : null;
}
function waitCell(text: string): string | null {
  try {
    const id = obj(JSON.parse(text)).cell_id;
    return typeof id === 'string' || typeof id === 'number' ? String(id) : null;
  } catch { return null; }
}
// Codex code mode yields a running cell instead of the bound call's result when
// a command exceeds the exec yield. Only an exact, unique cell-id link to a
// later `wait` result may turn that unknown into a run; everything else stays
// unknown. This does not infer a result from `event_msg` records, which carry
// no call id.
function completedExitCode(text: string): boolean {
  const body = text.trim(), start = body.indexOf('\nOutput:\n');
  if (start < 0 || !body.startsWith('Script completed\n')) return false;
  try {
    const result = obj(JSON.parse(body.slice(start + 9).trim()));
    return Number.isInteger(result.exit_code);
  } catch { return false; }
}
function cellOutcomes(events: NativeEvent[]): Map<string, ToolOutcome> {
  const linked = new Map<string, ToolOutcome>();
  // Build identity indexes before validating a candidate. Invalid or truncated
  // duplicates must not disappear from uniqueness checks.
  type Indexed = {event: NativeEvent; index: number; turn: number};
  const calls = new Map<string, Indexed[]>(), results = new Map<string, Indexed[]>();
  const origins = new Map<string, Indexed[]>(), waits = new Map<string, Indexed[]>();
  const add = (map: Map<string, Indexed[]>, key: string, entry: Indexed) => {
    const existing = map.get(key);
    if (existing) existing.push(entry); else map.set(key, [entry]);
  };
  let turn = 0;
  for (const [index, event] of events.entries()) {
    if (event.kind === 'gap') return linked; // an unreadable record may hide a duplicate
    if (event.kind === 'turn_end') { turn++; continue; }
    const entry = {event, index, turn};
    if (event.kind === 'tool_call') {
      if (event.call_id) add(calls, event.call_id, entry);
      if (event.tool === 'wait') {
        const cell = waitCell(event.text);
        if (!cell || event.truncated || !event.call_id) return linked;
        add(waits, cell, entry);
      }
    } else if (event.kind === 'tool_result') {
      if (event.call_id) add(results, event.call_id, entry);
      const cell = runningCell(event.text);
      if (cell) add(origins, cell, entry);
    }
  }
  for (const [cell, found] of origins) {
    const waiting = waits.get(cell);
    if (found.length !== 1 || waiting?.length !== 1) continue;
    const origin = found[0]!, wait = waiting[0]!;
    const originId = origin.event.call_id, waitId = wait.event.call_id;
    if (!originId || !waitId || originId === waitId || !origin.event.event_id ||
        origin.event.truncated || origin.event.outcome !== 'unknown') continue;
    const execCalls = calls.get(originId), execResults = results.get(originId);
    const waitCalls = calls.get(waitId), waitResults = results.get(waitId);
    if (execCalls?.length !== 1 || execResults?.length !== 1 ||
        waitCalls?.length !== 1 || waitResults?.length !== 1) continue;
    const exec = execCalls[0]!, result = waitResults[0]!;
    if (exec.event.tool !== 'exec' || exec.event.truncated || result.event.truncated ||
        exec.index >= origin.index || origin.index >= wait.index || wait.index >= result.index ||
        exec.turn !== origin.turn || origin.turn !== wait.turn || wait.turn !== result.turn) continue;
    if (result.event.outcome === 'ran' && completedExitCode(result.event.text))
      linked.set(origin.event.event_id, 'ran');
  }
  return linked;
}
export function linkCodexCells(page: NativeEvent[], evidence: NativeEvent[]): void {
  const linked = cellOutcomes(evidence);
  if (!linked.size) return;
  for (const event of page)
    if (event.kind === 'tool_result' && event.outcome === 'unknown' && event.event_id &&
        linked.has(event.event_id)) event.outcome = 'ran';
}
function blocks(msg: RecordValue, stamp: unknown, rid: unknown): NativeEvent[] {
  const role = str(msg.role);
  if (role === 'toolResult') return [event('tool_result', textOf(msg.content), stamp, rid,
    {call_id: str(msg.toolCallId) ?? null, tool: str(msg.toolName) ?? null, is_error: isError(msg.isError)})];
  if (role !== 'user' && role !== 'assistant') return [];
  const content = Array.isArray(msg.content) ? msg.content : [{type: 'text', text: msg.content}];
  return content.flatMap((raw, i) => {
    const b = obj(raw), id = (str(rid) ?? '') + ':' + i;
    if (['text', 'input_text', 'output_text'].includes(str(b.type) ?? '') && typeof b.text === 'string')
      return [event(role, b.text, stamp, id)];
    if (b.type === 'tool_use' || b.type === 'toolCall')
      return [event('tool_call', b.input ?? b.arguments ?? {}, stamp, id, {call_id: str(b.id) ?? null, tool: str(b.name) ?? null})];
    if (b.type === 'tool_result') {
      const text = textOf(b.content), is_error = isError(b.is_error);
      return [event('tool_result', text, stamp, id, {call_id: str(b.tool_use_id) ?? null, is_error,
        outcome: claudeOutcome(is_error, text)})];
    }
    return []; // excludes reasoning, private thinking, and non-text attachments
  });
}
const CLAUDE_SYSTEM = ['<system-reminder', '<local-command', '<task-notification', '<agent-message', '<command-'];
const CODEX_SYSTEM = ['<environment_context', '<user_instructions', '<permissions', '<skills_instructions', '<codex_internal_context'];
function parseTextRecord(fmt: Runtime, value: unknown): NativeEvent[] {
  const r = obj(value), stamp = r.timestamp;
  if (fmt === 'claude') {
    // Claude logs a message typed while it works as a queue enqueue; the
    // same message becomes a user record only when the runtime takes it.
    if (r.type === 'queue-operation') {
      if (r.operation !== 'enqueue' || typeof r.content !== 'string') return [];
      return [event('queued', r.content, stamp, null)];
    }
    if (r.isSidechain || r.isMeta || r.promptSource === 'system' || (r.type !== 'user' && r.type !== 'assistant')) return [];
    const m = obj(r.message);
    if (m.role === 'user' && CLAUDE_SYSTEM.some(p => textOf(m.content).startsWith(p))) return [];
    return blocks(m, stamp, r.uuid);
  }
  if (isTreeRuntime(fmt)) {
    if (r.type === 'compaction') return [event('boundary', 'compaction', stamp, r.id)];
    return r.type === 'message' ? blocks(obj(r.message), stamp, r.id) : [];
  }
  if(fmt!=='codex')return extendedRecord(fmt,r);
  const p = obj(r.payload);
  if (r.type === 'response_item') {
    if (p.type === 'message') {
      if (p.role === 'user' && CODEX_SYSTEM.some(s => textOf(p.content).startsWith(s))) return [];
      return blocks(p, stamp, p.id);
    }
    if (p.type === 'function_call' || p.type === 'custom_tool_call')
      return [event('tool_call', p.arguments ?? p.input ?? '', stamp, p.id, {call_id: str(p.call_id) ?? null, tool: str(p.name) ?? null})];
    if (p.type === 'function_call_output' || p.type === 'custom_tool_call_output') {
      const body = String(Array.isArray(p.output) ? textOf(p.output) : p.output ?? '');
      const match = /(?:Process exited with code|Exit code:)\s*(-?\d+)/.exec(body.slice(0, 500));
      return [event('tool_result', body, stamp, p.id, {call_id: str(p.call_id) ?? null,
        is_error: match ? Number(match[1]) !== 0 : null, outcome: codexOutcome(body)})];
    }
  }
  if (r.type === 'event_msg' && p.type === 'task_complete')
    return [event('turn_end', '', stamp, p.turn_id)];
  return [];
}
export function parseRecord(fmt: Runtime,value: unknown):NativeEvent[]{
  const rows=parseTextRecord(fmt,value),r=obj(value),m=obj(r.message),p=obj(r.payload);
  if(fmt==='claude'&&(r.isSidechain||r.isMeta||r.promptSource==='system'||
     (m.role==='user'&&CLAUDE_SYSTEM.some(s=>textOf(m.content).startsWith(s)))))return rows;
  if(fmt==='codex'&&p.role==='user'&&CODEX_SYSTEM.some(s=>textOf(p.content).startsWith(s)))return rows;
  const rid=str(r.uuid??r.id??p.id)??'';
  for(const image of imagesInRecord(fmt,value)){
    rows.push(event('media','[Image: '+image.ref.mime+']',r.timestamp,rid+':media:'+image.ref.index,
      {media:image.ref,call_id:image.call_id}));
  }
  return rows;
}
function inodeOf(st: {dev: bigint; ino: bigint}): string { return st.dev + ':' + st.ino; }
export async function readSlice(f: FileHandle, offset: number, length: number): Promise<Buffer> {
  const buf = Buffer.alloc(length);
  let n = 0;
  while (n < length) {
    const {bytesRead} = await f.read(buf, n, length - n, offset + n);
    if (!bytesRead) break;
    n += bytesRead;
  }
  return buf.subarray(0, n);
}
export async function anchor(f: FileHandle, offset: number): Promise<string> {
  const start = Math.max(0, offset - 4096);
  return createHash('sha256').update(await readSlice(f, start, offset - start)).digest('hex');
}
export function byteSize(events: NativeEvent[]): number {
  return events.reduce((n, e) => n + Buffer.byteLength(JSON.stringify(e)) + 1, 0);
}
function recentWindow(rows: NativeEvent[], limit: number): {rows: NativeEvent[]; truncated: boolean} {
  let start = Math.max(0, rows.length - limit), bytes = 0, i = rows.length;
  while (i > start) {
    const b = byteSize([rows[i - 1]!]);
    if (bytes + b > MAX_PAGE_BYTES) break;
    bytes += b; i--;
  }
  return {rows: rows.slice(i), truncated: i > 0};
}
export function piBranchRecords(data: Buffer, ref: SessionRef): RecordValue[] {
  const entries = new Map<string, RecordValue>();
  let start = 0, header = false, active: string|null|undefined;
  for (;;) {
    const end = data.indexOf(10, start);
    if (end < 0) break; // incomplete append remains unread
    if (end - start > MAX_LINE) throw new HerdrError('limit', 'Pi native record exceeds bounded read');
    let r: RecordValue;
    try { r = obj(JSON.parse(data.subarray(start, end).toString('utf8'))); }
    catch { throw new HerdrError('unresolved', 'Pi branch contains unreadable record'); }
    start = end + 1;
    if (!header) {
      if(ref.format==='omp'&&r.type==='title')continue;
      if (r.type !== 'session' || r.id !== ref.session) throw new HerdrError('changed', 'Pi session header changed');
      header = true;
      continue;
    }
    const id = str(r.id);
    if (id && r.type !== 'session') {
      if (entries.has(id)) throw new HerdrError('ambiguous', 'duplicate Pi entry identity');
      entries.set(id, r);
      if(ref.format==='omp')active=r.activeLeafId===null?null:str(r.activeLeafId)??id;
    }
  }
  if (!header) throw new HerdrError('unresolved', 'Pi session header incomplete');
  let leaf = ref.leaf ?? (ref.format==='omp' ? active??null : null);
  if (ref.format!=='omp'&&!leaf) {
    const parents = new Set([...entries.values()].map(r => str(r.parentId)));
    const tips = [...entries.keys()].filter(id => !parents.has(id));
    if (tips.length > 1) throw new HerdrError('ambiguous', 'Pi has multiple branches without a live leaf reference');
    leaf = tips[0] ?? null;
  }
  const chain: RecordValue[] = [], seen = new Set<string>();
  while (leaf) {
    const r = entries.get(leaf);
    if (!r || seen.has(leaf)) throw new HerdrError('unresolved', 'Pi active branch is incomplete');
    seen.add(leaf); chain.push(r); leaf = str(r.parentId) ?? null;
  }
  return chain.reverse();
}
export function piRows(data: Buffer, ref: SessionRef): NativeEvent[] {
  return piBranchRecords(data,ref).flatMap(r => parseRecord(ref.format, r).map((e,i)=>({...e,event_id:String(r.id)+':'+i})));
}

export function structuredRows(data:Buffer,ref:SessionRef,inode:string):NativeEvent[]{
  return isTreeRuntime(ref.format)?piRows(data,ref):
    ref.format==='grok'||ref.format==='agy'?extendedRows(ref.format,data,inode,parseRecord):[];
}
export async function readEvents(ref: SessionRef, binding: unknown, cursor?: unknown, limit = 80): Promise<EventPage> {
  if (!Number.isInteger(limit) || limit < 1 || limit > MAX_EVENTS) throw new HerdrError('invalid', 'limit must be 1–200');
  const f = await open(ref.path, 'r');
  try {
    const st = await f.stat({bigint: true}), inode = inodeOf(st), size = Number(st.size);
    if (!Number.isSafeInteger(size)) throw new HerdrError('limit', 'native file too large');
    const token = digest(binding), previous = obj(cursor);
    if (structuredRuntime(ref.format)) {
      if (size > MAX_READ) throw new HerdrError('limit', 'structured native session exceeds bounded read; no incomplete projection is inferred');
      const data = await readSlice(f, 0, size);
      if (data.length !== size) throw new HerdrError('changed', 'Pi log changed during read');
      const rows = structuredRows(data, ref,inode), count = int(previous.count);
      const valid = previous.binding === token && previous.inode === inode && count !== undefined &&
        count >= 0 && count <= rows.length && previous.prefix === digest(rows.slice(0, count));
      let start: number, end: number, events: NativeEvent[], truncated = false;
      if (!valid) {
        const recent = recentWindow(rows, limit);
        events = recent.rows; end = rows.length; start = end - events.length; truncated = recent.truncated;
      } else {
        start = count!; end = start; let bytes = 0;
        while (end < rows.length && end - start < limit) {
          const b = byteSize([rows[end]!]);
          if (bytes + b > MAX_PAGE_BYTES) break;
          bytes += b; end++;
        }
        if (end === start && start < rows.length) throw new HerdrError('limit', 'Pi event exceeds page limit');
        events = rows.slice(start, end);
      }
      // Structured projections may be rewritten by branch switches or late records.
      if(!data.equals(await readSlice(f,0,size)))throw new HerdrError('changed','structured native log changed during read');
      return {events, cursor: {binding: token, inode, count: end, prefix: digest(rows.slice(0, end))},
        reset: !valid, history_truncated: truncated, more: end < rows.length};
    }
    const offset = int(previous.offset);
    const valid = previous.binding === token && previous.inode === inode && offset !== undefined &&
      offset >= 0 && offset <= size && previous.anchor === await anchor(f, offset);
    let start = valid ? offset! : Math.max(0, size - MAX_READ);
    const originalStart = start;
    const data = await readSlice(f, start, Math.min(MAX_READ, size - start));
    if (data.length !== Math.min(MAX_READ, size - start)) throw new HerdrError('changed', 'native log changed during read');
    let pos = 0, historyTruncated = !valid && start > 0;
    // Only skip a cut line, not a complete record at an exact byte boundary.
    if (!valid && start > 0 && (await readSlice(f, start - 1, 1))[0] !== 10) {
      const end = data.indexOf(10);
      if (end < 0) throw new HerdrError('limit', 'no complete native record in bounded tail');
      pos = end + 1;
    }
    const events: NativeEvent[] = [], evidence: NativeEvent[] = [];
    let bytes = 0;
    while (pos < data.length) {
      const end = data.indexOf(10, pos);
      if (end < 0) {
        if (data.length - pos > MAX_LINE && !events.length) throw new HerdrError('limit', 'native record exceeds bounded read');
        break;
      }
      if (end - pos > MAX_LINE) {
        if (events.length) break;
        throw new HerdrError('limit', 'native record exceeds bounded read');
      }
      let rows: NativeEvent[];
      try { rows = parseRecord(ref.format, JSON.parse(data.subarray(pos, end).toString('utf8'))); }
      catch { rows = [event('gap', 'unreadable native record', null, String(start + pos))]; }
      rows.forEach((r, i) => { r.event_id = inode + ':' + (start + pos) + ':' + i; });
      const cost = byteSize(rows);
      if (rows.length > MAX_EVENTS || cost > MAX_PAGE_BYTES) throw new HerdrError('limit', 'one native record exceeds event page limit');
      if (valid && events.length && (events.length + rows.length > limit || bytes + cost > MAX_PAGE_BYTES)) break;
      evidence.push(...rows); events.push(...rows); bytes += cost; pos = end + 1;
      if (!valid) {
        while (events.length > limit || bytes > MAX_PAGE_BYTES) {
          bytes -= byteSize([events.shift()!]); historyTruncated = true;
        }
      } else if (events.length >= limit) break;
    }
    const end = originalStart + pos;
    // An append is fine, but do not issue a cursor into rewritten/truncated bytes.
    const after = await f.stat({bigint: true});
    if (inodeOf(after) !== inode || after.size < BigInt(end)) throw new HerdrError('changed', 'native log changed during read');
    if (pos > 0) {
      const tail = data.subarray(Math.max(0, pos - 4096), pos);
      const observed = await readSlice(f, end - tail.length, tail.length);
      if (!tail.equals(observed)) throw new HerdrError('changed', 'native log rewritten during read');
    }
    // A cell link is evidence about the whole session: only read from the
    // beginning and to the end of the file, otherwise an earlier duplicate
    // origin or a later wait could be outside the observed records.
    if (ref.format === 'codex' && start === 0 && data.length === size && pos === data.length &&
        events.some(e => e.kind === 'tool_result' && runningCell(e.text))) {
      if (!data.equals(await readSlice(f, 0, size)))
        throw new HerdrError('changed', 'native cell evidence rewritten during read');
      linkCodexCells(events, evidence);
    }
    return {events, cursor: {binding: token, inode, offset: end, anchor: await anchor(f, end)},
      reset: !valid, history_truncated: historyTruncated, more: end < Number(after.size)};
  } finally { await f.close(); }
}
