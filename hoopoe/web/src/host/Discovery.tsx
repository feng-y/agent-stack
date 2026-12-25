import { useState } from 'react';
import { peers } from '../api/http.ts';
import type { FoundBotDto } from '../api/http.ts';
import type { ChannelDto } from '../api/types.ts';
import { useRead } from './useRead.ts';

// Each lookup runs once per opening; the machine does not change under an open form.
const ONCE = 600_000;
const useDiscovery = (machine: string) => {
  const [load] = useState(() => (signal: AbortSignal) => peers.discover(machine, signal));
  return useRead(load, 0, ONCE);
};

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
  machine: string; field: 'soul' | 'memory'; disabled: boolean; onPick: (bot: FoundBotDto) => void;
}) {
  const { data } = useDiscovery(machine);
  const found = data?.bots.filter(bot => bot[field]) ?? [], problems = data?.bots.filter(bot => bot.problem) ?? [];
  if (!found.length && !problems.length) return null;
  return <div role="group" aria-label="发现的 Orca Bot" className="peer-provider-actions">
    <span>这台机器上的 Orca Bot：</span>
    {found.map(bot => <button type="button" key={bot.name} className="ct-button" disabled={disabled}
      onClick={() => onPick(bot)}>载入 {bot.name}</button>)}
    {problems.map(bot => <span role="note" key={bot.name}>{bot.name} 没有全部读到：{bot.problem}</span>)}
  </div>;
}
