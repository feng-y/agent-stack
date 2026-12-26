// Native result receipt is persisted before exposing it to a fallible consumer.
// This process owns one Claude Code child and never re-submits any input.
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { saveClaudeReceipt } from './claude-receipt.js';
const [folder, session, permissionMode, executable, ...args]=process.argv.slice(2);
if(!folder||!session||!executable)throw Error('native_claude_relay_arguments');
const child=spawn(executable,args,{stdio:['pipe','pipe','ignore'],shell:false});
// First line, so the host knows both processes before it sends any input.
if(child.pid)process.stdout.write(JSON.stringify({type:'claude_process',pid:child.pid})+'\n');
type Packet=Record<string,unknown>;
const parse=(line:string):Packet=>{try{return JSON.parse(line)??{};}catch{return {};}};
let connected=true,confirmed=false;
let rejectedMode=false;
let active:{uuid:string;interrupted:boolean;received:boolean}|undefined;
const interrupts=new Set<unknown>();
let grace:NodeJS.Timeout|undefined;
const terminate=()=>{child.stdin.end();child.kill();};
const orphan=()=>{
  if(!connected)return;
  connected=false;
  if(!active)terminate();
  else grace=setTimeout(terminate,Number(process.env.HOOPOE_CLAUDE_GRACE_MS)||30_000);
};
// Every time: the host signals twice while closing, and Claude must not outlive this process unseen.
process.on('SIGTERM',terminate);
process.on('SIGINT',terminate);
process.stdout.on('error',orphan);
child.stdin.on('error',()=>child.kill());
child.once('error',()=>{process.exitCode=1; process.stdin.destroy();});
const input=createInterface({input:process.stdin,crlfDelay:Infinity});
input.on('line',line=>{
  if(!connected)return;
  const p=parse(line);
  if(p.type==='user' && typeof p.uuid==='string' && p.session_id===session) {
    if(active){terminate();return;} // Never associate a result to two turns.
    active={uuid:p.uuid,interrupted:false,received:false};
  }
  if(p.type==='control_request' && (p.request as Packet|undefined)?.subtype==='interrupt')
    interrupts.add(p.request_id);
  child.stdin.write(line+'\n');
});
input.once('close',orphan);
const output=createInterface({input:child.stdout,crlfDelay:Infinity});
output.on('line',line=>{
  const p=parse(line);
  if(p.session_id && p.session_id!==session) confirmed=false;
  if(p.session_id===session && p.type==='system' && p.subtype==='init'){
    if(permissionMode && p.permissionMode!==permissionMode)rejectedMode=true;
    confirmed=!rejectedMode;
  }
  if(p.type==='control_response'){
    const response=p.response as Packet|undefined;
    if(interrupts.delete(response?.request_id) && response?.subtype==='success' && active)active.interrupted=true;
  }
  if(p.type==='user' && confirmed && active && p.session_id===session && p.uuid===active.uuid)active.received=true;
  if(p.type==='result' && confirmed && active && p.session_id===session && typeof p.subtype==='string'){
    const outcome=active.interrupted?'interrupted':(p.subtype==='success'&&p.is_error!==true?'succeeded':'failed');
    saveClaudeReceipt(folder,{session,uuid:active.uuid,outcome,text:outcome==='succeeded'&&typeof p.result==='string'?p.result.slice(0,20000):'',received:true});
    active=undefined;
    if(!connected)terminate();
  }
  if(connected)process.stdout.write(line+'\n');
});
child.once('close',code=>{
  connected=false;
  if(grace)clearTimeout(grace);
  if(active)saveClaudeReceipt(folder,{session,uuid:active.uuid,outcome:'interrupted',text:'',received:active.received});
  process.exitCode=code??1;
  input.close();
  process.stdin.destroy();
});
