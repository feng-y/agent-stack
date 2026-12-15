// Web Push only. No fetch listener or offline transcript cache.
self.addEventListener('install', event => event.waitUntil(self.skipWaiting()));
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));
self.addEventListener('push', event => {
  let data={};
  try{const value=event.data?.json();if(value&&typeof value==='object')data=value;}catch{}
  const text=(v,n)=>typeof v==='string'?v.slice(0,n):'';
  const thread=typeof data.thread==='string'&&/^[a-z0-9][a-z0-9_-]{0,127}$/.test(data.thread)?data.thread:null;
  event.waitUntil(self.registration.showNotification(text(data.title,120)||'Hoopoe', {
    body:text(data.body,200),icon:'/assets/hoopoe-pwa.svg',tag:text(data.tag,120)||'hoopoe',
    data:{thread}
  }));
});
self.addEventListener('notificationclick', event=>{
  event.notification.close();
  const thread=event.notification.data?.thread;
  const url=new URL('/',self.registration.scope);
  if(typeof thread==='string'&&/^[a-z0-9][a-z0-9_-]{0,127}$/.test(thread))url.searchParams.set('thread',thread);
  event.waitUntil((async()=>{
    const windows=await self.clients.matchAll({type:'window',includeUncontrolled:true});
    const client=windows.find(c=>new URL(c.url).origin===url.origin);
    if(client){
      try{await client.navigate(url.href);await client.focus();return;}catch{}
    }
    await self.clients.openWindow(url.href);
  })());
});
