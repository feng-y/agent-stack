import { useRef, useState } from 'react';
import { fitsBot, peers } from '../api/http.ts';
import { PipelineCatalog } from './PipelineCatalog.tsx';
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

export function ProjectMemorySettings({ machine, channel }: { machine: string; channel: string }) {
  return <section className="peer-runtime-picker" aria-label="项目记忆">
    <h3>项目记忆</h3>
    <BotEditor machine={machine} channel={channel}/>
  </section>;
}

function BotEditor({ machine, channel }: { machine: string; channel: string }) {
  const [load] = useState(() => (signal: AbortSignal) => peers.botSettings(machine, channel, signal));
  const [revision, reload] = useState(0);
  const { data, down, setData } = useRead(load, revision);
  const [edit, setEdit] = useState<{ text: string; expect: string }>();
  const [feedback, setFeedback] = useState('');
  const [saving, setSaving] = useState(false);
  const current = data?.fields.project;
  if (!data || !current) return <p role="status">{down ? '暂时读不了。' : '正在读取…'}</p>;
  if (!edit) return <>{current.text ? <pre className="peer-bot-text">{current.text}</pre> : <p>还没有记住什么。写在这里的内容，只用于 {channel} 的新任务。</p>}
    <button type="button" className="ct-button" disabled={down} onClick={() => { setEdit({ text: current.text, expect: current.version }); setFeedback(''); }}>修改项目记忆</button>
    {feedback && <p role="status">{feedback}</p>}</>;
  return <form onSubmit={async e => {
    e.preventDefault(); setSaving(true); setFeedback('');
    try {
      const saved = await peers.saveBotSetting(machine, channel, 'project', edit.text, edit.expect);
      setData({ ...data, fields: { ...data.fields, project: saved } }); setEdit(undefined); setFeedback('已保存。之后新建的任务会用到。');
    } catch (error) { setFeedback(error instanceof Error ? error.message : '保存结果待核对。'); reload(v => v + 1); }
    finally { setSaving(false); }
  }}>
    <textarea aria-label="项目记忆" rows={8} value={edit.text} disabled={saving} onChange={e => setEdit({ ...edit, text: e.target.value })}/>
    {feedback && <p role="status">{feedback}</p>}
    <div className="peer-provider-actions"><button type="submit" className="ct-button" disabled={down || saving || edit.text.trim() === current.text || !fitsBot(edit.text)}>保存项目记忆</button>
      <button type="button" className="ct-button" disabled={saving} onClick={() => setEdit(undefined)}>取消编辑</button></div>
  </form>;
}
