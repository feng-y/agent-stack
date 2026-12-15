import { obj, str, digest } from './types.js';
import type { NativeEvent, Observation } from './types.js';
import { observations } from './observation.js';

export type ResourceKind='pull_request'|'merge_request'|'issue'|'document'|'artifact'|'file'|'url'|'command';
export interface ResourceRef {
  id:string; kind:ResourceKind; target:string; source_event:string; timestamp:string|null;
  origin:'assistant_reference'|'observed_tool_call'; verification:'mentioned'|'observed';
}
export interface TurnFacts {
  scope:'latest_observed_turn'; start_event:string|null; start_known:boolean; end_event:string|null;
  ended:boolean; history_partial:boolean; facts:Observation; last_failed_command:string|null;
  last_test_after_edit:'observed'|'not_observed'|'unknown'; resources:ResourceRef[];
}
const source=(r:NativeEvent)=>r.event_id||r.native_id;
function classify(target:string):ResourceKind{
  if(/^https?:\/\//i.test(target)){
    try{
      const u=new URL(target);
      if(/\/(?:-\/)?merge_requests\/\d+(?:\/|$)/.test(u.pathname))return 'merge_request';
      if(/\/pull\/\d+(?:\/|$)/.test(u.pathname))return 'pull_request';
      if(/\/(?:-\/)?issues\/\d+(?:\/|$)/.test(u.pathname))return 'issue';
    }catch{/* keep as mentioned URL */}
    if(/\.(?:md|pdf|docx?|xlsx?|pptx?|html?)(?:[?#]|$)/i.test(target))return 'document';
    if(/\.(?:png|jpe?g|webp|svg|zip|tgz|whl|json)(?:[?#]|$)/i.test(target))return 'artifact';
    return 'url';
  }
  if(/\.(?:md|pdf|docx?|xlsx?|pptx?|html?)$/i.test(target))return 'document';
  if(/\.(?:png|jpe?g|webp|svg|zip|tgz|whl|json)$/i.test(target))return 'artifact';
  return 'file';
}
function argumentsOf(row:NativeEvent){
  try{return obj(JSON.parse(row.text));}catch{return {};}
}
const shellTools=new Set(['Bash','bash','exec_command','shell','exec','local_shell']);
const fileTools=new Set(['Edit','Write','MultiEdit','edit','write','Read','read']);
/** Observed references are pointers, never permission to open or execute them. */
export function resourceRefs(events:NativeEvent[]):ResourceRef[]{
  const result=new Map<string,ResourceRef>();
  const add=(r:NativeEvent,target:string,kind:ResourceKind,origin:ResourceRef['origin'])=>{
    if(!target||target.length>4000)return;
    const id=digest({kind,target});
    result.set(id,{id,kind,target,source_event:source(r),timestamp:r.timestamp,origin,
      verification:origin==='observed_tool_call'?'observed':'mentioned'});
  };
  for(const r of events){
    if(r.kind==='assistant'){
      // Inline code/fences are not interpreted as links. Fenced shell blocks
      // are separately surfaced as mentioned commands, not executed.
      for(const m of r.text.matchAll(/^(\x60{3,})(?:bash|sh|shell|zsh)\s*\n([\s\S]*?)^\1\s*$/gmi))
        for(const line of (m[2]??'').split('\n'))if(line.trim()&&!line.trim().startsWith('#'))add(r,line.trim(),'command','assistant_reference');
      const plain=r.text.replace(/^\x60{3,}[\s\S]*?^\x60{3,}\s*$/gm,' ').replace(/\x60[^\x60\n]*\x60/g,' ');
      for(const m of plain.matchAll(/https?:\/\/[^\s<>"']+/g)){
        const target=m[0].replace(/[.,;:)\]}。，；：]+$/,'');
        add(r,target,classify(target),'assistant_reference');
      }
      for(const m of plain.matchAll(/(?:^|[\s(])((?:\/|~\/|\.{1,2}\/|[\w.-]+\/)[^\s<>"')]+\.(?:md|pdf|html?|docx?|xlsx?|pptx?|png|jpe?g|webp|svg|json|ts|py|rs|zip|tgz|whl))(?=$|[\s),.;:])/gmi)){
        const target=m[1]!;add(r,target,classify(target),'assistant_reference');
      }
    }
    if(r.kind==='tool_call'&&!r.truncated){
      const a=argumentsOf(r),tool=r.tool??'';
      if(shellTools.has(tool)){
        const command=str(a.command)??str(a.cmd);
        if(command)add(r,command,'command','observed_tool_call');
      }
      if(fileTools.has(tool)){
        const target=str(a.file_path)??str(a.path);
        if(target)add(r,target,classify(target),'observed_tool_call');
      }
    }
  }
  return [...result.values()].slice(-100);
}
export function turnFacts(events:NativeEvent[],historyPartial:boolean):TurnFacts{
  const start=events.findLastIndex(e=>e.kind==='user');
  const turn=events.slice(Math.max(0,start));
  const results=new Map(turn.filter(e=>e.kind==='tool_result'&&e.call_id).map(e=>[e.call_id!,e]));
  let lastEdit=-1,lastTest=-1,lastFailed:string|null=null;
  for(let i=0;i<turn.length;i++){
    const e=turn[i]!;
    if(e.kind!=='tool_call'||!e.call_id)continue;
    const outcome=results.get(e.call_id),tool=e.tool??'';
    if(outcome?.is_error===false&&['Edit','Write','MultiEdit','edit','write','apply_patch'].includes(tool))lastEdit=i;
    if(!shellTools.has(tool))continue;
    const a=argumentsOf(e),command=str(a.command)??str(a.cmd)??'';
    if(outcome?.is_error===true)lastFailed=command||e.text;
    if(outcome&&/\b(?:pytest|unittest|cargo test|go test|npm (?:run )?test|pnpm (?:run )?test|ctest)\b/.test(command))lastTest=i;
  }
  return {scope:'latest_observed_turn',start_event:start>=0?source(turn[0]!):null,start_known:start>=0,
    end_event:turn.length?source(turn.at(-1)!):null,ended:turn.some(e=>e.kind==='turn_end'),
    history_partial:historyPartial&&start<0,facts:observations(turn),last_failed_command:lastFailed,
    last_test_after_edit:start<0||lastEdit<0?'unknown':lastTest>lastEdit?'observed':'not_observed',
    resources:resourceRefs(turn)};
}
