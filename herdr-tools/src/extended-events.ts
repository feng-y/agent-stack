import {arr,obj,str,int,HerdrError,MAX_BODY,MAX_LINE,digest} from './types.js';
import type {NativeEvent,RecordValue,Runtime} from './types.js';

function evt(kind:NativeEvent['kind'],body:unknown,stamp:unknown,id:string,more:Partial<NativeEvent>={}):NativeEvent{
  const text=typeof body==='string'?body:JSON.stringify(body)??'';
  return {kind,text:text.slice(0,MAX_BODY),timestamp:str(stamp)??null,native_id:id,truncated:text.length>MAX_BODY,...more};
}
const grokNames:Record<string,string>={run_terminal_command:'Bash',monitor:'Bash',get_command_or_subagent_output:'Bash',
  read_file:'Read',search_replace:'Edit',write:'Write',grep:'Grep',list_dir:'Glob',web_fetch:'WebFetch',web_search:'WebSearch',
  spawn_subagent:'Agent',todo_write:'TodoWrite'};
const agyNames:Record<string,string>={run_command:'Bash',view_file:'Read',read_file:'Read',write_to_file:'Write',write_file:'Write',
  replace_file_content:'Edit',multi_replace_file_content:'Edit',grep_search:'Grep',find_by_name:'Glob',list_dir:'Glob',code_search:'Grep'};
function tag(raw:string,name:string):string|null{
  const open='<'+name+'>',close='</'+name+'>',start=raw.indexOf(open);
  if(start>=0){const end=raw.indexOf(close,start+open.length);return end<0?null:raw.slice(start+open.length,end).trim();}
  const t=raw.trim();return t.startsWith('<')||t.startsWith('[')?null:t;
}
function grokStamp(r:RecordValue,meta:RecordValue):string|null{
  const ms=typeof meta.agentTimestampMs==='number'?meta.agentTimestampMs:
    typeof r.timestamp==='number'?r.timestamp*1000:NaN;
  return Number.isFinite(ms)&&Math.abs(ms)<=8.64e15?new Date(ms).toISOString():str(r.timestamp)??null;
}
export function extendedRecord(format:Runtime,r:RecordValue):NativeEvent[]{
  if(format==='cursor'){
    if(r.type==='turn_ended')return [evt('turn_end',str(r.status)??'',null,'')];
    if(r.role!=='user'&&r.role!=='assistant')return [];
    return arr(obj(r.message).content).flatMap((raw,i)=>{
      const b=obj(raw),id=String(i);
      if(b.type==='text'){
        const text=str(b.text)??'',value=r.role==='user'?tag(text,'user_query'):text.trim();
        return value?[evt(r.role as 'user'|'assistant',value,null,id)]:[];
      }
      if(r.role==='assistant'&&b.type==='tool_use'){
        const name=str(b.name)??'tool',tool=name==='Shell'||name==='AwaitShell'?'Bash':name==='StrReplace'?'Edit':name;
        // Cursor transcript has no native result/call identity. Never infer a result.
        return [evt('tool_call',b.input??{},null,id,{tool,call_id:null})];
      }
      return [];
    });
  }
  if(format==='grok'){
    if(r.method!=='session/update'&&r.method!=='_x.ai/session/update')return [];
    const p=obj(r.params),u=obj(p.update),meta=obj(p._meta),stamp=grokStamp(r,meta),id=str(meta.eventId)??'';
    if(u.sessionUpdate==='user_message_chunk'||u.sessionUpdate==='agent_message_chunk'){
      const c=obj(u.content);return c.type==='text'&&typeof c.text==='string'?
        [evt(u.sessionUpdate==='user_message_chunk'?'user':'assistant',c.text,stamp,id)]:[];
    }
    if(u.sessionUpdate==='tool_call'){
      const call_id=str(u.toolCallId);if(!call_id)return [];
      const name=str(obj(obj(u._meta)['x.ai/tool']).name)??str(u.title)??'tool',input=obj(u.rawInput);
      return [evt('tool_call',input,stamp,id,{call_id,tool:grokNames[name]??name})];
    }
    if(u.sessionUpdate==='tool_call_update'&&(u.status==='completed'||u.status==='failed')){
      const call_id=str(u.toolCallId);if(!call_id)return [];
      const text=arr(u.content).map(x=>str(obj(obj(x).content).text)??'').filter(Boolean).join('\n')||str(obj(u.rawOutput).output_for_prompt)||'';
      return [evt('tool_result',text,stamp,id,{call_id,is_error:u.status==='failed'})];
    }
    return u.sessionUpdate==='turn_completed'?[evt('turn_end',str(u.stop_reason)??'',stamp,id)]:[];
  }
  if(format==='agy'){
    const step=int(r.step_index);if(step===undefined||step<0)return [];
    const id='ag:'+step,stamp=r.created_at,body=str(r.content)??'';
    if(r.type==='USER_INPUT'){
      const t=tag(body,'USER_REQUEST');return t?[evt('user',t,stamp,id)]:[];
    }
    if(r.type==='PLANNER_RESPONSE'){
      const rows=body.trim()?[evt('assistant',body.trim(),stamp,id)]:[];
      for(const [i,raw] of arr(r.tool_calls).entries()){
        const c=obj(raw),a=obj(c.args),name=str(c.name)??'tool',args={...a};
        // Normalize the known command/path fields without dropping native args.
        if(str(a.CommandLine))args.command=a.CommandLine;
        if(str(a.AbsolutePath)||str(a.TargetFile))args.path=a.AbsolutePath??a.TargetFile;
        rows.push(evt('tool_call',args,stamp,id+':'+i,{tool:agyNames[name]??name,call_id:id+':'+i}));
      }
      return rows;
    }
    if(r.type==='GENERIC')return [evt('tool_result',body.split('\n').filter(x=>!/^Created At: |^Completed At: /.test(x)).join('\n').trim(),stamp,id,{call_id:null,is_error:r.status==='ERROR'})];
    return r.type==='CHECKPOINT'?[evt('boundary','compaction',stamp,id)]:[];
  }
  return [];
}
export interface LocatedRecord{raw:RecordValue;offset:number}
export function completeRecords(data:Buffer):LocatedRecord[]{
  const rows:LocatedRecord[]=[];let start=0;
  while(start<data.length){
    const end=data.indexOf(10,start);if(end<0)break;
    if(end-start>MAX_LINE)throw new HerdrError('limit','structured native record exceeds bounded read');
    try{rows.push({raw:obj(JSON.parse(data.subarray(start,end).toString('utf8'))),offset:start});}
    catch{throw new HerdrError('unresolved','structured native history contains an unreadable record');}
    start=end+1;
  }
  return rows;
}
export function extendedRows(format:'grok'|'agy',data:Buffer,inode:string,
  parse:(f:Runtime,v:unknown)=>NativeEvent[]):NativeEvent[]{
  const records=completeRecords(data),rows:NativeEvent[]=[];
  if(format==='grok'){
    let prior:NativeEvent|undefined;
    for(const {raw,offset} of records){
      const update=obj(obj(raw.params).update),kind=update.sessionUpdate;
      const messages=kind==='user_message_chunk'||kind==='agent_message_chunk';
      for(const [i,e] of parse(format,raw).entries()){
        e.event_id=inode+':'+offset+':'+i;
        if(messages&&(e.kind==='user'||e.kind==='assistant')&&prior?.kind===e.kind){
          const text=prior.text+e.text;prior.truncated=prior.truncated||e.truncated||text.length>MAX_BODY;
          prior.text=text.slice(0,MAX_BODY);continue;
        }
        rows.push(e);prior=messages&&(e.kind==='user'||e.kind==='assistant')?e:undefined;
      }
      if(!messages)prior=undefined;
    }
    return rows;
  }
  // Antigravity writes steps out of order. Build an ordered projection; the
  // result belongs only to its exact sequential slot, excluding injected steps.
  const byStep=new Map<number,LocatedRecord>();
  for(const r of records){
    const step=int(r.raw.step_index);if(step===undefined||step<0)continue;
    const before=byStep.get(step);
    if(before&&digest(before.raw)!==digest(r.raw))throw new HerdrError('ambiguous','conflicting Antigravity step records');
    byStep.set(step,r);
  }
  const steps=[...byStep.keys()].sort((a,b)=>a-b),slots=new Map<number,string>();
  for(const step of steps){
    const r=byStep.get(step)!.raw;
    if(r.type!=='PLANNER_RESPONSE')continue;
    let next=step+1;
    for(let i=0;i<arr(r.tool_calls).length;i++){
      while(byStep.has(next)&&!['GENERIC','USER_INPUT','PLANNER_RESPONSE'].includes(String(byStep.get(next)!.raw.type)))next++;
      if(byStep.get(next)?.raw.type!=='GENERIC')break;
      if(slots.has(next))throw new HerdrError('ambiguous','overlapping Antigravity tool results');
      slots.set(next,'ag:'+step+':'+i);next++;
    }
  }
  for(const step of steps){
    const {raw,offset}=byStep.get(step)!;
    for(const [i,e] of parse(format,raw).entries()){
      e.event_id=inode+':'+offset+':'+i;
      if(e.kind==='tool_result')e.call_id=slots.get(step)??null;
      rows.push(e);
    }
  }
  return rows;
}
