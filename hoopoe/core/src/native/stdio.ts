import { connect, createServer } from 'node:net';
import { chmodSync, lstatSync, realpathSync, unlinkSync } from 'node:fs';
import { basename, dirname, join } from 'node:path';
import { createInterface } from 'node:readline';
import type { Readable, Writable } from 'node:stream';
import { NativeRuntimeHost } from './host.js';
import type { NativeAnswer, NativeKind } from './contracts.js';

function object(input: unknown): Record<string, unknown> {
  if (!input || typeof input!=='object'||Array.isArray(input)) throw new Error('native_invalid_request');
  return input as Record<string, unknown>;
}
function str(message: Record<string, unknown>, key: string) {
  const value=message[key];
  if (typeof value!=='string' || !value.trim()) throw new Error('native_invalid_'+key);
  return value;
}
function num(message: Record<string, unknown>, key: string, defaultValue?:number) {
  const v=message[key]??defaultValue;
  if (typeof v!=='number' || !Number.isSafeInteger(v) || v<0) throw new Error('native_invalid_'+key);
  return v;
}
function pick(m: Record<string, unknown>) {
  if (m.runtime!=='claude' && m.runtime!=='codex') throw new Error('native_invalid_runtime');
  if (m.model!==undefined && m.model!==null && (typeof m.model!=='string'||!m.model.trim()||m.model.length>240)) throw new Error('native_invalid_model');
  return {runtime:m.runtime as NativeKind,...(typeof m.model==='string'?{model:m.model}:{})};
}
async function call(host:NativeRuntimeHost,m:Record<string,unknown>) {
  if (m.op === 'inventory') return host.inventory();
  if (m.op === 'instance') return host.instance();
  const task=str(m,'task');
  switch (m.op) {
    case 'register': {
      if ((m.readOnly !== undefined && typeof m.readOnly !== 'boolean') ||
          (m.permissionMode !== undefined && m.permissionMode !== 'auto')) throw new Error('native_invalid_permissions');
      return host.register(task,str(m,'worktree'),pick(m),m.readOnly === true,m.permissionMode,
        m.effort === undefined ? undefined : str(m,'effort'));
    }
    case 'select': {
      const model=m.expectedModel;
      if (model!==undefined && model!==null && typeof model!=='string') throw new Error('native_invalid_model');
      return host.select(task,pick(m),num(m,'epoch'),model);
    }
    case 'submit': return host.submit(task,str(m,'turn'),str(m,'text'),num(m,'epoch'));
    case 'withdraw': return host.withdraw(str(m,'turn'),str(m,'instance'));
    case 'enqueue': {
      const x=m.scope===undefined?null:object(m.scope);
      return host.enqueue(task,str(m,'turn'),str(m,'text'),num(m,'epoch'),
        x?{db:str(x,'db'),profile:str(x,'profile'),todo:str(x,'todo')}:undefined);
    }
    case 'queue_edit': return host.changeFollowup(task,str(m,'turn'),num(m,'revision'),'edit',str(m,'text'));
    case 'queue_cancel': return host.changeFollowup(task,str(m,'turn'),num(m,'revision'),'cancel');
    case 'queue_resume': return host.changeFollowup(task,str(m,'turn'),num(m,'revision'),'resume');
    case 'state': return host.inspect(task,num(m,'after',0));
    case 'response': return host.response(task,str(m,'turn'));
    case 'wait': {
      const timeoutMs=num(m,'timeoutMs');
      if (timeoutMs>120_000) throw new Error('native_invalid_timeoutMs');
      return host.wait(task,num(m,'after'),timeoutMs);
    }
    case 'interrupt': return host.interrupt(task,m.turn!==undefined || m.epoch!==undefined ? {turn:str(m,'turn'),epoch:num(m,'epoch')} : undefined);
    case 'reconcile': return host.reconcile(task,str(m,'turn'));
    case 'answer': {
      const a=object(m.answer);
      if (a.kind!=='allow' && a.kind!=='deny' && a.kind!=='input') throw new Error('native_invalid_answer');
      const values=a.answers;
      if (values!==undefined && (a.kind!=='input' || !Array.isArray(values) || !values.length || values.length>12 ||
          values.some(x=>!Array.isArray(x)||!x.length||x.length>12||x.some(y=>typeof y!=='string'||!y.trim()||y.length>4000))))
        throw new Error('native_invalid_answer');
      if (a.kind==='input' && values===undefined && typeof a.text!=='string') throw new Error('native_invalid_answer');
      return host.answer(task,str(m,'request'),{kind:a.kind,...(typeof a.text==='string'?{text:a.text}:{}),...(values!==undefined?{answers:values}: {})} as NativeAnswer);
    }
    default: throw new Error('native_unknown_operation');
  }
}

/** Internal owner-side IPC, not a public network endpoint. */
export async function serveNativeRuntime(host:NativeRuntimeHost,input:Readable,output:Writable, closeHost=true) {
  const lines=createInterface({input,crlfDelay:Infinity});
  const active=new Set<Promise<void>>();
  for await (const line of lines) {
    let id: string|null=null;
    try {
      if (line.length>600_000 || active.size>=32) throw new Error('native_host_request_limit');
      const m=object(JSON.parse(line));
      id=str(m,'id');
      if (!/^[a-zA-Z0-9._:-]{1,160}$/.test(id)) throw new Error('native_invalid_id');
      const p=call(host,m).then(
        data=>{output.write(JSON.stringify({id,ok:true,data:data??null})+'\n');},
        e=>{const code=(e as Error)?.message; output.write(JSON.stringify({id,ok:false,error:/^native_[a-z0-9_]{1,80}$/.test(code)?code:'native_runtime_error'})+'\n');}
      );
      active.add(p); void p.finally(()=>active.delete(p));
    } catch {
      output.write(JSON.stringify({id,ok:false,error:'native_invalid_request'})+'\n');
    }
  }
  await Promise.allSettled(active);
  if (closeHost) await host.close();
}

/** Only a socket whose listener is gone; a plain file refuses the connection too. */
async function abandoned(path:string):Promise<boolean> {
  if (!lstatSync(path,{throwIfNoEntry:false})?.isSocket()) return false;
  return new Promise(resolve=>{
    const probe=connect(path,()=>{probe.destroy();resolve(false);});
    probe.once('error',error=>resolve((error as NodeJS.ErrnoException).code==='ECONNREFUSED'));
  });
}

/** Local owner-only socket, deliberately not part of the network peer API. */
export async function serveNativeSocket(host:NativeRuntimeHost, value:string) {
  const directory=realpathSync(dirname(value));
  const info=lstatSync(directory);
  if (!info.isDirectory() || info.uid!==process.getuid?.() || (info.mode & 0o077))
    throw new Error('native_socket_needs_private_directory');
  const socket=join(directory,basename(value));
  const server=createServer(client=>{
    void serveNativeRuntime(host,client,client,false).catch(()=>client.destroy());
  });
  try {
    if (await abandoned(socket)) unlinkSync(socket);
    await new Promise<void>((resolve,reject)=>{
      server.once('error',reject);
      // Admittance is already restricted by the 0700 parent.
      server.listen(socket,()=>{chmodSync(socket,0o600);resolve();});
    });
  } catch (error) {
    await host.close();
    throw error;
  }
  const closing=()=>{
    // server.close waits for open connections; an open long-poll must not hold it.
    host.releaseWaits();
    // On failure exit at once: a Worker that did not stop would hold this process open.
    server.close(()=>{
      void host.close().then(()=>{try{unlinkSync(socket);}catch{}},()=>process.exit(1));
    });
  };
  process.once('SIGINT',closing);
  process.once('SIGTERM',closing);
}
