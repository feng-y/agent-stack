import { createHash } from 'node:crypto';

export const PROTOCOL = 1;
export const MAX_READ = 8 * 1024 * 1024;
export const MAX_LINE = 1024 * 1024;
export const MAX_BODY = 4000;
export const MAX_EVENTS = 200;
export type RecordValue = Record<string, unknown>;
export type Runtime = 'claude' | 'codex' | 'pi' | 'omp' | 'grok' | 'cursor' | 'agy';
export const isTreeRuntime = (r: Runtime): boolean => r==='pi'||r==='omp';
export const structuredRuntime = (r:Runtime):boolean => isTreeRuntime(r)||r==='grok'||r==='agy';
export class HerdrError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.name = 'HerdrError';
    this.code = code;
  }
}
export function obj(value: unknown): RecordValue {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value as RecordValue : {};
}
export function str(value: unknown): string | undefined {
  return typeof value === 'string' ? value : undefined;
}
export function arr(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}
export function int(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isSafeInteger(value) ? value : undefined;
}
export function canonical(value: unknown): string {
  if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']';
  if (value !== null && typeof value === 'object') {
    const row = obj(value);
    return '{' + Object.keys(row).filter(k => row[k] !== undefined).sort()
      .map(k => JSON.stringify(k) + ':' + canonical(row[k])).join(',') + '}';
  }
  return JSON.stringify(value) ?? 'null';
}
export function digest(value: unknown): string {
  return createHash('sha256').update(canonical(value)).digest('hex');
}
/** Native input digest is based on the complete normalized input, before
 * display truncation. Strip only a complete HC envelope, never a substring. */
export function inputDigest(text:string):string{
  let value=text.replace(/\r\n/g,'\n').trim();
  // Claude Code wraps multiline typed input in a paste envelope. Only the
  // complete pair with the same id is removed; the inner HC envelope follows.
  const pasted=/^<pasted_content id="([a-z0-9]+)">\n([\s\S]*?)\n<\/pasted_content id="\1">$/.exec(value);
  if(pasted)value=pasted[2]!.trim();
  const wrapper=/^<hc(?:\s[^>]*)?>\s*([\s\S]*?)\s*<\/hc>$/.exec(value);
  if(wrapper)value=wrapper[1]!.trim();
  return digest(value);
}
export const ADDRESS = /^(?:[A-Za-z0-9][A-Za-z0-9_.-]*\/)?t[0-9a-z]+$/;
export const UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
export function address(value: string): string {
  if (typeof value !== 'string' || !ADDRESS.test(value)) throw new HerdrError('invalid', 'expected HC terminal address, optionally machine/t…');
  return value;
}
export interface Identity {
  address: string; core: string; created_ms: number; pid: number; foreground_pid: number; app: string;
}
/** HC's reported reason, not a diagnosis or authority to respond. */
export interface BlockerInfo {
  kind: 'question' | 'permission' | 'authentication' | 'workspace_trust' | 'runtime_error' | 'unknown';
  native_kind: string | null;
  message: string | null;
  source: 'hc_status';
  turn: number | null;
  status_ms: number | null;
}
export interface AgentInfo {
  address: string; app: string | null; status: string | null; turn: number | null;
  status_ms: number | null; name: string | null; title: string | null; cwd: string | null; managed: boolean;
  blocker?: BlockerInfo;
}
export interface SessionRef {
  format: Runtime; session: string; path: string;
  source: 'claude_registry' | 'open_file' | 'pid_bound_label' | 'pi_live_ref' | 'codex_rollout_start' | 'grok_active_registry' | 'agy_presence' | 'omp_session_start';
  leaf?: string | null;
}
export interface MediaRef { index: number; sha256: string; mime: 'image/png'|'image/jpeg'|'image/gif'|'image/webp'; bytes: number }
/** What a tool result proves about the bound call. `unknown` means a result
 * exists but the runtime did not record enough to classify it. */
export type ToolOutcome = 'ran' | 'rejected' | 'aborted' | 'unknown';
export interface NativeEvent {
  kind: 'user' | 'queued' | 'assistant' | 'tool_call' | 'tool_result' | 'boundary' | 'turn_end' | 'gap' | 'media';
  text: string; timestamp: string | null; native_id: string; truncated: boolean;
  event_id?: string; call_id?: string | null; tool?: string | null; is_error?: boolean | null;
  outcome?: ToolOutcome; media?: MediaRef; input_sha256?: string;
}
export type Cursor =
  | {binding: string; inode: string; offset: number; anchor: string}
  | {binding: string; inode: string; count: number; prefix: string};
export interface EventPage {
  events: NativeEvent[]; cursor: Cursor; reset: boolean; history_truncated: boolean; more: boolean;
}
export interface Observation {
  tool_calls: number; tool_results: number; observed_errors: NativeEvent[];
  observed_edit_paths: string[]; test_commands: {command: string; state: string; call_id: string | null}[];
  question_candidates: NativeEvent[]; resources: string[]; artifact_mentions: string[];
  last_reply: NativeEvent | null; scope: 'returned_event_window'; verification: 'not_a_verdict';
}
export interface Pending {
  state: 'waiting' | 'unknown'; screen: string | null; truncated?: boolean; question_candidates?: NativeEvent[];
}
export type Snapshot =
  | ({agent: AgentInfo; identity: Identity; native: {state: 'resolved'; session: string; source: SessionRef['source']; binding: string}; observation: Observation; pending: Pending} & EventPage)
  | {agent: AgentInfo; identity: Identity; native: {state: 'unresolved' | 'ambiguous' | 'unsupported'; reason: string}; events: NativeEvent[]; observation: null; pending: Pending};

// The resolved page carries its own cursor; the discriminant is nested under
// native, so callers need a guard to reach it.
export type ResolvedSnapshot = Extract<Snapshot, {native: {state: 'resolved'}}>;
export function isResolved(snapshot: Snapshot): snapshot is ResolvedSnapshot {
  return snapshot.native.state === 'resolved';
}
