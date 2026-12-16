import assert from 'node:assert/strict';
import {test} from 'node:test';
import {readFollowup, followupEvent} from '../acceptance/github-pr-followup.mjs';

const repo='example/project';
const head='a'.repeat(40);
const pr={number:7,head:{sha:head},created_at:'2026-12-10T03:00:00Z',state:'open',draft:false};
const active={id:7,head_sha:head,name:'build',status:'completed',conclusion:'failure'};
function snapshot(changes={}) {
  let reads=0;
  return readFollowup(repo,7,path=>{
    if (path.includes('/check-runs')) return changes.checks ?? {total_count:1,check_runs:[active]};
    if (path.includes('/reviews')) return changes.reviews ?? [];
    if (++reads===1) return {...pr,...changes.updated};
    return {...pr, head:{sha:changes.secondHead ?? head}};
  });
}
test('follow-up accepts same-SHA failure and unchanged repeats get one stable event',()=>{
  const first=snapshot();
  assert.equal(first.facts.checks[0].conclusion,'failure');
  assert.equal(first.facts.mergeReadinessVerified,false);
  assert.deepEqual(followupEvent(first),followupEvent(snapshot({updated:{updated_at:'2026-12-15T00:00:00Z'}})));
  const success=snapshot({checks:{total_count:1,check_runs:[{...active,conclusion:'success'}]}});
  assert.notEqual(followupEvent(first).id,followupEvent(success).id);
  assert.equal(followupEvent(first).root,followupEvent(success).root);
});
test('follow-up fails closed on moving head and foreign check, partial coverage is explicit',()=>{
  assert.throws(()=>snapshot({secondHead:'b'.repeat(40)}), /head_changed/);
  assert.throws(()=>snapshot({checks:{total_count:1,check_runs:[{...active,head_sha:'b'.repeat(40)}]}}),/scope_unconfirmed/);
  assert.equal(snapshot({checks:{total_count:2,check_runs:[active]}}).facts.checkInventoryComplete,false);
});
