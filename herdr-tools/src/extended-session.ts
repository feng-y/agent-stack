import {open,stat,realpath,glob,readdir} from 'node:fs/promises';
import {join,relative,dirname,basename,isAbsolute} from 'node:path';
import {homedir,tmpdir} from 'node:os';
import {HerdrError,UUID,arr,obj,str,int,MAX_LINE} from './types.js';
import type {Identity,RecordValue,SessionRef,Runtime} from './types.js';
import type {RuntimeEnv} from './session.js';

type Extended = 'omp'|'grok'|'cursor'|'agy';
const aliases:Record<string,Extended>={omp:'omp','oh-my-pi':'omp',grok:'grok','grok-build':'grok',
  cursor:'cursor','cursor-agent':'cursor',agy:'agy',antigravity:'agy','antigravity-cli':'agy'};
function beneath(base:string,path:string):boolean{
  const r=relative(base,path);return !!r&&r!=='..'&&!r.startsWith('../')&&!isAbsolute(r);
}
async function checked(base:string,path:string):Promise<string|undefined>{
  try{
    const [b,p]=await Promise.all([realpath(base),realpath(path)]);
    if(!beneath(b,p)||!(await stat(p)).isFile())return undefined;
    return p;
  }catch{return undefined;}
}
async function head(path:string):Promise<RecordValue[]>{
  const f=await open(path,'r');
  try{
    const b=Buffer.alloc(MAX_LINE+1),{bytesRead}=await f.read(b,0,b.length,0),data=b.subarray(0,bytesRead);
    const result:RecordValue[]=[];let start=0;
    for(let i=0;i<2;i++){
      const end=data.indexOf(10,start);if(end<0)break;
      result.push(obj(JSON.parse(data.subarray(start,end).toString('utf8'))));start=end+1;
    }
    return result;
  }finally{await f.close();}
}
async function boundedJson(path:string):Promise<unknown>{
  const f=await open(path,'r');try{
    const s=await f.stat();if(!s.isFile()||s.size>1024*1024)return null;
    const b=Buffer.alloc(s.size);let offset=0;
    while(offset<b.length){const {bytesRead}=await f.read(b,offset,b.length-offset,offset);if(!bytesRead)return null;offset+=bytesRead;}
    return JSON.parse(b.toString('utf8'));
  }finally{await f.close();}
}
const runtimeDir=(value:string|undefined,base:string,fallback:string)=>value?(isAbsolute(value)?value:join(base,value)):fallback;
function ompFolder(cwd:string,base:string,home:string,tmp:string):string{
  const enc=(s:string)=>s.replace(/[\\/:]/g,'-');
  if(cwd===tmp||beneath(tmp,cwd))return join(base,'-tmp'+(cwd===tmp?'':'-'+enc(relative(tmp,cwd))));
  if(cwd===home||beneath(home,cwd))return join(base,'-'+enc(relative(home,cwd)));
  return join(base,'--'+enc(cwd.replace(/^\//,''))+'--');
}
export async function extendedSession(id:Identity,t:RecordValue,pids:number[],envs:Map<number,RuntimeEnv>,names:string[],
  home=homedir()):Promise<SessionRef>{
  const format=aliases[id.app];if(!format)throw new HerdrError('unsupported','runtime has no native parser');
  const found=new Map<string,SessionRef>();
  const cwd=str(obj(t.foreground).cwd)??str(t.cwd)??home;
  const realCwd=await realpath(cwd).catch(()=>cwd),realHome=await realpath(home).catch(()=>home);
  const roots=[...new Set(pids.map(p=>{
    const env=envs.get(p)??{};
    if(format==='grok')return join(runtimeDir(env.GROK_HOME,cwd,join(home,'.grok')),'sessions');
    if(format==='omp')return join(runtimeDir(env.PI_CODING_AGENT_DIR,cwd,join(home,'.omp/agent')),'sessions');
    return format==='cursor'?join(home,'.cursor/projects'):join(home,'.gemini/antigravity-cli');
  }))];
  const put=async(base:string,path:string,sid:string,source:SessionRef['source'])=>{
    if(!sid||sid.length>256||! /^[\w.-]+$/.test(sid))return;
    const p=await checked(base,path);if(!p)return;
    if(!found.has(p))found.set(p,{format,session:sid,path:p,source,leaf:null});
  };
  if(format==='grok'){
    for(const base of roots){
      for(const name of names){
        if(!isAbsolute(name)||!beneath(base,name))continue;
        const parts=relative(base,name).split('/');
        if(parts.length===3&&['events.jsonl','updates.jsonl'].includes(parts[2]!))
          await put(base,join(dirname(name),'updates.jsonl'),parts[1]!,'open_file');
      }
      // Active registry is PID-scoped, not a newest-by-cwd guess.
      try{
        const registry=arr(await boundedJson(join(dirname(base),'active_sessions.json'))).map(obj);
        const ids=new Set(registry.filter(x=>pids.includes(int(x.pid)??-1)).map(x=>str(x.session_id)).filter((s):s is string=>!!s&&/^[\w.-]+$/.test(s)));
        for(const sid of ids)for await(const p of glob('*/'+sid+'/updates.jsonl',{cwd:base}))
          await put(base,join(base,p),sid,'grok_active_registry');
      }catch{/* absent registry or inaccessible runtime root */}
    }
  }else if(format==='cursor'){
    for(const base of roots)for(const name of names){
      if(!isAbsolute(name)||!beneath(base,name))continue;
      const parts=relative(base,name).split('/');
      if(parts.length===4&&parts[1]==='agent-transcripts'&&parts[3]===parts[2]+'.jsonl')
        await put(base,name,parts[2]!,'open_file');
    }
  }else if(format==='agy'){
    for(const base of roots)for(const name of names){
      if(!isAbsolute(name)||!beneath(base,name))continue;
      const parts=relative(base,name).split('/'),sid=basename(name,'.lock');
      if(parts.length===2&&parts[0]==='presence'&&name.endsWith('.lock')&&UUID.test(sid))
        await put(base,join(base,'brain',sid,'.system_generated/logs/transcript_full.jsonl'),sid,'agy_presence');
    }
  }else{
    const consider=async(base:string,path:string,source:SessionRef['source'])=>{
      const p=await checked(base,path);if(!p)return;
      try{
        const h=(await head(p)).find(r=>r.type==='session');
        const sid=str(h?.id),dir=str(h?.cwd);
        if(!h||!sid||!dir||await realpath(dir).catch(()=>dir)!==realCwd)return;
        if(source==='omp_session_start'){
          const stamp=Date.parse(str(h.timestamp)??'');
          if(!Number.isFinite(stamp)||stamp<id.created_ms-2000)return;
        }
        await put(base,p,sid,source);
      }catch{/* no authoritative header */}
    };
    for(const base of roots)for(const name of names){
      if(name.endsWith('.jsonl'))await consider(base,name,'open_file');
    }
    if(!found.size){
      for(const base of roots){
        const tmp=await realpath(envs.get(id.foreground_pid)?.TMPDIR||tmpdir()).catch(()=>tmpdir());
        const folder=ompFolder(realCwd,base,realHome,tmp);
        let names:string[];try{names=await readdir(folder);}catch{continue;}
        if(names.length>1000)throw new HerdrError('limit','too many OMP candidate logs');
        for(const name of names)if(name.endsWith('.jsonl'))await consider(base,join(folder,name),'omp_session_start');
      }
    }
  }
  if(found.size>1)throw new HerdrError('ambiguous','multiple extended Runtime session candidates');
  const value=found.values().next().value;
  if(!value)throw new HerdrError('unresolved','no authoritative extended Runtime session evidence');
  return value;
}
