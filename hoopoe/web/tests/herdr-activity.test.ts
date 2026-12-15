import assert from 'node:assert/strict';
import {test} from 'node:test';
import {agentOverview,newlyWaiting,markSeen,since} from '../src/features/agents/herdr-activity.ts';
import type {ActivitySnapshot} from '../src/features/agents/herdr-activity.ts';
test('overview separates completed turn from idle; notification only for observed transitions',()=>{
  const prev=[{address:'t1',status:'working'},{address:'t2',status:'blocked'},{address:'t3',status:'done'}];
  const next=[{address:'t1',status:'blocked'},{address:'t2',status:'blocked'},{address:'t3',status:'idle'},{address:'t4',status:'waiting'}];
  assert.deepEqual(agentOverview(prev),{total:3,waiting:1,working:1,done:1,idle:0,other:0});
  assert.deepEqual(newlyWaiting(prev,next).map(a=>a.address),['t1']);
});
test('since-you-left counts only events after exact mark; missing anchor and session change are explicit',()=>{
  const snap:ActivitySnapshot={agent:{address:'t1',status:'working'},native:{state:'resolved',session:'s'},
    events:[{kind:'assistant',text:'first',event_id:'a',truncated:false}]};
  const mark=markSeen(snap,0)!;
  const now=6*60000;
  assert.equal(since(mark,snap,now).messages,0);
  const newer={...snap,events:[...snap.events,{kind:'tool_call',text:'call',event_id:'b',truncated:false},{kind:'assistant',text:'reply',event_id:'c',truncated:false}]};
  assert.equal(since(mark,newer,now).messages,1);assert.equal(since(mark,newer,now).tools,1);
  assert.equal(since(mark,{...snap,events:[]},now).state,'partial');
  assert.equal(since(mark,{...snap,native:{state:'resolved',session:'other'}},now).state,'changed');
  assert.equal(since(mark,{...snap,events:[{...snap.events[0]!,text:'extended'}]},now).changed_tail,true);
});
