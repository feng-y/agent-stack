import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp, writeFile, readFile, readdir, rm} from 'node:fs/promises';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {makeAgentStatusEvent, pushAgentStatus} from '../dist/status-push.js';

test('lost status ACK is retried with original bytes without discarding newer observations', async t=>{
  const dir=await mkdtemp(join(tmpdir(),'herdr-status-'));
  t.after(()=>rm(dir,{recursive:true,force:true}));
  const sink=join(dir,'sink'), log=join(dir,'received');
  await writeFile(sink, '#!'+process.execPath+'\n'+
    "const fs=require('node:fs');const p=process.argv[2];const e=JSON.parse(fs.readFileSync(0,'utf8'));const exists=fs.existsSync(p);fs.appendFileSync(p,JSON.stringify(e)+'\\n');if(!exists)process.exit(2);console.log(JSON.stringify({sourceEventId:e.eventId,receipt:{id:'native-status:'+e.eventId,state:'received',receivedAt:1}}));",
    {mode:0o700});
  const field={worker:'t1',binding:'a'.repeat(64),session:'native-s1',state:'working',turn:1,statusMs:42};
  const a=makeAgentStatusEvent(field), b=makeAgentStatusEvent({...field,state:'blocked',statusMs:43});
  const root=join(dir,'outbox');
  await assert.rejects(pushAgentStatus('t1',sink,[log],async()=>a,root),{code:'unconfirmed'});
  const dirs=await readdir(root);
  assert.deepEqual(await readdir(join(root,dirs[0])),[a.eventId+'.pending']);
  let sampled=false;
  const resumed=await pushAgentStatus('t1',sink,[log],async()=>{
    sampled=true;
    const rows=(await readFile(log,'utf8')).trim().split('\n').map(x=>JSON.parse(x));
    assert.deepEqual(rows,[a], 'capture current observation before trying to deliver');
    return b;
  },root);
  assert.equal(sampled,true);
  assert.equal(resumed.drained.length,2);
  assert.deepEqual((await readdir(join(root,dirs[0]))).sort(),[a.eventId+'.acked',b.eventId+'.acked'].sort());
  assert.equal((await pushAgentStatus('t1',sink,[log],async()=>b,root)).state,'already_acknowledged');
  assert.deepEqual((await readFile(log,'utf8')).trim().split('\n').map(x=>JSON.parse(x)),[a,a,b]);
});

test('wrong source event receipt never retires an unconfirmed status',async t=>{
  const dir=await mkdtemp(join(tmpdir(),'herdr-status-invalid-'));
  t.after(()=>rm(dir,{recursive:true,force:true}));
  const sink=join(dir,'sink'); await writeFile(sink,'#!'+process.execPath+'\nconsole.log(JSON.stringify({sourceEventId:"bad",receipt:{id:"i",state:"processed",receivedAt:1}}));',{mode:0o700});
  const event=makeAgentStatusEvent({worker:'t2',binding:'b'.repeat(64),session:'id-2',state:'done',turn:3,statusMs:555});
  const root=join(dir,'outbox');
  await assert.rejects(pushAgentStatus('t2',sink,[],async()=>event,root),{code:'unconfirmed'});
  const [child]=await readdir(root);
  assert.deepEqual(await readdir(join(root,child)),[event.eventId+'.pending']);
});

test('sink outage retains every sampled transition until a matching durable ACK',async t=>{
  const dir=await mkdtemp(join(tmpdir(),'herdr-status-outage-'));
  t.after(()=>rm(dir,{recursive:true,force:true}));
  const sink=join(dir,'sink'), gate=join(dir,'up'), log=join(dir,'delivered'), root=join(dir,'outbox');
  await writeFile(sink,'#!'+process.execPath+'\n'+
    "const fs=require('node:fs');const [gate,log]=process.argv.slice(2);if(!fs.existsSync(gate))process.exit(2);const e=JSON.parse(fs.readFileSync(0,'utf8'));fs.appendFileSync(log,e.state+'\\n');console.log(JSON.stringify({sourceEventId:e.eventId,receipt:{id:e.eventId,state:'received',receivedAt:1}}));",{mode:0o700});
  const field={worker:'t1',binding:'a'.repeat(64),session:'native-s1',turn:1};
  const [a,b,c]=['working','blocked','done'].map((state,i)=>makeAgentStatusEvent({...field,state,statusMs:i+10}));
  for(const event of [a,b])await assert.rejects(pushAgentStatus('t1',sink,[gate,log],async()=>event,root),{code:'unconfirmed'});
  const [subdir]=await readdir(root);
  assert.deepEqual((await readdir(join(root,subdir))).sort(),[a,b].map(e=>e.eventId+'.pending').sort());
  await writeFile(gate,'');
  const resumed=await pushAgentStatus('t1',sink,[gate,log],async()=>c,root);
  assert.deepEqual(resumed.drained.map(x=>x.sourceEventId),[a,b,c].map(x=>x.eventId));
  assert.equal((await readFile(log,'utf8')).trim(),'working\nblocked\ndone');
});
