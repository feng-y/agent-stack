import { open, mkdtemp, writeFile, rm } from 'node:fs/promises';
import { constants } from 'node:fs';
import { basename,isAbsolute,join } from 'node:path';
import { tmpdir } from 'node:os';
import { createHash } from 'node:crypto';
import { HerdrError } from './types.js';
import type { HcCall } from './hc.js';
export interface AttachmentRef {
  name:string;path:string;bytes:number;sha256:string;
  destination_hash_verified:boolean;
}
export interface AttachmentPreparation {
  binding:string;attachments:AttachmentRef[];prepared_message:string;
  state:'prepared';native_delivery:'not_sent';
}
const MAX_FILE=8*1024*1024,MAX_TOTAL=24*1024*1024;
const hash=(b:Buffer)=>createHash('sha256').update(b).digest('hex');
export function validateAttachmentInput(binding:string,message:string,files:string[]){
  if(typeof binding!=='string'||!/^[0-9a-f]{64}$/.test(binding)||typeof message!=='string'||
     Buffer.byteLength(message)>24000||message.includes('\0')||message.startsWith('-')||
     !Array.isArray(files)||!files.length||files.length>8||
     files.some(p=>typeof p!=='string'||!isAbsolute(p)||Buffer.byteLength(p)>4096||/[\x00-\x1f\x7f]/.test(p)))
    throw new HerdrError('invalid','inspected binding, bounded message and explicit absolute attachments required');
}
async function load(path:string):Promise<Buffer>{
  const f=await open(path,constants.O_RDONLY|constants.O_NOFOLLOW|constants.O_NONBLOCK);
  try{
    const a=await f.stat();
    if(!a.isFile()||a.size<=0||a.size>MAX_FILE)throw new HerdrError('limit','attachment must be a nonempty regular file up to 8 MiB');
    const b=Buffer.alloc(a.size);let pos=0;
    while(pos<b.length){
      const {bytesRead}=await f.read(b,pos,b.length-pos,pos);if(!bytesRead)throw new HerdrError('changed','attachment shortened during read');pos+=bytesRead;
    }
    const z=await f.stat();
    if(a.dev!==z.dev||a.ino!==z.ino||a.size!==z.size||a.mtimeMs!==z.mtimeMs||a.ctimeMs!==z.ctimeMs)
      throw new HerdrError('changed','attachment changed during read');
    return b;
  }finally{await f.close();}
}
/** HC owns the actual file transfer. Staging never writes keys to a terminal.
 * Every put is preceded by a fresh session check; returned paths are never
 * executed. A local destination is re-read and hashed. */
export async function stageFiles(hc:HcCall,addr:string,binding:string,message:string,files:string[],
  check:()=>Promise<void>):Promise<AttachmentPreparation>{
  validateAttachmentInput(binding,message,files);
  const input:{name:string;data:Buffer;sha256:string}[]=[];let size=0;
  // Validate the entire set before placing any file.
  for(const path of files){
    const data=await load(path);size+=data.length;
    if(size>MAX_TOTAL)throw new HerdrError('limit','attachments exceed 24 MiB total');
    input.push({name:basename(path),data,sha256:hash(data)});
  }
  const dir=await mkdtemp(join(tmpdir(),'herdr-attachments-')),attachments:AttachmentRef[]=[];
  try{
    for(const [i,a] of input.entries()){
      const safe=a.name.replace(/[^a-zA-Z0-9._-]/g,'_').slice(-100)||'attachment';
      const staged='herdr-'+binding.slice(0,12)+'-'+a.sha256.slice(0,16)+'-'+i+'-'+safe;
      const source=join(dir,staged);await writeFile(source,a.data,{flag:'wx',mode:0o600});
      await check();
      let receipt;
      try{receipt=await hc(['put','--json',addr,source],45000);}
      catch{throw new HerdrError('unconfirmed','attachment placement result unknown; no message sent');}
      const path=receipt.path;
      if(typeof path!=='string'||!isAbsolute(path)||basename(path)!==staged||/[\x00-\x1f\x7f]/.test(path)||
        receipt.bytes!==a.data.length)throw new HerdrError('unconfirmed','invalid attachment placement receipt; no message sent');
      let verified=false;
      if(!addr.includes('/')){
        const copy=await load(path).catch(()=>null);
        if(!copy||hash(copy)!==a.sha256)throw new HerdrError('changed','attachment destination digest mismatch; no message sent');
        verified=true;
      }
      attachments.push({name:a.name,path,bytes:a.data.length,sha256:a.sha256,destination_hash_verified:verified});
    }
    await check();
    const prepared_message=(message.trim()?message+'\n\n':'')+'Attached files (paths on your host):\n'+attachments.map(a=>
      JSON.stringify({name:a.name,path:a.path,sha256:a.sha256})).join('\n');
    if(Buffer.byteLength(prepared_message)>24000)throw new HerdrError('limit','prepared message too large; no message sent');
    return {binding,attachments,prepared_message,state:'prepared',native_delivery:'not_sent'};
  }finally{
    // Only our newly allocated local staging directory. HC owns destination
    // file lifetime; it is never removed while a native send may use it.
    await rm(dir,{recursive:true,force:true});
  }
}
