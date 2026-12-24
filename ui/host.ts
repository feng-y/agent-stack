/** What an application page asks of the product around it. Hoopoe and Rook each bring their own. */

/** One request to the application's own routes. Without `body` it reads. It throws an Error whose message is for the person. */
export type Call = <T>(path: string, body?: object, signal?: AbortSignal) => Promise<T>;
/** Small conveniences kept in this browser. Losing them must not lose work. */
export type Keep = { get(key: string): string | null; set(key: string, value: string): void };
/** A program the machine can run, and its models. */
export type RuntimeOption = { id: string; agent: string; name: string; ready: boolean; models: { id: string; label: string }[] };

export const reason = (error: unknown) => error instanceof Error ? error.message : '没有收到回执，请重新读取。';
/** An id for one request, so that sending it again is the same request. */
export const newKey = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('');
/** A click that the page handles itself; a click that opens a new tab stays the browser's. */
export const plainClick = (act: () => void) => (event: { metaKey: boolean; ctrlKey: boolean; shiftKey: boolean; preventDefault(): void }) => {
  if (event.metaKey || event.ctrlKey || event.shiftKey) return;
  event.preventDefault(); act();
};
