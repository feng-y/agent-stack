export type AgentBucket='waiting'|'working'|'done'|'idle'|'other';
export interface ActivityAgent{address:string;status:string|null;title?:string|null;name?:string|null}
export function agentBucket(status:string|null):AgentBucket{
  if(['blocked','waiting','needs_input','attention'].includes(status??''))return 'waiting';
  if(['working','running'].includes(status??''))return 'working';
  if(status==='done')return 'done';
  if(status==='idle')return 'idle';
  return 'other';
}
export function agentOverview(agents:ActivityAgent[]):Record<AgentBucket|'total',number>{
  const result={total:agents.length,waiting:0,working:0,done:0,idle:0,other:0};
  for(const a of agents)result[agentBucket(a.status)]++;
  return result;
}
export function newlyWaiting(previous:ActivityAgent[],current:ActivityAgent[]):ActivityAgent[]{
  const seen=new Map(previous.map(a=>[a.address,agentBucket(a.status)]));
  // Discovery is not a transition. An already-blocked newly discovered agent
  // is visible in Needs you but is not a repeated browser notification.
  return current.filter(a=>agentBucket(a.status)==='waiting'&&seen.has(a.address)&&seen.get(a.address)!=='waiting');
}
export interface ActivityEvent {kind:string;event_id?:string;text:string;timestamp?:string|null;truncated:boolean;is_error?:boolean}
export interface ActivitySnapshot {agent:ActivityAgent;native:{state:string;session?:string};events:ActivityEvent[];history_truncated?:boolean;more?:boolean}
export interface SeenMark {version:1;session:string;at:number;event_id:string;fingerprint:string}
export type SinceResult={state:'known'|'partial'|'changed'|'too_recent';minutes:number;messages:number;tools:number;errors:number;changed_tail:boolean};
function fingerprint(event:ActivityEvent):string{
  // Display-only fingerprint to distinguish a streamed row that changed.
  // It is never a control or authorization token.
  let h=2166136261;
  for(const c of event.kind+'\0'+event.text){h^=c.codePointAt(0)!;h=Math.imul(h,16777619);}
  return (h>>>0).toString(16);
}
export function markSeen(s:ActivitySnapshot,now:number):SeenMark|null{
  const event=s.events.at(-1),session=s.native.session;
  return s.native.state==='resolved'&&session&&event?.event_id?{
    version:1,session,at:now,event_id:event.event_id,fingerprint:fingerprint(event)}:null;
}
export function since(mark:SeenMark,s:ActivitySnapshot,now:number):SinceResult{
  const minutes=Math.max(0,Math.floor((now-mark.at)/60000));
  const result={minutes,messages:0,tools:0,errors:0,changed_tail:false};
  if(mark.version!==1||!s.native.session||s.native.session!==mark.session)return {...result,state:'changed'};
  if(minutes<5)return {...result,state:'too_recent'};
  const at=s.events.findIndex(e=>e.event_id===mark.event_id);
  if(at<0)return {...result,state:'partial'};
  const tail=s.events[at]!,events=s.events.slice(at+1);
  return {state:s.more?'partial':'known',minutes,
    messages:events.filter(e=>e.kind==='user'||e.kind==='assistant').length,
    tools:events.filter(e=>e.kind==='tool_call').length,
    errors:events.filter(e=>e.kind==='tool_result'&&e.is_error===true).length,
    changed_tail:fingerprint(tail)!==mark.fingerprint};
}
