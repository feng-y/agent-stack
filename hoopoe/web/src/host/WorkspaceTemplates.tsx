import { useRef, useState } from 'react';
import { peers, type BotField } from '../api/http.ts';
import { PipelineCatalog } from './PipelineCatalog.tsx';
import { FoundBots } from './Discovery.tsx';
import { useRead } from './useRead.ts';

export function PipelineSettings({ machine }: { machine: string }) {
  const [load] = useState(() => (signal: AbortSignal) => peers.taskOptions(machine, signal));
  const [revision, reload] = useState(0);
  const { data, down, setData } = useRead(load, revision);
  const [edit, setEdit] = useState<{ id: string; expect: string }>();
  const [feedback, setFeedback] = useState('');
  const busy = useRef(false);
  const [saving, setSaving] = useState(false);
  const selected = data?.pipelines.find(p => p.id === (edit?.id ?? data.defaultPipeline));
  return <section className="peer-runtime-picker" aria-label="Pipeline 模板">
    <h3>可用模板</h3>
    {data && <p>新任务默认使用 <strong>{data.pipelines.find(p => p.id === data.defaultPipeline)?.name ?? data.defaultPipeline ?? '尚未配置'}</strong>。正在运行的任务不受影响。</p>}
    {down ? <p role="status">模板暂不可读。 <button type="button" className="ct-button" onClick={() => reload(v => v + 1)}>重试</button></p>
      : !data && <p role="status">正在读取模板…</p>}
    {data && <form onSubmit={async e => {
      e.preventDefault();
      if (!edit || down || busy.current || edit.id === data.defaultPipeline) return;
      busy.current = true; setSaving(true); setFeedback('');
      try {
        const receipt = await peers.setPipelineDefault(machine, edit.id, edit.expect);
        if (receipt.defaultPipeline !== edit.id) throw Error('未确认保存，请读取当前默认模板。');
        setData({ ...data, defaultPipeline: receipt.defaultPipeline }); setEdit(undefined);
        setFeedback('已保存，新交办的 Task 默认使用此模板。');
      } catch (error) {
        setFeedback(error instanceof Error ? error.message : '保存结果待核对。');
        setEdit(undefined);
      } finally { busy.current = false; setSaving(false); reload(v => v + 1); }
    }}>
      <div className="peer-settings-template-layout">
        <ul className="peer-settings-template-list" aria-label="模板列表">
          {data.pipelines.map(p => <li key={p.id}><button type="button" className="ct-button"
            aria-pressed={selected?.id === p.id} disabled={saving}
            onClick={() => { setEdit(p.id === data.defaultPipeline ? undefined : { id: p.id, expect: data.defaultPipeline }); setFeedback(''); }}>
            <strong>{p.name}</strong><small>{p.id}{p.id === data.defaultPipeline ? ' · 当前默认' : ''}</small>
          </button></li>)}
        </ul>
        <div className="peer-settings-preview">
          <h4>{selected ? `${selected.name} · 阶段预览` : '没有可预览的模板'}</h4>
          <ol aria-label="模板阶段">{selected?.stages?.map(stage =>
            <li key={stage.id}><b>{stage.title}</b><p>{stage.acceptance}</p></li>)}</ol>
          {selected && <p>最终验收：{selected.chiefAccepts ? 'Chief 可代为验收' : '由你验收'}</p>}
        </div>
      </div>
      <button type="submit" className="ct-button" disabled={down || saving || !edit || edit.id === data.defaultPipeline}>保存默认 Pipeline</button>
    </form>}
    {feedback && <p role="status">{feedback}</p>}
    <PipelineCatalog machine={machine} defaultPipeline={data?.defaultPipeline} onPublished={() => reload(v => v + 1)}/>
  </section>;
}

export function BotSettings({ machine, onRuntimeSettings }: { machine: string; onRuntimeSettings: () => void }) {
  const [scope, pick] = useState<'soul' | 'memory'>('soul');
  return <section className="peer-runtime-picker" aria-label="开发 Bot 和 Memory">
    <div className="peer-settings-section-head">
      <div><h3>开发 Bot</h3><p>开发任务都按这里的职责和记忆工作。用什么程序和模型在另一页设置，不必先连接 Magpie。</p></div>
      <button type="button" className="ct-button" onClick={onRuntimeSettings}>配置 Runtime 与模型</button>
    </div>
    <div className="peer-settings-toggle" role="group" aria-label="Bot 设置范围">
      <button type="button" className="ct-button" aria-pressed={scope === 'soul'} onClick={() => pick('soul')}>职责</button>
      <button type="button" className="ct-button" aria-pressed={scope === 'memory'} onClick={() => pick('memory')}>共用记忆</button>
    </div>
    <BotEditor key={scope} machine={machine} field={scope} channel=""/>
  </section>;
}

export function ProjectMemorySettings({ machine, channel }: { machine: string; channel: string }) {
  return <section className="peer-runtime-picker" aria-label="项目 Memory">
    <h3>项目 Memory</h3>
    <BotEditor machine={machine} field="project" channel={channel}/>
  </section>;
}

const BOT_LABEL: Record<BotField, string> = { soul: 'Bot 模板', memory: 'Bot 共用 Memory', project: '项目 Memory' };

function BotEditor({ machine, field, channel }: { machine: string; field: BotField; channel: string }) {
  const [load] = useState(() => (signal: AbortSignal) => peers.botSettings(machine, channel, signal));
  const [revision, reload] = useState(0);
  const { data, down, setData } = useRead(load, revision);
  const [edit, setEdit] = useState<{ text: string; expect: string }>();
  const [feedback, setFeedback] = useState('');
  const [editing, setEditing] = useState(false);
  const busy = useRef(false);
  const [saving, setSaving] = useState(false);
  const current = data?.fields[field];
  const label = BOT_LABEL[field];
  const canSave = !down && !saving && Boolean(edit && current && edit.text.trim() !== current.text
    && new TextEncoder().encode(edit.text).length <= 4096);
  function change(text: string) {
    if (current) setEdit({ text, expect: edit?.expect ?? current.version });
    setFeedback('');
  }
  return <form onSubmit={async e => {
    e.preventDefault();
    if (!canSave || !data || !edit || busy.current) return;
    busy.current = true; setSaving(true); setFeedback('');
    try {
      const receipt = await peers.saveBotSetting(machine, channel, field, edit.text, edit.expect);
      if (receipt.text !== edit.text.trim()) throw Error('未收到对应版本，请重新读取。');
      setData({ ...data, fields: { ...data.fields, [field]: receipt } }); setEdit(undefined);
      setEditing(false); setFeedback('已保存。新 Task 创建时采用。');
    } catch (error) {
      setFeedback(error instanceof Error ? error.message : '保存结果待核对。');
    } finally { busy.current = false; setSaving(false); reload(v => v + 1); }
  }}>
    {down ? <p role="status">Bot 设置暂不可读。 <button type="button" className="ct-button" onClick={() => reload(v => v + 1)}>重试</button></p>
      : !data && <p role="status">正在读取 Bot 设置…</p>}
    {data && current && <>
      {field === 'soul' ? <>
        <h4>{data.bot.name} <small>{data.bot.version}</small></h4>
        <p><strong>{current.text ? '使用工作区覆盖' : '使用 Core 内置职责'}</strong> · 仅对新 Task 生效。</p>
        <details><summary>查看内置职责</summary><pre className="peer-bot-text">{data.defaultSoul}</pre></details>
      </> : <p><strong>{current.text ? '已配置' : '未配置'}</strong> · {field === 'project' ? `只用于 ${channel} 的新 Task。` : '用于此工作区所有新 Task。'}</p>}
      {!editing && <>
        {current.text && <details><summary>查看保存内容</summary><pre className="peer-bot-text">{current.text}</pre></details>}
        <div><button type="button" className="ct-button" disabled={down} onClick={() => setEditing(true)}>编辑{label}</button></div>
      </>}
      {editing && <>
      {field === 'soul' && <p>可使用 Orca 的 SOUL.md 文本。留空沿用 Core 默认职责。</p>}
      <label>{label}<textarea rows={5} value={edit?.text ?? current.text} disabled={down || saving}
        onChange={e => change(e.target.value)}/></label>
      {field !== 'project' && <FoundBots machine={machine} field={field} disabled={down || saving} onPick={change}/>}
      {field !== 'project' && <label>载入 Orca Markdown<input type="file" accept=".md,text/markdown,text/plain"
        disabled={down || saving} onChange={async e => {
          const file = e.target.files?.[0];
          e.target.value = '';
          if (!file) return;
          if (file.size > 4096) { setFeedback('Markdown 文件最多 4096 字节。'); return; }
          try { change(await file.text()); }
          catch { setFeedback('无法读取 Markdown 文件。'); }
        }}/></label>}
      <div className="peer-provider-actions">
        <button type="submit" disabled={!canSave} className="ct-button">保存{label}</button>
        <button type="button" className="ct-button" disabled={saving}
          onClick={() => { setEditing(false); setEdit(undefined); setFeedback(''); }}>取消编辑</button>
      </div>
      </>}
    </>}
    {feedback && <p role="status">{feedback}</p>}
  </form>;
}
