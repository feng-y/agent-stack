import { useRef, useState } from 'react';
import { peers, type SshProbeDto } from '../api/http.ts';
import type { ChannelDto } from '../api/types.ts';
import { useRead } from './useRead.ts';

// Each lookup runs once per opening; the machine does not change under an open form.
const ONCE = 600_000;
const useDiscovery = (machine: string) => {
  const [load] = useState(() => (signal: AbortSignal) => peers.discover(machine, signal));
  return useRead(load, 0, ONCE);
};

const PROBE_TEXT: Record<SshProbeDto['state'] | 'checking' | 'failed', string> = {
  checking: '正在连接…', failed: '没有收到结果，请重试', found: '已安装 Hoopoe', registered: '已添加', local: '就是当前这台机器',
  uninitialized: '已安装 Hoopoe，还没有初始化', missing: '没有安装 Hoopoe', auth: '不能免密登录', unreachable: '连接不上',
  hostkey: '主机密钥未确认，先在终端里 ssh 一次', unreadable: 'Hoopoe 没有正常应答',
};
type Row = SshProbeDto | { state: 'checking' | 'failed' };

export function SshHosts({ onSaved, onOpen }: { onSaved: () => void; onOpen: (id: string) => void }) {
  const [load] = useState(() => (signal: AbortSignal) => peers.sshHosts(signal));
  const { data: hosts, down } = useRead(load, 0, ONCE);
  const [rows, setRows] = useState<Record<string, Row>>({});
  const active = useRef(new Set<string>());
  const [error, setError] = useState('');
  const ask = async (ssh: string, add = false) => {
    if (active.current.has(ssh)) return;
    active.current.add(ssh);
    const put = (row: Row) => setRows(current => ({ ...current, [ssh]: row }));
    put({ state: 'checking' });
    try {
      const row = await (add ? peers.sshAdd : peers.sshProbe)(ssh);
      put(row);
      if (add && row.state === 'registered') onSaved();
    } catch (reason) {
      put({ state: 'failed' });
      setError(reason instanceof Error ? reason.message : '没有收到结果，请重试。');
    } finally { active.current.delete(ssh); }
  };
  const all = async () => {
    setError('');
    const queue = (hosts ?? []).map(h => h.ssh).filter(ssh => rows[ssh]?.state !== 'registered');
    // Four connections at a time leaves the browser room for the page's own reads.
    await Promise.all(Array.from({ length: 4 }, async () => { for (let next; (next = queue.shift());) await ask(next); }));
  };
  const checking = Object.values(rows).some(row => row.state === 'checking');
  return <>
    <p>主机来自 Hoopoe 所在机器的 <code>~/.ssh/config</code>。检测时才会连接，不需要输入密码或私钥。</p>
    {down ? <p role="status">SSH 主机列表暂不可读，可以手动填写。</p>
      : !hosts ? <p role="status">正在读取 SSH 主机…</p>
      : !hosts.length ? <p role="status">SSH 配置里没有可用的主机。</p> : <>
        <button type="button" className="ct-button" disabled={checking} onClick={() => void all()}>{checking ? '正在检测…' : '检测全部'}</button>
        <ul className="peer-settings-list" aria-label="SSH 主机">{hosts.map(({ ssh, host }) => {
          const row = rows[ssh];
          const add = row?.state === 'found' || row?.state === 'uninitialized';
          const verb = row?.state === 'uninitialized' ? '初始化并添加' : add ? '添加' : row ? '重新检测' : '检测';
          return <li key={ssh}>
            <div><b>{ssh}</b><small>{host !== ssh && host + ' · '}{row ? PROBE_TEXT[row.state] : '未检测'}</small></div>
            {row?.state === 'registered' ? <button type="button" className="ct-button" aria-label={'打开 ' + row.label} onClick={() => onOpen(row.key)}>打开</button>
              : row?.state !== 'local' && <button type="button" className="ct-button" disabled={row?.state === 'checking'} aria-label={verb + ' ' + ssh}
                onClick={() => { setError(''); void ask(ssh, add); }}>{verb}</button>}
          </li>;
        })}</ul></>}
    {error && <p role="alert">{error}</p>}
  </>;
}

const SHOWN = 8;
export function FoundProjects({ machine, disabled, onPick }: { machine: string; disabled: boolean; onPick: (entry: ChannelDto) => void }) {
  const { data, down } = useDiscovery(machine);
  const [filter, setFilter] = useState('');
  const word = filter.trim().toLowerCase();
  const found = data?.projects.filter(p => (p.name + ' ' + p.repo).toLowerCase().includes(word)) ?? [];
  return <section aria-label="发现的项目">
    {down ? <p role="status">这个 Core 不能自动查找项目，请手动填写。</p>
      : !data ? <p role="status">正在查找这台机器上的项目…</p>
      : !data.projects.length ? <p role="status">没有找到新项目。用 Claude Code 或 Codex 打开过的 Git 仓库会出现在这里。</p> : <>
        <p>用 Claude Code 或 Codex 打开过的仓库，最近改动的在前。</p>
        {data.projects.length > SHOWN && <label>筛选项目<input type="search" value={filter} onChange={e => setFilter(e.target.value)} placeholder="名称或路径"/></label>}
        <ul className="peer-settings-list">{found.slice(0, SHOWN).map(p => <li key={p.repo}>
          <div><b>{p.name}</b><small>{p.repo}</small></div>
          <button type="button" className="ct-button" disabled={disabled} title={'worktree 放在 ' + p.worktreeRoot} aria-label={'关联 ' + p.name} onClick={() => onPick(p)}>关联</button>
        </li>)}</ul>
        {found.length > SHOWN && <p className="peer-muted">还有 {found.length - SHOWN} 个，可以用筛选查找。</p>}
        {!found.length && <p role="status">没有匹配的项目。</p>}</>}
  </section>;
}

export function FoundMagpie({ machine, onConnected }: { machine: string; onConnected: (models: number) => void }) {
  const { data } = useDiscovery(machine);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const found = data?.magpie;
  if (!found) return null;
  return <div className="peer-settings-inset" role="group" aria-label="发现的 Magpie">
    <p>在这台机器上发现 Magpie，端口 {found.port}，{found.modelCount} 个模型。</p>
    <button type="button" className="ct-button" disabled={busy} onClick={async () => {
      setBusy(true); setError('');
      try {
        const saved = await peers.editMagpie(machine, { action: 'save', port: found.port, expect: 0 });
        if (!saved.saved) throw Error('没有收到可核对的配置回执。');
        onConnected(saved.modelCount);
      } catch (reason) { setError(reason instanceof Error ? reason.message : '未确认连接，请刷新后核对。'); }
      finally { setBusy(false); }
    }}>{busy ? '连接中…' : '连接 Magpie'}</button>
    {error && <p role="alert">{error}</p>}
  </div>;
}

export function FoundBots({ machine, field, disabled, onPick }: {
  machine: string; field: 'soul' | 'memory'; disabled: boolean; onPick: (text: string) => void;
}) {
  const { data } = useDiscovery(machine);
  const found = data?.bots.filter(bot => bot[field]) ?? [];
  if (!found.length) return null;
  return <div role="group" aria-label="发现的 Orca Bot" className="peer-provider-actions">
    <span>这台机器上的 Orca Bot：</span>
    {found.map(bot => <button type="button" key={bot.name} className="ct-button" disabled={disabled}
      onClick={() => onPick(bot[field])}>载入 {bot.name}</button>)}
  </div>;
}
