import { useState } from 'react';

/** A removal: says what will and will not go, and only then does it. */
export function Confirm({ label, ask, disabled, act, done }: { label: string; ask: string; disabled?: boolean; act: () => Promise<unknown>; done: () => void }) {
  const [open, setOpen] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const run = async () => {
    setBusy(true); setError('');
    try { await act(); setOpen(false); done(); } catch (e) { setError(e instanceof Error ? e.message : '没有收到结果，请刷新后核对。'); } finally { setBusy(false); }
  };
  if (!open) return <button type="button" className="ct-button peer-quiet" disabled={disabled} onClick={() => { setError(''); setOpen(true); }}>{label}</button>;
  return <span className="peer-confirm" role="group" aria-label={label}><span>{ask}</span><button type="button" className="ct-button" disabled={busy || disabled} onClick={() => void run()}>确认{label}</button>
    <button type="button" className="ct-button" disabled={busy} onClick={() => setOpen(false)}>不了</button>{error && <span role="alert">{error}</span>}</span>;
}
