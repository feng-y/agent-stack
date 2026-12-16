import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp, writeFile, readFile, readdir, rm} from 'node:fs/promises';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {makeAgentStatusEvent, pushAgentStatus} from '../dist/status-push.js';

test('lost status ACK is retried with original bytes before sampling a new state', async t=>{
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
    assert.deepEqual(rows,[a,a], 'recover prior pending bytes before sampling');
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
