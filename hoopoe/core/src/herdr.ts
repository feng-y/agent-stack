import { HerdrClient, HerdrError } from '@feng-y/herdr-tools';
import type { HerdrReader, Identity, Snapshot, Cursor, Observation, Pending, HistoryOptions, HistoryCursor } from '@feng-y/herdr-tools';

// Hoopoe owns logical bindings and work acceptance. Herdr Tools owns the
// native observation. The view never creates a member or exposes input.
export type WorkerBinding = Identity;
export type NativeEvidence =
  | { state: 'observed'; source: 'native_execution'; session: string; observation: Observation; pending: Pending;
      cursor: Cursor; reset: boolean; more: boolean; history_truncated: boolean; bounded: true;
      attribution: 'observed tool events; not work completion or independent verification' }
  | { state: 'identity_changed' | 'unresolved' | 'unavailable'; reason: string };

type HttpReply = { status: number; body: unknown };
export interface HerdrRequest {
  method: string;
  // The host supplies the parsed request URL and its existing auth decision.
  url: URL;
  authenticated: boolean;
}
const prefix = '/api/chief/v1/herdr/agents';
const addressPattern = /^(?:[A-Za-z0-9][A-Za-z0-9_.-]*\/)?t[0-9a-z]+$/;
const fields = ['core', 'created_ms', 'pid', 'foreground_pid', 'app'] as const;

function matchesBinding(binding: WorkerBinding, snap: Snapshot): boolean {
  const local = binding.address.split('/').at(-1);
  return snap.agent.address === binding.address &&
    (snap.identity.address === binding.address || snap.identity.address === local) &&
    fields.every(key => binding[key] === snap.identity[key]);
}
function error(status: number, code: string): HttpReply {
  return { status, body: { error: { code } } };
}
function viewerSnapshot(snap: Snapshot) {
  // Only fields needed by the existing global Viewer. Never return the
  // native send binding, HC process identifiers, or an executable command.
  const native = snap.native.state === 'resolved'
    ? { state: snap.native.state, session: snap.native.session, source: snap.native.source }
    : snap.native;
  const page = 'cursor' in snap
    ? { reset: snap.reset, more: snap.more, history_truncated: snap.history_truncated }
    : {};
  return { agent: snap.agent, native, events: snap.events, observation: snap.observation,
    pending: snap.pending, ...page };
}

/** A direct-import application module, not a separate server or CLI bridge. */
export class HoopoeHerdr {
  private readonly reader: HerdrReader;
  constructor(reader: HerdrReader = new HerdrClient().readOnly()) {
    this.reader = reader;
  }

  async observeBound(binding: WorkerBinding, cursor?: Cursor): Promise<NativeEvidence> {
    try {
      const snap = await this.reader.inspect(binding.address, { limit: 40, cursor });
      if (!matchesBinding(binding, snap)) return { state: 'identity_changed', reason: 'native observation identity mismatch' };
      if (snap.native.state !== 'resolved' || !snap.observation || !('cursor' in snap))
        return { state: 'unresolved', reason: 'native session not resolved' };
      return { state: 'observed', source: 'native_execution', session: snap.native.session,
        observation: snap.observation, pending: snap.pending, cursor: snap.cursor, reset: snap.reset,
        more: snap.more, history_truncated: snap.history_truncated, bounded: true,
        attribution: 'observed tool events; not work completion or independent verification' };
    } catch (e) {
      if (e instanceof HerdrError && e.code === 'changed')
        return { state: 'identity_changed', reason: 'native session changed during read' };
      return { state: 'unavailable', reason: 'native observation unavailable' };
    }
  }

  /** Route adapter for the existing authenticated Hoopoe host. No listener,
   * state store, dispatch method, or authority to approve pending requests. */
  async handle(request: HerdrRequest): Promise<HttpReply | undefined> {
    const path = request.url.pathname;
    if (path !== prefix && !path.startsWith(prefix + '/')) return undefined;
    if (!request.authenticated) return error(401, 'unauthenticated');
    if (request.method !== 'GET') return error(404, 'not_found');
    try {
      if(path===prefix)return request.url.search?error(404,'not_found'):{status:200,body:await this.reader.listAgents()};
      const parts=path.slice(prefix.length+1).split('/');
      if(!parts[0]||parts.length>2)return error(404,'not_found');
      let addr:string;
      try{addr=decodeURIComponent(parts[0]);}catch{return error(404,'not_found');}
      if(!addressPattern.test(addr))return error(404,'not_found');
      if(parts.length===1)return request.url.search?error(404,'not_found'):{status:200,body:viewerSnapshot(await this.reader.inspect(addr,{limit:80}))};
      const operation=parts[1],params=request.url.searchParams;
      if(operation==='queue'){
        if(request.url.search||!this.reader.queue)return error(404,'not_found');
        const q=await this.reader.queue(addr);
        return {status:200,body:{...q,binding:null,request_id:null,pullable:false}};
      }
      if(operation==='status'||operation==='glance'||operation==='commands'){
        if(request.url.search||!this.reader[operation])return error(404,'not_found');
        return {status:200,body:await this.reader[operation](addr)};
      }
      if(operation==='picture'){
        const session=params.get('session')??'',event_id=params.get('event_id')??'',sha256=params.get('sha256')??'';
        const keys=['session','event_id','sha256'];
        if([...params.keys()].some(k=>!keys.includes(k))||keys.some(k=>params.getAll(k).length!==1)||
          !session||session.length>256||!event_id||event_id.length>512||!/^[0-9a-f]{64}$/.test(sha256))return error(400,'invalid');
        if(!this.reader.picture)return error(404,'not_found');
        return {status:200,body:await this.reader.picture(addr,{session,event_id,sha256})};
      }
      if(operation!=='history'&&operation!=='search'&&operation!=='resources')return error(404,'not_found');
      const allowed=new Set(['direction','cursor','limit',...(operation==='search'?['query']:[])]);
      for(const key of params.keys())if(!allowed.has(key)||params.getAll(key).length!==1)return error(400,'invalid');
      const direction=params.get('direction')??'older',limit=Number(params.get('limit')??(operation==='search'?200:80));
      if((direction!=='older'&&direction!=='newer')||!Number.isInteger(limit)||limit<1||limit>200)return error(400,'invalid');
      let cursor:HistoryCursor|undefined;
      const raw=params.get('cursor');
      if(raw!==null){if(Buffer.byteLength(raw)>4096)return error(400,'invalid');try{cursor=JSON.parse(raw) as HistoryCursor;}catch{return error(400,'invalid');}}
      const options:HistoryOptions={direction,limit,cursor};
      if(operation==='search'){
        const query=params.get('query')??'';
        if(!query.trim()||query.length>512)return error(400,'invalid');
        if(!this.reader.search)return error(404,'not_found');
        return {status:200,body:await this.reader.search(addr,query,options)};
      }
      if(!this.reader[operation])return error(404,'not_found');
      return {status:200,body:await this.reader[operation](addr,options)};
    } catch (e) {
      if (e instanceof HerdrError && ['changed', 'ambiguous', 'not_agent'].includes(e.code))
        return error(409, e.code);
      if(e instanceof HerdrError&&e.code==='invalid')return error(400,'invalid');
      return error(503, 'unavailable');
    }
  }
}
