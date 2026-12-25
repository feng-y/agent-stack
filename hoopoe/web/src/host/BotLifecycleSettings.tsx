import { useRef, useState } from 'react';
import { errorCode } from '../api/error.ts';
import { BOT_FILES_BYTES, fitsBot, peers, type BotDefinitionDto, type BotTemplateMutation, type BotTemplateDto } from '../api/http.ts';
import { FoundBots } from './Discovery.tsx';
import { useRead } from './useRead.ts';

type Note = { topic: string; text: string };
type Editor = { name: string; job: string; memory: string; notes: Note[]; slug: string; expect: number; fresh: boolean };
type Version = BotTemplateDto['versions'][number];

function ordinal(id: string) {
  const suffix = id.slice(id.lastIndexOf('@') + 1);
  return /^[1-9]\d*$/.test(suffix) && Number.isSafeInteger(Number(suffix)) ? Number(suffix) : null;
}

const notePath = (topic: string) => `memory/${topic.trim()}.md`;
/** A definition as the form edits it, and back. An empty MEMORY.md or an empty note without a name is no file. */
function opened(source?: BotDefinitionDto): Pick<Editor, 'name' | 'job' | 'memory' | 'notes'> {
  const { 'MEMORY.md': memory = '', ...notes } = source?.files ?? {};
  return { name: source?.name ?? '', job: source?.job ?? '', memory,
    notes: Object.entries(notes).map(([path, text]) => ({ topic: path.slice('memory/'.length, -'.md'.length), text })) };
}
function definitionOf(editor: Editor): BotDefinitionDto {
  const files = Object.fromEntries([
    ...(editor.memory.trim() ? [['MEMORY.md', editor.memory]] : []),
    ...editor.notes.filter(n => n.topic.trim() || n.text.trim()).map(n => [notePath(n.topic), n.text])]);
  return { name: editor.name.trim(), job: editor.job.trim(), ...(Object.keys(files).length ? { files } : {}) };
}
const sameFiles = (a: BotDefinitionDto['files'] = {}, b: BotDefinitionDto['files'] = {}) =>
  Object.keys(a).length === Object.keys(b).length && Object.entries(a).every(([path, text]) => b[path] === text);
/** What still keeps the form from being saved; the Core checks everything again. */
function missing(editor: Editor): string {
  const topics = editor.notes.filter(n => n.topic.trim() || n.text.trim()).map(n => n.topic.trim());
  if (editor.notes.some(n => Boolean(n.topic.trim()) !== Boolean(n.text.trim()))) return '每条笔记都需要主题和内容。';
  if (topics.some(t => /[\\/:]/.test(t) || t.startsWith('.'))) return '笔记主题不能包含 / \\ :，也不能以点开头。';
  if (new Set(topics.map(t => t.toLowerCase())).size !== topics.length) return '两条笔记的主题相同。';
  if (![editor.job, editor.memory, ...editor.notes.map(n => n.text)].every(fitsBot)) return '每个文件最多 128 KB。';
  if (new TextEncoder().encode(JSON.stringify(JSON.stringify(definitionOf(editor)))).length > BOT_FILES_BYTES) return '所有文件加起来最多 500 KB。';
  return '';
}

function BotFiles({ definition }: { definition: BotDefinitionDto }) {
  return <>{Object.entries({ 'SOUL.md': definition.job, ...definition.files }).map(([path, text]) =>
    <div key={path}><b>{path}</b><pre className="peer-bot-text">{text}</pre></div>)}</>;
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
  const lacks = editor ? missing(editor) : '';
  const isDuplicate = Boolean(editor?.fresh && data?.templates.some(t => t.slug === slug));
  const isStale = Boolean(editor && !editor.fresh && record?.revision !== editor.expect);
  const inputValid = /^[a-z][a-z0-9-]{0,31}$/.test(slug) && name.length > 0 && Array.from(name).length <= 100
    && !/[\x00-\x1f\x7f]/.test(name) && Boolean(editor?.job.trim()) && !lacks;

  async function write(request: BotTemplateMutation) {
    if (!writable || pending.current) return;
    pending.current = true; setBusy(true); setFeedback('');
    try {
      const next = await peers.mutateBotTemplate(machine, request);
      const confirmed = next.slug === request.slug && next.revision > request.expect && (
        request.action === 'draft' ? next.draft?.name === request.definition.name && next.draft.job === request.definition.job && sameFiles(next.draft.files, request.definition.files)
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

  const change = (part: Partial<Editor>) => setEditor(current => current && { ...current, ...part });
  const changeNote = (at: number, part: Partial<Note>) => editor && change({ notes: editor.notes.map((n, i) => i === at ? { ...n, ...part } : n) });

  /** A Bot's folder as Orca keeps it. Files that are no part of a Bot here are left out by name. */
  async function openFolder(list: FileList) {
    const parts = { job: '', memory: '', notes: [] as Note[] };
    const left: string[] = [];
    for (const file of list) {
      const path = file.webkitRelativePath.split('/').slice(1).join('/');
      const topic = /^memory\/([^/.][^/]*)\.md$/.exec(path)?.[1];
      if (path !== 'SOUL.md' && path !== 'MEMORY.md' && !topic) {
        if (!path.split('/').some(part => part.startsWith('.'))) left.push(path);
        continue;
      }
      const text = (await file.text()).replace(/^\uFEFF/, '');
      if (path === 'SOUL.md') parts.job = text;
      else if (path === 'MEMORY.md') parts.memory = text;
      else if (topic && text.trim()) parts.notes.push({ topic, text });
    }
    if (!parts.job) { setFeedback('这个文件夹里没有 SOUL.md，没有载入。'); return; }
    change(parts);
    setFeedback(left.length ? `已载入。没有用到：${left.slice(0, 5).join('、')}${left.length > 5 ? ` 等 ${left.length} 个文件` : ''}。` : '已载入。');
  }

  function changeSelection(next: string) {
    setSelected(next); setEditor(undefined); setRetiring(undefined); setFeedback('');
  }

  function fresh(source?: Version) {
    const copy = opened(source);
    setEditor({...copy, slug:'', expect:0, fresh:true, name:source ? source.name+' 副本' : ''});
    setRetiring(undefined); setFeedback('');
  }

  return <section aria-labelledby="bot-versions-title">
    <h4 id="bot-versions-title">Bot 模板与版本</h4>
    <p className="peer-muted">范围：{machine === 'local' ? '本机工作区' : machine} · 开发角色。发布后，新建开发任务时可以选用；不改写已有任务。</p>
    {down ? <p role="status">Bot 版本暂不可读，不能更改。 <button type="button" className="ct-button" onClick={()=>reload(n=>n+1)}>重新读取</button></p>
      : !data && <p role="status">正在读取 Bot 版本…</p>}
    {data && <>
      <label>Bot 模板<select value={selected} disabled={busy || !!editor} onChange={e=>changeSelection(e.target.value)}>
        <option value="">{data.templates.length ? '选择模板' : '还没有自定义模板'}</option>
        {data.templates.map(t=><option key={t.slug} value={t.slug}>{t.draft?.name || t.versions.at(-1)?.name || t.slug} · {t.slug}</option>)}
      </select></label>
      {!editor && <div className="peer-provider-actions">
        <button type="button" className="ct-button" disabled={!writable} onClick={()=>fresh()}>新建 Bot</button>
        {record && <><button type="button" className="ct-button" disabled={!writable} onClick={()=>{
          const base = record.draft ?? record.versions.at(-1);
          setEditor({...opened(base), slug:record.slug, expect:record.revision, fresh:false});
          setRetiring(undefined); setFeedback('');
        }}>{record.draft ? '编辑 Bot 草稿' : '创建新版本草稿'}</button>
        {record.draft && <button type="button" className="ct-button" disabled={!writable}
          onClick={()=>void write({action:'publish', slug:record.slug, expect:record.revision})}>发布 Bot 草稿</button>}</>}
      </div>}
    </>}
    {record && <>
      {record.draft && <details><summary>已保存草稿 · {record.draft.name}</summary><BotFiles definition={record.draft}/></details>}
      {record.versions.length > 0 && <ul aria-label="Bot 版本记录">
        {[...record.versions].reverse().map(version => {
          const number = ordinal(version.id);
          return <li key={version.id}>
            <details><summary>{version.name} · <code>{version.id}</code> · {version.state === 'published' ? '已发布' : '已停用'}</summary>
              <BotFiles definition={version}/>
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
      if (inputValid && !isDuplicate && !isStale) void write({action:'draft', slug, expect:editor.expect, definition:definitionOf(editor)});
    }}>
      <label>模板标识<input required value={editor.slug} readOnly={!editor.fresh} maxLength={32}
        pattern="[a-z][a-z0-9\-]*" disabled={busy} onChange={e=>setEditor({...editor,slug:e.target.value})}/></label>
      <label>Bot 名称<input required value={editor.name} maxLength={100} disabled={busy} onChange={e=>setEditor({...editor,name:e.target.value})}/></label>
      <FoundBots machine={machine} field="soul" disabled={busy} onPick={bot => {
        change({ job: bot.soul, memory: bot.memory, name: editor.name || bot.name,
          notes: Object.entries(bot.notes ?? {}).map(([path, text]) => ({ topic: path.slice('memory/'.length, -'.md'.length), text })) });
        setFeedback(`已载入 ${bot.name}。`);
      }}/>
      <label>载入 Bot 文件夹（SOUL.md、MEMORY.md、memory/）<input type="file" disabled={busy} ref={input => { if (input) input.webkitdirectory = true; }}
        onChange={async e => { const files = e.target.files; if (files?.length) await openFolder(files); e.target.value = ''; }}/></label>
      <label>SOUL.md · 职责<textarea required rows={8} value={editor.job} disabled={busy} onChange={e=>change({job:e.target.value})}/></label>
      <label>MEMORY.md · 记忆索引（可选）<textarea rows={4} value={editor.memory} disabled={busy} onChange={e=>change({memory:e.target.value})}/></label>
      <fieldset className="peer-bot-notes" disabled={busy}><legend>memory/ · 笔记（可选）</legend>
        <p className="peer-muted">Agent 开工时读 SOUL.md 和 MEMORY.md；做到相关主题时才读对应的笔记。</p>
        {editor.notes.map((note, at) => <div key={at} className="peer-bot-note">
          <label>主题<input value={note.topic} onChange={e => changeNote(at, { topic: e.target.value })}/></label>
          <button type="button" className="ct-button" aria-label={`删除笔记 ${note.topic || at + 1}`}
            onClick={() => change({ notes: editor.notes.filter((_, i) => i !== at) })}>删除</button>
          <label>内容<textarea rows={4} value={note.text} onChange={e => changeNote(at, { text: e.target.value })}/></label>
        </div>)}
        <button type="button" className="ct-button" onClick={() => change({ notes: [...editor.notes, { topic: '', text: '' }] })}>添加笔记</button>
      </fieldset>
      <p className="peer-muted">标识以小写字母开头，可含数字和短横线；SOUL.md 不能为空。</p>
      {lacks && <p role="status">{lacks}</p>}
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
