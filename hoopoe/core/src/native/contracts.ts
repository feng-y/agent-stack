import type { NativeProcess } from './process.js';

/** Runtime wire contract. A transport write is not proof that the native turn started. */
export type NativeOpen = {
  executable: string;
  args?: readonly string[];
  cwd: string;
  model?: string;
  readOnly?: boolean;
  permissionMode?: 'auto';
  nativeSessionId?: string;
  claudeReceiptDir?: string;
  newClaudeSessionId?: string;
  env?: NodeJS.ProcessEnv;
  /** Called with every process of this Worker known so far, as soon as each one has a pid and before any input. */
  onSpawn?(processes: NativeProcess[]): void;
};
export type NativeTurn = { effort?: string; id: string; text: string; model?: string | null };
export type NativeQuestion = { prompt: string; secret?: boolean; options?: string[]; multi?: boolean };
export type NativeAnswer = { kind: 'allow' | 'deny' | 'input'; text?: string; answers?: string[][] };
/** On `settled`, only the host sets `recovered` (read back later) and `lost` (the native session has no record of the turn). */
export type NativeEvent =
  | { kind: 'session'; sessionId: string; model?: string; permissionMode?: 'auto' }
  | { kind: 'input'; turnId: string; nativeTurnId?: string }
  | { kind: 'text'; turnId: string; text: string }
  | { kind: 'request'; turnId: string; requestId: string; requestKind: 'approval' | 'input'; detail?: string; questions?: NativeQuestion[] }
  | { kind: 'settled'; turnId: string; outcome: 'succeeded' | 'failed' | 'interrupted' | 'unknown'; detail?: string; recovered?: {nativeTurnId:string;text:string}; lost?: true };
export type NativeEmit = (event: NativeEvent) => void;
export type NativeLookup = "succeeded" | "failed" | "interrupted" | "unknown" | {outcome:"succeeded";text:string};
export interface NativeConnection {
  submit(request: NativeTurn): Promise<void>;
  answer(requestId: string, answer: NativeAnswer): Promise<void>;
  interrupt(): Promise<void>;
  close(): Promise<void>;
  isConnected?(): boolean;
  lookup?(turn: { id: string; nativeTurnId: string }): Promise<NativeLookup>;
}
export type NativeOpener = (options: NativeOpen, emit: NativeEmit) => Promise<NativeConnection>;
export type NativeKind = 'claude' | 'codex';
