import { useRef, useState } from 'react';
import { BOT_TEXT_BYTES, fitsBot, peers, type BotField } from '../api/http.ts';
import { PipelineCatalog } from './PipelineCatalog.tsx';
import { BotLifecycleSettings } from './BotLifecycleSettings.tsx';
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

/** `titled`: the page around it does not name the Bot yet. */
export function BotSettings({ machine, titled = true, onRuntimeSettings }: { machine: string; titled?: boolean; onRuntimeSettings: () => void }) {
  const [scope, pick] = useState<'soul' | 'memory'>('soul');
  return <section className="peer-runtime-picker" aria-label="开发 Bot 和 Memory">
    <div className="peer-settings-section-head">
      <div>{titled && <h3>开发 Bot</h3>}<p>没有另选 Bot 的开发任务，都按这里的职责和记忆工作。改动只影响之后新建的任务。</p></div>
      <button type="button" className="ct-button" onClick={onRuntimeSettings}>选择程序与模型</button>
    </div>
    <div className="peer-settings-toggle" role="group" aria-label="Bot 设置范围">
      <button type="button" className="ct-button" aria-pressed={scope === 'soul'} onClick={() => pick('soul')}>职责</button>
      <button type="button" className="ct-button" aria-pressed={scope === 'memory'} onClick={() => pick('memory')}>共用记忆</button>
    </div>
    <BotEditor key={scope} machine={machine} field={scope} channel=""/>
    <BotLifecycleSettings machine={machine}/>
  </section>;
}

export function ProjectMemorySettings({ machine, channel }: { machine: string; channel: string }) {
  return <section className="peer-runtime-picker" aria-label="项目记忆">
    <h3>项目记忆</h3>
    <BotEditor machine={machine} field="project" channel={channel}/>
  </section>;
}

const BOT_LABEL: Record<BotField, string> = { soul: '职责', memory: '共用记忆', project: '项目记忆' };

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
    && fitsBot(edit.text));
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
      setEditing(false); setFeedback('已保存。之后新建的任务会用到。');
    } catch (error) {
      setFeedback(error instanceof Error ? error.message : '保存结果待核对。');
    } finally { busy.current = false; setSaving(false); reload(v => v + 1); }
  }}>
    {down ? <p role="status">暂时读不了。 <button type="button" className="ct-button" onClick={() => reload(v => v + 1)}>重试</button></p>
      : !data && <p role="status">正在读取…</p>}
    {data && current && <>
      {field === 'soul' ? <>
        <p><strong>{current.text ? '正在用你写的职责' : '正在用自带的职责'}</strong></p>
        {!editing && !current.text && <pre className="peer-bot-text">{data.defaultSoul}</pre>}
      </> : <p><strong>{current.text ? '已经记住下面的内容' : '还没有记住什么'}</strong> · {field === 'project' ? `只用于 ${channel} 的新任务。` : '这个工作区的新任务都会用到。'}</p>}
      {!editing && <>
        {current.text && <pre className="peer-bot-text">{current.text}</pre>}
        <div><button type="button" className="ct-button" disabled={down} onClick={() => setEditing(true)}>修改{label}</button></div>
      </>}
      {editing && <>
      {field === 'soul' && <p>留空就用自带的职责。</p>}
      <label>{label}<textarea rows={5} value={edit?.text ?? current.text} disabled={down || saving}
        onChange={e => change(e.target.value)}/></label>
      {field !== 'project' && <FoundBots machine={machine} field={field} disabled={down || saving} onPick={bot => change(bot[field])}/>}
      {field !== 'project' && <label>载入 Orca Markdown<input type="file" accept=".md,text/markdown,text/plain"
        disabled={down || saving} onChange={async e => {
          const file = e.target.files?.[0];
          e.target.value = '';
          if (!file) return;
          if (file.size > BOT_TEXT_BYTES) { setFeedback('文件太大，最多 128 KB。'); return; }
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
