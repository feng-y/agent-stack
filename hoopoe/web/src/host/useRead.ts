import { useEffect, useState } from 'react';
import { errorCode } from '../api/error.ts';
import type { ApiErrorCode } from '../api/types.ts';

// Read-only observation keeps the last snapshot on disconnect. No automatic mutation retry.
export function useRead<T>(load: (signal: AbortSignal) => Promise<T>, refresh = 0, interval = 8000, enabled = true) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<ApiErrorCode | null>(null);
  useEffect(() => {
    if (!enabled) return;
    const ctl = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const value = await load(ctl.signal);
        if (!ctl.signal.aborted) { setData(value); setError(null); }
      } catch (e) {
        if (!ctl.signal.aborted) setError(errorCode(e));
      }
      if (!ctl.signal.aborted) timer = setTimeout(poll, interval);
    }
    void poll();
    return () => { ctl.abort(); clearTimeout(timer); };
  }, [load, refresh, interval, enabled]);
  return { data, setData, down: error !== null, error };
}
