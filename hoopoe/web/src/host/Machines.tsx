import { useRef, useState, type FormEvent, type ReactNode } from 'react';
import { CircleCheck, Server, X } from 'lucide-react';
import { peers, type MachineDto, type SshProbeDto } from '../api/http.ts';
import { useRead } from './useRead.ts';

const INSTALL = 'curl -fsSL https://github.com/feng-y/agent-stack/releases/latest/download/install.sh | sh';
/** Why a machine was not added, and what the person can do about it. */
const REFUSED: Partial<Record<SshProbeDto['state'], ReactNode>> = {
  local: '这就是当前这台机器', auth: '不能免密登录。先配好 SSH 密钥', unreachable: '连接不上。确认机器开着，并且终端里能 ssh 过去',
  hostkey: '还没有确认过主机密钥。先在终端里 ssh 一次', unreadable: '那台机器上的 Hoopoe 没有正常应答，可能版本太旧',
  missing: <>那台机器没有安装 Hoopoe。在上面运行：<code>{INSTALL}</code></>,
};
const why = (error: unknown) => error instanceof Error ? error.message : '没有收到结果，请重试。';

/** The machines Hoopoe reaches, this one first. */
export function Machines({ machines, current, preferred, onChanged, onOpen, onRemoved }: {
  machines: MachineDto[]; current: string; preferred: string; onChanged: () => void; onOpen: (key: string) => void; onRemoved: (key: string) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null), [adding, setAdding] = useState(false);
  return <>
    <ul className="machine-list" aria-label="机器">
      {machines.map(m => <Machine key={m.key} machine={m} current={m.key === current} preferred={m.key === preferred} onChanged={onChanged} onOpen={() => onOpen(m.key)} onRemoved={() => onRemoved(m.key)}/>)}
      <li><button type="button" className="ct-button" aria-haspopup="dialog" onClick={() => { setAdding(true); dialog.current?.showModal(); }}>添加机器</button></li>
    </ul>
    <p>你的机器，通过 SSH 连接。断开以后，上面的任务照常运行。</p>
    <dialog ref={dialog} className="peer-progress-dialog peer-runtime-picker machine-dialog" aria-labelledby="add-machine" onClose={() => setAdding(false)}>
      <div className="peer-dialog-head"><h2 id="add-machine">添加机器</h2>
        <button type="button" className="ct-icon-button" aria-label="关闭" onClick={() => dialog.current?.close()}><X size={16}/></button></div>
      {adding && <AddMachine machines={machines} onAdded={onChanged}/>}
    </dialog>
  </>;
}

function Machine({ machine: m, current, preferred, onChanged, onOpen, onRemoved }: { machine: MachineDto; current: boolean; preferred: boolean; onChanged: () => void; onOpen: () => void; onRemoved: () => void }) {
  const [read] = useState(() => (signal: AbortSignal) => peers.status(m.key, signal)), { data, down } = useRead(read, 0, 15000);
  const [mode, setMode] = useState<'' | 'rename' | 'remove'>(''), [name, setName] = useState(m.label), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const act = async (work: () => Promise<unknown>, done: () => void) => { setBusy(true); setError(''); try { await work(); setMode(''); done(); onChanged(); } catch (e) { setError(why(e)); } finally { setBusy(false); } };
  const rename = (e: FormEvent) => { e.preventDefault(); if (name.trim()) void act(() => peers.renameMachine(m.key, name.trim()), () => {}); };
  return <li>
    <i className="machine-dot" data-state={down ? 'down' : data ? 'up' : ''} aria-hidden="true"/>
    {mode === 'rename' ? <form className="machine-name" onSubmit={rename}><input autoFocus aria-label={'新名字：' + m.label} value={name} maxLength={80} disabled={busy} onChange={e => setName(e.target.value)} onKeyDown={e => { if (e.key === 'Escape') setMode(''); }}/>
        <button type="submit" className="ct-button" disabled={busy || !name.trim()}>保存</button><button type="button" className="ct-button" onClick={() => setMode('')}>取消</button></form>
      : <div className="machine-name"><b>{m.label}</b><small>{[m.ssh, down ? '连接不上' : data ? '已连接' : '正在连接…', data && 'Hoopoe ' + data.version.replace(/^v/, ''), current && '正在使用', preferred && !m.local && '默认打开'].filter(Boolean).join(' · ')}</small></div>}
    {mode === '' && <div className="machine-actions">
      {!current && <button type="button" className="ct-button" aria-label={'打开 ' + m.label} onClick={onOpen}>打开</button>}
      {!m.local && <><button type="button" className="ct-button" aria-label={'改名 ' + m.label} onClick={() => { setName(m.label); setMode('rename'); }}>改名</button>
        <button type="button" className="ct-button" aria-label={'移除 ' + m.label} onClick={() => setMode('remove')}>移除</button></>}</div>}
    {mode === 'remove' && <div className="machine-actions"><span>只从这里移除，那台机器上的任务不受影响。</span>
      <button type="button" className="ct-button" disabled={busy} onClick={() => void act(() => peers.removeMachine(m.key), onRemoved)}>确认移除</button><button type="button" className="ct-button" onClick={() => setMode('')}>取消</button></div>}
    {error && <p role="alert">{error}</p>}
  </li>;
}

function AddMachine({ machines, onAdded }: { machines: MachineDto[]; onAdded: () => void }) {
  const [load] = useState(() => (signal: AbortSignal) => peers.sshHosts(signal)), { data: hosts, down } = useRead(load, 0, 600_000);
  const [rows, setRows] = useState<Record<string, { state: 'busy' | 'added' | 'refused'; text?: ReactNode }>>({}), [typed, setTyped] = useState('');
  const add = async (ssh: string) => {
    const put = (state: 'busy' | 'added' | 'refused', text?: ReactNode) => setRows(old => ({ ...old, [ssh]: { state, text } }));
    if (rows[ssh]?.state === 'busy') return;
    put('busy');
    try {
      const found = await peers.sshAdd(ssh);
      if (found.state === 'registered') { put('added'); onAdded(); return true; }
      put('refused', REFUSED[found.state] ?? '没有添加成功，请重试。');
    } catch (e) { put('refused', why(e)); }
    return false;
  };
  const known = new Set(machines.map(m => m.ssh)), own = typed.trim(), last = rows[own], listed = hosts?.some(h => h.ssh === own);
  return <div className="machine-add">
    <p>开发机、云主机、家里的电脑都可以。Hoopoe 用 SSH 连过去，你合上电脑后，那边的任务照常运行。</p>
    <h3>来自 SSH 配置</h3>
    {down ? <p role="status">SSH 配置读不了，可以在下面直接输入。</p> : !hosts ? <p role="status">正在读取…</p> : !hosts.length ? <p>SSH 配置里没有机器，可以在下面直接输入。</p>
      : <ul aria-label="SSH 配置里的机器">{hosts.map(({ ssh, host, user }) => { const row = rows[ssh]; return <li key={ssh}><Server size={16} aria-hidden="true"/>
        <span className="machine-name"><b>{ssh}</b><small>{(user ? user + '@' : '') + host}</small></span>
        {known.has(ssh) || row?.state === 'added' ? <span className="machine-added"><CircleCheck size={16} aria-hidden="true"/>已添加</span>
          : <button type="button" className="ct-button" aria-label={'添加 ' + ssh} disabled={row?.state === 'busy'} onClick={() => void add(ssh)}>{row?.state === 'busy' ? '正在连接…' : row ? '重试' : '添加'}</button>}
        {row?.state === 'refused' && <p role="alert">{row.text}</p>}</li>; })}</ul>}
    <h3>或者直接输入</h3>
    <form onSubmit={e => { e.preventDefault(); if (own) void add(own).then(ok => { if (ok) setTyped(''); }); }}>
      <input aria-label="SSH 地址" placeholder="user@host" value={typed} autoComplete="off" autoCapitalize="off" spellCheck={false} onChange={e => setTyped(e.target.value)}/>
      <button type="submit" className="ct-button" disabled={!own || last?.state === 'busy'}>{last?.state === 'busy' ? '正在连接…' : '添加'}</button></form>
    {last?.state === 'refused' && !listed && <p role="alert">{last.text}</p>}
  </div>;
}
