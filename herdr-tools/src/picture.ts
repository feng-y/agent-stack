import { open } from 'node:fs/promises';
import { HerdrError,MAX_LINE,MAX_READ,isTreeRuntime } from './types.js';
import type { SessionRef,MediaRef,RecordValue } from './types.js';
import { readSlice,parseRecord,piBranchRecords } from './transcript.js';
import { imagesInRecord } from './media.js';
export interface PictureQuery {session:string;event_id:string;sha256:string}
export interface PictureResult extends MediaRef {session:string;event_id:string;data:string}
export function validPictureQuery(q:PictureQuery):void{
  if(!q||typeof q.session!=='string'||!q.session||q.session.length>256||
    typeof q.event_id!=='string'||!q.event_id||q.event_id.length>512||
    typeof q.sha256!=='string'||!/^[0-9a-f]{64}$/.test(q.sha256))throw new HerdrError('invalid','exact native image reference required');
}
export async function readPicture(ref:SessionRef,query:PictureQuery,inode:string):Promise<PictureResult>{
  validPictureQuery(query);
  if(ref.session!==query.session)throw new HerdrError('changed','native session changed');
  const f=await open(ref.path,'r');
  try{
    const st=await f.stat({bigint:true}),size=Number(st.size);
    if(st.dev+':'+st.ino!==inode||!Number.isSafeInteger(size))throw new HerdrError('changed','native log changed');
    let record:RecordValue|undefined,offset=0,data:Buffer,index:number;
    if(isTreeRuntime(ref.format)){
      if(size>MAX_READ)throw new HerdrError('limit','Pi log exceeds bounded picture read');
      data=await readSlice(f,0,size);
      const split=query.event_id.lastIndexOf(':');
      if(split<1)throw new HerdrError('invalid','invalid Pi event id');
      const id=query.event_id.slice(0,split);index=Number(query.event_id.slice(split+1));
      record=piBranchRecords(data,ref).find(r=>r.id===id);
    }else{
      const m=/^(\d+:\d+):(\d+):(\d+)$/.exec(query.event_id);
      if(!m||m[1]!==inode)throw new HerdrError('changed','native image event does not match log inode');
      offset=Number(m[2]);index=Number(m[3]);
      if(!Number.isSafeInteger(offset)||offset<0||offset>=size||(offset>0&&(await readSlice(f,offset-1,1))[0]!==10))
        throw new HerdrError('changed','native image event boundary changed');
      const raw=await readSlice(f,offset,Math.min(size-offset,MAX_LINE+1)),end=raw.indexOf(10);
      if(end<0||end>MAX_LINE)throw new HerdrError('limit','native image record incomplete or oversized');
      data=raw.subarray(0,end+1);
      try{record=JSON.parse(data.toString('utf8'));}catch{throw new HerdrError('changed','native image record changed');}
    }
    if(!record||!Number.isSafeInteger(index)||index<0)throw new HerdrError('changed','native image event not found');
    const e=parseRecord(ref.format,record)[index],media=e?.media;
    if(e?.kind!=='media'||!media||media.sha256!==query.sha256)throw new HerdrError('changed','native image fingerprint changed');
    const image=imagesInRecord(ref.format,record)[media.index];
    if(!image||image.ref.sha256!==media.sha256)throw new HerdrError('changed','native image data changed');
    if(!data.equals(await readSlice(f,offset,data.length)))throw new HerdrError('changed','native image record rewritten');
    return {...image.ref,session:ref.session,event_id:query.event_id,data:image.data};
  }finally{await f.close();}
}
