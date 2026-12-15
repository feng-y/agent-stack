import {useEffect,useRef,useState} from 'react';
import {markSeen,since} from './herdr-activity.ts';
import type {ActivitySnapshot,SeenMark} from './herdr-activity.ts';
function key(address:string){return 'hoopoe.herdr.seen.v1.'+encodeURIComponent(address);}
function load(address:string):SeenMark|null{
  try{
    const m=JSON.parse(localStorage.getItem(key(address))??'null') as SeenMark|null;
    return m?.version===1&&typeof m.session==='string'&&typeof m.event_id==='string'&&Number.isFinite(m.at)?m:null;
  }catch{return null;}
}
function save(s:ActivitySnapshot){
  try{const mark=markSeen(s,Date.now());if(mark)localStorage.setItem(key(s.agent.address),JSON.stringify(mark));}catch{/* storage is optional */}
}
export function HerdrSince({snapshot}:{snapshot:ActivitySnapshot}){
  const [mark,setMark]=useState<SeenMark|null>(()=>load(snapshot.agent.address));
  const [returned,setReturned]=useState(Date.now);
  const latest=useRef(snapshot),lastVisible=useRef(snapshot);
  latest.current=snapshot;
  useEffect(()=>{
    if(document.visibilityState==='visible')lastVisible.current=snapshot;
  },[snapshot]);
  useEffect(()=>{
    const visibility=()=>{
      if(document.visibilityState==='hidden')save(lastVisible.current);
      else{setMark(load(latest.current.agent.address));setReturned(Date.now());}
    };
    const leaving=()=>save(lastVisible.current);
    document.addEventListener('visibilitychange',visibility);window.addEventListener('pagehide',leaving);
    return()=>{document.removeEventListener('visibilitychange',visibility);window.removeEventListener('pagehide',leaving);save(lastVisible.current);};
  },[]);
  if(!mark)return null;
  const s=since(mark,snapshot,returned);
  if(s.state==='too_recent')return null;
  return <section className="herdr-since">
    <strong>离开期间 · {s.minutes} 分钟</strong>
    {s.state==='changed'?<p>原生会话已切换，不能与上一次记录直接比较。</p>:
      s.state==='partial'?<p>当前日志窗口不足以完整统计；可使用历史检索回查。</p>:
      <p>新增 {s.messages} 条消息、{s.tools} 次调用、{s.errors} 条工具错误{s.changed_tail?'；上一条回复仍有更新':''}。</p>}
    <button onClick={()=>{save(snapshot);setMark(null);}}>已查看</button>
  </section>;
}
