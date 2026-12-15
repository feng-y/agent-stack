import { useEffect, useRef, useState } from 'react';
import { API_BASE } from '../../api/http.ts';
import { Markdown } from '../../components/Markdown.tsx';

type Media = {sha256:string;mime:string;bytes:number};
type Event = {kind:string;text:string;native_id:string;event_id?:string;tool?:string;media?:Media;truncated:boolean};
type Resource = {id:string;kind:string;target:string;source_event:string;verification:string};
type Page = {session:string;events?:Event[];hits?:Event[];resources?:Resource[];older_cursor?:unknown;newer_cursor?:unknown;
  has_older?:boolean;has_newer?:boolean;cursor?:unknown;more?:boolean};
type Status = {model:string|null;provider:string|null;effort:string|null;context_window:number|null;usage?:{scope:string;input_tokens:number|null;output_tokens:number|null;total_tokens:number|null;cost:number|null};limitations?:string[]};
type Commands = {commands:{name:string;kind:string;source:string;description:string;availability:string;opens_screen:boolean|null}[];models:{id:string;label:string;source:string}[];partial:boolean};
type Glance = {start_known:boolean;history_partial:boolean;last_failed_command:string|null;last_test_after_edit:string;facts:{tool_calls:number;tool_results:number;observed_edit_paths:string[]}};
type Queue = {state:string;session:string|null;items:{text:string|null;event_id:string|null}[];partial:boolean;reason:string|null};
type Mode = 'history'|'search'|'resources'|'status'|'commands'|'glance'|'queue';
const labels:Record<Mode,string>={history:'历史',search:'检索',resources:'资源',status:'模型状态',commands:'命令与 Skills',glance:'本轮事实',queue:'原生队列'};
async function read<T>(address:string,operation:string,params:URLSearchParams,signal:AbortSignal):Promise<T>{
  const r=await fetch(API_BASE+'/herdr/agents/'+encodeURIComponent(address)+'/'+operation+(params.size?'?'+params:''),
    {credentials:'same-origin',signal,headers:{Accept:'application/json'}});
  if(!r.ok)throw Error('读取失败 ('+r.status+')');
  return await r.json() as T;
}
function NativeImage({address,session,event}:{address:string;session:string;event:Event}){
  const [data,setData]=useState(''),[error,setError]=useState(''),[loading,setLoading]=useState(false);
  const controller=useRef<AbortController|null>(null);
  useEffect(()=>()=>controller.current?.abort(),[]);
  async function load(){
    if(!event.media||!event.event_id)return;
    controller.current?.abort();const abort=new AbortController();controller.current=abort;setLoading(true);
    try{
      const p=new URLSearchParams({session,event_id:event.event_id,sha256:event.media.sha256});
      const r=await read<{mime:string;data:string;sha256:string}>(address,'picture',p,abort.signal);
      if(r.sha256!==event.media.sha256||!['image/png','image/jpeg','image/gif','image/webp'].includes(r.mime))throw Error('图片引用已变化');
      if(!abort.signal.aborted){setData('data:'+r.mime+';base64,'+r.data);setError('');}
    }catch(e){if(!abort.signal.aborted)setError(String(e));}
    finally{if(!abort.signal.aborted)setLoading(false);}
  }
  return data?<img src={data} alt="原生会话图片"/>:<><button disabled={loading} onClick={()=>void load()}>{loading?'读取中…':'查看原生图片'}</button>{error&&<span role="status">{error}</span>}</>;
}
export function HerdrMore({address,session}:{address:string;session:string}){
  const [mode,setMode]=useState<Mode|null>(null),[query,setQuery]=useState(''),[activeQuery,setActiveQuery]=useState('');
  const [value,setValue]=useState<Page|Status|Commands|Glance|Queue|null>(null),[error,setError]=useState(''),[loading,setLoading]=useState(false);
  const controller=useRef<AbortController|null>(null);
  useEffect(()=>()=>controller.current?.abort(),[]);
  async function load(next:Mode,direction:'older'|'newer'='older',cursor?:unknown,q=activeQuery){
    controller.current?.abort();const abort=new AbortController();controller.current=abort;
    setMode(next);setLoading(true);setError('');
    const p=new URLSearchParams();
    if(['history','search','resources'].includes(next)){
      p.set('direction',direction);if(cursor!==undefined)p.set('cursor',JSON.stringify(cursor));
      if(next==='search'){p.set('query',q);setActiveQuery(q);}
    }
    try{
      const result=await read<Page|Status|Commands|Glance|Queue>(address,next,p,abort.signal);
      if('session' in result&&result.session&&result.session!==session)throw Error('会话已切换，请刷新');
      if(!abort.signal.aborted)setValue(result);
    }catch(e){if(!abort.signal.aborted){setError(String(e));setValue(null);}}
    finally{if(!abort.signal.aborted)setLoading(false);}
  }
  function choose(next:Mode){
    setValue(null);setError('');setMode(next);
    if(next==='search'){controller.current?.abort();setLoading(false);return;}
    void load(next);
  }
  const page=value&&mode!==null&&['history','search','resources'].includes(mode)&&'session' in value?value as Page:null;
  const status=mode==='status'?value as Status|null:null,commands=mode==='commands'?value as Commands|null:null,
    glance=mode==='glance'?value as Glance|null:null,queue=mode==='queue'?value as Queue|null:null;
  return <section className="herdr-more">
    <h3>会话详情</h3>
    <div className="herdr-more-controls">{(Object.keys(labels) as Mode[]).map(m=>
      <button key={m} aria-pressed={mode===m} onClick={()=>choose(m)}>{labels[m]}</button>)}</div>
    {mode==='search'&&<form className="herdr-more-controls" onSubmit={e=>{e.preventDefault();if(query.trim()){setValue(null);void load('search','older',undefined,query);}}}>
      <input aria-label="搜索会话" value={query} maxLength={512} onChange={e=>setQuery(e.target.value)} placeholder="搜索用户与 Agent 消息"/>
      <button type="submit" disabled={!query.trim()||loading}>检索</button></form>}
    {loading&&<p role="status">读取中…</p>}{error&&<p role="status">{error}</p>}
    {!loading&&page&&<>
      {(page.events??page.hits??[]).map((e,i)=><article className="herdr-event" key={e.event_id??e.native_id+':'+i}>
        <h4>{e.kind}{e.tool?' · '+e.tool:''}</h4>
        {e.kind==='media'?<NativeImage address={address} session={page.session} event={e}/>:e.kind==='user'||e.kind==='assistant'?<Markdown text={e.text}/>:<pre>{e.text}</pre>}
        {e.truncated&&<small>内容已截断</small>}</article>)}
      {page.resources?.map(r=><p key={r.id}><b>{r.kind}</b> · {/^https?:\/\//i.test(r.target)?
        <a href={r.target} target="_blank" rel="noopener noreferrer">{r.target}</a>:<code>{r.target}</code>} <small>（{r.verification}）</small></p>)}
      {!(page.events?.length||page.hits?.length||page.resources?.length)&&<p>本页无记录。</p>}
      <div className="herdr-more-controls">
        {mode==='search'?page.more&&<button onClick={()=>void load('search','older',page.cursor)}>继续检索更早记录</button>:<>
          {page.has_older&&<button onClick={()=>void load(mode!,'older',page.older_cursor)}>更早</button>}
          {page.has_newer&&<button onClick={()=>void load(mode!,'newer',page.newer_cursor)}>更新</button>}
        </>}
      </div></>}
    {!loading&&status&&<><p>模型：{status.model??'未知'} · Provider：{status.provider??'未知'} · Effort：{status.effort??'未知'}</p>
      <p>上下文窗口：{status.context_window??'未知'}</p>{status.usage&&<p>用量（{status.usage.scope}）：输入 {status.usage.input_tokens??'未知'} / 输出 {status.usage.output_tokens??'未知'} / 总计 {status.usage.total_tokens??'未知'}；成本 {status.usage.cost??'未知'}</p>}
      {status.limitations?.map(t=><p className="herdr-muted" key={t}>{t}</p>)}</>}
    {!loading&&commands&&<><p className="herdr-muted">参考内置命令和已配置候选；不代表当前会话已加载。</p>
      {commands.commands.map((c,i)=><p key={c.name+':'+i}><code>{c.name}</code> · {c.kind} · {c.source}{c.opens_screen?' · 打开终端选择器':''} {c.description}</p>)}
      {commands.models.map(m=><p key={m.id}><code>{m.id}</code> · {m.source}</p>)}</>}
    {!loading&&queue&&<>
      <p>原生队列：{queue.state==='visible'?'已观察到':queue.state==='empty'?'为空':queue.state==='not_working'?'当前未运行':queue.state==='unsupported'?'Runtime 暂无适配':'无法确认'} · {queue.items.length} 条</p>
      {queue.partial&&<p className="herdr-muted">仅显示可观察内容，不保证队列完整。</p>}
      {queue.items.map((item,i)=><article className="herdr-event" key={item.event_id??i}><h4>排队消息 {i+1}</h4><pre>{item.text??'原生文本未完整记录'}</pre></article>)}
      <button onClick={()=>void load('queue')}>刷新队列</button>
    </>}
    {!loading&&glance&&<><p>{glance.start_known?'本轮起点已定位':'本轮起点未确定'} · {glance.facts.tool_calls} 次调用 / {glance.facts.tool_results} 次结果</p>
      {glance.last_failed_command&&<pre>{glance.last_failed_command}</pre>}<p>编辑后测试记录：{glance.last_test_after_edit}</p>
      {glance.facts.observed_edit_paths.map(p=><p key={p}><code>{p}</code></p>)}<p className="herdr-muted">原生执行事实，不是验收结论。</p></>}
  </section>;
}
