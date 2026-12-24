import { useCallback, useEffect, useState } from 'react';

/** Reads now and at an interval. A failed read keeps the last value and says so; nothing is ever sent again for it. */
export function useRead<T>(load: (signal: AbortSignal) => Promise<T>, interval = 15000) {
  const [data, setData] = useState<T>(), [error, setError] = useState<Error | null>(null), [turn, setTurn] = useState(0);
  useEffect(() => {
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const read = async () => {
      try { const value = await load(abort.signal); if (!abort.signal.aborted) { setData(value); setError(null); } }
      catch (e) { if (!abort.signal.aborted) setError(e instanceof Error ? e : new Error(String(e))); }
      if (!abort.signal.aborted) timer = setTimeout(read, interval);
    };
    void read();
    return () => { abort.abort(); clearTimeout(timer); };
  }, [load, interval, turn]);
  return { data, setData, error, again: useCallback(() => setTurn(n => n + 1), []) };
}
