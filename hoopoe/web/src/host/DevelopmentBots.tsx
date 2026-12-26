import type { DraftStore } from '../module/index.ts';
import { workStatusText } from '../components/coreText.ts';
import { PeerComposer } from './PeerView.tsx';
import { useMemo, useRef, useState, type ReactNode } from 'react';
import { ChevronDown, FileText, FolderOpen, Plus, Trash2 } from 'lucide-react';
import { BotsPage, type BotsHost, type HostBot } from '../../../../bot/web/bots-page.tsx';
import { Face } from '../../../../bot/web/face.tsx';
import { peers, type BotSettingsDto, type BotTemplateDto } from '../api/http.ts';
import { definitionOf, draftOf, draftOfFound, EMPTY, lacks, latest, readFolder, slugFor, versionNumber, type Draft } from './bot-files.ts';
import { Confirm } from './Confirm.tsx';
import { useRead } from './useRead.ts';

const why = (e: unknown) => e instanceof Error ? e.message : '没有收到结果，请刷新后核对。';
const faceOf = (slug: string) => { let n = 7; for (const c of slug) n = (n * 31 + c.charCodeAt(0)) >>> 0; return { c: n % 8, s: (n >>> 3) % 6, e: (n >>> 6) % 4, w: (n >>> 9) % 5, r: (n >>> 12) % 60 / 10 }; };
/** A Bot of the Tasks beside the ones a person talks to; its id cannot meet one of theirs. */
const OWN = 'development', idOf = (slug: string) => 'own-' + slug /* the id the Bots process gives it too, so both are one Bot */, LOAD = 'load';
const OWN_ROLE = '按目标和验收条件工作，做最小的正确改动，跑约定的检查，如实交付证据和缺口。不合入、不发布。';

/** The Bots page of a workspace. Every Bot stands on its own in the one list: those a person talks to, and those that do the work of a Task. */
export function HoopoeBots({ machine, host, selected, onSelect, store }: { store: DraftStore; machine: string; host: BotsHost; selected: string | null; onSelect: (id: string | null) => void }) {
  const [readBots] = useState(() => (signal: AbortSignal) => peers.botTemplates(machine, signal)), [readOwn] = useState(() => (signal: AbortSignal) => peers.botSettings(machine, '', signal));
  const [round, again] = useState(0), bots = useRead(readBots, round), own = useRead(readOwn, round), down = bots.down || own.down, [said, setSaid] = useState<{ id: string; text: string }>();
  const list = bots.data?.templates ?? [], reload = () => again(n => n + 1), say = (id: string, text: string) => setSaid({ id, text });
  const put = (next: BotTemplateDto) => bots.setData(now => ({ templates: [...(now?.templates ?? []).filter(b => b.slug !== next.slug), next].sort((a, b) => a.slug.localeCompare(b.slug)) }));
  /** Saves as a draft, and publishes when asked. Says what became of it on the page of that Bot. */
  const save = async (slug: string, draft: Draft, publish: boolean) => {
    const saved = await peers.mutateBotTemplate(machine, { action: 'draft', slug, expect: list.find(b => b.slug === slug)?.revision ?? 0, definition: definitionOf(draft) });
    put(saved);
    if (!publish) return say(idOf(slug), '草稿已保存，还没有发布。');
    try { put(await peers.mutateBotTemplate(machine, { action: 'publish', slug, expect: saved.revision })); say(idOf(slug), '已发布，新建任务时可以选它。'); }
    catch (e) { say(idOf(slug), '草稿已保存，但没有发布：' + why(e)); }
  };
  const create = async (draft: Draft, publish: boolean) => { const slug = slugFor(draft.name, list.map(b => b.slug)); await save(slug, draft, publish); onSelect(idOf(slug)); };
  const page = (id: string, content: ReactNode) => <div data-chief-time="" className="ct-root peer-root peer-v3 peer-apple hosted-settings"><div className="peer-settings-v4"><section className="devbots">
    {down && <p role="status">暂时读不了，显示的是上次读到的内容。 <button type="button" className="ct-button" onClick={reload}>重试</button></p>}{said?.id === id && <p className="devbot-said" role="status">{said.text}</p>}{content}</section></div></div>;
  const extra: HostBot[] = [
    { id: OWN, name: '开发 Bot', job: '写代码。任务没有另选 Bot 时由它做', face: { c: 4, s: 0, e: 0, w: 3, r: 0 }, page: page(OWN, own.data ? <Default machine={machine} data={own.data} off={down} saved={() => { reload(); say(OWN, '已保存，之后新建的任务会用到。'); }}/> : <p role="status">正在读取…</p>) },
    ...list.map(bot => { const now = latest(bot), shown = bot.draft ?? now ?? bot.versions.at(-1)!, id = idOf(bot.slug);
      return { id, name: shown.name, face: faceOf(bot.slug), job: now ? `做任务 · 版本 ${versionNumber(now.id)}${bot.draft ? '，有新草稿' : ''}` : bot.versions.length ? '已停用' : '草稿，还没有发布',
        page: page(id, <One key={id} bot={bot} machine={machine} off={down} put={put} say={text => say(id, text)} reload={reload} save={(draft, publish) => save(bot.slug, draft, publish)} copy={create}/>) }; }),
    { id: LOAD, name: '载入 Bot', job: '从文件夹、Orca，或者自己写', face: faceOf(LOAD), unlisted: true, page: page(LOAD, <Load machine={machine} off={down || !bots.data} create={create} leave={() => onSelect(null)}/>) },
  ];
  const foot = useMemo(() => <button type="button" className="bot-load" aria-current={selected === LOAD ? 'page' : undefined} onClick={() => onSelect(LOAD)}><FolderOpen size={16} aria-hidden="true"/>载入已有的 Bot</button>, [selected]); // eslint-disable-line react-hooks/exhaustive-deps
  const [readTasks] = useState(() => (signal: AbortSignal) => peers.goals(machine, signal));
  const tasks = useRead(readTasks, round, 8000);
  const taskView: BotsHost['taskView'] = (thread, channel, title) => {
    const task = tasks.data?.find(t => t.thread === thread);
    const source = 'bot:' + (selected ?? 'chief') + ':' + thread.replace(/^task-/, '');
    const available = task && !task.unavailable && task.channel === channel && task.source === source && !tasks.down;
    const url = './?' + new URLSearchParams({ machine, channel, thread });
    return <section className="bot-plan" aria-label={title}>
      <div className="bot-plan-head"><span><b>{title}</b><small>{channel} · {!available ? '任务状态待核对' :
        task.counts.asks || task.goalsForUser ? '待你处理' : workStatusText(task.workStatus)}</small></span></div>
      {available && task.decision.firstQuestion && <p className="bot-follow">{task.decision.firstQuestion}</p>}
      <div className="bot-opts bot-follow"><a className="bot-btn bot-main" href={url}>打开任务</a></div>
      {available && !task.ended && task.workStatus !== 'completed' &&
        <FollowTask machine={machine} thread={thread} store={store} source={source}/>}
    </section>;
  };
  return <BotsPage host={{ ...host, taskView }} extra={extra} foot={foot} selected={selected} onSelect={onSelect}/>;
}

/** A new Bot from files: a folder, one that Orca keeps on the machine, or written here. */
function Load({ machine, off, create, leave }: { machine: string; off: boolean; create: (draft: Draft, publish: boolean) => Promise<void>; leave: () => void }) {
  const [readFound] = useState(() => (signal: AbortSignal) => peers.discover(machine, signal)), found = useRead(readFound, 0, 600_000), [from, open] = useState<Draft>(EMPTY);
  return <>{from === EMPTY && !!found.data?.bots.length && <><h4>这台机器上的 Orca Bot</h4><ul className="devbot-rows">{found.data.bots.map(b => <li key={b.name}><div className="devbot-row"><Face face={faceOf(b.name)} size={36}/><span><b>{b.name}</b><small>{b.problem || ['职责', b.memory && '记忆', Object.keys(b.notes ?? {}).length && `${Object.keys(b.notes ?? {}).length} 条笔记`].filter(Boolean).join('、')}</small></span>
      <button type="button" className="ct-button" aria-label={`载入 ${b.name}`} disabled={off || !b.soul} onClick={() => open(draftOfFound(b))}>载入</button></div></li>)}</ul></>}
    <Editor key={from.name} from={from} fresh cancel={() => from === EMPTY ? leave() : open(EMPTY)} save={create}/></>;
}

/** The files of one version. Each opens where it stands. */
function Files({ of }: { of: Draft }) {
  const [open, setOpen] = useState<string | null>(null), files = [['SOUL.md', '职责', of.soul], ['MEMORY.md', '记忆', of.memory], ...of.notes.map(n => [`memory/${n.topic}.md`, n.topic, n.text])].filter(f => f[2]!.trim()) as [string, string, string][];
  return <ul className="devbot-rows">{files.map(([path, title, text]) => <li key={path}><button type="button" className="devbot-row" aria-expanded={open === path} onClick={() => setOpen(open === path ? null : path)}>
    <FileText size={18} aria-hidden="true"/><span><b>{title}</b><small>{path}</small></span><ChevronDown size={16} aria-hidden="true"/></button>{open === path && <pre className="devbot-text">{text}</pre>}</li>)}</ul>;
}

const Acts = ({ line, children }: { line: string; children: ReactNode }) => <div className="devbot-head"><p>{line}</p><span className="devbot-acts">{children}</span></div>;

function Default({ machine, data, off, saved }: { machine: string; data: BotSettingsDto; off: boolean; saved: () => void }) {
  const [editing, edit] = useState(false), fields = data.fields, soul = fields.soul?.text ?? '', memory = fields.memory?.text ?? '', now = { name: '开发 Bot', soul: soul || data.defaultSoul, memory, notes: [] };
  if (editing) return <Editor from={now} own cancel={() => edit(false)} save={async draft => {
    const role = draft.soul.trim() === data.defaultSoul.trim() ? '' : draft.soul; // the one it comes with stays its own
    for (const [field, text] of [['soul', role], ['memory', draft.memory]] as const) if (text.trim() !== (fields[field]?.text ?? '')) await peers.saveBotSetting(machine, '', field, text, fields[field]!.version);
    saved(); edit(false);
  }}/>;
  return <><Acts line={soul ? '用的是你写的职责。' : OWN_ROLE}><button type="button" className="ct-button devbot-main" disabled={off} onClick={() => edit(true)}>编辑</button></Acts><Files of={now}/></>;
}

function One({ bot, machine, off, put, say, reload, save, copy }: { bot: BotTemplateDto; machine: string; off: boolean; put: (next: BotTemplateDto) => void; say: (text: string) => void; reload: () => void; save: (draft: Draft, publish: boolean) => Promise<void>; copy: (draft: Draft, publish: boolean) => Promise<void> }) {
  const [picked, pick] = useState<string | null>(null), [busy, setBusy] = useState(false), [editing, edit] = useState<{ from: Draft; copy?: boolean } | null>(null), now = latest(bot);
  const version = bot.versions.find(v => v.id === picked) ?? now ?? bot.versions.at(-1), shown = picked ? version! : bot.draft ?? version!, isDraft = shown === bot.draft;
  if (editing) return <Editor from={editing.from} fresh={editing.copy} cancel={() => edit(null)} save={async (draft, publish) => { await (editing.copy ? copy : save)(draft, publish); pick(null); edit(null); }}/>;
  const publish = async () => { setBusy(true); try { put(await peers.mutateBotTemplate(machine, { action: 'publish', slug: bot.slug, expect: bot.revision })); pick(null); say('已发布，新建任务时可以选它。'); } catch (e) { say(why(e)); reload(); } finally { setBusy(false); } };
  return <><Acts line={isDraft ? '这是草稿，还没有发布。' : version!.state === 'retired' ? `版本 ${versionNumber(version!.id)} 已停用。` : `对话和任务都按下面的文件来。改动发布后生效。`}>
      <button type="button" className={'ct-button' + (isDraft ? '' : ' devbot-main')} disabled={off || busy} onClick={() => edit({ from: draftOf(bot.draft ?? shown) })}>{bot.draft ? '继续编辑' : '编辑'}</button>
      {isDraft && <button type="button" className="ct-button devbot-main" disabled={off || busy} onClick={() => void publish()}>发布</button>}</Acts>
    <Files key={isDraft ? 'draft' : version!.id} of={draftOf(shown)}/>
    {bot.versions.length > 0 && <><h4>版本</h4><ul className="devbot-rows">
      {bot.draft && <li><div className="devbot-row"><button type="button" className="devbot-pick" aria-pressed={isDraft} onClick={() => pick(null)}><b>草稿</b></button></div></li>}
      {[...bot.versions].reverse().map(v => <li key={v.id}><div className="devbot-row"><button type="button" className="devbot-pick" aria-pressed={!isDraft && v === version} onClick={() => pick(v.id)}><b>版本 {versionNumber(v.id)}</b>{v.state === 'retired' && <small>已停用</small>}</button>
        {v.state === 'published' && <Confirm label="停用" ask={`停用后新任务不能再选版本 ${versionNumber(v.id)}，已有任务不受影响。`} disabled={off || busy} act={async () => put(await peers.mutateBotTemplate(machine, { action: 'retire', slug: bot.slug, expect: bot.revision, version: versionNumber(v.id) }))} done={() => say(`版本 ${versionNumber(v.id)} 已停用。`)}/>}</div></li>)}</ul></>}
    <p className="devbot-foot"><button type="button" className="ct-button" disabled={off || busy} onClick={() => edit({ from: { ...draftOf(shown), name: shown.name + ' 副本' }, copy: true })}>复制为新 Bot</button></p></>;
}

/** Its files on the left, the one being written on the right. */
function Editor({ from, own, fresh, cancel, save }: { from: Draft; /** Not a Bot yet, so whatever it starts with is still to be saved. */ fresh?: boolean; /** The default Bot: no name to give, no notes, nothing to publish. */ own?: boolean; cancel: () => void; save: (draft: Draft, publish: boolean) => Promise<void> }) {
  const [draft, set] = useState(from), [file, open] = useState<'soul' | 'memory' | number>('soul'), [busy, setBusy] = useState(false), [error, setError] = useState(''), [leaving, leave] = useState(false), folder = useRef<HTMLInputElement>(null);
  const change = (part: Partial<Draft>) => { set(d => ({ ...d, ...part })); setError(''); }, note = typeof file === 'number' ? draft.notes[file] : undefined;
  const missing = own ? '' : lacks(draft), dirty = JSON.stringify(draft) !== JSON.stringify(from);
  const text = file === 'soul' ? draft.soul : file === 'memory' ? draft.memory : note?.text ?? '';
  const write = (value: string) => change(file === 'soul' ? { soul: value } : file === 'memory' ? { memory: value } : { notes: draft.notes.map((n, i) => i === file ? { ...n, text: value } : n) });
  const send = async (publish: boolean) => { setBusy(true); setError(''); try { await save(draft, publish); } catch (e) { setError(why(e)); setBusy(false); } };
  const tab = (key: typeof file, title: string, path: string) => <button type="button" key={String(key)} aria-current={file === key ? 'true' : undefined} onClick={() => open(key)}><b>{title}</b><small>{path}</small></button>;
  return <form className="devbot-edit" aria-label="编辑 Bot" onSubmit={e => { e.preventDefault(); if (!missing && !busy) void send(true); }}>
    <header>{own ? <h3>开发 Bot</h3> : <input className="devbot-name" aria-label="名字" placeholder="给它起个名字" value={draft.name} maxLength={100} disabled={busy} autoFocus={!draft.name} onChange={e => change({ name: e.target.value })}/>}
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
      : <><button type="button" className="ct-button" disabled={busy} onClick={() => dirty ? leave(true) : cancel()}>取消</button>{!own && <button type="button" className="ct-button" disabled={busy || !!missing || (!fresh && !dirty)} onClick={() => void send(false)}>存草稿</button>}
        <button key="send" /* never the same element as 继续编辑: a click on that one would submit */ type="submit" className="ct-button" disabled={busy || !!missing || (!fresh && !dirty)}>{busy ? '正在保存…' : own ? '保存' : '发布'}</button></>}</footer>
  </form>;
}

function FollowTask({ machine, thread, store, source }: { machine: string; thread: string; store: DraftStore; source: string }) {
  const [open, toggle] = useState(false), [round, refresh] = useState(0);
  const [read] = useState(() => (signal: AbortSignal) => peers.state(machine, thread, signal));
  const { data, down } = useRead(read, round, 8000, open);
  const reload = () => refresh(n => n + 1);
  return <details className="bot-follow" onToggle={e => toggle(e.currentTarget.open)}>
    <summary>追加要求</summary>
    {open && <div data-chief-time="" className="ct-root peer-root peer-v3 peer-apple bot-task-compose">
      {down ? <p role="status">暂时无法读取任务，请稍后重试。</p> : !data ? <p>正在核对任务…</p> :
        data.thread.pipeline && data.thread.source === source ?
          <PeerComposer key={data.served.profileId} state={data} machine={machine} goal={thread} store={store} down={down} changed={reload} onSent={reload}/> :
          <p>任务来源或执行方式已变化，请打开任务核对。</p>}
    </div>}
  </details>;
}
