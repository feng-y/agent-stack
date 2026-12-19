import { useRef, useState } from 'react';
import { errorCode } from '../api/error.ts';
import { peers, type BotTemplateMutation, type BotTemplateDto } from '../api/http.ts';
import { useRead } from './useRead.ts';

type Editor = NonNullable<BotTemplateDto['draft']> & { slug: string; expect: number; fresh: boolean };
type Version = BotTemplateDto['versions'][number];

function ordinal(id: string) {
  const suffix = id.slice(id.lastIndexOf('@') + 1);
  return /^[1-9]\d*$/.test(suffix) && Number.isSafeInteger(Number(suffix)) ? Number(suffix) : null;
}

export function BotLifecycleSettings({ machine }: {machine: string}) {
  const [load] = useState(() => (signal: AbortSignal) => peers.botTemplates(machine, signal));
  const [refresh, reload] = useState(0);
  const {data, down, setData} = useRead(load, refresh);
  const [editor, setEditor] = useState<Editor>();
  const [selected, setSelected] = useState('');
  const [retiring, setRetiring] = useState<{id:string; slug:string; revision:number}>();
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const [feedback, setFeedback] = useState('');
  const record = data?.templates.find(t => t.slug === selected);
  const writable = Boolean(data && !down && !busy);
  const slug = editor?.slug.trim() ?? '';
  const name = editor?.name.trim() ?? '';
  const job = editor?.job.trim() ?? '';
  const isDuplicate = Boolean(editor?.fresh && data?.templates.some(t => t.slug === slug));
  const isStale = Boolean(editor && !editor.fresh && record?.revision !== editor.expect);
  const inputValid = /^[a-z][a-z0-9-]{0,31}$/.test(slug) && name.length > 0 && Array.from(name).length <= 100
    && !/[\x00-\x1f\x7f]/.test(name) && job.length > 0 && new TextEncoder().encode(job).length <= 4096;

  async function write(request: BotTemplateMutation) {
    if (!writable || pending.current) return;
    pending.current = true; setBusy(true); setFeedback('');
    try {
      const next = await peers.mutateBotTemplate(machine, request);
      const confirmed = next.slug === request.slug && next.revision > request.expect && (
        request.action === 'draft' ? next.draft?.name === request.definition.name && next.draft.job === request.definition.job
          : request.action === 'publish' ? next.draft === null && next.versions.some(v => v.state === 'published' &&
              !record?.versions.some(prior => prior.id === v.id))
            : next.versions.some(v => ordinal(v.id) === request.version && v.state === 'retired'));
      if (!confirmed) throw Error('未收到匹配的回执，请读取当前状态。');
      setData(previous => ({templates: [...(previous?.templates ?? []).filter(t => t.slug !== next.slug), next]
        .sort((a,b) => a.slug.localeCompare(b.slug))}));
      setSelected(next.slug);
      if (request.action === 'draft') setEditor(undefined);
      setRetiring(undefined);
      setFeedback(request.action === 'draft' ? '草稿已保存并通过 Core 校验，可发布。'
        : request.action === 'publish' ? '版本已发布，可在支持的任务中选用。'
          : '版本已停用，既有任务及记录保持不变。');
    } catch(error) {
      const code = errorCode(error);
      setFeedback(code === 'conflict' ? '版本已更新，请核对最新记录后重试。'
        : code === 'unknown' ? '未确认操作结果。已重新读取，不会自动重试。'
          : error instanceof Error ? error.message : '操作未确认，请读取当前状态。');
      if (code === 'conflict') setRetiring(undefined);
    } finally { pending.current = false; setBusy(false); reload(n => n + 1); }
  }

  function changeSelection(next: string) {
    setSelected(next); setEditor(undefined); setRetiring(undefined); setFeedback('');
  }

  function fresh(source?: Version) {
    setEditor({slug:'', expect:0, fresh:true, name:source ? source.name+' 副本' : '', job:source?.job ?? ''});
    setRetiring(undefined); setFeedback('');
  }

  return <section aria-labelledby="bot-versions-title">
    <h4 id="bot-versions-title">Bot 模板与版本</h4>
    <p className="peer-muted">范围：{machine === 'local' ? '本机工作区' : machine} · 开发角色。已发布版本可在 Rook 交付 Pipeline 的开发任务中选择；不改写已有任务。</p>
    {down ? <p role="status">Bot 版本暂不可读，不能更改。 <button type="button" className="ct-button" onClick={()=>reload(n=>n+1)}>重新读取</button></p>
      : !data && <p role="status">正在读取 Bot 版本…</p>}
    {data && <>
      <label>Bot 模板<select value={selected} disabled={busy || !!editor} onChange={e=>changeSelection(e.target.value)}>
        <option value="">{data.templates.length ? '选择模板' : '还没有自定义模板'}</option>
        {data.templates.map(t=><option key={t.slug} value={t.slug}>{t.draft?.name || t.versions.at(-1)?.name || t.slug} · {t.slug}</option>)}
      </select></label>
      <button type="button" className="ct-button" disabled={!writable || !!editor} onClick={()=>fresh()}>新建 Bot</button>
    </>}
    {record && <>
      {!editor && <div className="peer-provider-actions">
        <button type="button" className="ct-button" disabled={!writable} onClick={()=>{
          const base = record.draft ?? record.versions.at(-1);
          setEditor({slug:record.slug, expect:record.revision, fresh:false, name:base?.name ?? '', job:base?.job ?? ''});
          setRetiring(undefined); setFeedback('');
        }}>{record.draft ? '编辑 Bot 草稿' : '创建新版本草稿'}</button>
        {record.draft && <button type="button" className="ct-button" disabled={!writable}
          onClick={()=>void write({action:'publish', slug:record.slug, expect:record.revision})}>发布 Bot 草稿</button>}
      </div>}
      {record.draft && <details><summary>已保存草稿 · {record.draft.name}</summary><pre className="peer-bot-text">{record.draft.job}</pre></details>}
      {record.versions.length > 0 && <ul aria-label="Bot 版本记录">
        {[...record.versions].reverse().map(version => {
          const number = ordinal(version.id);
          return <li key={version.id}>
            <details><summary>{version.name} · <code>{version.id}</code> · {version.state === 'published' ? '已发布' : '已停用'}</summary>
              <pre className="peer-bot-text">{version.job}</pre>
              <div className="peer-provider-actions">
                <button type="button" className="ct-button" disabled={!writable || !!editor} onClick={()=>fresh(version)}>复制为新 Bot</button>
                {version.state === 'published' && number !== null && (retiring?.id === version.id ?
                  <><button type="button" className="ct-button" disabled={!writable || !!editor || retiring.revision !== record.revision}
                    onClick={()=>void write({action:'retire', slug:retiring.slug, expect:retiring.revision, version:number})}>确认停用版本</button>
                    <button type="button" className="ct-button" disabled={busy} onClick={()=>setRetiring(undefined)}>取消停用</button>
                    {retiring.revision !== record.revision && <span role="status">记录已更新，请取消并重新检查。</span>}</>
                  : <button type="button" className="ct-button" disabled={!writable || !!editor}
                    onClick={()=>setRetiring({id:version.id,slug:record.slug,revision:record.revision})}>停用版本…</button>)}
              </div>
            </details>
          </li>;
        })}
      </ul>}
    </>}
    {editor && <form aria-label="Bot 草稿" onSubmit={e=>{
      e.preventDefault();
      if (inputValid && !isDuplicate && !isStale) void write({action:'draft', slug, expect:editor.expect, definition:{name, job}});
    }}>
      <label>模板标识<input required value={editor.slug} readOnly={!editor.fresh} maxLength={32}
        pattern="[a-z][a-z0-9\-]*" disabled={busy} onChange={e=>setEditor({...editor,slug:e.target.value})}/></label>
      <label>Bot 名称<input required value={editor.name} maxLength={100} disabled={busy} onChange={e=>setEditor({...editor,name:e.target.value})}/></label>
      <label>开发职责<textarea required rows={5} value={editor.job} disabled={busy} onChange={e=>setEditor({...editor,job:e.target.value})}/></label>
      <p className="peer-muted">标识以小写字母开头，可含数字和短横线；职责不能为空，最多 4096 字节。</p>
      {isDuplicate && <p role="status">该模板标识已存在。</p>}
      {isStale && <p role="status">草稿已有其他更新，请保留需要的文字，取消后查看最新草稿。</p>}
      <div className="peer-provider-actions">
        <button type="submit" className="ct-button" disabled={!writable || !inputValid || isDuplicate || isStale}>校验并保存 Bot 草稿</button>
        <button type="button" className="ct-button" disabled={busy} onClick={()=>setEditor(undefined)}>取消编辑</button>
      </div>
    </form>}
    {feedback && <p role="status">{feedback}</p>}
  </section>;
}
