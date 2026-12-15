export interface KeyedRead<T> { key: string; value: T; }

// A response is shown only for the exact artifact version that requested it; a late reply
// from a card the user already switched away from is ignored.
export function readFor<T>(read: KeyedRead<T> | null, key: string): T | null {
  return read && read.key === key ? read.value : null;
}
