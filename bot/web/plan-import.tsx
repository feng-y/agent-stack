import { useEffect, useRef, useState } from 'react';
import { reason } from '../../ui/host.ts';
import type { BotsApi } from './api.ts';

function messages(body: string) {
  // Template contents stay inert. Only text ever leaves this document.
  const template = document.implementation.createHTMLDocument('').createElement('template');
  template.innerHTML = body;
  const root = template.content;
  root.querySelectorAll('script,style,svg,iframe,form,noscript,header,footer,button,[hidden],[aria-hidden=true],[data-role=divider]').forEach(el => el.remove());
  root.querySelectorAll('br,p,div,li,pre,blockquote,h1,h2,h3,tr').forEach(el => el.after('\n'));
  const selector = 'article[data-role],[data-message-author-role]';
  return Array.from(root.querySelectorAll(selector))
    .filter(el => !el.querySelector(selector))
    .map(el => (el.textContent ?? '').trim()).filter(Boolean);
}

export function PlanImport({ api, draft, close }: { api: BotsApi; draft: string; close: (next?: string) => void }) {
  const dialog = useRef<HTMLDialogElement>(null), file = useRef<HTMLInputElement>(null), pending = useRef<AbortController | null>(null);
  const [url, setUrl] = useState(''), [busy, setBusy] = useState(false), [error, fail] = useState('');
  const [items, show] = useState<string[]>([]), [selected, select] = useState<boolean[]>([]);
  useEffect(() => {
    dialog.current?.showModal();
    return () => pending.current?.abort();
  }, []);
  function add(content: string) {
    const next = [draft, content].filter(Boolean).join('\n\n');
    if (new TextEncoder().encode(next).length > 60000) return fail('合并后超过 60000 字节，请减少选中的内容或缩短草稿。');
    close(next);
  }
  async function read(doc?: File) {
    const request = pending.current = new AbortController();
    setBusy(true); fail(''); show([]); select([]);
    try {
      if (doc && doc.size > 3 << 20) throw Error('文件超过 3 MiB，请导出需要的消息。');
      const { body, html } = doc
        ? { body: new TextDecoder('utf-8', { fatal: true }).decode(await doc.arrayBuffer()), html: /\.html?$/i.test(doc.name) }
        : await api.readPlan(url.trim(), request.signal);
      if (request.signal.aborted) return;
      if (!body.trim() || body.includes('\0')) throw Error('请选择非空的 UTF-8 文件。');
      if (doc && !html) return add(body);
      const parts = html ? messages(body) : [body];
      if (!parts.length) throw Error('没有找到对话正文。若页面需要登录，请导出对话文件或粘贴正文。');
      show(parts);
    } catch (e) { if (!request.signal.aborted) fail(e instanceof TypeError ? '无法读取，请检查文件编码或链接。' : reason(e)); }
    finally { if (!request.signal.aborted) setBusy(false); }
  }
  return <dialog ref={dialog} className="bot-import" aria-label="导入方案" onCancel={() => close()}>
    <h3>导入方案</h3>
    <p>当前机器只读取公开链接。需要登录时，请选择导出的文件。</p>
    <div><input type="url" aria-label="分享链接" placeholder="https://" disabled={busy} value={url}
      onChange={e => { setUrl(e.target.value); show([]); fail(''); }}
      onKeyDown={e => { if (e.key === 'Enter' && url.trim() && !busy) void read(); }}/>
      <button className="bot-btn" disabled={busy || !url.trim()} onClick={() => void read()}>{busy ? '读取中…' : '读取'}</button></div>
    <input hidden aria-label="选择方案文件" ref={file} type="file" accept=".md,.txt,.html,.htm" onChange={e => {
      const doc = e.target.files?.[0]; e.target.value = ''; if (doc) void read(doc);
    }}/>
    <div><button className="bot-btn" disabled={busy} onClick={() => file.current?.click()}>选择文件</button><small>Markdown、TXT 或 HTML</small></div>
    {!!items.length && <section aria-label="选择要加入草稿的内容">{items.map((text, i) =>
      <label key={i}><input type="checkbox" checked={!!selected[i]} onChange={e => { const next = [...selected]; next[i] = e.target.checked; select(next); fail(''); }}/>{text}</label>)}</section>}
    {error && <p role="alert">{error}</p>}
    <div><button className="bot-btn" onClick={() => close()}>取消</button>
      <button className="bot-btn bot-main" disabled={!selected.some(Boolean) || !items.length} onClick={() => add(items.filter((_, i) => selected[i]).join('\n\n'))}>加入草稿</button></div>
  </dialog>;
}
