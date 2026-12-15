import assert from 'node:assert/strict';
import {test} from 'node:test';
import {createECDH,randomBytes} from 'node:crypto';
import {mkdtemp,rm,writeFile,readFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {HoopoePush} from '../dist/index.js';
const snap=(...events)=>({complete:true,events});
const e=(id,kind='decision',thread='test-thread')=>({id,kind,thread});
const sub=(name='phone')=>{
  const k=createECDH('prime256v1');k.generateKeys();
  return {endpoint:'https://web.push.apple.com/'+name,keys:{p256dh:k.getPublicKey().toString('base64url'),auth:randomBytes(16).toString('base64url')}};
};
async function setup(t){
  const dir=await mkdtemp(join(tmpdir(),'hoopoe-push-'));t.after(()=>rm(dir,{recursive:true,force:true}));
  const notices=[];let outcome='accepted',time=0;
  const create=()=>new HoopoePush(dir,async(s,n)=>{notices.push(n);return outcome},()=>time);
  return {dir,create,notices,setOutcome:v=>{outcome=v;},advance:n=>{time+=n;}};
}
test('subscribe baseline, new user decision and accepted completion, restart deduplication',async t=>{
  const f=await setup(t),p=f.create(),s=sub();
  await p.subscribe(s,snap(e('existing')));
  assert.deepEqual(await p.sync(snap(e('existing'))),{accepted:0,retry:0,gone:0});
  const current=snap(e('existing'),e('new'),e('done','completed'));
  assert.equal((await p.sync(current)).accepted,1);
  assert.equal((await p.sync(current)).accepted,1);
  assert.deepEqual(f.notices.map(n=>n.thread),['test-thread','test-thread']);
  assert.ok(!JSON.stringify(f.notices).includes('existing'));
  assert.equal((await f.create().sync(current)).accepted,0);
  await p.subscribe(s,current);
  assert.equal((await p.sync(current)).accepted,0);
  await p.unsubscribe(s.endpoint);
  assert.equal((await f.create().status()).subscriptionIds.length,0);
});
test('partial reads do not reset dedup; retries and removed endpoints are explicit',async t=>{
  const f=await setup(t),p=f.create(),s=sub();
  await p.subscribe(s,snap(e('old')));
  await p.sync({complete:false,events:[]});
  f.setOutcome('retry');
  const current=snap(e('old'),e('new'));
  assert.equal((await p.sync(current)).retry,1);
  assert.equal((await p.sync(current)).retry,0);
  f.advance(60_000);f.setOutcome('accepted');
  assert.equal((await p.sync(current)).accepted,1);
  assert.equal(f.notices.length,2);
  f.setOutcome('gone');
  assert.equal((await p.sync(snap(e('other')))).gone,1);
  assert.equal((await p.status()).subscriptionIds.length,0);
});
test('completion burst coalesces; decisions still get individual notices',async t=>{
  const f=await setup(t),p=f.create();
  await p.subscribe(sub(),snap());
  const events=snap(e('d1'),e('d2'),...Array.from({length:8},(_,i)=>e('c'+i,'completed')));
  for(let i=0;i<3;i++)await p.sync(events);
  assert.equal(f.notices.length,3);assert.match(f.notices[2].title,/8/);
  assert.equal(f.notices[2].thread,'test-thread');
});
test('two accepted Todos group by Thread; mixed Threads open the workbench; decisions stay single',async t=>{
  const same=await setup(t),p1=same.create();
  await p1.subscribe(sub(),snap());
  await p1.sync(snap(e('a','completed','thread-a'),e('b','completed','thread-a')));
  assert.equal(same.notices.length,1);assert.match(same.notices[0].title,/2 项任务已验收/);
  assert.equal(same.notices[0].thread,'thread-a');

  const mixed=await setup(t),p2=mixed.create();
  await p2.subscribe(sub(),snap());
  await p2.sync(snap(e('c','completed','thread-a'),e('d','completed','thread-b')));
  assert.equal(mixed.notices.length,1);assert.equal(mixed.notices[0].thread,null);

  const single=await setup(t),p3=single.create();
  await p3.subscribe(sub(),snap());
  await p3.sync(snap(e('decision','decision'),e('e','completed','thread-a'),e('f','completed','thread-a')));
  assert.equal(single.notices.length,1);assert.equal(single.notices[0].thread,'test-thread');
  await p3.sync(snap(e('decision','decision'),e('e','completed','thread-a'),e('f','completed','thread-a')));
  assert.equal(single.notices.length,2);assert.equal(single.notices[1].thread,'thread-a');
});
test('invalid external endpoints and corrupt state cannot be used or overwritten',async t=>{
  const f=await setup(t),p=f.create(),s=sub();
  await assert.rejects(p.subscribe({...s,endpoint:'https://example.test/hook'},snap()));
  await assert.rejects(p.subscribe({...s,endpoint:'https://push.apple.com@evil.test/hook'},snap()));
  await assert.rejects(p.subscribe({...s,endpoint:'https://push.apple.com:8443/hook'},snap()));
  await p.status();const path=join(f.dir,'state.json');
  await writeFile(path,'broken');
  await assert.rejects(p.status());assert.equal(await readFile(path,'utf8'),'broken');
});

test('unavailable Thread does not block healthy decisions or erase prior deduplication',async t=>{
  const f=await setup(t),p=f.create(),s=sub();
  const old={id:'existing',thread:'unavailable-thread',kind:'decision'};
  await p.subscribe(s,snap(old));
  const missing={complete:false,unavailableThreads:['unavailable-thread'],events:[e('healthy')]};
  assert.equal((await p.sync(missing)).accepted,1);
  assert.equal((await p.sync(snap(old,e('healthy')))).accepted,0);
  const s2=sub('second');
  await p.subscribe(s2,missing);
  assert.equal((await p.sync(snap(old,e('healthy')))).accepted,0);
  assert.equal(f.notices.length,1);
});
