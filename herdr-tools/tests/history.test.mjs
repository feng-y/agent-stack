import assert from 'node:assert/strict';
import {test} from 'node:test';
import {mkdtemp,writeFile,appendFile,rm} from 'node:fs/promises';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {HerdrClient} from '../dist/index.js';
import {readHistory,searchPage} from '../dist/history.js';
import {turnFacts,resourceRefs} from '../dist/facts.js';
import {parseRecord} from '../dist/transcript.js';
const jsonl=rs=>rs.map(r=>JSON.stringify(r)+'\n').join('');
const message=(role,id,content)=>({type:role,uuid:id,message:{role,content}});
async function fixture(t,format='claude'){
  const dir=await mkdtemp(join(tmpdir(),'herdr-history-'));
  t.after(()=>rm(dir,{recursive:true,force:true}));
  return {format,path:join(dir,'session.jsonl'),session:'s',source:'open_file'};
}
const isCode=code=>e=>e.code===code;
test('history walks backwards and forwards without skipped records, append partial line stays invisible',async t=>{
  const ref=await fixture(t),binding={session:'s'};
  await writeFile(ref.path,jsonl(Array.from({length:7},(_,i)=>message('assistant','m'+i,'text '+i))));
  const tail=await readHistory(ref,binding,{limit:3});
  assert.deepEqual(tail.events.map(e=>e.text),['text 4','text 5','text 6']);
  assert.equal(tail.has_older,true);assert.equal(tail.has_newer,false);
  const mid=await readHistory(ref,binding,{cursor:tail.older_cursor,limit:3});
  assert.deepEqual(mid.events.map(e=>e.text),['text 1','text 2','text 3']);
  const first=await readHistory(ref,binding,{cursor:mid.older_cursor,limit:3});
  assert.deepEqual(first.events.map(e=>e.text),['text 0']);assert.equal(first.has_older,false);
  const next=await readHistory(ref,binding,{cursor:first.newer_cursor,direction:'newer',limit:3});
  assert.deepEqual(next.events,mid.events);
  await appendFile(ref.path,JSON.stringify(message('assistant','m7','text 7')));
  const partial=await readHistory(ref,binding,{cursor:tail.newer_cursor,direction:'newer'});
  assert.equal(partial.incomplete_tail,true);assert.equal(partial.has_newer,false);assert.deepEqual(partial.events,[]);
  await appendFile(ref.path,'\n');
  const final=await readHistory(ref,binding,{cursor:partial.newer_cursor,direction:'newer'});
  assert.deepEqual(final.events.map(e=>e.text),['text 7']);
});
test('history cursor rejects changed file, binding and invalid boundary',async t=>{
  const ref=await fixture(t),binding={session:'s'};
  await writeFile(ref.path,jsonl([message('user','u','hello'),message('assistant','a','world')]));
  const p=await readHistory(ref,binding);
  await assert.rejects(readHistory(ref,{session:'new'},{cursor:p.newer_cursor}),isCode('changed'));
  await assert.rejects(readHistory(ref,binding,{cursor:{...p.newer_cursor,position:1}}),isCode('changed'));
  await writeFile(ref.path,jsonl([message('user','u','HELLO'),message('assistant','a','world')]));
  await assert.rejects(readHistory(ref,binding,{cursor:p.newer_cursor}),isCode('changed'));
});
test('multi-block native record remains whole; caller can increase page limit',async t=>{
  const ref=await fixture(t);
  await writeFile(ref.path,jsonl([message('assistant','a',[{type:'text',text:'1'},{type:'text',text:'2'}]),message('assistant','b','3')]));
  const latest=await readHistory(ref,{}, {limit:1});
  assert.deepEqual(latest.events.map(e=>e.text),['3']);
  await assert.rejects(readHistory(ref,{}, {cursor:latest.older_cursor,limit:1}),isCode('limit'));
  const older=await readHistory(ref,{}, {cursor:latest.older_cursor,limit:2});
  assert.deepEqual(older.events.map(e=>e.text),['1','2']);
});
test('Pi history follows selected branch and rejects switched leaf',async t=>{
  const ref=await fixture(t,'pi');
  await writeFile(ref.path,jsonl([{type:'session',id:'s'},
    {type:'message',id:'u',parentId:null,message:{role:'user',content:'start'}},
    {type:'message',id:'a',parentId:'u',message:{role:'assistant',content:'A'}},
    {type:'message',id:'b',parentId:'u',message:{role:'assistant',content:'B'}}]));
  const p=await readHistory({...ref,leaf:'a'}, {}, {limit:1});
  assert.deepEqual(p.events.map(e=>e.text),['A']);
  assert.deepEqual((await readHistory({...ref,leaf:'a'}, {}, {cursor:p.older_cursor})).events.map(e=>e.text),['start']);
  await assert.rejects(readHistory({...ref,leaf:'b'}, {}, {cursor:p.older_cursor}),isCode('changed'));
});
test('search scans bounded pages and preserves source IDs, excludes tool output and thinking',async t=>{
  const ref=await fixture(t);
  await writeFile(ref.path,jsonl([message('user','u','Earlier NEEDLE'),message('assistant','a',[{type:'thinking',thinking:'needle'},{type:'tool_use',id:'c',name:'Bash',input:{command:'echo needle'}}]),message('assistant','b','Newest needle')]));
  const p=await readHistory(ref,{}, {limit:2});
  const s=searchPage(p,'NEEDLE','older');
  assert.deepEqual(s.hits.map(e=>e.text),['Newest needle']);assert.ok(s.hits[0].event_id);assert.equal(s.more,true);
  const older=searchPage(await readHistory(ref,{}, {cursor:s.cursor}),'needle','older');
  assert.deepEqual(older.hits.map(e=>e.text),['Earlier NEEDLE']);
});
test('glance isolates current turn and gives typed resource references without verification claims',()=>{
  const rows=[message('user','old','prior'),message('assistant','old2','https://example.test/old'),
    message('user','u','fix'),message('assistant','a',[{type:'tool_use',id:'e',name:'Edit',input:{file_path:'/repo/src/a.ts'}}]),
    message('user','r',[{type:'tool_result',tool_use_id:'e',content:'ok',is_error:false}]),
    message('assistant','b',[{type:'tool_use',id:'c',name:'Bash',input:{command:'pytest -q'}}]),
    message('user','rr',[{type:'tool_result',tool_use_id:'c',content:'failed',is_error:true}]),
    message('assistant','end','See https://github.com/example/repo/pull/42 and docs/report.md')].flatMap(r=>parseRecord('claude',r));
  const f=turnFacts(rows,true);
  assert.equal(f.start_known,true);assert.equal(f.history_partial,false);
  assert.equal(f.last_failed_command,'pytest -q');assert.equal(f.last_test_after_edit,'observed');
  assert.equal(f.ended,false);assert.equal(f.facts.verification,'not_a_verdict');
  assert.ok(f.resources.some(r=>r.kind==='pull_request'&&r.source_event));
  assert.ok(f.resources.some(r=>r.kind==='document'&&r.target==='docs/report.md'));
  assert.ok(!f.resources.some(r=>r.target.includes('/old')));
  assert.ok(resourceRefs(rows).some(r=>r.kind==='command'&&r.verification==='observed'));
});
test('direct API pins the live session and exposes only read operations to the viewer',async t=>{
  const ref=await fixture(t);await writeFile(ref.path,jsonl([message('assistant','a','hello')]));
  let changed=false;
  const c=new HerdrClient({hc:async args=>args[0]==='server'?{core:{id:'core'}}:
    {state:'live',reported:true,created_ms:1,pid:11,foreground:{pid:12},status:{app:'claude-code',state:'idle'}},
    resolve:async()=>({...ref,session:changed?'new':'s'})});
  const ro=c.readOnly(),page=await ro.history('t1');
  assert.equal(page.events[0].text,'hello');assert.equal('send' in ro,false);
  changed=true;
  await assert.rejects(ro.history('t1',{cursor:page.older_cursor}),isCode('changed'));
});
