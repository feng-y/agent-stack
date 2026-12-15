import { open } from 'node:fs/promises';
import type { FileHandle } from 'node:fs/promises';
import { digest, int, obj, HerdrError, MAX_READ, MAX_LINE, MAX_EVENTS, structuredRuntime } from './types.js';
import type { NativeEvent, SessionRef } from './types.js';
import { readSlice, anchor, byteSize, structuredRows, parseRecord, runningCell, linkCodexCells } from './transcript.js';

const PAGE_BYTES = 240_000;
export type HistoryDirection = 'older' | 'newer';
export interface HistoryCursor {
  version: 1; binding: string; inode: string; position: number; anchor: string;
}
export interface HistoryOptions {direction?: HistoryDirection; cursor?: HistoryCursor; limit?: number}
export interface HistoryPage {
  session: string; events: NativeEvent[]; older_cursor: HistoryCursor; newer_cursor: HistoryCursor;
  has_older: boolean; has_newer: boolean; scanned_bytes: number; incomplete_tail: boolean;
}
export interface SearchPage {
  session: string; query: string; hits: NativeEvent[]; cursor: HistoryCursor;
  direction: HistoryDirection; more: boolean; scanned_events: number; scanned_bytes: number;
  incomplete_tail: boolean; scope: 'normalized_text';
}
function fail(message: string): never {throw new HerdrError('changed', message);}
function cursorValue(token:string,inode:string,position:number,hash:string):HistoryCursor {
  return {version:1,binding:token,inode,position,anchor:hash};
}
function cursorPosition(raw: unknown,token:string,inode:string,upper:number):number|undefined {
  if (raw===undefined) return undefined;
  const c=obj(raw), pos=int(c.position);
  if(c.version!==1 || c.binding!==token || c.inode!==inode || pos===undefined || pos<0 || pos>upper ||
    typeof c.anchor!=='string' || !/^[0-9a-f]{64}$/.test(c.anchor)) fail('history cursor is no longer bound to the current session');
  return pos;
}
function parseLine(ref:SessionRef,raw:Buffer,position:number,inode:string):NativeEvent[] {
  if(raw.length>MAX_LINE) throw new HerdrError('limit','native record exceeds bounded read');
  let rows:NativeEvent[];
  try{rows=parseRecord(ref.format,JSON.parse(raw.toString('utf8')));}
  catch{rows=[{kind:'gap',text:'unreadable native record',timestamp:null,native_id:String(position),truncated:false}];}
  rows.forEach((r,i)=>{r.event_id=inode+':'+position+':'+i;});
  return rows;
}
function validateGroup(rows:NativeEvent[],limit:number):number {
  const bytes=byteSize(rows);
  if(rows.length>limit || bytes>PAGE_BYTES) throw new HerdrError('limit','one record exceeds the requested page; increase the event limit');
  return bytes;
}
async function verifyRange(f:FileHandle,start:number,observed:Buffer,inode:string) {
  const st=await f.stat({bigint:true});
  if(st.dev+':'+st.ino!==inode || st.size<BigInt(start+observed.length)) fail('native file changed during history read');
  if(observed.length && !observed.equals(await readSlice(f,start,observed.length))) fail('native bytes changed during history read');
}
function params(options:HistoryOptions) {
  const direction=options.direction??'older',limit=options.limit??80;
  if(direction!=='older'&&direction!=='newer')throw new HerdrError('invalid','history direction must be older or newer');
  if(!Number.isInteger(limit)||limit<1||limit>MAX_EVENTS)throw new HerdrError('invalid','limit must be 1–200');
  return {direction,limit};
}

/** History cursors are separate from the live feed cursor. They name an exact
 * record boundary in the currently resolved log; no caller supplies a path. */
export async function readHistory(ref:SessionRef,binding:unknown,options:HistoryOptions={}):Promise<HistoryPage>{
  const {direction,limit}=params(options),f=await open(ref.path,'r');
  try{
    const st=await f.stat({bigint:true}),inode=st.dev+':'+st.ino,size=Number(st.size);
    if(!Number.isSafeInteger(size))throw new HerdrError('limit','native file too large');
    if(structuredRuntime(ref.format)){
      if(size>MAX_READ)throw new HerdrError('limit','structured native session exceeds bounded history read');
      const data=await readSlice(f,0,size);
      if(data.length!==size)fail('Pi log changed during history read');
      const rows=structuredRows(data,ref,inode),token=digest({binding,leaf:ref.leaf??null});
      const at=cursorPosition(options.cursor,token,inode,rows.length);
      const prefix=(n:number)=>digest(rows.slice(0,n));
      if(at!==undefined&&options.cursor?.anchor!==prefix(at))fail('Pi branch changed; restart history');
      const position=at??(direction==='older'?rows.length:0);
      let start=position,end=position,bytes=0;
      while(direction==='older'?start>0:end<rows.length){
        const row=rows[direction==='older'?start-1:end]!,cost=byteSize([row]);
        if(end-start>=limit||bytes+cost>PAGE_BYTES)break;
        if(direction==='older')start--;else end++;
        bytes+=cost;
      }
      await verifyRange(f,0,data,inode);
      return {session:ref.session,events:rows.slice(start,end),older_cursor:cursorValue(token,inode,start,prefix(start)),
        newer_cursor:cursorValue(token,inode,end,prefix(end)),has_older:start>0,has_newer:end<rows.length,
        scanned_bytes:size,incomplete_tail:size>0&&data.at(-1)!==10};
    }

    // Cursor validity checks include the original file header and a bounded
    // anchor at the exact record boundary. Appends do not invalidate history.
    const header=await readSlice(f,0,Math.min(size,MAX_LINE+1));
    const headerEnd=header.indexOf(10);
    const token=digest({binding,header:digest(headerEnd>=0?header.subarray(0,headerEnd+1).toString('base64'):'')});
    const at=cursorPosition(options.cursor,token,inode,size);
    if(at!==undefined){
      if(at>0&&(await readSlice(f,at-1,1))[0]!==10)fail('history cursor is not a record boundary');
      if(options.cursor?.anchor!==await anchor(f,at))fail('native history cursor anchor changed');
    }

    let start:number,end:number,scanStart:number,scanEnd:number,incomplete=false;
    const groups:NativeEvent[][]=[];let count=0,bytes=0;
    if(direction==='older'){
      const boundary=at??size,base=Math.max(0,boundary-MAX_READ);
      const data=await readSlice(f,base,boundary-base);
      if(data.length!==boundary-base)fail('native log shortened during history read');
      const firstComplete=base===0||(await readSlice(f,base-1,1))[0]===10;
      const lower=firstComplete?0:data.indexOf(10)+1;
      if(!firstComplete&&lower===0)throw new HerdrError('limit','no complete native record in history window');
      let p=at===undefined?data.lastIndexOf(10)+1:data.length;
      incomplete=at===undefined&&p<data.length;
      if(p===0&&boundary>0&&base>0)throw new HerdrError('limit','no complete native record in history window');
      if(p<lower)throw new HerdrError('limit','native record exceeds history window');
      const initial=p;
      while(p>lower){
        const previous=p>1?data.lastIndexOf(10,p-2):-1;
        const line=Math.max(lower,previous+1);
        const rows=parseLine(ref,data.subarray(line,p-1),base+line,inode);
        if(count>0&&count+rows.length>limit)break;
        const cost=validateGroup(rows,limit);
        if(count+rows.length>limit||bytes+cost>PAGE_BYTES)break;
        groups.push(rows);count+=rows.length;bytes+=cost;p=line;
        if(count>=limit)break;
      }
      start=base+p;end=base+initial;scanStart=start;scanEnd=end;
      await verifyRange(f,scanStart,data.subarray(p,initial),inode);
      groups.reverse();
    }else{
      const boundary=at??0, data=await readSlice(f,boundary,Math.min(MAX_READ,size-boundary));
      if(data.length!==Math.min(MAX_READ,size-boundary))fail('native log shortened during history read');
      let p=0;
      while(p<data.length){
        const newline=data.indexOf(10,p);
        if(newline<0){
          if(data.length-p>MAX_LINE)throw new HerdrError('limit','native record exceeds bounded read');
          incomplete=boundary+data.length===size;
          break;
        }
        const rows=parseLine(ref,data.subarray(p,newline),boundary+p,inode);
        if(count>0&&count+rows.length>limit)break;
        const cost=validateGroup(rows,limit);
        if(count+rows.length>limit||bytes+cost>PAGE_BYTES)break;
        groups.push(rows);count+=rows.length;bytes+=cost;p=newline+1;
        if(count>=limit)break;
      }
      start=boundary;end=boundary+p;scanStart=start;scanEnd=end;
      await verifyRange(f,scanStart,data.subarray(0,p),inode);
    }
    // A trailing incomplete line is not another page of completed events.
    const hasNewer=end<size&&(!incomplete||direction==='older'&&end<(at??size)&&at!==undefined);
    const events=groups.flat();
    // Match inspect/readEvents: a running cell can be confirmed only from a
    // complete session read, even when this history page is a smaller slice.
    if(ref.format==='codex'&&events.some(e=>e.kind==='tool_result'&&runningCell(e.text))&&size<=MAX_READ){
      try{
        const data=await readSlice(f,0,size);
        if(data.length===size&&data.at(-1)===10){
          const evidence:NativeEvent[]=[];let p=0;
          while(p<data.length){
            const lineEnd=data.indexOf(10,p);
            if(lineEnd<0)break;
            evidence.push(...parseLine(ref,data.subarray(p,lineEnd),p,inode));
            p=lineEnd+1;
          }
          if(p===data.length){await verifyRange(f,0,data,inode);linkCodexCells(events,evidence);}
        }
      }catch{/* incomplete, changed or oversized evidence stays unknown */}
    }
    return {session:ref.session,events,older_cursor:cursorValue(token,inode,start,await anchor(f,start)),
      newer_cursor:cursorValue(token,inode,end,await anchor(f,end)),has_older:start>0,has_newer:hasNewer,
      scanned_bytes:scanEnd-scanStart,incomplete_tail:incomplete};
  }finally{await f.close();}
}
export function searchPage(page:HistoryPage,query:string,direction:HistoryDirection):SearchPage{
  if(typeof query!=='string'||!query.trim()||query.length>512)throw new HerdrError('invalid','bounded nonempty search query required');
  const q=query.toLowerCase();
  const hits=page.events.filter(e=>(e.kind==='user'||e.kind==='assistant')&&e.text.toLowerCase().includes(q));
  return {session:page.session,query,hits:direction==='older'?hits.reverse():hits,
    cursor:direction==='older'?page.older_cursor:page.newer_cursor,direction,
    more:direction==='older'?page.has_older:page.has_newer,scanned_events:page.events.length,
    scanned_bytes:page.scanned_bytes,incomplete_tail:page.incomplete_tail,scope:'normalized_text'};
}
