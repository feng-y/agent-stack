import {open,mkdir,readFile,rename,unlink} from 'node:fs/promises';
import {join} from 'node:path';
import {randomUUID} from 'node:crypto';
import {digest,HerdrError,MAX_READ,MAX_LINE,obj,str} from './types.js';
import type {SessionRef} from './types.js';
import {readSlice} from './transcript.js';

export interface QueueItem {text:string|null;event_id:string|null}
export interface QueueSnapshot {
  state:'visible'|'empty'|'not_working'|'unknown'|'unsupported';
  agent:string;session:string|null;binding:string|null;request_id:string|null;
  items:QueueItem[];source:'log_and_screen'|'log'|'screen_only'|'none';
  partial:boolean;pullable:boolean;pulls_all:boolean;reason:string|null;
}
export interface QueueReceipt {
  binding:string;request_id:string;state:'pulling'|'pulled'|'partial'|'unconfirmed';
  text:string;keys_sent:number;reason:string|null;atomic_session_check:false;
}
export interface QueueLog {items:QueueItem[];complete:boolean;inode:string}
const CLAUDE_HINT='ctrl+enter to send now';
const PLACEHOLDER='Press up to edit queued messages';
const lines=(s:string)=>s.replace(/\r\n/g,'\n').split('\n');
const trailing=(s:string)=>s.replace(/\u00a0/g,' ').trimEnd();
const rule=(s:string)=>/^─{10,}$/.test(s.trim());
const compact=(s:string)=>s.replace(/\s/g,'');
// Only characters with known terminal width. Ambiguous-width symbols,
// combining characters, and emoji need real display evidence before a pull.
function knownColumns(text:string):number|null{
  let width=0;
  for(const ch of text){
    const cp=ch.codePointAt(0)!;
    if(cp>=0x20&&cp<=0x7e)width++;
    else if((cp>=0x2e80&&cp<=0x303e)||(cp>=0x3041&&cp<=0x30ff)||
      (cp>=0x3400&&cp<=0x4dbf)||(cp>=0x4e00&&cp<=0x9fff)||
      (cp>=0xac00&&cp<=0xd7a3)||(cp>=0xf900&&cp<=0xfaff)||
      (cp>=0xff01&&cp<=0xff60))width+=2;
    else return null;
  }
  return width;
}
function emptyRows(a:string[]){return a.length===0||a.every(x=>!x.trim());}
export function claudeBox(screen:string):{rows:string[];width:number;room:number}|null{
  const ls=lines(screen),rules=ls.map((s,i)=>rule(s)?i:-1).filter(i=>i>=0);
  if(rules.length<2)return null;
  const a=rules.at(-2)!,b=rules.at(-1)!,inside=ls.slice(a+1,b);
  if(!inside.length||!/^❯(?:[ \u00a0]|$)/.test(inside[0]!))return null;
  const rows=inside.map((s,i)=>i===0?s.slice(2):/^[ \u00a0]{2}/.test(s)?s.slice(2):s);
  return {rows,width:ls[b]!.trim().length-4,room:Math.min(ls.length,60)-(ls.length-b)-2};
}
export function claudeQueueScreen(screen:string):{items:string[];empty:boolean}|null{
  const ls=lines(screen),hint=ls.findLastIndex(s=>s.trim()===CLAUDE_HINT);
  const box=claudeBox(screen);
  if(hint<0){
    // Claude 2.1.341 shows only the placeholder above the composer; the
    // pending text itself remains exact only in the queue-operation log.
    if(box&&box.rows.map(x=>x.trimEnd()).join('\n')===PLACEHOLDER)return {items:[],empty:true};
    return null;
  }
  if(!box)return null;
  const groups:string[]=[],cont:string[]=[];
  for(let i=hint-1;i>=0;i--){
    const l=ls[i]!;
    if(l.startsWith('❯ ')){
      const rows=[trailing(l.slice(2)),...cont.reverse()];
      if(groups.length&&rows.at(-1)==='')rows.pop();
      groups.unshift(rows.join('\n'));cont.length=0;
    }else if(!l.trim()&&(groups.length||cont.length))cont.push('');
    else if(l.startsWith('  ')&&l.trim())cont.push(trailing(l.slice(2)));
    else break;
  }
  if(!groups.length)return null;
  return {items:groups,empty:emptyRows(box.rows)||box.rows.join('\n')===PLACEHOLDER};
}
function codexQueue(screen:string):string[]|null{
  const ls=lines(screen),head=ls.findLastIndex(l=>l.trim()==='• Queued follow-up inputs');
  if(head<0)return null;
  const out:string[]=[];
  let margin=0,ended=false;
  for(const line of ls.slice(head+1)){
    const s=line.trim();
    if(s==='⇧← edit last queued message'){ended=true;break;}
    if(s.startsWith('↳ ')){margin=line.indexOf('↳')+2;out.push(trailing(s.slice(2)));}
    else if(s&&out.length&&line.startsWith(' '.repeat(margin)))out[out.length-1]+='\n'+trailing(line.slice(margin));
    else break;
  }
  return ended&&out.length?out:null;
}
function grokQueue(screen:string):string[]|null{
  const ls=lines(screen);
  if(!ls.findLast(l=>l.trim())?.includes('Ctrl+;:queue'))return null;
  const box=ls.findLastIndex(l=>l.trim().startsWith('╭'));
  if(box<0)return null;
  const row=(s:string)=>/^ {4}#(\d+) (.+)$/.exec(trailing(s));
  let last=box-1;while(last>=0&&!row(ls[last]!))last--;
  if(last<0)return null;
  let first=last;while(first>0&&row(ls[first-1]!))first--;
  const entries=ls.slice(first,last+1).map(row);
  return entries.every((m,i)=>m&&Number(m[1])===i+1)?entries.map(m=>m![2]!):null;
}
export async function readClaudeQueue(ref:SessionRef):Promise<QueueLog>{
  const f=await open(ref.path,'r');
  try{
    const st=await f.stat({bigint:true}),size=Number(st.size),inode=st.dev+':'+st.ino;
    if(!Number.isSafeInteger(size))throw new HerdrError('limit','native queue log too large');
    const start=Math.max(0,size-MAX_READ),data=await readSlice(f,start,size-start);
    if(data.length!==size-start)throw new HerdrError('changed','native queue log changed');
    let complete=start===0,pos=0;
    if(start>0&&(await readSlice(f,start-1,1))[0]!==10){
      const end=data.indexOf(10);pos=end<0?data.length:end+1;
    }
    const items:QueueItem[]=[];
    while(pos<data.length){
      const end=data.indexOf(10,pos);
      if(end<0){complete=false;break;}
      const offset=start+pos,raw=data.subarray(pos,end);pos=end+1;
      if(raw.length>MAX_LINE){complete=false;continue;}
      // Do not parse unrelated conversation or tool content.
      if(!raw.includes(Buffer.from('queue-operation')))continue;
      let r;try{r=obj(JSON.parse(raw.toString('utf8')));}catch{complete=false;continue;}
      if(r.type!=='queue-operation'||(typeof r.sessionId==='string'&&r.sessionId!==ref.session))continue;
      const text=str(r.content)??null;
      if(r.operation==='enqueue')items.push({text,event_id:inode+':'+offset});
      else if(r.operation==='dequeue'){
        if(!items.length)complete=false;else items.shift();
      }else if(r.operation==='remove'||r.operation==='popAll'){
        const matches=items.map((x,i)=>x.text===text?i:-1).filter(i=>i>=0);
        if(matches.length===1)items.splice(matches[0]!,1);
        else if(matches.length>1){complete=false;items.splice(matches[0]!,1);}
        else{
          const unknown=items.findIndex(x=>x.text===null);
          complete=false;
          if(unknown>=0)items.splice(unknown,1);
          else if(text===null&&items.length)items.shift();
        }
      }else complete=false;
    }
    const after=await f.stat({bigint:true});
    if(after.ino!==st.ino||after.dev!==st.dev||after.size!==st.size||
       !data.equals(await readSlice(f,start,data.length)))throw new HerdrError('changed','native queue changed during read');
    return {items,complete,inode};
  }finally{await f.close();}
}
export function queueView(app:string,session:string,binding:string,turn:number|null,screen:string,log?:QueueLog):QueueSnapshot{
  const format=app==='claude-code'?'claude':app;
  const base={agent:app,session,binding,request_id:null,items:[] as QueueItem[],source:'none' as const,
    partial:true,pullable:false,pulls_all:format==='claude',reason:null};
  if(!['claude','codex','grok','grok-build'].includes(format))
    return {...base,state:'unsupported',reason:'native queue layout not supported'};
  if(!screen||Buffer.byteLength(screen)>64*1024||screen.includes('\x1b'))
    return {...base,state:'unknown',reason:'visible screen incomplete'};
  if(format==='claude'){
    const visible=claudeQueueScreen(screen),box=claudeBox(screen);
    if(!visible){
      if(log?.complete&&!log.items.length&&box)
        return {...base,state:'empty',partial:false};
      return {...base,state:'unknown',reason:'queue not confirmed on current screen'};
    }
    // Placeholder-only queues keep exact text in the log. The visible
    // placeholder proves the queue state; the pull still matches the pulled
    // composer against the log before clearing anything.
    if(!visible.items.length&&log?.items.length){
      const entries=log.items;
      const exact=!!log.complete&&entries.every(x=>x.text!==null);
      const text=entries.map(x=>x.text??'').join('\n'),rows=text.split('\n');
      const displayable=!!box&&rows.length<=box.room&&rows.length<=20&&rows[0]!==''&&rows.at(-1)!==''&&
        rows.every(s=>{const width=knownColumns(s);return width!==null&&width<=box.width&&s===s.trimEnd()&&!rule(s);});
      const pullable=exact&&displayable&&turn!==null;
      return {...base,state:'visible',items:entries,source:'log',partial:!exact,
        pullable,request_id:pullable?digest({binding,turn,items:entries}):null,
        reason:pullable?null:'queue text or input box is not exactly verified'};
    }
    const entries=log?.items??[],suffix=entries.slice(-visible.items.length);
    const aligned=suffix.length===visible.items.length&&suffix.every((x,i)=>x.text===null||
      compact(x.text)===compact(visible.items[i]!)||
      (visible.items[i]!.endsWith('…')&&compact(x.text).startsWith(compact(visible.items[i]!.slice(0,-1)))));
    const items=aligned?entries.map((e,i)=>e.text===null&&i>=entries.length-suffix.length?
      {text:visible.items[i-(entries.length-suffix.length)]!,event_id:e.event_id}:e):
      visible.items.map(text=>({text,event_id:null}));
    const exact=!!log?.complete&&aligned&&entries.length===visible.items.length&&
      entries.every((x,i)=>x.text!==null&&x.text===visible.items[i]);
    const text=entries.map(x=>x.text??'').join('\n'),rows=text.split('\n');
    const displayable=!!box&&rows.length<=box.room&&rows.length<=20&&rows[0]!==''&&rows.at(-1)!==''&&
      rows.every(s=>{const width=knownColumns(s);return width!==null&&width<=box.width&&s===s.trimEnd()&&!rule(s);});
    const pullable=exact&&visible.empty&&displayable&&turn!==null;
    return {...base,state:'visible',items,source:aligned?'log_and_screen':'screen_only',partial:!exact,
      pullable,request_id:pullable?digest({binding,turn,items:entries}):null,
      reason:pullable?null:'queue text or input box is not exactly verified'};
  }
  const visible=format==='codex'?codexQueue(screen):grokQueue(screen);
  if(!visible)return {...base,state:'unknown',reason:'native queue not visible'};
  return {...base,state:'visible',items:visible.map(text=>({text,event_id:null})),source:'screen_only',
    reason:'screen-only text is not exact evidence for withdrawing queued input'};
}
export function clearedRows(rows:string[]):string[]{
  if(rows.length<=1)return [];
  const rest=rows.slice(0,-1);
  if(rows.at(-1)!=='')rest.push('');
  return rest.length===1&&rest[0]===''?[]:rest;
}
export class QueueClaims{
  constructor(private readonly dir:string){}
  private path(id:string){if(!/^[0-9a-f]{64}$/.test(id))throw new HerdrError('invalid','invalid queue request id');return join(this.dir,id+'.json');}
  async get(id:string,binding:string):Promise<QueueReceipt|null>{
    try{
      const r=JSON.parse(await readFile(this.path(id),'utf8')) as QueueReceipt;
      if(r.binding!==binding||r.request_id!==id)throw new HerdrError('changed','queue request binding changed');
      return r;
    }catch(e){if((e as NodeJS.ErrnoException).code==='ENOENT')return null;throw e;}
  }
  async claim(r:QueueReceipt):Promise<boolean>{
    await mkdir(this.dir,{recursive:true,mode:0o700});
    let f;try{f=await open(this.path(r.request_id),'wx',0o600);}
    catch(e){if((e as NodeJS.ErrnoException).code==='EEXIST')return false;throw e;}
    try{await f.writeFile(JSON.stringify(r));await f.sync();}finally{await f.close();}
    return true;
  }
  async save(r:QueueReceipt):Promise<void>{
    const path=this.path(r.request_id),temp=path+'.'+randomUUID();
    try{
      const f=await open(temp,'wx',0o600);
      try{await f.writeFile(JSON.stringify(r));await f.sync();}finally{await f.close();}
      await rename(temp,path);
    }finally{await unlink(temp).catch(()=>{});}
  }
  async release(id:string){await unlink(this.path(id));}
}
