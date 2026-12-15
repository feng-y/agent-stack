import { Bell } from 'lucide-react';
import { useEffect,useState } from 'react';
import { API_BASE } from '../api/http.ts';

type Status = {enabled:true;publicKey:string;subscriptionIds:string[]} | {enabled:false;reason:string};
type DeviceState='checking'|'unavailable'|'off'|'on';
const capable=()=>window.isSecureContext&&'serviceWorker' in navigator&&'PushManager' in window&&'Notification' in window;
async function call<T>(operation:string,body?:object):Promise<T>{
  const r=await fetch(API_BASE+'/push/'+operation,{credentials:'same-origin',
    ...(body===undefined?{headers:{Accept:'application/json'}}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})});
  if(!r.ok)throw Error('通知服务请求失败 ('+r.status+')');
  return await r.json() as T;
}
async function current(){
  const registration=await navigator.serviceWorker.getRegistration('/');
  return registration?.pushManager.getSubscription()??null;
}
async function hash(endpoint:string){
  const bytes=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(endpoint));
  return Array.from(new Uint8Array(bytes),x=>x.toString(16).padStart(2,'0')).join('');
}
function publicKey(value:string){
  const b64=value.replace(/-/g,'+').replace(/_/g,'/');
  return Uint8Array.from(atob(b64+'='.repeat((4-b64.length%4)%4)),c=>c.charCodeAt(0));
}
export function PushControl(){
  const [status,setStatus]=useState<Status|null>(null),[state,setState]=useState<DeviceState>('checking');
  const [expanded,setExpanded]=useState(false),[busy,setBusy]=useState(false),[message,setMessage]=useState('');
  async function refresh(){
    if(!capable()){setState('unavailable');return;}
    const next=await call<Status>('status');setStatus(next);
    if(!next.enabled){setState('unavailable');return;}
    const sub=await current();
    setState(sub&&next.subscriptionIds.includes(await hash(sub.endpoint))?'on':'off');
  }
  useEffect(()=>{void refresh().catch(()=>setState('unavailable'));},[]);
  async function toggle(){
    if(busy||!status?.enabled)return;
    setBusy(true);setMessage('');
    try{
      if(state==='on'){
        const sub=await current();
        if(sub){await call('unsubscribe',{endpoint:sub.endpoint});await sub.unsubscribe();}
        await refresh();return;
      }
      // Directly invoked by the user gesture before any network await (iOS).
      const permission=Notification.permission==='granted'?'granted':await Notification.requestPermission();
      if(permission!=='granted')throw Error('系统通知权限未授予。');
      await navigator.serviceWorker.register('/assets/hoopoe-sw.js',{scope:'/'});
      const registration=await navigator.serviceWorker.ready;
      let sub=await registration.pushManager.getSubscription();
      if(!sub)sub=await registration.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:publicKey(status.publicKey)});
      await call('subscribe',{subscription:sub.toJSON()});
      await refresh();setMessage('本设备已订阅后台通知。');
    }catch(e){setMessage(String(e));}
    finally{setBusy(false);}
  }
  async function test(){
    setBusy(true);setMessage('');
    try{
      const sub=await current();if(!sub)throw Error('本设备尚未订阅。');
      const result=await call<{accepted:boolean}>('test',{endpoint:sub.endpoint});
      setMessage(result.accepted?'推送服务已接收测试通知，请检查系统通知。':'测试通知未获推送服务确认。');
    }catch(e){setMessage(String(e));}finally{setBusy(false);}
  }
  return <section className="host-push">
    <button className="host-nav" type="button" aria-expanded={expanded} onClick={()=>setExpanded(v=>!v)}>
      <span className="host-nav-label"><Bell size={16} aria-hidden/> 后台推送</span>
      <span className="host-small">{state==='on'?'已开启':state==='off'?'未开启':state==='checking'?'检查中':'不可用'}</span>
    </button>
    {expanded&&<>
      <p className="host-small">需要你决定或任务验收完成时通知。不会推送所有 Agent 的运行状态。</p>
      {state==='unavailable'?<>
        <p className="host-small">需要已启用推送的 HTTPS 宿主；iPhone 请先将 Hoopoe 添加到主屏幕。</p>
        <div className="host-push-actions"><button type="button" onClick={()=>void refresh().catch(e=>setMessage(String(e)))}>重新检查</button></div>
      </>:<div className="host-push-actions">
        <button type="button" disabled={busy||state==='checking'} onClick={()=>void toggle()}>{state==='on'?'关闭本设备':'开启本设备'}</button>
        {state==='on'&&<button type="button" disabled={busy} onClick={()=>void test()}>测试推送</button>}
      </div>}
      {message&&<p className="host-small" role="status">{message}</p>}
    </>}
  </section>;
}
