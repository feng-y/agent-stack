import { useRef, useState, type ReactNode } from 'react';
import { ChevronDown, ChevronLeft, ChevronRight, FileText, Folder, FolderOpen, Plus, Trash2 } from 'lucide-react';
import { Face } from '../../../../bot/web/face.tsx';
import '../../../../bot/web/bots.css';
import { peers, type BotTemplateDto } from '../api/http.ts';
import { definitionOf, draftOf, draftOfFound, EMPTY, lacks, latest, readFolder, slugFor, versionNumber, type Draft } from './bot-files.ts';
import { Confirm } from './Confirm.tsx';
import { useRead } from './useRead.ts';
import { ProjectMemorySettings } from './WorkspaceTemplates.tsx';

type Place = { at: 'list' } | { at: 'default' } | { at: 'bot'; slug: string } | { at: 'project'; name: string } | { at: 'edit'; slug: string | null; from: Draft; back: Place };
const why = (e: unknown) => e instanceof Error ? e.message : '没有收到结果，请刷新后核对。';
const faceOf = (slug: string) => { let n = 7; for (const c of slug) n = (n * 31 + c.charCodeAt(0)) >>> 0; return { c: n % 8, s: (n >>> 3) % 6, e: (n >>> 6) % 4, w: (n >>> 9) % 5, r: (n >>> 12) % 60 / 10 }; };
const DEFAULT_FACE = { c: 4, s: 0, e: 0, w: 3, r: 0 }, OWN_ROLE = '按目标和验收条件工作，做最小的正确改动，跑约定的检查，如实交付证据和缺口。不合入、不发布。';

/** Who does the development work: one place at a time, a list, one Bot, or its files being written. */
export function DevelopmentBots({ machine, projects = [], onRuntimeSettings }: { machine: string; projects?: string[]; onRuntimeSettings: () => void }) {
  const [readBots] = useState(() => (signal: AbortSignal) => peers.botTemplates(machine, signal)), [readOwn] = useState(() => (signal: AbortSignal) => peers.botSettings(machine, '', signal));
  const [readFound] = useState(() => (signal: AbortSignal) => peers.discover(machine, signal));
  const [round, again] = useState(0), bots = useRead(readBots, round), own = useRead(readOwn, round), found = useRead(readFound, 0, 600_000);
  const [place, go] = useState<Place>({ at: 'list' }), [said, say] = useState('');
  const move = (to: Place, text = '') => { say(text); go(to); }, reload = () => again(n => n + 1);
  const list = bots.data?.templates ?? [], bot = place.at === 'bot' ? list.find(b => b.slug === place.slug) : undefined;
  const put = (next: BotTemplateDto) => { bots.setData({ templates: [...list.filter(b => b.slug !== next.slug), next].sort((a, b) => a.slug.localeCompare(b.slug)) }); };
  const edit = (slug: string | null, from: Draft, back: Place) => move({ at: 'edit', slug, from, back });
  const down = bots.down || own.down;

  let page: ReactNode;
  if (place.at === 'edit' && place.slug === 'default') page = <Editor from={place.from} own cancel={() => move(place.back)} save={async draft => {
    const fields = own.data!.fields, soul = draft.soul.trim() === own.data!.defaultSoul.trim() ? '' : draft.soul; // the one it comes with stays its own
    for (const [field, text] of [['soul', soul], ['memory', draft.memory]] as const) if (text.trim() !== (fields[field]?.text ?? '')) await peers.saveBotSetting(machine, '', field, text, fields[field]!.version);
    reload(); move({ at: 'default' }, '已保存，之后新建的任务会用到。');
  }}/>;
  else if (place.at === 'edit') page = <Editor from={place.from} cancel={() => move(place.back)} save={async (draft, publish) => {
    const slug = place.slug ?? slugFor(draft.name, list.map(b => b.slug)), expect = list.find(b => b.slug === slug)?.revision ?? 0;
    const saved = await peers.mutateBotTemplate(machine, { action: 'draft', slug, expect, definition: definitionOf(draft) });
    put(saved);
    if (!publish) return move({ at: 'bot', slug }, '草稿已保存，还没有发布。');
    try { put(await peers.mutateBotTemplate(machine, { action: 'publish', slug, expect: saved.revision })); move({ at: 'bot', slug }, '已发布，新建任务时可以选它。'); }
    catch (e) { move({ at: 'bot', slug }, '草稿已保存，但没有发布：' + why(e)); }
  }}/>;
  else if (place.at === 'default' && own.data) page = <Default data={own.data} back={() => move({ at: 'list' })} edit={() => edit('default', { name: '默认 Bot', soul: own.data!.fields.soul?.text || own.data!.defaultSoul, memory: own.data!.fields.memory?.text ?? '', notes: [] }, place)}/>;
  else if (bot) page = <One key={bot.slug} bot={bot} machine={machine} off={down} back={() => move({ at: 'list' })} edit={(slug, from) => edit(slug, from, place)} put={put} say={say} reload={reload}/>;
  else if (place.at === 'project') page = <><button type="button" className="devbot-back" onClick={() => move({ at: 'list' })}><ChevronLeft size={16} aria-hidden="true"/>全部 Bot</button>
    <header className="devbot-head"><div><h3>{place.name}</h3><p>不管哪个 Bot，做这个项目的任务时都会读。</p></div></header><ProjectMemorySettings machine={machine} channel={place.name}/></>;
  else page = <>
    <p className="devbot-lead">做开发任务的 Agent 按 Bot 的职责和记忆工作。改动只影响之后新建的任务。</p>
    <ul className="devbot-rows">
      <Row face={DEFAULT_FACE} name="默认 Bot" line={own.data ? `没有另选时用它 · ${own.data.fields.soul?.text ? '你写的职责' : '自带的职责'}` : '正在读取…'} disabled={!own.data} open={() => move({ at: 'default' })}/>
      {list.map(b => { const now = latest(b), shown = b.draft ?? now ?? b.versions.at(-1)!; return <Row key={b.slug} face={faceOf(b.slug)} name={shown.name}
        line={[now ? `版本 ${versionNumber(now.id)}` : b.versions.length ? '已停用' : '', b.draft && '草稿没有发布'].filter(Boolean).join(' · ')} open={() => move({ at: 'bot', slug: b.slug })}/>; })}
      <li><button type="button" className="devbot-row devbot-new" disabled={down || !bots.data} onClick={() => edit(null, EMPTY, { at: 'list' })}><span className="devbot-tile"><Plus size={18} aria-hidden="true"/></span><b>新建 Bot</b></button></li>
    </ul>
    {!!found.data?.bots.length && <><h4>从 Orca 导入</h4><ul className="devbot-rows">{found.data.bots.map(b => <li key={b.name}><div className="devbot-row"><Face face={faceOf(b.name)} size={36}/><span><b>{b.name}</b><small>{b.problem || ['职责', b.memory && '记忆', Object.keys(b.notes ?? {}).length && `${Object.keys(b.notes ?? {}).length} 条笔记`].filter(Boolean).join('、')}</small></span>
      <button type="button" className="ct-button" aria-label={`导入 ${b.name}`} disabled={down || !bots.data || !b.soul} onClick={() => edit(null, draftOfFound(b), { at: 'list' })}>导入</button></div></li>)}</ul></>}
    {projects.length > 0 && <><h4>项目记忆</h4><ul className="devbot-rows">{projects.map(name => <li key={name}><button type="button" className="devbot-row" aria-label={`${name} 的项目记忆`} onClick={() => move({ at: 'project', name })}><Folder size={18} aria-hidden="true"/><span><b>{name}</b></span><ChevronRight size={16} aria-hidden="true"/></button></li>)}</ul></>}
    <ul className="devbot-rows"><li><button type="button" className="devbot-row" aria-label="程序与模型" onClick={onRuntimeSettings}><span><b>程序与模型</b><small>开发任务用什么来跑</small></span><ChevronRight size={16} aria-hidden="true"/></button></li></ul>
  </>;
  return <section className="devbots" aria-label="开发 Bot">
    {down && <p role="status">暂时读不了，显示的是上次读到的内容。 <button type="button" className="ct-button" onClick={reload}>重试</button></p>}
    {page}{said && <p className="devbot-said" role="status">{said}</p>}
  </section>;
}

const Row = ({ face, name, line, disabled, open }: { face: Parameters<typeof Face>[0]['face']; name: string; line: string; disabled?: boolean; open: () => void }) =>
  <li><button type="button" className="devbot-row" aria-label={name} disabled={disabled} onClick={open}><Face face={face} size={36}/><span><b>{name}</b><small>{line}</small></span><ChevronRight size={16} aria-hidden="true"/></button></li>;
const Head = ({ face, name, line, back, children }: { face: Parameters<typeof Face>[0]['face']; name: string; line: string; back: () => void; children?: ReactNode }) => <>
  <button type="button" className="devbot-back" onClick={back}><ChevronLeft size={16} aria-hidden="true"/>全部 Bot</button>
  <header className="devbot-head"><Face face={face} size={56}/><div><h3>{name}</h3><p>{line}</p></div><span className="devbot-acts">{children}</span></header></>;

/** The files of one version. Each opens where it stands. */
function Files({ of }: { of: Draft }) {
  const [open, setOpen] = useState<string | null>(null), files = [['SOUL.md', '职责', of.soul], ['MEMORY.md', '记忆', of.memory], ...of.notes.map(n => [`memory/${n.topic}.md`, n.topic, n.text])].filter(f => f[2]!.trim()) as [string, string, string][];
  return <ul className="devbot-rows">{files.map(([path, title, text]) => <li key={path}><button type="button" className="devbot-row" aria-expanded={open === path} onClick={() => setOpen(open === path ? null : path)}>
    <FileText size={18} aria-hidden="true"/><span><b>{title}</b><small>{path}</small></span><ChevronDown size={16} aria-hidden="true"/></button>{open === path && <pre className="devbot-text">{text}</pre>}</li>)}</ul>;
}

function Default({ data, back, edit }: { data: NonNullable<Awaited<ReturnType<typeof peers.botSettings>>>; back: () => void; edit: () => void }) {
  const soul = data.fields.soul?.text ?? '', memory = data.fields.memory?.text ?? '';
  return <><Head face={DEFAULT_FACE} name="默认 Bot" line="没有另选 Bot 的开发任务都由它做。" back={back}><button type="button" className="ct-button devbot-main" onClick={edit}>编辑</button></Head>
    {!soul && <p className="devbot-lead">{OWN_ROLE}</p>}
    <Files of={{ name: '', soul: soul || data.defaultSoul, memory, notes: [] }}/></>;
}

function One({ bot, machine, off, back, edit, put, say, reload }: { bot: BotTemplateDto; machine: string; off: boolean; back: () => void; edit: (slug: string | null, from: Draft) => void; put: (next: BotTemplateDto) => void; say: (text: string) => void; reload: () => void }) {
  const [picked, pick] = useState<string | null>(null), [busy, setBusy] = useState(false), now = latest(bot);
  const version = bot.versions.find(v => v.id === picked) ?? now ?? bot.versions.at(-1), shown = picked ? version! : bot.draft ?? version!;
  const publish = async () => { setBusy(true); say(''); try { put(await peers.mutateBotTemplate(machine, { action: 'publish', slug: bot.slug, expect: bot.revision })); pick(null); say('已发布，新建任务时可以选它。'); } catch (e) { say(why(e)); reload(); } finally { setBusy(false); } };
  const isDraft = shown === bot.draft;
  return <><Head face={faceOf(bot.slug)} name={shown.name} line={isDraft ? '草稿，还没有发布' : `版本 ${versionNumber(version!.id)}${version!.state === 'retired' ? ' · 已停用' : version === now ? ' · 新任务可以选用' : ''}`} back={back}>
      <button type="button" className={'ct-button' + (isDraft ? '' : ' devbot-main')} disabled={off || busy} onClick={() => edit(bot.slug, draftOf(bot.draft ?? shown))}>{bot.draft ? '继续编辑' : '编辑'}</button>
      {isDraft && <button type="button" className="ct-button devbot-main" disabled={off || busy} onClick={() => void publish()}>发布</button>}</Head>
    <Files key={isDraft ? 'draft' : version!.id} of={draftOf(shown)}/>
    {bot.versions.length > 0 && <><h4>版本</h4><ul className="devbot-rows">
      {bot.draft && <li><div className="devbot-row"><button type="button" className="devbot-pick" aria-pressed={isDraft} onClick={() => pick(null)}><b>草稿</b></button></div></li>}
      {[...bot.versions].reverse().map(v => <li key={v.id}><div className="devbot-row"><button type="button" className="devbot-pick" aria-pressed={!isDraft && v === version} onClick={() => pick(v.id)}><b>版本 {versionNumber(v.id)}</b>{v.state === 'retired' && <small>已停用</small>}</button>
        {v.state === 'published' && <Confirm label="停用" ask={`停用后新任务不能再选版本 ${versionNumber(v.id)}，已有任务不受影响。`} disabled={off || busy} act={async () => put(await peers.mutateBotTemplate(machine, { action: 'retire', slug: bot.slug, expect: bot.revision, version: versionNumber(v.id) }))} done={() => say(`版本 ${versionNumber(v.id)} 已停用。`)}/>}</div></li>)}</ul></>}
    <p className="devbot-foot"><button type="button" className="ct-button" disabled={off || busy} onClick={() => edit(null, { ...draftOf(shown), name: shown.name + ' 副本' })}>复制为新 Bot</button></p></>;
}

/** Its files on the left, the one being written on the right. */
function Editor({ from, own, cancel, save }: { from: Draft; /** The default Bot: no name to give, no notes, nothing to publish. */ own?: boolean; cancel: () => void; save: (draft: Draft, publish: boolean) => Promise<void> }) {
  const [draft, set] = useState(from), [file, open] = useState<'soul' | 'memory' | number>('soul'), [busy, setBusy] = useState(false), [error, setError] = useState(''), [leaving, leave] = useState(false), folder = useRef<HTMLInputElement>(null);
  const change = (part: Partial<Draft>) => { set(d => ({ ...d, ...part })); setError(''); }, note = typeof file === 'number' ? draft.notes[file] : undefined;
  const missing = own ? '' : lacks(draft), dirty = JSON.stringify(draft) !== JSON.stringify(from);
  const text = file === 'soul' ? draft.soul : file === 'memory' ? draft.memory : note?.text ?? '';
  const write = (value: string) => change(file === 'soul' ? { soul: value } : file === 'memory' ? { memory: value } : { notes: draft.notes.map((n, i) => i === file ? { ...n, text: value } : n) });
  const send = async (publish: boolean) => { setBusy(true); setError(''); try { await save(draft, publish); } catch (e) { setError(why(e)); setBusy(false); } };
  const tab = (key: typeof file, title: string, path: string) => <button type="button" key={String(key)} aria-current={file === key ? 'true' : undefined} onClick={() => open(key)}><b>{title}</b><small>{path}</small></button>;
  return <form className="devbot-edit" aria-label="编辑 Bot" onSubmit={e => { e.preventDefault(); if (!missing && !busy) void send(true); }}>
    <header>{own ? <h3>默认 Bot</h3> : <input className="devbot-name" aria-label="名字" placeholder="给它起个名字" value={draft.name} maxLength={100} disabled={busy} autoFocus={!draft.name} onChange={e => change({ name: e.target.value })}/>}
      {!own && <><button type="button" className="ct-button" disabled={busy} onClick={() => folder.current?.click()}><FolderOpen size={15} aria-hidden="true"/>载入文件夹</button>
        <input type="file" hidden aria-label="Bot 文件夹" ref={input => { folder.current = input; if (input) input.webkitdirectory = true; }} onChange={async e => { const files = [...e.target.files ?? []]; e.target.value = ''; if (!files.length) return;
          const { draft: read, left } = await readFolder(files); if (!read) return setError('这个文件夹里没有 SOUL.md。'); set(d => ({ ...read, name: d.name || read.name })); open('soul'); setError(left.length ? `没有用到：${left.slice(0, 3).join('、')}${left.length > 3 ? ` 等 ${left.length} 个文件` : ''}` : ''); }}/></>}</header>
    <div className="devbot-files"><nav aria-label="文件">{tab('soul', '职责', 'SOUL.md')}{tab('memory', '记忆', 'MEMORY.md')}{draft.notes.map((n, i) => tab(i, n.topic || '新笔记', `memory/${n.topic || '…'}.md`))}
        {!own && <button type="button" className="devbot-add" disabled={busy} onClick={() => { change({ notes: [...draft.notes, { topic: '', text: '' }] }); open(draft.notes.length); }}><Plus size={14} aria-hidden="true"/>添加笔记</button>}</nav>
      <div>{note && <div className="devbot-topic"><input aria-label="笔记主题" placeholder="主题，例如：表结构" value={note.topic} disabled={busy} autoFocus={!note.topic} onChange={e => change({ notes: draft.notes.map((n, i) => i === file ? { ...n, topic: e.target.value } : n) })}/>
          <button type="button" className="devbot-icon" aria-label="删除这条笔记" title="删除这条笔记" disabled={busy} onClick={() => { change({ notes: draft.notes.filter((_, i) => i !== file) }); open('soul'); }}><Trash2 size={16} aria-hidden="true"/></button></div>}
        <textarea key={String(file)} aria-label={file === 'soul' ? '职责' : file === 'memory' ? '记忆' : '笔记内容'} value={text} disabled={busy} onChange={e => write(e.target.value)}
          placeholder={file === 'soul' ? '它负责什么，怎么做，什么不能做。' : file === 'memory' ? '一行一件事。Agent 开工时会读；长的内容放进笔记，在这里写明什么时候去看。' : '做到这个主题时，Agent 才会读它。'}/></div></div>
    <footer><p role="status">{error || (dirty ? missing : '')}</p>{leaving ? <><span>放弃没保存的改动？</span><button type="button" className="ct-button" onClick={cancel}>放弃</button><button type="button" className="ct-button" onClick={() => leave(false)}>继续编辑</button></>
      : <><button type="button" className="ct-button" disabled={busy} onClick={() => dirty ? leave(true) : cancel()}>取消</button>{!own && <button type="button" className="ct-button" disabled={busy || !!missing} onClick={() => void send(false)}>存草稿</button>}
        <button key="send" /* never the same element as 继续编辑: a click on that one would submit */ type="submit" className="ct-button" disabled={busy || !!missing || (own && !dirty)}>{busy ? '正在保存…' : own ? '保存' : '发布'}</button></>}</footer>
  </form>;
}
