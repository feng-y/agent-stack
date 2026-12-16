import { makeAgentStatusEvent, parseAgentStatusEvent, type AgentStatusEvent } from './status-push.js';
import { randomUUID } from 'node:crypto';
import { stat } from 'node:fs/promises';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { address, digest, HerdrError, obj, str, int, PROTOCOL, MAX_EVENTS, inputDigest } from './types.js';
import type { Identity, SessionRef, Snapshot, AgentInfo, Observation, Pending, RecordValue, Cursor, ToolOutcome } from './types.js';
import { HcClient, describe, statusOf, blockerOf } from './hc.js';
import type { HcCall } from './hc.js';
import { resolveSession } from './session.js';
import type { SessionResolver } from './session.js';
import { readEvents, bounded, runningCell } from './transcript.js';
import { observations } from './observation.js';
import { readHistory, searchPage } from './history.js';
import type { HistoryOptions, HistoryPage, SearchPage } from './history.js';
import { resourceRefs, turnFacts } from './facts.js';
import { checkResource, validResourceQuery } from './open-check.js';
import type { ResourceQuery, ResourceCheck } from './open-check.js';
import type { ResourceRef, TurnFacts } from './facts.js';
import { readNativeMetadata, discoverCapabilities } from './metadata.js';
import type { RuntimeStatus, CapabilityInventory } from './metadata.js';
import { readPicture, validPictureQuery } from './picture.js';
import type { PictureQuery, PictureResult } from './picture.js';
import { readFile } from 'node:fs/promises';
import { stageFiles, validateAttachmentInput } from './attachments.js';
import type { AttachmentPreparation } from './attachments.js';
import { readClaudeQueue, queueView, claudeBox, clearedRows, QueueClaims } from './queue.js';
import type { QueueSnapshot, QueueReceipt } from './queue.js';
import { InteractionClaims, SendClaims, parsePrompt, requestId, claimKey, inputSteps, textKeys, nativeAnswers, answersMatch, expectedNativeAnswers, parseInteractionLookupReceipt, parseSendLookupReceipt } from './interaction.js';
import type { InteractionCard, InteractionAction, InteractionReceipt, InteractionCheckpoint, InteractionLookupReceipt, SendLookupReceipt, SendWaitReceipt, Answer, InputStep, Prompt, StepExpect, NativeResult, Parsed } from './interaction.js';

export interface InspectOptions {cursor?: unknown; limit?: number}
export interface SendOptions {queue?: boolean; requestId?: string; recoverable?: boolean}
export interface SendReceipt {
  submission: 'hc_returned' | 'unconfirmed' | 'already_sent'; binding: string; receipt: RecordValue;
  native_delivery: 'confirmed' | 'unconfirmed'; atomic_session_check: false;
  duplicate: boolean; queue: boolean; request_id: string;
  delivery_stage: 'accepted'|'queued'|'unknown';
}
export interface HerdrReader {
  listAgents(options?: {local?: boolean}): Promise<{agents: AgentInfo[]; scope: 'local' | 'hc'; partial: boolean}>;
  inspect(addr: string, options?: InspectOptions): Promise<Snapshot>;
  history?(addr: string, options?: HistoryOptions): Promise<HistoryPage>;
  search?(addr: string, query: string, options?: HistoryOptions): Promise<SearchPage>;
  glance?(addr: string): Promise<TurnFacts>;
  resources?(addr: string, options?: HistoryOptions): Promise<ResourcePage>;
  status?(addr:string):Promise<RuntimeStatus>;
  commands?(addr:string):Promise<CapabilityInventory>;
  picture?(addr:string,query:PictureQuery):Promise<PictureResult>;
  openCheck?(addr:string,query:ResourceQuery):Promise<ResourceCheck>;
  queue?(addr:string):Promise<QueueSnapshot>;
}
export interface ResourcePage {session: string; resources: ResourceRef[]; older_cursor: HistoryPage['older_cursor']; newer_cursor: HistoryPage['newer_cursor']; has_older: boolean; has_newer: boolean;}
export interface HerdrOptions {hc?: HcCall; resolve?: SessionResolver; claimsDir?: string; sendClaimsDir?: string; queueClaimsDir?: string}
function split(addr: string): {machine?: string; local: string} {
  const a = address(addr), i = a.indexOf('/');
  return i < 0 ? {local: a} : {machine: a.slice(0, i), local: a.slice(i + 1)};
}
type ReadyCard = Extract<InteractionCard, {state: 'ready'}>;
type CapturedReady = {card: ReadyCard; claim: string; ref?: SessionRef; binding?: RecordValue; parsed?: Parsed};
const nativeCallOf = (prompt: Prompt): string | null => prompt.native_call_id ?? null;
function stepMatches(prompt: Prompt, expect: StepExpect): boolean {
  if (expect.stage === 'same') return true;
  if (prompt.kind !== 'question') return false;
  if (expect.stage === 'review') return prompt.stage === 'review';
  return prompt.stage === 'question' && expect.stage === 'question' && prompt.current === expect.current;
}
async function logIdentity(ref: SessionRef): Promise<string> {
  const s = await stat(ref.path, {bigint: true});
  return s.dev + ':' + s.ino;
}
async function bound(ident: Identity, ref: SessionRef) {
  return {...ident, session: ref.session, log: ref.path, inode: await logIdentity(ref)};
}
function sendToken(binding: Awaited<ReturnType<typeof bound>>, ref: SessionRef): string {
  return digest({...binding, ...(ref.format === 'pi' ? {leaf: ref.leaf ?? null} : {})});
}

/** One implementation for local TS callers and the CLI. No state store, scheduling or model calls. */
export class HerdrClient implements HerdrReader {
  readonly hc: HcClient;
  private readonly resolve: SessionResolver;
  private readonly claims: InteractionClaims;
  private readonly sendClaims: SendClaims;
  private readonly queueClaims: QueueClaims;
  constructor(options: HerdrOptions = {}) {
    this.hc = new HcClient(options.hc);
    this.resolve = options.resolve ?? resolveSession;
    const state = process.env.XDG_STATE_HOME || join(homedir(), '.local/state');
    this.claims = new InteractionClaims(options.claimsDir ?? join(state, 'herdr-tools', 'interaction-claims'));
    this.sendClaims = new SendClaims(options.sendClaimsDir ?? join(state, 'herdr-tools', 'send-claims'));
    this.queueClaims = new QueueClaims(options.queueClaimsDir ?? join(state,'herdr-tools','queue-claims'));
  }
  async version(){
    const packageInfo=obj(JSON.parse(await readFile(new URL('../package.json',import.meta.url),'utf8')));
    return {protocol:PROTOCOL,version:str(packageInfo.version)??null,
      commands:['version','doctor','list','inspect','history','search','glance','resources','status','commands','picture','open-check','attach','card','answer','approve','interaction-receipt','send','send-receipt','send-wait','queue','pull-queue','queue-receipt']};
  }
  async doctor() { return {...await this.version(), core: await this.hc.core()}; }
  listAgents(options: {local?: boolean} = {}) { return this.hc.listAgents(options.local); }
  readOnly(): HerdrReader {
    return {listAgents: options => this.listAgents(options), inspect: (addr, options) => this.inspect(addr, options),
      history: (addr, options) => this.history(addr, options), search: (addr, query, options) => this.search(addr, query, options),
      glance: addr => this.glance(addr), resources: (addr, options) => this.resources(addr, options),
      status: addr=>this.status(addr),commands: addr=>this.commands(addr),picture:(addr,query)=>this.picture(addr,query),openCheck:(addr,query)=>this.openCheck(addr,query),queue:addr=>this.queue(addr)};
  }
  async history(addr: string, options: HistoryOptions = {}): Promise<HistoryPage> {
    const {machine,local}=split(addr), direction=options.direction??'older', limit=options.limit??80;
    if(direction!=='older'&&direction!=='newer')throw new HerdrError('invalid','invalid history direction');
    if(!Number.isInteger(limit)||limit<1||limit>MAX_EVENTS)throw new HerdrError('invalid','limit must be 1–200');
    if(machine){
      const args=['history',local,'--direction='+direction,'--limit='+limit];
      if(options.cursor!==undefined){
        const encoded=JSON.stringify(options.cursor);
        if(Buffer.byteLength(encoded)>4096)throw new HerdrError('invalid','cursor too large');
        args.push('--cursor='+encoded);
      }
      const value=await this.hc.remote(machine,args);
      if(!Array.isArray(value.events)||typeof value.session!=='string'||!value.older_cursor||!value.newer_cursor||
        typeof value.has_older!=='boolean'||typeof value.has_newer!=='boolean')
        throw new HerdrError('unavailable','remote history malformed');
      return value as unknown as HistoryPage;
    }
    const t=await this.hc.terminal(local),id=await this.hc.identity(t,local),ref=await this.resolve(t,id);
    // A stale label may point at a past conversation after /clear. Historical
    // access still requires the resolved live native conversation.
    if(ref.source==='pid_bound_label')throw new HerdrError('unresolved','live native history evidence required');
    const binding=await bound(id,ref),page=await readHistory(ref,binding,options);
    const latest=await this.hc.terminal(local),now=await this.hc.identity(latest,local),next=await this.resolve(latest,now);
    if(sendToken(await bound(now,next),next)!==sendToken(binding,ref)||page.older_cursor.inode!==binding.inode)
      throw new HerdrError('changed','native session changed during history read');
    return page;
  }
  async search(addr:string,query:string,options:HistoryOptions={}):Promise<SearchPage>{
    if(typeof query!=='string'||!query.trim()||query.length>512)throw new HerdrError('invalid','bounded nonempty search query required');
    return searchPage(await this.history(addr,{...options,limit:options.limit??MAX_EVENTS}),query,options.direction??'older');
  }
  async glance(addr:string):Promise<TurnFacts>{
    const page=await this.history(addr,{limit:MAX_EVENTS});
    return turnFacts(page.events,page.has_older);
  }
  async resources(addr:string,options:HistoryOptions={}):Promise<ResourcePage>{
    const page=await this.history(addr,options);
    return {session:page.session,resources:resourceRefs(page.events),older_cursor:page.older_cursor,
      newer_cursor:page.newer_cursor,has_older:page.has_older,has_newer:page.has_newer};
  }
  async status(addr:string):Promise<RuntimeStatus>{
    const {machine,local}=split(addr);
    if(machine){
      const v=await this.hc.remote(machine,['status',local]);
      if(!obj(v.agent).address||!['native_log','hc_only'].includes(String(v.source)))
        throw new HerdrError('unavailable','remote status malformed');
      return {...v,agent:{...obj(v.agent),address:addr}} as unknown as RuntimeStatus;
    }
    const t=await this.hc.terminal(local),id=await this.hc.identity(t,local),agent=describe(t,local);
    let ref:SessionRef|undefined;
    let data:RuntimeStatus;
    try{
      ref=await this.resolve(t,id);
      if(ref.source==='pid_bound_label')throw new HerdrError('unresolved','live native metadata evidence required');
    }catch(e){
      if(!(e instanceof HerdrError)||!['unresolved','ambiguous','unsupported'].includes(e.code))throw e;
      data={agent,session:null,model:null,provider:null,effort:null,context_window:null,usage:null,
        source:'hc_only',history_partial:true,limitations:[e.message]};
      const latest=await this.hc.terminal(local);
      if(digest(await this.hc.identity(latest,local))!==digest(id))throw new HerdrError('changed','Agent changed during status read');
      return {...data,agent:describe(latest,local)};
    }
    const binding=await bound(id,ref);
    data=await readNativeMetadata(ref,agent);
    const latest=await this.hc.terminal(local),now=await this.hc.identity(latest,local),next=await this.resolve(latest,now);
    if(sendToken(await bound(now,next),next)!==sendToken(binding,ref))throw new HerdrError('changed','native session changed during status read');
    return {...data,agent:describe(latest,local)};
  }
  async statusEvent(addr:string):Promise<AgentStatusEvent>{
    const {machine,local}=split(addr);
    if(machine){
      const result=parseAgentStatusEvent(await this.hc.remote(machine,['status-event',local]));
      if(result.worker!==local)throw new HerdrError('changed','remote status event names another terminal');
      return makeAgentStatusEvent({...result,worker:addr});
    }
    const t=await this.hc.terminal(local), id=await this.hc.identity(t,local), ref=await this.resolve(t,id);
    if(ref.source==='pid_bound_label')throw new HerdrError('unresolved','verified native session required for a status event');
    const first=await bound(id,ref);
    const latest=await this.hc.terminal(local), latestId=await this.hc.identity(latest,local), next=await this.resolve(latest,latestId);
    const token=sendToken(await bound(latestId,next),next);
    if(next.source==='pid_bound_label'||token!==sendToken(first,ref))
      throw new HerdrError('changed','Agent/session changed during status observation');
    const agent=describe(latest,local);
    return makeAgentStatusEvent({worker:local,session:next.session,binding:token,
      state:agent.status as AgentStatusEvent['state'],turn:agent.turn??-1,statusMs:agent.status_ms??-1});
  }
  async commands(addr:string):Promise<CapabilityInventory>{
    const {machine,local}=split(addr);
    if(machine){
      const v=await this.hc.remote(machine,['commands',local]);
      if(!obj(v.agent).address||!Array.isArray(v.commands)||!Array.isArray(v.models))
        throw new HerdrError('unavailable','remote capabilities malformed');
      return {...v,agent:{...obj(v.agent),address:addr}} as unknown as CapabilityInventory;
    }
    const t=await this.hc.terminal(local),id=await this.hc.identity(t,local);
    const result=await discoverCapabilities(describe(t,local),id);
    const latest=await this.hc.terminal(local);
    if(digest(await this.hc.identity(latest,local))!==digest(id)||describe(latest,local).cwd!==result.agent.cwd)
      throw new HerdrError('changed','Agent or work directory changed during capability discovery');
    return {...result,agent:describe(latest,local)};
  }
  async picture(addr:string,query:PictureQuery):Promise<PictureResult>{
    validPictureQuery(query);
    const {machine,local}=split(addr);
    if(machine){
      const v=await this.hc.remote(machine,['picture',local,'--ref='+JSON.stringify(query)]);
      if(v.session!==query.session||v.event_id!==query.event_id||v.sha256!==query.sha256||typeof v.data!=='string')
        throw new HerdrError('unavailable','remote picture malformed');
      return v as unknown as PictureResult;
    }
    const t=await this.hc.terminal(local),id=await this.hc.identity(t,local),ref=await this.resolve(t,id);
    if(ref.source==='pid_bound_label')throw new HerdrError('unresolved','live native image evidence required');
    const binding=await bound(id,ref),picture=await readPicture(ref,query,binding.inode);
    const latest=await this.hc.terminal(local),now=await this.hc.identity(latest,local),next=await this.resolve(latest,now);
    if(sendToken(await bound(now,next),next)!==sendToken(binding,ref))throw new HerdrError('changed','native session changed during picture read');
    return picture;
  }
  async openCheck(addr:string,query:ResourceQuery):Promise<ResourceCheck>{
    validResourceQuery(query);
    const {machine,local}=split(addr);
    if(machine){
      const v=await this.hc.remote(machine,['open-check',local,'--ref='+JSON.stringify(query)]);
      if(v.session!==query.session||v.resource_id!==query.resource_id||!['available','unavailable','reference_only'].includes(String(v.state)))
        throw new HerdrError('unavailable','remote resource check malformed');
      return v as unknown as ResourceCheck;
    }
    const t=await this.hc.terminal(local),id=await this.hc.identity(t,local),ref=await this.resolve(t,id);
    if(ref.source==='pid_bound_label'||ref.session!==query.session)throw new HerdrError('changed','native resource session changed');
    const binding=await bound(id,ref),page=await readHistory(ref,binding,query.page??{limit:MAX_EVENTS});
    const result=await checkResource(page,query,describe(t,local).cwd);
    const latest=await this.hc.terminal(local),now=await this.hc.identity(latest,local),next=await this.resolve(latest,now);
    if(sendToken(await bound(now,next),next)!==sendToken(binding,ref)||describe(latest,local).cwd!==describe(t,local).cwd)
      throw new HerdrError('changed','native resource session or cwd changed');
    return result;
  }
  private async pending(t: RecordValue, addr: string, obs?: Observation): Promise<Pending> {
    if (!['blocked', 'waiting', 'needs_input', 'attention'].includes(statusOf(t).state ?? '')) return {state: 'unknown', screen: null};
    const s = await this.hc.call(['read', '--json', '--lines', '25', addr]);
    const {text, truncated} = bounded(str(s.text) ?? '');
    return {state: 'waiting', screen: text, truncated: truncated || !s.complete,
      question_candidates: obs?.question_candidates ?? []};
  }
  async inspect(addr: string, options: InspectOptions = {}): Promise<Snapshot> {
    const {machine, local} = split(addr), limit = options.limit ?? 80;
    if (!Number.isInteger(limit) || limit < 1 || limit > MAX_EVENTS) throw new HerdrError('invalid', 'limit must be 1–200');
    if (machine) {
      const args = ['inspect', local, '--limit', String(limit)];
      if (options.cursor !== undefined) {
        const encoded = JSON.stringify(options.cursor);
        if (Buffer.byteLength(encoded) > 4096) throw new HerdrError('invalid', 'cursor too large');
        args.push('--cursor=' + encoded);
      }
      const value = await this.hc.remote(machine, args);
      if (!obj(value.agent).address || !obj(value.native).state || !Array.isArray(value.events))
        throw new HerdrError('unavailable', 'remote snapshot malformed');
      return {...value, agent: {...obj(value.agent), address: addr}} as unknown as Snapshot;
    }
    const t = await this.hc.terminal(local), ident = await this.hc.identity(t, local);
    let ref: SessionRef;
    try { ref = await this.resolve(t, ident); }
    catch (e) {
      if (!(e instanceof HerdrError) || (e.code !== 'unresolved' && e.code !== 'ambiguous' && e.code !== 'unsupported')) throw e;
      const latest = await this.hc.terminal(local), pending = await this.pending(latest, local);
      if (digest(await this.hc.identity(await this.hc.terminal(local), local)) !== digest(ident))
        throw new HerdrError('changed', 'agent changed during read');
      return {agent: describe(latest, local), identity: ident, native: {state: e.code, reason: e.message},
        events: [], observation: null, pending};
    }
    const binding = await bound(ident, ref), page = await readEvents(ref, binding, options.cursor, limit);
    const obs = observations(page.events);
    const latest = await this.hc.terminal(local), pending = await this.pending(latest, local, obs);
    const current = await this.hc.terminal(local), currentId = await this.hc.identity(current, local);
    const currentRef = await this.resolve(current, currentId);
    if (sendToken(await bound(currentId, currentRef), currentRef) !== sendToken(binding, ref) || page.cursor.inode !== binding.inode)
      throw new HerdrError('changed', 'agent/session changed during read; inspect again');
    return {agent: describe(latest, local), identity: ident,
      native: {state: 'resolved', session: ref.session, source: ref.source, binding: sendToken(binding, ref)},
      ...page, observation: obs, pending};
  }
  private async captureCard(local: string): Promise<{card: InteractionCard; claim?: string; ref?: SessionRef; binding?: RecordValue; parsed?: Parsed}> {
    const t = await this.hc.terminal(local);
    const blocker = blockerOf(t);
    if (!blocker) return {card:{state:'none',reason:'Agent is not reporting a blocked request'}};
    // Auth, workspace trust and errors may exist before a native session is
    // resolved. Expose the actual reason, but never reinterpret them as Answer.
    if (blocker.kind !== 'question' && blocker.kind !== 'permission')
      return {card:{state:'unsupported',reason:'Reported blocker has no native Answer/Approve adapter',blocker}};
    const id = await this.hc.identity(t,local);
    const turn=int(t.turn), statusMs=int(t.status_ms);
    if (turn===undefined || statusMs===undefined)
      return {card:{state:'unresolved',reason:'HC blocked episode identity incomplete',blocker}};
    let ref: SessionRef;
    try {ref=await this.resolve(t,id);}
    catch(e){
      if(e instanceof HerdrError && ['unresolved','ambiguous','unsupported'].includes(e.code))
        return {card:{state:'unresolved',reason:'native session identity not verified',blocker}};
      throw e;
    }
    if(ref.source==='pid_bound_label' || (ref.format==='pi' && ref.source!=='pi_live_ref'))
      return {card:{state:'unresolved',reason:'live native session evidence required',blocker}};
    const binding=await bound(id,ref), token=sendToken(binding,ref);
    const page=await readEvents(ref,binding,undefined,MAX_EVENTS);
    // Compare the fresh core/terminal/session before the screen read. Never
    // use scrollback as the current prompt and never treat a failed read as none.
    const now=await this.hc.terminal(local), current=await this.hc.identity(now,local);
    const currentRef=await this.resolve(now,current);
    if(sendToken(await bound(current,currentRef),currentRef)!==token || page.cursor.inode!==binding.inode ||
      statusOf(now).state!=='blocked' || int(now.turn)!==turn || int(now.status_ms)!==statusMs || blockerOf(now)?.kind!==blocker.kind)
      throw new HerdrError('changed','Agent/session/request changed during inspection');
    const screen=await this.hc.call(['read','--json','--lines','0',local]);
    if(screen.complete!==true || typeof screen.text!=='string')
      return {card:{state:'unresolved',reason:'visible screen incomplete',blocker}};
    const parsed=parsePrompt(id.app,screen.text,page.events,str(obj(now.status).kind));
    if(!parsed) return {card:{state:'unsupported',reason:'no complete supported request on the current screen',blocker}};
    const request_id=requestId(token,turn,statusMs,parsed);
    // One response per native question or blocked episode, even if focus, the
    // current question or line wrapping changes. Request identity binds content.
    const claim=claimKey(token,turn,statusMs,parsed);
    return {card:{state:'ready',request_id,binding:token,prompt:parsed.prompt,blocker},claim,ref,binding,parsed};
  }
  private async matchStepRequest(local: string, request: string, binding: string, expect: StepExpect) {
    const deadline=Date.now()+3000;
    for(;;){
      let captured:Awaited<ReturnType<HerdrClient['captureCard']>>|null=null, error:unknown=null;
      try {captured=await this.captureCard(local);}
      catch(e){error=e;}
      if(captured?.card.state==='ready' && captured.card.request_id===request && captured.card.binding===binding && captured.claim &&
         stepMatches(captured.card.prompt,expect)) return captured;
      if(Date.now()>=deadline) throw error ?? new HerdrError('changed','native request did not reach the expected step');
      await new Promise(r=>setTimeout(r,100));
    }
  }
  private async nativeOutcome(prompt: Prompt, ref: SessionRef|undefined, binding: RecordValue|undefined, callId: string|null|undefined):
    Promise<{result: NativeResult; outcome: ToolOutcome|null; answers: Record<string, string[]>|null}> {
    if(!callId || !ref || !binding) return {result:'unknown', outcome:null, answers:null};
    // The runtime appends its result after the picker closes; a tool call may
    // take a few seconds more. Bounded: absence is reported as pending. A
    // Codex running cell is not a result, so keep polling for its wait link.
    let unresolved: {outcome: ToolOutcome|null}|null = null;
    for(let i=0;i<10;i++){
      try {
        const page=await readEvents(ref,binding,undefined,MAX_EVENTS);
        const results=page.events.filter(e=>e.kind==='tool_result' && e.call_id===callId);
        if(results.length){
          const row=results.at(-1)!;
          if(prompt.kind==='question'){
            // An answer map is the only proof of a question result; a missing
            // map is not a denial and must stay unknown.
            const answers=nativeAnswers(prompt,row.text);
            if(answers) return {result:'confirmed', outcome:'ran', answers};
            return {result:'unknown', outcome:row.outcome ?? 'unknown', answers:null};
          }
          const outcome=row.outcome ?? 'unknown';
          if(!(outcome==='unknown' && runningCell(row.text)))
            return {result: outcome==='ran' ? 'confirmed' : outcome==='rejected' ? 'declined' : 'unknown',
              outcome, answers:null};
          unresolved = {outcome};
        }
      } catch { return {result:'unknown', outcome:null, answers:null}; }
      if(i<9) await new Promise(r=>setTimeout(r,300));
    }
    return unresolved ? {result:'unknown', outcome:unresolved.outcome, answers:null}
      : {result:'pending', outcome:null, answers:null};
  }
  async card(addr: string): Promise<InteractionCard> {
    const {machine,local}=split(addr);
    if(machine){
      const value=await this.hc.remote(machine,['card',local]);
      if(!['none','unresolved','unsupported','ready'].includes(String(value.state)))
        throw new HerdrError('unavailable','remote card malformed');
      return value as unknown as InteractionCard;
    }
    return (await this.captureCard(local)).card;
  }
  async interactionReceipt(addr: string, binding: string, request: string): Promise<InteractionLookupReceipt|null> {
    const {machine, local} = split(addr);
    if (!/^[0-9a-f]{64}$/.test(binding) || !/^[0-9a-f]{64}$/.test(request))
      throw new HerdrError('invalid', 'exact binding and request id required');
    if (!machine) {
      const previous=await this.claims.lookup(local,binding,request);
      if(previous?.native_result==='confirmed'||previous?.native_result==='declined')return previous;
      const proof=await this.claims.checkpoint(local,binding,request);
      if(!proof)return previous;
      const result:InteractionLookupReceipt={binding,request_id:request,action:proof.kind,
        submission:previous?.submission ?? 'unconfirmed', native_result:'pending',native_outcome:null,native_answer_match:null};
      try {
        const t=await this.hc.terminal(local), id=await this.hc.identity(t,local), ref=await this.resolve(t,id), current=await bound(id,ref);
        if(ref.source==='pid_bound_label'||sendToken(current,ref)!==binding)return previous??{...result,native_result:'unknown'};
        const page=await readEvents(ref,current,undefined,MAX_EVENTS);
        if(page.more||page.history_truncated||page.cursor.inode!==current.inode||page.events.some(e=>e.kind==='gap'))
          return previous??{...result,native_result:'unknown'};
        const calls=page.events.filter(e=>e.kind==='tool_call'&&e.call_id===proof.call_id);
        const rows=page.events.filter(e=>e.kind==='tool_result'&&e.call_id===proof.call_id);
        const row=rows[0];
        if(calls.length!==1||rows.length>1||(row&&page.events.indexOf(calls[0]!)>=page.events.indexOf(row)))
          return previous??{...result,native_result:'unknown'};
        if(!row)return previous??result;
        if(row.truncated)return previous??{...result,native_result:'unknown'};
        if(proof.kind==='question'&&proof.question){
          const answers=nativeAnswers(proof.question,row.text);
          result.native_answer_match=answers?digest(answers)===proof.expected:null;
          result.native_result=result.native_answer_match?'confirmed':'unknown';
          result.native_outcome=answers?'ran':row.outcome??'unknown';
        }else{
          result.native_outcome=row.outcome??'unknown';
          result.native_result=row.outcome==='ran'?'confirmed':row.outcome==='rejected'?'declined':'unknown';
        }
        if(result.native_result==='confirmed'||result.native_result==='declined')
          await this.claims.recordRecovery(local,binding,result).catch(()=>{});
        return result;
      }catch{return previous??{...result,native_result:'unknown'};}
    }
    const v = await this.hc.remote(machine, ['interaction-receipt', local, '--binding=' + binding, '--request=' + request]);
    return v.receipt === null ? null : parseInteractionLookupReceipt(v.receipt, binding, request);
  }
  private async respond(addr: string, binding: string, request: string, action: InteractionAction): Promise<InteractionReceipt> {
    const {machine,local}=split(addr);
    if(!/^[0-9a-f]{64}$/.test(binding) || !/^[0-9a-f]{64}$/.test(request))
      throw new HerdrError('invalid','exact binding and request id required');
    if(machine){
      const args=action.kind==='approval'
        ? ['approve',local,'--binding='+binding,'--request='+request,'--decision='+action.decision]
        : ['answer',local,'--binding='+binding,'--request='+request,'--answers='+JSON.stringify(action.answers)];
      const v=await this.hc.remote(machine,args,true);
      if(v.request_id!==request || v.action!==action.kind || !['hc_returned','unconfirmed','already_claimed'].includes(String(v.submission)))
        throw new HerdrError('unconfirmed','remote interaction receipt malformed');
      return v as unknown as InteractionReceipt;
    }
    const checked=async():Promise<CapturedReady>=>{
      const captured=await this.captureCard(local);
      if(captured.card.state!=='ready' || captured.card.request_id!==request || captured.card.binding!==binding || !captured.claim)
        throw new HerdrError('changed','the current native request is not the one inspected');
      return captured as CapturedReady;
    };
    const first=await checked();
    // Validate the whole action before claiming: a bad answer leaves no claim.
    const steps=inputSteps(first.card.prompt,action);
    const result=(submission:InteractionReceipt['submission'], duplicate=false):InteractionReceipt=>({
      request_id:request,action:action.kind,submission,native_delivery:'unconfirmed',
      atomic_session_check:false,prompt_state:'unknown',duplicate,
      steps_sent:0,steps_total:steps.length,stopped:null,native_result:'unknown',
      native_outcome:null,native_answer:null,native_answer_match:null});
    if(!await this.claims.claim(first.claim,request,binding,action))
      return result('already_claimed',true);
    let fresh:Awaited<ReturnType<typeof checked>>;
    try {
      fresh=await checked();
      const again=inputSteps(fresh.card.prompt,action);
      if(fresh.claim!==first.claim || JSON.stringify(again)!==JSON.stringify(steps))
        throw new HerdrError('changed','native request changed before dispatch');
    }catch(e){
      // This owner has not attempted a key, so this claim can be released.
      await this.claims.release(first.claim);
      throw e;
    }
    const prompt=fresh.card.prompt,callId=nativeCallOf(prompt);
    if(callId){
      const proof:InteractionCheckpoint={kind:action.kind,call_id:callId};
      if(prompt.kind==='question'&&action.kind==='question'){
        proof.question={...prompt,display:'',questions:prompt.questions.map(q=>({...q,options:[]}))};
        proof.expected=digest(expectedNativeAnswers(prompt,action.answers));
      }
      try { await this.claims.beforeDispatch(local,binding,request,proof); }
      catch(e){await this.claims.release(first.claim);throw e;}
    }
    let receipt=result('hc_returned');
    const persist = async () => {
      // Keep the dispatch claim independent of a lost/stale-readable lookup.
      await this.claims.recordLookup(local,binding,receipt).catch(()=>{});
      await this.claims.finish(first.claim,receipt).catch(()=>{});
      return receipt;
    };
    let ref=fresh.ref, sessionBinding=fresh.binding;
    let sent=0;
    const recordNative=async(prompt:Prompt)=>{
      const outcome=await this.nativeOutcome(prompt,ref,sessionBinding,nativeCallOf(prompt));
      receipt.native_result=outcome.result;
      receipt.native_outcome=outcome.outcome;
      receipt.native_answer=outcome.answers;
      receipt.native_answer_match=prompt.kind==='question' && action.kind==='question'
        ? answersMatch(prompt,action.answers,outcome.answers) : null;
    };
    try {
      for (const step of steps) {
        // Every key is preceded by a fresh terminal/session/screen check.
        const stepCard=await this.matchStepRequest(local,request,binding,step.expect);
        ref=stepCard.ref; sessionBinding=stepCard.binding;
        const keys=step.kind==='text' ? textKeys(step.text) : step.keys;
        if(!keys.length) throw new HerdrError('invalid','empty input step');
        try {
          await this.hc.call(['keys','--json',local,...keys],15000);
        }catch(e){
          // HC may still deliver the keys. Retain the claim rather than retrying.
          receipt.submission='unconfirmed';
          receipt.stopped='unconfirmed';
          throw e;
        }
        sent++;
      }
    }catch(e){
      if(receipt.stopped!=='unconfirmed'){
        receipt.stopped=e instanceof HerdrError && e.code==='unconfirmed' ? 'unconfirmed' : 'changed';
      }
      // No key left this process and none is known to be in flight: safe to release.
      if(sent===0 && receipt.stopped!=='unconfirmed'){
        await this.claims.clearCheckpoint(local,binding,request);
        await this.claims.release(first.claim); throw e;
      }
      receipt.steps_sent=sent;
      await recordNative(first.card.prompt);
      try {
        const after=await this.captureCard(local);
        if(after.card.state==='none' || (after.card.state==='ready' && after.card.request_id!==request))
          receipt.prompt_state='changed';
        else if(after.card.state==='ready' && after.card.request_id===request)
          receipt.prompt_state='still_pending';
      }catch{ /* a failed read is not a confirmed prompt transition */ }
      return persist();
    }
    receipt.steps_sent=sent;
    try {
      const after=await this.captureCard(local);
      if(after.card.state==='none' || (after.card.state==='ready' && after.card.request_id!==request))
        receipt.prompt_state='changed';
      else if(after.card.state==='ready' && after.card.request_id===request)
        receipt.prompt_state='still_pending';
    }catch{ /* a failed read is not a confirmed prompt transition */ }
    // A prompt transition does not prove the native result or model reply.
    await recordNative(first.card.prompt);
    return persist();
  }
  async approve(addr: string,binding: string,request: string,decision: 'allow_once' | 'deny'):Promise<InteractionReceipt>{
    if(decision!=='allow_once' && decision!=='deny')throw new HerdrError('invalid','explicit allow_once or deny required');
    return this.respond(addr,binding,request,{kind:'approval',decision});
  }
  async answer(addr: string,binding: string,request: string,answers: Answer[]):Promise<InteractionReceipt>{
    if(!Array.isArray(answers) || !answers.length || Buffer.byteLength(JSON.stringify(answers))>24000)
      throw new HerdrError('invalid','bounded structured answers required');
    return this.respond(addr,binding,request,{kind:'question',answers});
  }
  private async queueCapture(local:string):Promise<{snapshot:QueueSnapshot;turn:number|null;ref?:SessionRef}>{
    const t=await this.hc.terminal(local),id=await this.hc.identity(t,local),turn=int(t.turn)??null;
    const empty=(state:'not_working'|'unsupported'|'unknown',reason:string):QueueSnapshot=>({
      state,agent:id.app,session:null,binding:null,request_id:null,items:[],source:'none',
      partial:true,pullable:false,pulls_all:false,reason});
    if(statusOf(t).state!=='working')return {snapshot:empty('not_working','Agent is not working'),turn};
    if(!['claude','claude-code','codex','grok','grok-build'].includes(id.app))
      return {snapshot:empty('unsupported','native queue layout not supported'),turn};
    let ref:SessionRef;
    try{ref=await this.resolve(t,id);}catch(e){
      if(e instanceof HerdrError&&['unresolved','ambiguous','unsupported'].includes(e.code))return {snapshot:empty('unknown',e.message),turn};
      throw e;
    }
    if(ref.source==='pid_bound_label')return {snapshot:empty('unknown','live native session not verified'),turn};
    const b=await bound(id,ref),token=sendToken(b,ref);
    const log=ref.format==='claude'?await readClaudeQueue(ref):undefined;
    if(log&&log.inode!==b.inode)throw new HerdrError('changed','native queue log inode changed');
    const screen=await this.hc.call(['read','--json','--lines','0',local]);
    const latest=await this.hc.terminal(local),now=await this.hc.identity(latest,local),next=await this.resolve(latest,now);
    if(sendToken(await bound(now,next),next)!==token||statusOf(latest).state!=='working'||(int(latest.turn)??null)!==turn)
      throw new HerdrError('changed','native queue target changed during read');
    return {snapshot:queueView(id.app,ref.session,token,turn,screen.complete===true?str(screen.text)??'':'',log),turn,ref};
  }
  async queue(addr:string):Promise<QueueSnapshot>{
    const {machine,local}=split(addr);
    if(machine){
      const v=await this.hc.remote(machine,['queue',local]);
      if(!Array.isArray(v.items)||!['visible','empty','not_working','unknown','unsupported'].includes(String(v.state))||
        typeof v.pullable!=='boolean')throw new HerdrError('unavailable','remote queue response malformed');
      return v as unknown as QueueSnapshot;
    }
    return (await this.queueCapture(local)).snapshot;
  }
  async queueReceipt(addr:string,binding:string,request:string):Promise<QueueReceipt|null>{
    const {machine}=split(addr);
    if(!/^[0-9a-f]{64}$/.test(binding)||!/^[0-9a-f]{64}$/.test(request))
      throw new HerdrError('invalid','exact queue binding and request id required');
    if(machine){
      const v=await this.hc.remote(machine,['queue-receipt',split(addr).local,'--binding='+binding,'--request='+request]);
      const r=v.receipt;
      if(r===null)return null;
      const receipt=obj(r);
      if(receipt.binding!==binding||receipt.request_id!==request)throw new HerdrError('unavailable','remote queue receipt malformed');
      return receipt as unknown as QueueReceipt;
    }
    return this.queueClaims.get(request,binding);
  }
  async pullQueue(addr:string,binding:string,request:string):Promise<QueueReceipt>{
    const {machine,local}=split(addr);
    if(!/^[0-9a-f]{64}$/.test(binding)||!/^[0-9a-f]{64}$/.test(request))
      throw new HerdrError('invalid','exact queue binding and request id required');
    if(machine){
      const v=await this.hc.remote(machine,['pull-queue',local,'--binding='+binding,'--request='+request],true);
      if(v.binding!==binding||v.request_id!==request||!['pulling','pulled','partial','unconfirmed'].includes(String(v.state)))
        throw new HerdrError('unconfirmed','remote queue withdrawal receipt malformed');
      return v as unknown as QueueReceipt;
    }
    const prior=await this.queueClaims.get(request,binding);
    if(prior)return prior; // Never re-send a withdrawal key after a lost reply.
    const checked=async()=>{
      const current=await this.queueCapture(local),q=current.snapshot;
      if(!q.pullable||q.binding!==binding||q.request_id!==request||current.turn===null||!current.ref)
        throw new HerdrError('changed','the exact withdrawable queue is no longer visible');
      return current;
    };
    const first=await checked(),text=first.snapshot.items.map(x=>x.text!).join('\n');
    const result:QueueReceipt={binding,request_id:request,state:'pulling',text,keys_sent:0,reason:null,atomic_session_check:false};
    if(!await this.queueClaims.claim(result)){
      const saved=await this.queueClaims.get(request,binding);
      if(!saved)throw new HerdrError('unconfirmed','queue withdrawal already claimed');
      return saved;
    }
    try{await checked();}catch(e){await this.queueClaims.release(request);throw e;}
    const settle=()=>new Promise(r=>setTimeout(r,150));
    const freshScreen=async()=>{
      const verify=async()=>{
        const t=await this.hc.terminal(local),id=await this.hc.identity(t,local),ref=await this.resolve(t,id);
        if(sendToken(await bound(id,ref),ref)!==binding||statusOf(t).state!=='working'||int(t.turn)!==first.turn)
          throw new HerdrError('changed','native queue target or turn changed');
      };
      await verify();
      const s=await this.hc.call(['read','--json','--lines','0',local]);
      await verify();
      if(s.complete!==true||typeof s.text!=='string')throw new HerdrError('unavailable','visible input box unavailable');
      return s.text;
    };
    const save=async(state:QueueReceipt['state'],reason:string|null)=>{
      result.state=state;result.reason=reason;
      await this.queueClaims.save(result);
    };
    const deadline=Date.now()+60_000;
    const key=async(k:'up'|'ctrl+u',verify:()=>Promise<unknown>)=>{
      // Persist the attempted step first. Only these two non-submitting keys
      // are used. A transport failure is not permission to repeat a key.
      result.keys_sent++;
      await this.queueClaims.save(result);
      if(Date.now()>=deadline)throw new HerdrError('unconfirmed','queue withdrawal reached its time bound');
      await verify();
      await this.hc.call(['keys','--json',local,k],12000);
    };
    let recovered=false;
    try{
      await key('up',checked);
      let rows:string[]|undefined;
      for(let i=0;i<6;i++){
        const s=await freshScreen(),box=claudeBox(s);
        if(box&&box.rows.join('\n')===text&&!s.split('\n').some(l=>l.trim()==='ctrl+enter to send now')){rows=box.rows;break;}
        if(box&&!box.rows.every(x=>!x.trim())&&box.rows.join('\n')!=='Press up to edit queued messages')
          throw new HerdrError('changed','input box does not contain exactly the withdrawn text');
        await settle();
      }
      if(!rows)throw new HerdrError('unconfirmed','queue did not return exact text to the input box');
      recovered=true;
      // Durable text already exists in the claim. Mark it recovered before
      // clearing anything, so a caller can recover it even on transport loss.
      await save('partial','exact queued text recovered; input not yet cleared');
      const same=(a:string[],b:string[])=>digest(a)===digest(b);
      const clearLimit=2*rows.length+4;
      for(let step=0;step<clearLimit;step++){
        const s=await freshScreen(),box=claudeBox(s);
        if(!box||!same(box.rows,rows)||s.split('\n').some(l=>l.trim()==='ctrl+enter to send now'))
          throw new HerdrError('changed','input or queue changed while clearing');
        const next=clearedRows(rows);
        await key('ctrl+u',async()=>{
          const check=await freshScreen(),current=claudeBox(check);
          if(!current||!same(current.rows,rows!)||check.split('\n').some(l=>l.trim()==='ctrl+enter to send now'))
            throw new HerdrError('changed','input changed before clear key');
        });
        let transitioned=false;
        for(let i=0;i<6;i++){
          const s=await freshScreen(),box=claudeBox(s);
          if(!box||s.split('\n').some(l=>l.trim()==='ctrl+enter to send now'))
            throw new HerdrError('changed','queue or composer changed while clearing');
          const empty=box.rows.every(x=>!x.trim())||box.rows.join('\n')==='Press up to edit queued messages';
          if(!next.length&&empty){rows=[];transitioned=true;break;}
          if(same(box.rows,next)){rows=next;transitioned=true;break;}
          if(!same(box.rows,rows))throw new HerdrError('changed','input changed while clearing');
          await settle();
        }
        if(!transitioned)throw new HerdrError('unconfirmed','input clear not confirmed');
        if(!rows.length){
          const log=await readClaudeQueue(first.ref!);
          const original=new Set(first.snapshot.items.map(x=>x.event_id));
          if(!log.complete||log.items.some(x=>original.has(x.event_id)))
            throw new HerdrError('unconfirmed','native queue removal not confirmed in log');
          await save('pulled',null);return result;
        }
      }
      throw new HerdrError('unconfirmed','bounded input clear not completed');
    }catch(e){
      const reason=e instanceof HerdrError?e.message:'queue withdrawal outcome unknown';
      await save(recovered?'partial':'unconfirmed',reason).catch(()=>{});
      return result;
    }
  }
  async attach(addr:string,binding:string,message:string,files:string[]):Promise<AttachmentPreparation>{
    address(addr);validateAttachmentInput(binding,message,files);
    const check=async()=>{
      const snap=await this.inspect(addr,{limit:1});
      if(snap.native.state!=='resolved'||snap.native.binding!==binding)
        throw new HerdrError('changed','attachment target is not the inspected live session');
      if(!['claude','claude-code','codex','pi'].includes(snap.agent.app??''))
        throw new HerdrError('unsupported','attachment send not verified for this runtime');
      if(snap.native.source==='pid_bound_label'||(snap.agent.app==='pi'&&snap.native.source!=='pi_live_ref'))
        throw new HerdrError('unresolved','live session evidence required for attachments');
    };
    await check();
    // Preparation and delivery are separate. If a send is unconfirmed, reuse
    // the exact prepared message with the existing send receipt/idempotency
    // semantics; do not stage again and silently create another input.
    return stageFiles(this.hc.call,addr,binding,message,files,check);
  }
  private async delivered(local:string,before:{ref:SessionRef;binding:Awaited<ReturnType<typeof bound>>},cursor:Cursor,
    message:string):Promise<'accepted'|'queued'|'unknown'>{
    const needle=inputDigest(message);let stage:'queued'|'unknown'='unknown';
    // Only records appended after the pre-dispatch cursor count. A rewritten
    // history or replaced native conversation cannot confirm this input.
    for(let i=0;i<5;i++){
      try{
        const t=await this.hc.terminal(local),id=await this.hc.identity(t,local),ref=await this.resolve(t,id);
        if(digest(await bound(id,ref))!==digest(before.binding))return stage;
        for(let j=0;j<4;j++){
          const page=await readEvents(ref,before.binding,cursor,MAX_EVENTS);
          if(page.reset)return stage;
          for(const e of page.events){
            if((e.kind!=='user'&&e.kind!=='queued')||
              (e.input_sha256??(!e.truncated?inputDigest(e.text):''))!==needle)continue;
            if(e.kind==='user')return 'accepted';
            stage='queued';
          }
          const next=page.cursor;
          if(digest(next)===digest(cursor))break;
          cursor=next;
          if(!page.more)break;
        }
        if(stage==='queued')return stage;
      }catch{return stage;}
      if(i<4)await new Promise(r=>setTimeout(r,150));
    }
    return stage;
  }
  async sendReceipt(addr:string,binding:string,request:string):Promise<SendLookupReceipt|null>{
    const {machine,local}=split(addr);
    if(!/^[0-9a-f]{64}$/.test(binding)||!/^[A-Za-z0-9._:-]{1,128}$/.test(request))
      throw new HerdrError('invalid','exact binding and send request id required');
    if(machine){
      const v=await this.hc.remote(machine,['send-receipt',local,'--binding='+binding,'--request='+request]);
      if(v.receipt===null)return null;
      const received=parseSendLookupReceipt(v.receipt,local,binding,request);
      if(!received)throw new HerdrError('unavailable','remote send receipt malformed');
      return {...received,terminal:addr};
    }
    const explicit=digest({binding,requestId:request});
    const keys=/^[0-9a-f]{64}$/.test(request)?[explicit,request]:[explicit];
    return this.sendClaims.lookup(keys,local,binding,request);
  }
  /** One reconciliation attempt. Never sends or retries the original input. */
  async sendWait(addr:string,binding:string,request:string):Promise<SendWaitReceipt|null>{
    const {machine,local}=split(addr);
    if(!/^[0-9a-f]{64}$/.test(binding)||!/^[A-Za-z0-9._:-]{1,128}$/.test(request))
      throw new HerdrError('invalid','exact binding and send request id required');
    if(machine){
      const v=await this.hc.remote(machine,['send-wait',local,'--binding='+binding,'--request='+request]);
      if(v.receipt===null)return null;
      const r=parseSendLookupReceipt(v.receipt,local,binding,request);
      if(!r)throw new HerdrError('unavailable','remote send wait receipt malformed');
      const state=r.delivery_stage==='unknown'?'unproven':r.delivery_stage;
      if(obj(v.receipt).state!==state)throw new HerdrError('unavailable','remote send wait receipt malformed');
      const observed=obj(v.receipt).observed_stage;
      return {...r,terminal:addr,state,...(observed==='accepted'||observed==='queued'?{observed_stage:observed}:{})};
    }
    const explicit=digest({binding,requestId:request});
    const keys=/^[0-9a-f]{64}$/.test(request)?[explicit,request]:[explicit];
    const saved=await this.sendClaims.lookup(keys,local,binding,request);
    if(saved?.delivery_stage==='accepted')return {...saved,state:'accepted'};
    const raw=await this.sendClaims.checkpoint(keys,local,binding,request), r=parseSendLookupReceipt(raw,local,binding,request);
    if(!r||!raw)return null;
    const stage=r.delivery_stage;
    let observedStage:'accepted'|'queued'|undefined;
    if(stage!=='accepted'&&typeof raw.message==='string'&&raw.cursor){
      try{
        const t=await this.hc.terminal(local),id=await this.hc.identity(t,local),ref=await this.resolve(t,id), b=await bound(id,ref);
        if(ref.source!=='pid_bound_label'&&sendToken(b,ref)===binding){
          const observed=await this.delivered(local,{ref,binding:b},raw.cursor as Cursor,raw.message);
          // A late same-text row could belong to other input. Until the
          // runtime records a request marker, this is not a settlement.
          if(observed==='accepted' && raw.recoverable===true){
            const recovered:SendLookupReceipt={...r,delivery_stage:'accepted'};
            await this.sendClaims.recordRecovery(recovered);
            return {...recovered,state:'accepted'};
          }
          if(observed==='accepted'||observed==='queued')observedStage=observed;
        }
      }catch{ /* unavailable evidence is never proof of rejection or delivery */ }
    }
    return {...r,state:stage==='unknown'?'unproven':stage,...(observedStage?{observed_stage:observedStage}:{})};
  }
  async send(addr: string, expected: string, message: string, options: SendOptions = {}): Promise<SendReceipt> {
    const {machine,local}=split(addr),queue=options.queue===true,explicit=options.requestId,recoverable=options.recoverable===true;
    if(typeof expected!=='string'||!/^[0-9a-f]{64}$/.test(expected)||typeof message!=='string'||
      !message.trim()||Buffer.byteLength(message)>24000||message.includes('\0')||message.startsWith('-')||
      (explicit!==undefined&&(typeof explicit!=='string'||!/^[A-Za-z0-9._:-]{1,128}$/.test(explicit))))
      throw new HerdrError('invalid','binding, bounded nonempty message and valid request id required');
    if(recoverable&&(!explicit||/^[!\/]/.test(message.trimStart())||Buffer.byteLength(message)>23900))
      throw new HerdrError('invalid','recoverable send requires an explicit request id and ordinary text');
    const key=explicit?digest({binding:expected,requestId:explicit}):digest({binding:expected,message});
    const request_id=explicit??key,payload=digest(recoverable?{message,queue,recoverable}:{message,queue});
    if(machine){
      const args=['send',local,'--binding='+expected,'--message='+message,...(queue?['--queue']:[]),...(recoverable?['--recoverable']:[]),...(explicit?['--request-id='+explicit]:[])];
      const v=await this.hc.remote(machine,args,true);
      if(!['hc_returned','unconfirmed','already_sent'].includes(String(v.submission))||v.binding!==expected||
        v.request_id!==request_id||!['accepted','queued','unknown'].includes(String(v.delivery_stage))||
        (v.native_delivery!=='confirmed'&&v.native_delivery!=='unconfirmed'))
        throw new HerdrError('unconfirmed','remote send receipt malformed or helper outdated; inspect before retrying');
      return v as unknown as SendReceipt;
    }
    const check=async(ready:boolean)=>{
      const t=await this.hc.terminal(local),id=await this.hc.identity(t,local),ref=await this.resolve(t,id);
      if(!['claude','codex','pi'].includes(ref.format))throw new HerdrError('unsupported','native send not yet verified for this runtime');
      if(ref.source==='pid_bound_label'||(ref.format==='pi'&&ref.source!=='pi_live_ref'))
        throw new HerdrError('unresolved','native send requires live session evidence');
      const binding=await bound(id,ref);
      if(sendToken(binding,ref)!==expected)throw new HerdrError('changed','agent/session no longer matches inspected binding');
      const state=statusOf(t).state??'unknown';
      if(ready&&state!=='idle'&&state!=='done'&&!(queue&&state==='working'))
        throw new HerdrError('not_ready',queue?'queued send requires idle, done or working':'guarded send requires idle or done');
      return {state,ref,binding};
    };
    const pre=await check(false);
    if(recoverable&&!['claude','codex'].includes(pre.ref.format))
      throw new HerdrError('unsupported','recoverable send is supported only for Claude Code and Codex');
    const wire=recoverable?message+'\n\n[Herdr delivery: '+randomUUID()+']':message;
    const scope={terminal:local,binding:expected,request_id};
    const claim=await this.sendClaims.claim(key,payload,scope);
    const result=(submission:SendReceipt['submission'],stage:SendReceipt['delivery_stage'],receipt:RecordValue={},duplicate=false):SendReceipt=>({
      submission,binding:expected,receipt,native_delivery:stage==='unknown'?'unconfirmed':'confirmed',
      atomic_session_check:false,duplicate,queue,request_id,delivery_stage:stage});
    if(!claim.claimed){
      const known=await this.sendReceipt(local,expected,request_id);
      return result('already_sent',known?.delivery_stage??claim.stage,{},true);
    }
    let before:Awaited<ReturnType<typeof check>>,cursor:Cursor|undefined;
    try{
      let observed:Cursor|undefined;
      for(let attempt=0;attempt<(recoverable?3:1);attempt++){
        before=await check(true);
        const page=await readEvents(before.ref,before.binding,observed,MAX_EVENTS);
        if(page.cursor.inode!==before.binding.inode || (observed&&page.reset))
          throw new HerdrError('changed','native transcript changed before dispatch');
        if(!page.more){cursor=page.cursor;break;}
        if(recoverable&&attempt<2){
          // A native writer may not have appended the newline yet. Resume
          // only from the last complete record in the same bound transcript.
          observed=page.cursor;
          await new Promise(r=>setTimeout(r,150));
        }
      }
      if(recoverable&&!cursor)
        throw new HerdrError('not_dispatched','native transcript still incomplete; no input sent');
      before=await check(true);
      // Checkpoint the private payload and pre-send position before the first
      // external write. A restart can read back the exact request, not resend it.
      await this.sendClaims.beforeDispatch(key,payload,scope,{message:wire,cursor:cursor??null,...(recoverable?{recoverable:true}:{})});
    }catch(e){await this.sendClaims.release(key);throw e;}
    const ifArgs=before.state==='working'?['--if','working']:before.state==='idle'?['--if','idle']:[];
    let receipt:RecordValue={},submission:SendReceipt['submission']='hc_returned';
    try{receipt=await this.hc.call(['send','--json',...ifArgs,local,wire],80000);}
    catch{submission='unconfirmed';}
    const stage=cursor?await this.delivered(local,before,cursor,wire):'unknown';
    // The claim is retained even on a confirmed send. A caller deliberately
    // repeating text must provide a new request id, not retry the old one.
    await this.sendClaims.finish(key,payload,{...scope,delivery_stage:stage},{message:wire,cursor:cursor??null,...(recoverable?{recoverable:true}:{})}).catch(()=>{});
    return result(submission,stage,receipt);
  }
}
