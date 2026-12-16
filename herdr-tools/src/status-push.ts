import { spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { link, mkdir, open, readFile, readdir, rename, unlink } from 'node:fs/promises';
import { homedir } from 'node:os';
import { isAbsolute, join } from 'node:path';
import { address, digest, HerdrError, obj } from './types.js';

const states = ['idle','working','done','blocked','error','waiting','needs_input','attention'] as const;
type State = typeof states[number];
type Fields = {
  worker:string; session:string; binding:string; state:State; turn:number; statusMs:number;
};
export type AgentStatusEvent = Fields & {schema:'herdr.worker-status.v1'; eventId:string};
export function makeAgentStatusEvent(v:Fields):AgentStatusEvent {
  address(v.worker);
  if(typeof v.session!=='string'||typeof v.binding!=='string'||!/^[A-Za-z0-9_.:-]{1,128}$/.test(v.session)||!/^[0-9a-f]{64}$/.test(v.binding)||
    !states.includes(v.state)||!Number.isSafeInteger(v.turn)||v.turn<0||
    !Number.isSafeInteger(v.statusMs)||v.statusMs<1)
    throw new HerdrError('unresolved','Agent status has no verified native epoch');
  return {schema:'herdr.worker-status.v1',eventId:digest([v.worker,v.session,v.binding,v.state,v.turn,v.statusMs]),
    worker:v.worker,session:v.session,binding:v.binding,state:v.state,turn:v.turn,statusMs:v.statusMs};
}
export function parseAgentStatusEvent(value:unknown):AgentStatusEvent {
  const v=obj(value);
  if(v.schema!=='herdr.worker-status.v1'||Object.keys(v).length!==8)
    throw new HerdrError('invalid','invalid Herdr status schema');
  const event=makeAgentStatusEvent(v as Fields);
  if(event.eventId!==v.eventId)
    throw new HerdrError('invalid','Herdr status event id does not match its contents');
  return event;
}
type Ack={sourceEventId:string;receipt:{id:string;state:string;receivedAt:number}};
function invoke(sink:string,args:string[],event:AgentStatusEvent):Promise<Ack> {
  return new Promise((resolve,reject)=>{
    const child=spawn(sink,args,{stdio:['pipe','pipe','ignore']});
    let out='', open=true;
    const fail=()=>{if(!open)return;open=false;clearTimeout(timer);child.kill();reject(new HerdrError('unconfirmed','no matching durable status receipt; retained for retry'));};
    const timer=setTimeout(fail,30000);
    child.on('error',fail);
    child.stdin.on('error',fail);
    child.stdout.on('data',(chunk:Buffer)=>{
      if(Buffer.byteLength(out)+chunk.length>65536){fail();return;}
      out+=chunk.toString('utf8');
    });
    child.on('close',code=>{
      if(!open)return;
      try {
        const v=obj(JSON.parse(out)), r=obj(v.receipt);
        if(code!==0||v.sourceEventId!==event.eventId||typeof r.id!=='string'||!r.id||
           typeof r.receivedAt!=='number'||!Number.isFinite(r.receivedAt)||
           !['received','recorded','submitted','processing','waiting','processed','failed','not_dispatched'].includes(String(r.state))) {fail();return;}
        open=false;clearTimeout(timer);resolve(v as Ack);
      }catch{fail();}
    });
    child.stdin.end(JSON.stringify(event)+'\n');
  });
}

/** The source owns a tiny one-way spool; only the receiver's durable receipt
 * retires a staged observation. The receiver dedupes concurrent or lost-ACK retries. */
export async function pushAgentStatus(worker:string,sink:string,args:string[],
  observe:()=>Promise<AgentStatusEvent>, root=process.env.HERDR_STATUS_OUTBOX||join(process.env.XDG_STATE_HOME||join(homedir(),'.local/state'),'herdr-tools','status-outbox')) {
  address(worker);
  if(!isAbsolute(sink)||args.some(a=>a.includes('\0')))throw new HerdrError('invalid','status sink must be an absolute executable');
  const dir=join(root,digest([worker,sink,args]));
  await mkdir(dir,{recursive:true,mode:0o700});
  const send=async(event:AgentStatusEvent,file:string)=>{
    if(event.worker!==worker)throw new HerdrError('changed','spooled status belongs to another worker');
    const ack=await invoke(sink,args,event);
    await rename(file,file.replace(/\.pending$/,'.acked')).catch(e=>{if((e as NodeJS.ErrnoException).code!=='ENOENT')throw e;});
    return ack;
  };
  const drained:Ack[]=[];
  for(const name of (await readdir(dir)).filter(n=>/^[0-9a-f]{64}\.pending$/.test(n)).sort()){
    const file=join(dir,name);
    let raw:string;
    try{raw=await readFile(file,'utf8');}catch(e){if((e as NodeJS.ErrnoException).code==='ENOENT')continue;throw e;}
    drained.push(await send(parseAgentStatusEvent(JSON.parse(raw)),file));
  }
  const event=await observe();
  if(event.worker!==worker)throw new HerdrError('changed','status snapshot belongs to another worker');
  if(drained.some(a=>a.sourceEventId===event.eventId))return {drained,current:event.eventId,state:'acknowledged'};
  const pending=join(dir,event.eventId+'.pending'), acked=join(dir,event.eventId+'.acked');
  try{await readFile(acked);return {drained,current:event.eventId,state:'already_acknowledged'};}
  catch(e){if((e as NodeJS.ErrnoException).code!=='ENOENT')throw e;}
  const temp=pending+'.'+randomUUID();
  try{
    const f=await open(temp,'wx',0o600);
    try{await f.writeFile(JSON.stringify(event));await f.sync();}finally{await f.close();}
    try{await link(temp,pending);}catch(e){if((e as NodeJS.ErrnoException).code!=='EEXIST')throw e;}
  }finally{await unlink(temp).catch(()=>{});}
  drained.push(await send(event,pending));
  return {drained,current:event.eventId,state:'acknowledged'};
}
