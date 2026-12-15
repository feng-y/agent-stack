import { errorCode } from '../api/error.ts';

export const HIDDEN_SLOWDOWN = 4;
export const MAX_BACKOFF_MS = 60_000;

export interface PollerOptions<T> {
  load(signal: AbortSignal): Promise<T>;
  intervalMs: number;
  doc: Document | undefined; // the document the module lives in, for visibility
  onData(data: T): void;
  onError(error: unknown): void;
}

export interface Poller {
  stop(): void;
  refresh(): void;
}

// One read in flight at a time. stop() aborts it and drops its late result; the caller starts a new
// poller when the query changes. Failures back off exponentially; a 401 stops polling for good.
export function startPoller<T>({ load, intervalMs, doc, onData, onError }: PollerOptions<T>): Poller {
  let stopped = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let controller: AbortController | undefined;
  let failures = 0;
  let again = false;
  const hidden = () => doc?.visibilityState === 'hidden';

  function schedule() {
    const base = hidden() ? intervalMs * HIDDEN_SLOWDOWN : intervalMs;
    timer = setTimeout(tick, Math.min(base * 2 ** failures, MAX_BACKOFF_MS));
  }

  async function tick() {
    timer = undefined;
    const current = new AbortController();
    controller = current;
    try {
      const data = await load(current.signal);
      if (current.signal.aborted) return;
      failures = 0;
      onData(data);
    } catch (error) {
      if (current.signal.aborted) return;
      failures++;
      onError(error);
      if (errorCode(error) === 'unauthenticated') return;
    } finally {
      if (controller === current) controller = undefined;
    }
    if (stopped) return;
    if (again) {
      again = false;
      void tick();
    } else schedule();
  }

  function onVisibility() {
    if (!hidden() && timer !== undefined && failures === 0) {
      clearTimeout(timer);
      void tick();
    }
  }

  doc?.addEventListener('visibilitychange', onVisibility);
  void tick();
  return {
    stop() {
      stopped = true;
      clearTimeout(timer);
      controller?.abort();
      doc?.removeEventListener('visibilitychange', onVisibility);
    },
    refresh() {
      if (stopped) return;
      if (controller) again = true;
      else {
        clearTimeout(timer);
        void tick();
      }
    },
  };
}
