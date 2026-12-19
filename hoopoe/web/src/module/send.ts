import { errorCode } from '../api/error.ts';
import type { ApiErrorCode, ChiefApi, PostMessageInput } from '../api/types.ts';
import type { DraftStore } from './types.ts';

export type SendOutcome =
  | { kind: 'sent'; messageId: string; state: string }
  | { kind: 'unknown'; code: ApiErrorCode; message: string } // pending kept; retry only with the same id
  | { kind: 'conflict'; message: string }
  | { kind: 'rejected'; code: ApiErrorCode; message: string };

// These leave the request's effect unknown or retryable with the same id; everything else is a definite answer.
const KEEP_PENDING = new Set<ApiErrorCode>(['unknown', 'unavailable', 'unauthenticated']);

export function newMessageId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
}

export const draftKey = (profileId: string, recipient: string) => `${profileId}:draft:${recipient}`;
export const pendingKey = (profileId: string, recipient: string) => `${profileId}:pending:${recipient}`;
// The last Chief start that did not reach ready, so a Thread opened later still shows what it waits on.
export const startKey = (profileId: string) => `${profileId}:start:@chief`;

export function readPending(store: DraftStore, key: string): PostMessageInput | null {
  try {
    const value: unknown = JSON.parse(store.get(key) ?? 'null');
    if (value && typeof value === 'object' && 'recipient' in value && 'body' in value && 'messageId' in value
      && value.recipient === '@chief' && typeof value.body === 'string' && typeof value.messageId === 'string'
      && /^[0-9a-f]{32}$/.test(value.messageId)) {
      return { recipient: value.recipient, body: value.body, messageId: value.messageId };
    }
  } catch { /* a corrupt entry is dropped below */ }
  store.remove(key);
  return null;
}

// Persists the exact payload before the first attempt so a lost response is retried with the same id.
export async function deliver(api: Pick<ChiefApi, "postMessage">, store: DraftStore, key: string, pending: PostMessageInput): Promise<SendOutcome> {
  store.set(key, JSON.stringify(pending));
  try {
    const result = await api.postMessage(pending);
    store.remove(key);
    return { kind: 'sent', messageId: result.messageId, state: result.state };
  } catch (error) {
    const code = errorCode(error);
    const message = error instanceof Error ? error.message : String(error);
    if (KEEP_PENDING.has(code)) return { kind: 'unknown', code, message };
    store.remove(key);
    return code === 'conflict' ? { kind: 'conflict', message } : { kind: 'rejected', code, message };
  }
}
