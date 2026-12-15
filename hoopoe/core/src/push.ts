import {createHash,createECDH,randomUUID} from 'node:crypto';
import {createRequire} from 'node:module';
import {mkdir,lstat,readFile,open,rename,unlink} from 'node:fs/promises';
import {join} from 'node:path';

export type PushEvent = {id:string;thread:string;kind:'decision'|'completed'};
export interface PushSnapshot {events:PushEvent[];complete:boolean;unavailableThreads?:string[]}
export interface PushSubscription {endpoint:string;keys:{p256dh:string;auth:string}}
export interface PushNotice {title:string;body:string;tag:string;thread:string|null}
export interface PushStatus {enabled:true;publicKey:string;subscriptionIds:string[]}
type DeliveryResult = 'accepted'|'gone'|'retry';
export type PushDelivery = (subscription:PushSubscription, notice:PushNotice, keys:VapidKeys)=>Promise<DeliveryResult>;
interface VapidKeys {publicKey:string;privateKey:string}
interface Device {subscription:PushSubscription;seen:string[];baselineThreads:string[];retryAt:number}
interface State {schema:1;keys:VapidKeys;devices:Record<string,Device>}
interface WebPush {
  generateVAPIDKeys():VapidKeys;
  sendNotification(s:PushSubscription,payload:string,options:{TTL:number;urgency:string;timeout:number;
    vapidDetails:{subject:string;publicKey:string;privateKey:string}}):Promise<unknown>;
}
const webpush=createRequire(import.meta.url)('web-push') as WebPush;
const HOSTS=['push.apple.com','fcm.googleapis.com','android.googleapis.com','push.services.mozilla.com','notify.windows.com'];
const MAX_EVENTS=10000,MAX_SUBS=10,MAX_STATE=8*1024*1024;
const digest=(value:string)=>createHash('sha256').update(value).digest('hex');
const object=(v:unknown):v is Record<string,unknown>=>!!v&&typeof v==='object'&&!Array.isArray(v);
const threadName=(v:unknown):v is string=>typeof v==='string'&&/^[a-z0-9][a-z0-9_-]{0,127}$/.test(v);
const keyBytes=(v:unknown,n:number):boolean=>typeof v==='string'&&/^[A-Za-z0-9_-]+$/.test(v)&&
  Buffer.from(v,'base64url').length===n&&Buffer.from(v,'base64url').toString('base64url')===v;

export function subscription(value:unknown):PushSubscription {
  if(!object(value)||typeof value.endpoint!=='string'||value.endpoint.length>2048||
     /[^\x21-\x7e]|\\/.test(value.endpoint)||!object(value.keys))throw Error('invalid push subscription');
  const u=new URL(value.endpoint);
  if(u.protocol!=='https:'||u.username||u.password||u.port||u.hash||
     !HOSTS.some(h=>u.hostname===h||u.hostname.endsWith('.'+h)))throw Error('unsupported push endpoint');
  if(!keyBytes(value.keys.p256dh,65)||!keyBytes(value.keys.auth,16))throw Error('invalid push subscription keys');
  // Verify the point, not merely its encoding/length.
  const ecdh=createECDH('prime256v1');ecdh.generateKeys();
  ecdh.computeSecret(Buffer.from(value.keys.p256dh as string,'base64url'));
  return {endpoint:value.endpoint,keys:{p256dh:value.keys.p256dh as string,auth:value.keys.auth as string}};
}
function snapshot(value:PushSnapshot):{events:PushEvent[];unavailable:Set<string>}{
  if(!object(value)||typeof value.complete!=='boolean'||!Array.isArray(value.events)||value.events.length>MAX_EVENTS||
     (!value.complete&&!Array.isArray(value.unavailableThreads)))throw Error('bounded Hoopoe event snapshot required');
  const missing=value.unavailableThreads??[];
  if(!Array.isArray(missing)||missing.length>MAX_EVENTS||missing.some(t=>!threadName(t))||(value.complete&&missing.length))
    throw Error('invalid partial snapshot scope');
  const unavailable=new Set(missing);
  const found=new Map<string,PushEvent>();
  for(const e of value.events){
    if(!object(e)||typeof e.id!=='string'||!e.id||e.id.length>512||!threadName(e.thread)||
      (e.kind!=='decision'&&e.kind!=='completed'))throw Error('invalid Hoopoe event');
    if(unavailable.has(e.thread))throw Error('event belongs to unreadable Thread');
    const id=digest(JSON.stringify([e.thread,e.kind,e.id]));
    found.set(id,{id,thread:e.thread,kind:e.kind});
  }
  return {events:[...found.values()],unavailable};
}
function notice(e:PushEvent):PushNotice{
  return {title:e.kind==='decision'?'Hoopoe · 需要你的决定':'Hoopoe · 任务已验收',
    body:e.thread,tag:'hoopoe-'+e.id,thread:e.thread};
}
export function delivery(subject='https://github.com/feng-y/skill'):PushDelivery{
  return async(s,n,keys)=>{
    try{
      // Endpoint validated above; web-push uses https.request (no redirect).
      await webpush.sendNotification(s,JSON.stringify(n),{TTL:3600,urgency:'normal',timeout:5000,
        vapidDetails:{subject,publicKey:keys.publicKey,privateKey:keys.privateKey}});
      return 'accepted';
    }catch(e){
      const code=object(e)?e.statusCode:undefined;
      return code===404||code===410?'gone':'retry';
    }
  };
}

/** Application-owned notifications. Only the existing Hoopoe host supplies
 * authoritative decision and accepted-completion snapshots. No HC polling,
 * separate daemon, model, or execution/approval authority. */
export class HoopoePush {
  private chain:Promise<unknown>=Promise.resolve();
  constructor(private readonly dir:string,private readonly deliver:PushDelivery=delivery(),
    private readonly clock:()=>number=Date.now){}
  private run<T>(fn:()=>Promise<T>):Promise<T>{
    const result=this.chain.then(fn,fn);this.chain=result.then(()=>{},()=>{});return result;
  }
  private path(){return join(this.dir,'state.json');}
  private async ready(){
    await mkdir(this.dir,{recursive:true,mode:0o700});
    const s=await lstat(this.dir);
    if(!s.isDirectory()||s.isSymbolicLink()||(s.mode&0o077))throw Error('push state directory must be private');
  }
  private async save(s:State){
    const body=JSON.stringify(s);
    if(Buffer.byteLength(body)>MAX_STATE)throw Error('push state exceeds bound');
    const temp=join(this.dir,'.push-'+randomUUID());
    try{
      const f=await open(temp,'wx',0o600);
      try{await f.writeFile(body);await f.sync();}finally{await f.close();}
      await rename(temp,this.path());
    }finally{await unlink(temp).catch(()=>{});}
  }
  private async load():Promise<State>{
    await this.ready();
    let raw:string;
    try{
      const st=await lstat(this.path());
      if(!st.isFile()||st.isSymbolicLink()||(st.mode&0o077)||st.size>MAX_STATE)throw Error('invalid private push state');
      raw=await readFile(this.path(),'utf8');
    }catch(e){
      if((e as NodeJS.ErrnoException).code!=='ENOENT')throw e;
      const s:State={schema:1,keys:webpush.generateVAPIDKeys(),devices:{}};
      await this.save(s);return s;
    }
    const s=JSON.parse(raw) as State;
    if(!object(s)||s.schema!==1||!object(s.keys)||!keyBytes(s.keys.publicKey,65)||
       !keyBytes(s.keys.privateKey,32)||!object(s.devices)||Object.keys(s.devices).length>MAX_SUBS)
      throw Error('invalid push state; existing keys must not be replaced');
    const key=createECDH('prime256v1');key.setPrivateKey(Buffer.from(s.keys.privateKey,'base64url'));
    if(key.getPublicKey().toString('base64url')!==s.keys.publicKey)throw Error('push key mismatch');
    for(const [id,d] of Object.entries(s.devices)){
      if(!object(d)||digest(subscription(d.subscription).endpoint)!==id||!Array.isArray(d.seen)||
        d.seen.length>MAX_EVENTS||d.seen.some(k=>typeof k!=='string'||!/^[0-9a-f]{64}$/.test(k))||
        !Array.isArray(d.baselineThreads)||d.baselineThreads.length>MAX_EVENTS||d.baselineThreads.some(t=>!threadName(t))||
        !Number.isFinite(d.retryAt))throw Error('invalid push subscription state');
    }
    return s;
  }
  private statusOf(s:State):PushStatus{return {enabled:true,publicKey:s.keys.publicKey,subscriptionIds:Object.keys(s.devices)};}
  status():Promise<PushStatus>{return this.run(async()=>this.statusOf(await this.load()));}
  subscribe(value:unknown,baseline:PushSnapshot):Promise<PushStatus>{
    return this.run(async()=>{
      const sub=subscription(value),{events,unavailable}=snapshot(baseline),s=await this.load(),id=digest(sub.endpoint);
      // Re-syncing an existing browser does not clear its unseen events.
      const previous=s.devices[id];
      if(!previous&&Object.keys(s.devices).length>=MAX_SUBS)throw Error('maximum subscribed devices reached');
      s.devices[id]={subscription:sub,seen:previous?.seen??events.map(e=>e.id),baselineThreads:previous?.baselineThreads??[...unavailable],retryAt:0};
      await this.save(s);return this.statusOf(s);
    });
  }
  unsubscribe(endpoint:unknown):Promise<PushStatus>{
    return this.run(async()=>{
      if(typeof endpoint!=='string'||endpoint.length>2048)throw Error('invalid subscription endpoint');
      const s=await this.load();delete s.devices[digest(endpoint)];await this.save(s);return this.statusOf(s);
    });
  }
  test(endpoint:unknown):Promise<{accepted:boolean}>{
    return this.run(async()=>{
      if(typeof endpoint!=='string'||endpoint.length>2048)throw Error('invalid subscription endpoint');
      const s=await this.load(),id=digest(endpoint),device=s.devices[id];
      if(!device)throw Error('device is not subscribed');
      const result=await this.deliver(device.subscription,{title:'Hoopoe · 测试通知',body:'后台推送已连接',tag:'hoopoe-test',thread:null},s.keys);
      if(result==='gone'){delete s.devices[id];await this.save(s);}
      return {accepted:result==='accepted'};
    });
  }
  sync(value:PushSnapshot):Promise<{accepted:number;retry:number;gone:number}>{
    return this.run(async()=>{
      if(value.complete!==true&&!Array.isArray(value.unavailableThreads))return {accepted:0,retry:0,gone:0};
      const {events,unavailable}=snapshot(value),s=await this.load(),active=new Set(events.map(e=>e.id));
      let accepted=0,retry=0,gone=0;
      for(const [id,d] of Object.entries(s.devices)){
        // A failed Profile read must neither block healthy Threads nor erase
        // prior deduplication marks. On a full read prune settled events.
        const seen=new Set(value.complete?d.seen.filter(k=>active.has(k)):d.seen);
        const baselined=new Set(d.baselineThreads.filter(t=>!unavailable.has(t)));
        for(const e of events)if(baselined.has(e.thread))seen.add(e.id);
        d.baselineThreads=d.baselineThreads.filter(t=>unavailable.has(t));
        if(seen.size>MAX_EVENTS)throw Error('push history requires a complete snapshot to compact');
        d.seen=[...seen];
        if(d.retryAt>this.clock())continue;
        const pending=events.filter(e=>!seen.has(e.id));
        // Decisions are never coalesced away. Process a bounded batch per tick.
        const decisions=pending.filter(e=>e.kind==='decision').slice(0,1);
        const completions=pending.filter(e=>e.kind==='completed');
        const batches:{events:PushEvent[];notice:PushNotice}[]=decisions.map(e=>({events:[e],notice:notice(e)}));
        // Two or more accepted Todos in one tick are one completion event.
        // A single Thread keeps its Thread deep link; a mixed batch opens the
        // workbench result overview instead of choosing one Thread.
        if(completions.length>=2){
          const threads=new Set(completions.map(e=>e.thread)),thread=threads.size===1?completions[0]!.thread:null;
          batches.push({events:completions,notice:{title:'Hoopoe · '+completions.length+' 项任务已验收',
            body:thread??'打开工作台查看交付结果',
            tag:'hoopoe-completed-'+digest([...threads].sort().join(':')+':'+completions.map(e=>e.id).sort().join(':')),
            thread}});
        }else if(completions.length===1)batches.push({events:[completions[0]!],notice:notice(completions[0]!)});
        for(const batch of batches.slice(0,1)){
          if(seen.size+batch.events.length>MAX_EVENTS)break;
          const result=await this.deliver(d.subscription,batch.notice,s.keys);
          if(result==='gone'){delete s.devices[id];gone++;await this.save(s);break;}
          if(result==='retry'){d.retryAt=this.clock()+60_000;retry++;await this.save(s);break;}
          // Persist after every accepted provider receipt; deterministic tags
          // coalesce a retry if a crash occurred before this write.
          for(const e of batch.events)seen.add(e.id);
          d.seen=[...seen];d.retryAt=0;accepted++;await this.save(s);
        }
      }
      await this.save(s);return {accepted,retry,gone};
    });
  }
}
