import './native-interaction.css';
import {useRef,useState} from 'react';
import {peers,type DirectRuntimeRequest,type DirectRuntimeState} from '../api/http.ts';

type Kind = 'allow'|'deny'|'input';

function NativeQuestionForm({req,disabled,answer}:{
  req:DirectRuntimeRequest;disabled:boolean;answer:(kind:Kind,values?:string[][])=>void;
}) {
  const questions=req.questions?.length ? req.questions : [{prompt:req.detail || '请输入答复'}];
  const [values,setValues]=useState<string[][]>(()=>questions.map(()=>[]));
  const change=(index:number,row:string[])=>setValues(all=>all.map((v,i)=>i===index?row:v));
  return <form className="peer-native-request" onSubmit={e=>{
    e.preventDefault();
    if(!disabled&&values.every(v=>v.some(text=>text.trim()))) answer('input',values.map(v=>v.filter(text=>text.trim())));
  }}>
    <b>Agent 提问</b>
    {questions.map((question,index)=><fieldset key={index} disabled={disabled}>
      <legend>{question.prompt}</legend>
      {question.multi && question.options?.length ? <>
        {question.options.map((option,i)=><label key={i}><input type="checkbox" checked={values[index]?.includes(option)??false}
          onChange={e=>change(index,e.target.checked ? [...values[index]!,option] : values[index]!.filter(x=>x!==option))}/>{option}</label>)}
      </> : <>
        {!!question.options?.length && <small>选项：{question.options.join(' / ')}</small>}
        <input aria-label={'答复 '+(index+1)} type={question.secret?'password':'text'} autoComplete="off" maxLength={4000}
          value={values[index]?.[0]??''} onChange={e=>change(index,[e.target.value])}/>
      </>}
    </fieldset>)}
    <button type="submit" className="ct-button" disabled={disabled || !values.every(v=>v.some(text=>text.trim()))}>回答此轮</button>
  </form>;
}

export function NativeInteraction({machine,goal,profile,runtime,fresh,refresh}:{
  machine:string;goal:string;profile:string;runtime:DirectRuntimeState;fresh:boolean;refresh:()=>void;
}) {
  const locked=useRef(false);
  const [pending,setPending]=useState<string|null>(null);
  const [sent,setSent]=useState<Record<string,string>>({});
  const handle=async(key:string,operation:()=>Promise<{admitted:boolean}>,ok:string)=>{
    if(!fresh||locked.current||sent[key])return;
    locked.current=true;setPending(key);
    try {
      const result=await operation();
      if(!result?.admitted) throw Error();
      setSent(previous=>({...previous,[key]:ok}));
    } catch {
      setSent(previous=>({...previous,[key]:'结果未确认；请核对原轮次，不要重复发送。'}));
    } finally {locked.current=false;setPending(null);refresh();}
  };
  const stop=runtime.stop;
  const stopKey=stop?'interrupt:'+runtime.epoch+':'+stop.turn:null;
  if(!runtime.requests?.length&&!stop) return null;
  return <section className="peer-native-interactions" aria-label="原生 Runtime 交互">
    {runtime.requests?.map(req=>{
      const disabled=!fresh || !req.actionable || pending!==null || Boolean(sent[req.id]) || Boolean(stop?.requested);
      const answer=(kind:Kind,values?:string[][])=>{ if(disabled)return;void handle(req.id,()=>peers.answerDirectRuntime(machine,goal,
        {profile,request:req.id,kind,answers:values?JSON.stringify(values):''}),'答复已发送，等待原生 Runtime 确认。'); };
      return <article key={req.id}>
        {req.kind==='input'&&!sent[req.id]&&<NativeQuestionForm req={req} disabled={disabled} answer={answer}/>}
        {req.kind==='approval'&&<div className="peer-native-request">
          <b>Agent 请求审批</b><p>{req.detail || '原生 Runtime 等待一次性审批。'}</p>
          <small>这里只显示请求摘要，不含完整执行参数。无法确认操作时，请先拒绝。</small>
          <button type="button" className="ct-button" disabled={disabled} onClick={()=>answer('allow')}>仅批准这次</button>
          <button type="button" className="ct-button" disabled={disabled} onClick={()=>answer('deny')}>拒绝</button>
        </div>}
        {(sent[req.id] || !req.actionable) && <small role="status">{sent[req.id] || '此请求当前不可答复，请核对原轮次。'}</small>}
      </article>;
    })}
    {stop&&stopKey&&<div className="peer-native-stop">
      <button type="button" className="ct-button" disabled={!fresh||pending!==null||stop.requested||Boolean(sent[stopKey])}
        onClick={()=>void handle(stopKey,()=>peers.interruptDirectRuntime(machine,goal,{profile,epoch:String(runtime.epoch),turn:stop.turn}),'中断请求已发送，等待原生轮次结束。')}>中断当前轮次</button>
      {(stop.requested||sent[stopKey])&&<small role="status">{sent[stopKey]||'已请求中断，等待原生轮次结果。'}</small>}
    </div>}
  </section>;
}
