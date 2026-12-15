import { stat } from 'node:fs/promises';
import { homedir } from 'node:os';
import { isAbsolute,resolve } from 'node:path';
import { HerdrError } from './types.js';
import type { HistoryPage,HistoryOptions } from './history.js';
import { resourceRefs } from './facts.js';
export interface ResourceQuery {session:string;resource_id:string;source_event:string;page?:HistoryOptions}
export interface ResourceCheck {
  session:string;resource_id:string;source_event:string;
  state:'available'|'unavailable'|'reference_only';path:string|null;bytes:number|null;
  reason:string|null;
}
export function validResourceQuery(q:ResourceQuery){
  if(!q||typeof q.session!=='string'||!q.session||q.session.length>256||
    typeof q.resource_id!=='string'||!/^[0-9a-f]{64}$/.test(q.resource_id)||
    typeof q.source_event!=='string'||!q.source_event||q.source_event.length>512||
    Buffer.byteLength(JSON.stringify(q))>4096)throw new HerdrError('invalid','exact bounded resource reference required');
}
export async function checkResource(page:HistoryPage,q:ResourceQuery,cwd:string|null):Promise<ResourceCheck>{
  validResourceQuery(q);
  if(page.session!==q.session)throw new HerdrError('changed','native resource session changed');
  const r=resourceRefs(page.events).find(x=>x.id===q.resource_id&&x.source_event===q.source_event);
  if(!r)throw new HerdrError('changed','resource is not in the referenced native page');
  const base={session:q.session,resource_id:q.resource_id,source_event:q.source_event};
  if(r.kind==='command'||/^https?:\/\//i.test(r.target))return {...base,state:'reference_only',path:null,bytes:null,reason:'URL or command is not opened or executed'};
  let path=r.target.startsWith('~/')?resolve(homedir(),r.target.slice(2)):r.target;
  if(!isAbsolute(path)){
    if(!cwd||!isAbsolute(cwd))return {...base,state:'unavailable',path:null,bytes:null,reason:'native cwd unavailable'};
    path=resolve(cwd,path);
  }
  try{
    const s=await stat(path);
    if(!s.isFile())return {...base,state:'unavailable',path,bytes:null,reason:'not a regular file'};
    return {...base,state:'available',path,bytes:s.size,reason:null};
  }catch{return {...base,state:'unavailable',path,bytes:null,reason:'file metadata unavailable'};}
}
