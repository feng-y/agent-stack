import { open, readdir, stat, realpath } from 'node:fs/promises';
import { join, dirname, basename, extname, isAbsolute } from 'node:path';
import { homedir } from 'node:os';
import { arr, obj, str, int, HerdrError, MAX_READ, MAX_LINE, isTreeRuntime } from './types.js';
import type { AgentInfo, Identity, SessionRef, RecordValue } from './types.js';
import { readSlice, piBranchRecords } from './transcript.js';
import { processEnv } from './session.js';
import type { RuntimeEnv } from './session.js';
import { commandCatalog } from './native-catalog.js';
import { interactionCapabilities } from './interaction.js';
import type { InteractionCapabilities } from './interaction.js';

export interface UsageFact {
  scope:'last_response'|'session_total'; input_tokens:number|null; output_tokens:number|null;
  cached_input_tokens:number|null; cache_write_tokens:number|null; total_tokens:number|null;
  cost:number|null; currency:'USD'|null;
}
export interface RuntimeStatus {
  agent:AgentInfo; session:string|null; model:string|null; provider:string|null; effort:string|null;
  context_window:number|null; usage:UsageFact|null; source:'native_log'|'hc_only';
  history_partial:boolean; limitations:string[];
}
export interface CommandInfo {
  name:string; kind:'command'|'skill'|'prompt'; source:'reference_builtin'|'project'|'user'|'plugin';
  path:string|null; description:string; hint:string; opens_screen:boolean|null;
  invocation:'slash'|'skill'|'unknown'; availability:'reference'|'configured_candidate';
}
export interface ModelInfo {id:string; label:string; source:'native_config'|'native_cache'|'reference_alias';}
export interface CapabilityInventory {
  agent:AgentInfo; commands:CommandInfo[]; models:ModelInfo[]; partial:boolean; limitations:string[];
  interactions?: InteractionCapabilities;
}
const nonnegative=(v:unknown)=>typeof v==='number'&&Number.isFinite(v)&&v>=0?v:null;
const n=(v:unknown)=>{const value=int(v);return value!==undefined&&value>=0?value:null;};
function readUsage(u:RecordValue,format:SessionRef['format'],scope:UsageFact['scope']):UsageFact|null {
  const input=n(u.input_tokens??u.input),output=n(u.output_tokens??u.output),
    cached=n(u.cached_input_tokens??u.cache_read_input_tokens??u.cacheRead),
    cacheWrite=n(u.cache_creation_input_tokens??u.cacheWrite),total=n(u.total_tokens??u.totalTokens);
  const cost=isTreeRuntime(format)?nonnegative(obj(u.cost).total):null;
  if([input,output,cached,cacheWrite,total,cost].every(x=>x===null))return null;
  return {scope,input_tokens:input,output_tokens:output,cached_input_tokens:cached,cache_write_tokens:cacheWrite,
    total_tokens:total,cost,currency:cost===null?null:'USD'};
}
export function metadataFacts(format:SessionRef['format'],records:RecordValue[]) {
  let model:string|null=null,provider:string|null=null,effort:string|null=null,context_window:number|null=null,usage:UsageFact|null=null;
  for(const r of records){
    const m=obj(r.message),p=obj(r.payload);
    if(format==='claude'){
      if(r.isSidechain||r.isMeta||r.type!=='assistant'||m.role!=='assistant')continue;
      model=str(m.model)??model;
      usage=readUsage(obj(m.usage),format,'last_response')??usage;
    }else if(format==='codex'){
      if(r.type==='turn_context'){
        model=str(p.model)??model;effort=str(p.effort)??effort;
      }
      if(r.type==='session_meta')provider=str(p.model_provider)??provider;
      if(r.type==='event_msg'&&p.type==='token_count'){
        const info=obj(p.info);
        context_window=n(info.model_context_window)??context_window;
        usage=readUsage(obj(info.total_token_usage),format,'session_total')??
          readUsage(obj(info.last_token_usage),format,'last_response')??usage;
      }
    }else if(isTreeRuntime(format)){
      if(r.type==='model_change'){model=str(r.modelId)??str(r.model)??model;provider=str(r.provider)??provider;}
      if(r.type==='model_usage'&&format==='omp'){model=str(r.model)??model;provider=str(r.provider)??provider;usage=readUsage(obj(r.usage),format,'last_response')??usage;}
      if(r.type==='thinking_level_change')effort=str(r.thinkingLevel)??effort;
      if(r.type==='message'&&m.role==='assistant'){
        model=str(m.model)??model;provider=str(m.provider)??provider;
        usage=readUsage(obj(m.usage),format,'last_response')??usage;
      }
    }
  }
  return {model,provider,effort,context_window,usage};
}
export async function readNativeMetadata(ref:SessionRef,agent:AgentInfo):Promise<RuntimeStatus>{
  const f=await open(ref.path,'r');
  try{
    const st=await f.stat({bigint:true}),size=Number(st.size);
    if(!Number.isSafeInteger(size))throw new HerdrError('limit','native log too large');
    if(isTreeRuntime(ref.format)&&size>MAX_READ)throw new HerdrError('limit','Pi branch exceeds bounded metadata read');
    const start=Math.max(0,size-MAX_READ),data=await readSlice(f,start,size-start);
    if(data.length!==size-start)throw new HerdrError('changed','native log changed');
    let records:RecordValue[]=[];
    let gaps=false;
    if(isTreeRuntime(ref.format))records=piBranchRecords(data,ref);
    else{
      let pos=start>0&&(await readSlice(f,start-1,1))[0]!==10?data.indexOf(10)+1:0;
      if(start>0&&pos===0&&(await readSlice(f,start-1,1))[0]!==10)gaps=true;
      while(pos<data.length){
        const end=data.indexOf(10,pos);
        if(end<0)break;
        if(end-pos<=MAX_LINE){
          try{records.push(obj(JSON.parse(data.subarray(pos,end).toString('utf8'))));}catch{gaps=true;}
        }else gaps=true;
        pos=end+1;
      }
    }
    const after=await f.stat({bigint:true});
    if(st.dev!==after.dev||st.ino!==after.ino||after.size<st.size||
       !data.equals(await readSlice(f,start,data.length)))throw new HerdrError('changed','native log changed');
    const facts=metadataFacts(ref.format,records);
    const limitations=['Usage is the observed native record scope, not an inferred total cost or quota.'];
    if(gaps||start>0)limitations.push('Native metadata window is partial.');
    return {agent,session:ref.session,...facts,source:'native_log',history_partial:gaps||start>0,limitations};
  }finally{await f.close();}
}
const MAX_ITEMS=500,MAX_DIRS=1000,MAX_METADATA=64*1024;
async function readText(path:string,max=MAX_METADATA):Promise<string|undefined>{
  let f;
  try{
    f=await open(path,'r');const s=await f.stat();
    if(!s.isFile()||s.size>max)return undefined;
    return (await readSlice(f,0,s.size)).toString('utf8');
  }catch{return undefined;}finally{await f?.close();}
}
async function readJson(path:string):Promise<RecordValue>{
  try{return obj(JSON.parse(await readText(path,2*1024*1024)??'{}'));}catch{return {};}
}
function frontMatter(text:string){
  const header=/^---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|$)/.exec(text)?.[1]??'';
  const field=(name:string)=>new RegExp('^'+name+':\\s*(.*?)\\s*$','m').exec(header)?.[1]?.replace(/^['"]|['"]$/g,'');
  return {description:field('description')?.slice(0,240)??'',hint:field('argument-hint')?.slice(0,240)??'',
    name:field('name'),invocable:field('user-invocable')!=='false'};
}
function runtime(app:string|null):string {
  return app==='claude-code'?'claude':app==='antigravity'||app==='antigravity-cli'?'agy':
    app==='oh-my-pi'?'omp':app==='grok-build'?'grok':app??'unknown';
}
async function parents(cwd:string|null):Promise<string[]>{
  if(!cwd||!isAbsolute(cwd))return [];
  let p=await realpath(cwd).catch(()=>cwd);
  const result:string[]=[];
  while(dirname(p)!==p&&result.length<24){
    result.push(p);
    if(await stat(join(p,'.git')).then(()=>true,()=>false))return result;
    p=dirname(p);
  }
  return result.slice(0,1); // no repository root: don't search unrelated ancestors
}
export async function discoverCapabilities(agent:AgentInfo,id:Identity,options:{home?:string;env?:RuntimeEnv}={}):Promise<CapabilityInventory>{
  const home=options.home??homedir(),env=options.env??await processEnv(id.foreground_pid);
  const kind=runtime(agent.app),roots=await parents(agent.cwd),commands=new Map<string,CommandInfo>(),models=new Map<string,ModelInfo>();
  let dirs=0,partial=false;
  const limitations=['Built-ins are a pinned upstream reference catalog; configured candidates are not proof of current session loading.',
    'Dynamically registered extension commands and provider availability may require a native Runtime probe.'];
  const add=(c:CommandInfo)=>{if(commands.size>=MAX_ITEMS){partial=true;return;}const key=c.invocation+':'+c.name;if(!commands.has(key))commands.set(key,c);};
  for(const b of commandCatalog[kind]??[])add({name:b.name,kind:'command',source:'reference_builtin',path:null,description:'',
    hint:b.hint,opens_screen:b.opens_screen,invocation:'slash',availability:'reference'});
  const scan=async(base:string,mode:'command'|'skill'|'prompt',source:CommandInfo['source'],prefix:string,depth:number,invocation:CommandInfo['invocation'])=>{
    const seen=new Set<string>();
    const walk=async(dir:string,remaining:number,namespace:string)=>{
      if(dirs++>=MAX_DIRS||commands.size>=MAX_ITEMS){partial=true;return;}
      let names:string[],canonical:string;
      try{canonical=await realpath(dir);if(seen.has(canonical))return;seen.add(canonical);names=(await readdir(dir)).sort();}catch{return;}
      if(mode==='skill'&&names.includes('SKILL.md')){
        const path=join(dir,'SKILL.md'),body=await readText(path);if(body===undefined){partial=true;return;}
        const fm=frontMatter(body);const name=fm.name||basename(dir);
        if(fm.invocable&&/^[\w.-]+$/.test(name))add({name:prefix+name,kind:'skill',source,path,description:fm.description,
          hint:fm.hint,opens_screen:null,invocation,availability:'configured_candidate'});
        return;
      }
      for(const name of names){
        if(commands.size>=MAX_ITEMS){partial=true;break;}
        if(name.startsWith('.'))continue;
        const path=join(dir,name);
        const st=await stat(path).catch(()=>undefined);
        if(st?.isDirectory()&&remaining>0)await walk(path,remaining-1,namespace+name+':');
        else if(st?.isFile()&&mode!=='skill'&&extname(name)==='.md'){
          const body=await readText(path);if(body===undefined){partial=true;continue;}
          const fm=frontMatter(body),stem=basename(name,'.md');
          if(!fm.invocable||!/^[\w.-]+$/.test(stem))continue;
          add({name:prefix+namespace+stem,kind:mode,source,path,description:fm.description,hint:fm.hint,
            opens_screen:null,invocation,availability:'configured_candidate'});
        }
      }
    };
    await walk(base,depth,'');
  };
  const model=(value:unknown,label:unknown,source:ModelInfo['source'])=>{
    const name=str(value);
    if(name&&name.length<=160&&!/\s/.test(name)&&models.size<400&&!models.has(name))
      models.set(name,{id:name,label:str(label)?.slice(0,200)??name,source});
  };
  const claude=env.CLAUDE_CONFIG_DIR||process.env.CLAUDE_CONFIG_DIR||join(home,'.claude');
  const codex=env.CODEX_HOME||process.env.CODEX_HOME||join(home,'.codex');
  const pi=env.PI_CODING_AGENT_DIR||process.env.PI_CODING_AGENT_DIR||join(home,'.pi/agent');
  if(kind==='claude'){
    for(const p of roots){
      await scan(join(p,'.claude/commands'),'command','project','',3,'slash');
      await scan(join(p,'.claude/skills'),'skill','project','',1,'slash');
    }
    await scan(join(claude,'commands'),'command','user','',3,'slash');
    await scan(join(claude,'skills'),'skill','user','',1,'slash');
    const settings=await readJson(join(claude,'settings.json')),plugins=obj((await readJson(join(claude,'plugins/installed_plugins.json'))).plugins);
    const enabled=obj(settings.enabledPlugins);
    for(const [name,entries] of Object.entries(plugins)){
      if(enabled[name]===false)continue;
      for(const e of arr(entries).map(obj)){
        const path=str(e.installPath),pname=name.split('@')[0]!;
        if(!path||!isAbsolute(path)||!/^[\w.-]+$/.test(pname))continue;
        await scan(join(path,'commands'),'command','plugin',pname+':',3,'slash');
        await scan(join(path,'skills'),'skill','plugin',pname+':',1,'slash');
      }
    }
    model(settings.model,undefined,'native_config');
    for(const name of arr(settings.availableModels))model(name,undefined,'native_config');
    for(const name of ['default','opus','sonnet','haiku'])model(name,undefined,'reference_alias');
  }else if(kind==='codex'){
    for(const p of roots)await scan(join(p,'.agents/skills'),'skill','project','',3,'skill');
    await scan(join(codex,'skills'),'skill','user','',3,'skill');
    await scan(join(home,'.agents/skills'),'skill','user','',3,'skill');
    for(const m of arr((await readJson(join(codex,'models_cache.json'))).models).map(obj))model(m.slug,m.display_name,'native_cache');
  }else if(kind==='pi'||kind==='omp'){
    const agentHome=kind==='omp'?(env.PI_CODING_AGENT_DIR||join(home,'.omp/agent')):pi;
    await scan(join(agentHome,'prompts'),'prompt','user','',0,'slash');
    const settings=await readJson(join(agentHome,'settings.json'));
    const inv=settings.enableSkillCommands===false?'skill':'slash';
    for(const p of roots){
      await scan(join(p,'.pi/skills'),'skill','project',inv==='slash'?'skill:':'',3,inv);
      await scan(join(p,'.agents/skills'),'skill','project',inv==='slash'?'skill:':'',3,inv);
    }
    await scan(join(agentHome,'skills'),'skill','user',inv==='slash'?'skill:':'',3,inv);
    await scan(join(home,'.agents/skills'),'skill','user',inv==='slash'?'skill:':'',3,inv);
    for(const [provider,p] of Object.entries(obj((await readJson(join(agentHome,'models.json'))).providers))){
      for(const m of arr(obj(p).models).map(obj))if(str(m.id))model(provider+'/'+str(m.id),m.name,'native_config');
    }
    for(const name of arr(settings.enabledModels))model(name,undefined,'native_config');
    if(str(settings.defaultProvider)&&str(settings.defaultModel))model(str(settings.defaultProvider)+'/'+str(settings.defaultModel),undefined,'native_config');
  }else if(kind==='grok'){
    for(const p of [...roots,home])for(const d of ['.grok','.agents']){
      await scan(join(p,d,'skills'),'skill',p===home?'user':'project','',1,'slash');
      await scan(join(p,d,'commands'),'command',p===home?'user':'project','',0,'slash');
    }
  }else if(kind==='agy'){
    for(const p of [join(home,'.gemini/skills'),join(home,'.gemini/antigravity/skills')])await scan(p,'skill','user','',1,'slash');
  }else if(kind==='cursor'){
    for(const p of [...roots,home]){
      await scan(join(p,'.cursor/commands'),'command',p===home?'user':'project','',1,'slash');
      await scan(join(p,'.cursor/skills'),'skill',p===home?'user':'project','',1,'skill');
    }
  }else partial=true;
  return {agent,commands:[...commands.values()].sort((a,b)=>a.name.localeCompare(b.name)),models:[...models.values()],
    interactions:interactionCapabilities(agent.app),partial,limitations};
}
