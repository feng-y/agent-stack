import { useRef, useState } from 'react';
import { peers, type PipelineDefinition, type PipelineTemplateEntry, type PipelineTemplateWrite } from '../api/http.ts';
import { useRead } from './useRead.ts';

type Draft = PipelineDefinition & {slug:string;expect:number};
const newDraft = ():Draft => ({slug:'',expect:0,name:'',stages:[{id:'',title:'',acceptance:''}]});
const idPattern = /^[a-z][a-z0-9-]{0,31}$/;
const plain = (value:string) => !/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/u.test(value);

export function PipelineCatalog({machine, defaultPipeline, onPublished}: {
  machine:string; defaultPipeline?:string; onPublished:()=>void;
}) {
  const [read] = useState(() => (signal:AbortSignal) => peers.pipelineTemplates(machine, signal));
  const [revision, refresh] = useState(0);
  const {data,down,setData} = useRead(read, revision);
  const [form,setForm] = useState<Draft>();
  const [pending,setPending] = useState<PipelineTemplateWrite>();
  const [message,setMessage] = useState('');
  const [saving,setSaving] = useState(false);
  const lock = useRef(false);
  const update = (row:PipelineTemplateEntry) => setData({templates:[
    ...(data?.templates ?? []).filter(e=>e.slug!==row.slug),row,
  ].sort((a,b)=>a.slug.localeCompare(b.slug))});
  const save = async (request:PipelineTemplateWrite) => {
    if (down || !data || lock.current) return;
    lock.current=true; setSaving(true); setMessage('');
    try {
      const receipt=await peers.writePipelineTemplate(machine,request);
      if(receipt.slug!==request.slug || receipt.revision<=request.expect) throw Error('未核对到版本回执。');
      const last=receipt.versions.at(-1);
      if (request.action==='draft' && (!receipt.draft || receipt.draft.name!==request.definition.name ||
        Boolean(receipt.draft.chiefAccepts)!==Boolean(request.definition.chiefAccepts) ||
        receipt.draft.stages.length!==request.definition.stages.length || receipt.draft.stages.some((s,i)=>{
          const expected=request.definition.stages[i]; return !expected || s.id!==expected.id || s.title!==expected.title || s.acceptance!==expected.acceptance;
        }))) throw Error('未核对到草稿内容。');
      if (request.action==='discard' && receipt.draft) throw Error('未核对到丢弃回执。');
      if (request.action==='publish' && (!last || last.state!=='published' || receipt.draft)) throw Error('未核对到发布回执。');
      if (request.action==='retire' && receipt.versions[request.version-1]?.state!=='retired') throw Error('未核对到停用回执。');
      if (request.action==='discard' && !receipt.versions.length) setData({templates:data.templates.filter(e=>e.slug!==receipt.slug)}); else update(receipt);
      setForm(undefined); setPending(undefined);
      if(request.action!=='draft') onPublished();
      setMessage(request.action==='draft'?'草稿已保存，尚未发布。':request.action==='publish'
        ? `已发布 ${last?.id}。默认模板未更改。`:request.action==='discard'?'草稿已丢弃。':'版本已停用，历史任务保留原版本。');
    } catch(error) {
      setPending(undefined); refresh(n=>n+1);
      setMessage(error instanceof Error?error.message:'未确认保存结果，已请求重新读取。');
    } finally {lock.current=false;setSaving(false);}
  };
  const startEdit=(row:PipelineTemplateEntry) => {
    const definition=row.draft ?? row.versions.at(-1);
    if (definition) {
      setForm({slug:row.slug,expect:row.revision,name:definition.name,stages:definition.stages,chiefAccepts:definition.chiefAccepts});
      setMessage('');
    }
  };
  const changeStage=(index:number,key:'id'|'title'|'acceptance',value:string) => {
    if(form) setForm({...form,stages:form.stages.map((s,i)=>i===index?{...s,[key]:value}:s)});
  };
  return <section className="peer-settings-card peer-pipeline-catalog" aria-label="工作区 Pipeline 生命周期">
    <div className="peer-settings-section-head">
      <div><h3>自己的模板</h3><p>先存草稿，再发布版本；发布后可以设为默认。</p></div>
      <button type="button" className="ct-button" disabled={down||!data||saving||Boolean(form||pending)}
        onClick={()=>{setForm(newDraft());setMessage('');}}>新建 Pipeline</button>
    </div>
    {down ? <p role="status">此 Core 暂不可读取模板目录。<button type="button" className="ct-button" onClick={()=>refresh(n=>n+1)}>重试目录</button></p>
      : !data ? <p role="status">正在读取模板目录…</p> : <>
        {!data.templates.length && !form && <p>还没有自己的模板。</p>}
        {data.templates.map(row=><details key={row.slug}><summary>{row.draft?.name??row.versions.at(-1)?.name??row.slug} · {row.slug}</summary>
          {row.draft && <p><strong>未发布草稿</strong></p>}
          <button type="button" className="ct-button" disabled={saving||Boolean(form||pending)}
            onClick={()=>startEdit(row)}>{row.draft?'编辑草稿':'从最新版本起草'}</button>
          {row.draft && <button type="button" className="ct-button" disabled={saving||Boolean(form||pending)}
            onClick={()=>setPending({action:'publish',slug:row.slug,expect:row.revision})}>发布草稿</button>}
          {row.draft && <button type="button" className="ct-button" disabled={saving||Boolean(form||pending)}
            onClick={()=>setPending({action:'discard',slug:row.slug,expect:row.revision})}>丢弃草稿</button>}
          <ol aria-label={row.slug+' 的版本'}>{row.versions.map((v,index)=><li key={v.id}>
            <span>{v.id} · {v.state==='published'?'已发布':'已停用'}{v.id===defaultPipeline?' · 当前默认':''}</span>
            {v.state==='published' && v.id!==defaultPipeline && defaultPipeline && <button type="button" className="ct-button"
              disabled={saving||Boolean(form||pending)}
              onClick={()=>setPending({action:'retire',slug:row.slug,expect:row.revision,version:index+1})}>停用 {v.id}</button>}
            <details><summary>查看阶段 {v.id}</summary>{v.chiefAccepts && <p>最终验收：Chief 可代为验收</p>}<ol>{v.stages.map(s=><li key={s.id}><b>{s.title}</b><p>{s.acceptance}</p></li>)}</ol></details>
          </li>)}</ol>
        </details>)}
        {pending && <div className="peer-settings-preview" role="group" aria-label="确认模板操作">
          <p>{pending.action==='publish' ? `发布 ${pending.slug} 将生成不可变的新版本，不会改默认值。`
            : pending.action==='discard' ? `丢弃 ${pending.slug} 的草稿。已发布的版本不受影响。`
            : `停用 ${pending.slug} 的第 ${pending.action==='retire'?pending.version:0} 个版本后，已有任务仍保留原版本。`}</p>
          <button type="button" className="ct-button" disabled={saving} onClick={()=>void save(pending)}>{pending.action==='publish'?'确认发布':pending.action==='discard'?'确认丢弃':'确认停用'}</button>
          <button type="button" className="ct-button" disabled={saving} onClick={()=>setPending(undefined)}>取消</button>
        </div>}
        {form && <form aria-label="Pipeline 草稿" onSubmit={e=>{
          e.preventDefault(); const {slug,expect,name,stages,chiefAccepts}=form;
          const definition={name:name.trim(),stages:stages.map(v=>({id:v.id.trim(),title:v.title.trim(),acceptance:v.acceptance.trim()})),
            ...(chiefAccepts?{chiefAccepts:true}:{})};
          if(!idPattern.test(slug)||!definition.name||!plain(definition.name)||
            definition.stages.some(s=>!idPattern.test(s.id)||!s.title||!s.acceptance||!plain(s.title)||!plain(s.acceptance))||
            new Set(definition.stages.map(s=>s.id)).size!==definition.stages.length) {
            setMessage('模板和阶段标识须以小写字母开头，只含小写字母、数字或短横线；阶段标识不能重复，名称和验收条件须填写单行文字。'); return;
          }
          void save({action:'draft',slug,expect,definition});
        }}>
          <label>模板标识<input value={form.slug} required maxLength={32} disabled={saving||form.expect>0}
            placeholder="例如 team-delivery" onChange={e=>setForm({...form,slug:e.target.value})}/></label>
          <label>模板名称<input value={form.name} required maxLength={100} disabled={saving}
            onChange={e=>setForm({...form,name:e.target.value})}/></label>
          <label className="peer-settings-check"><input type="checkbox" checked={Boolean(form.chiefAccepts)} disabled={saving}
            onChange={e=>setForm({...form,chiefAccepts:e.target.checked})}/> 允许 Chief 代为验收</label>
          <p>勾选后，每条验收条件仍须有合格证据。不勾选则由你验收。</p>
          {form.stages.map((s,i)=><fieldset key={i} disabled={saving}>
            <legend>阶段 {i+1}</legend>
            <label>阶段标识<input required maxLength={32} value={s.id} onChange={e=>changeStage(i,'id',e.target.value)}/></label>
            <label>阶段名称<input required maxLength={100} value={s.title} onChange={e=>changeStage(i,'title',e.target.value)}/></label>
            <label>验收条件<input required maxLength={320} value={s.acceptance} onChange={e=>changeStage(i,'acceptance',e.target.value)}/></label>
            <button type="button" className="ct-button" disabled={form.stages.length===1}
              onClick={()=>setForm({...form,stages:form.stages.filter((_,j)=>i!==j)})}>移除阶段 {i+1}</button>
          </fieldset>)}
          <div className="peer-provider-actions"><button type="button" className="ct-button" disabled={saving||form.stages.length>=8}
            onClick={()=>setForm({...form,stages:[...form.stages,{id:'',title:'',acceptance:''}]})}>添加阶段</button>
          <button type="submit" className="ct-button" disabled={saving}>保存草稿</button>
          <button type="button" className="ct-button" disabled={saving} onClick={()=>{setForm(undefined);setMessage('');}}>取消草稿编辑</button></div>
        </form>}
      </>}
    {message && <p role="status">{message}</p>}
  </section>;
}
