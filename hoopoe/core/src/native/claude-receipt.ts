import { existsSync, mkdirSync, readFileSync, writeFileSync, renameSync, unlinkSync, lstatSync, realpathSync } from 'node:fs';
import { createHash, randomUUID } from 'node:crypto';
import { join } from 'node:path';

type Outcome = 'succeeded'|'failed'|'interrupted';
/** `received`: Claude Code confirmed the input, so the session has a conversation to resume. */
export type ClaudeReceipt={session:string; uuid:string; outcome:Outcome; text:string; received:boolean};
const uuidOk=(s:string)=>/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(s);
export function claudeInputId(turnId:string):string {
  const v=createHash('sha256').update('hoopoe-claude-turn:v1:'+turnId).digest('hex');
  return v.slice(0,8)+'-'+v.slice(8,12)+'-4'+v.slice(13,16)+'-8'+v.slice(17,20)+'-'+v.slice(20,32);
}
export function receiptDir(path:string):string {
  if(!existsSync(path)){
    try{mkdirSync(path,{mode:0o700});}
    catch(error){if((error as NodeJS.ErrnoException).code!=='EEXIST')throw error;}
  }
  const info=lstatSync(path);
  if(!info.isDirectory() || (info.mode & 0o077)!==0 || (process.getuid && info.uid!==process.getuid()))
    throw Error('native_claude_receipt_store_not_private');
  return realpathSync(path);
}
function file(path:string,session:string,uuid:string) {
  if(!uuidOk(session)||!uuidOk(uuid)) throw Error('invalid_claude_receipt_binding');
  return join(path,session+'.'+uuid+'.json');
}
export function saveClaudeReceipt(path:string,receipt:ClaudeReceipt) {
  const target=file(path,receipt.session,receipt.uuid),tmp=target+'.'+randomUUID()+'.tmp';
  try{
    writeFileSync(tmp,JSON.stringify(receipt),{flag:'wx',mode:0o600,flush:true});
    renameSync(tmp,target);
  }finally{if(existsSync(tmp))unlinkSync(tmp);}
}
export function readClaudeReceipt(path:string,session:string,uuid:string):ClaudeReceipt|undefined {
  const target=file(path,session,uuid);
  let r:ClaudeReceipt;
  // Receipts without `received` predate it and all came from a native result.
  try{r={received:true,...JSON.parse(readFileSync(target,'utf8')) as Omit<ClaudeReceipt,'received'>};}
  catch(e){if((e as NodeJS.ErrnoException).code==='ENOENT')return;throw e;}
  if(r.session!==session||r.uuid!==uuid||!['succeeded','failed','interrupted'].includes(r.outcome)||typeof r.text!=='string'||typeof r.received!=='boolean')
    throw Error('invalid_claude_native_receipt');
  return r;
}
export function dropClaudeReceipt(path:string,session:string,uuid:string) {
  try{unlinkSync(file(path,session,uuid));}
  catch(e){if((e as NodeJS.ErrnoException).code!=='ENOENT')throw e;}
}
