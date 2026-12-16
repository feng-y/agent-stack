import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { writeFile } from 'node:fs/promises';
import { pathToFileURL } from 'node:url';

const hex = /^[0-9a-f]{40}$/;
const repoPattern = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$/;
const imm = v => createHash('sha256').update(JSON.stringify(v)).digest('hex');
const state = x => typeof x === 'string' ? x : 'unknown';
const safeNumber = x => Number.isSafeInteger(x) && x > 0;

function gitHub(path) {
  const r = spawnSync('gh',['api','--method','GET','-H','Accept: application/vnd.github+json',path],
    { encoding:'utf8',timeout:20_000,maxBuffer:2_000_000 });
  if (r.error || r.status !== 0) throw new Error('github_followup_read_failed');
  return JSON.parse(r.stdout);
}

export function readFollowup(repository, number, get=gitHub) {
  if (!repoPattern.test(repository) || !safeNumber(number)) throw new Error('invalid_pr_followup_target');
  const path='repos/'+repository;
  const first=get(path+'/pulls/'+number);
  const head=first.head?.sha;
  const occurredAt=Date.parse(first.created_at);
  if (!hex.test(head ?? '') || first.number !== number || !Number.isSafeInteger(occurredAt)) {
    throw new Error('invalid_pr_followup_record');
  }
  const checkList=get(path+'/commits/'+head+'/check-runs?per_page=100');
  const reviewList=get(path+'/pulls/'+number+'/reviews?per_page=100');
  const checkHead=get(path+'/pulls/'+number).head?.sha;
  if (checkHead !== head) throw new Error('pr_followup_head_changed');
  if (!Array.isArray(checkList.check_runs) || !Array.isArray(reviewList) ||
      checkList.check_runs.some(item=>item.head_sha !== head || !safeNumber(item.id)) ||
      reviewList.some(item=>!safeNumber(item.id))) throw new Error('pr_followup_evidence_scope_unconfirmed');
  const checks=checkList.check_runs.map(c=>({id:c.id,name:state(c.name),status:state(c.status),
    conclusion:c.conclusion === null ? null : state(c.conclusion)})).sort((a,b)=>a.id-b.id);
  const reviews=reviewList.map(r=>({id:r.id, state:state(r.state), sameHead:r.commit_id === head}))
    .sort((a,b)=>a.id-b.id);
  const facts={repository,number,head,state:state(first.state),draft:first.draft === true,checks,reviews,
    checkInventoryComplete: checkList.total_count === checks.length,
    reviewInventoryComplete: reviews.length < 100, requiredChecksKnown:false, mergeReadinessVerified:false,
    workerStatusKnown:false};
  return {facts,occurredAt};
}

export function followupEvent(input) {
  const {facts,occurredAt}=input;
  const label='GitHub PR follow-up. The host checked actual API facts at the reported commit. '+
    'Give an inspection result only: do not take actions, post, retry checks or claim merge readiness. '+
    'Actually read the local engineering-lead-chase/SKILL.md with read-only tools and use its rubric. Report exact head SHA, check count/success, whether review evidence is present, '+
    'and what remains unverified. Distinguish a confirmed failure from no review or unknown readiness. '+
    'Return one JSON line with head, checkCount, completedSuccess, reviewCount, mergeReadyVerified (boolean), then a short explanation. Output the fields exactly once. Facts: ';
  // A pass on an unchanged PR is the exact same event, even across invocations.
  const snapshot=imm(facts);
  return {source:'github',account:'public-github',channel:facts.repository,kind:'pr.review.followup',
    id:'pr-followup-'+snapshot,root:'pr-'+facts.number+'-'+facts.head,topLevel:true,
    occurredAt,text:label+JSON.stringify(facts)};
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [repo,number,target]=process.argv.slice(2);
  assert.ok(target,'usage: node github-pr-followup.mjs OWNER/REPO PR EVENT_PATH');
  const result=readFollowup(repo,Number(number));
  await writeFile(target,JSON.stringify(followupEvent(result)),{mode:0o600,flag:'wx'});
  console.log(JSON.stringify(result.facts));
}
