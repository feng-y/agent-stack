import assert from 'node:assert/strict';
import {test} from 'node:test';
import {mkdtemp,mkdir,writeFile,appendFile,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {readEvents,parseRecord} from '../dist/transcript.js';
import {readHistory,searchPage} from '../dist/history.js';
import {readNativeMetadata} from '../dist/metadata.js';
import {extendedSession} from '../dist/extended-session.js';
const jsonl=rows=>rows.map(x=>JSON.stringify(x)+'\n').join('');
const fixture=async t=>{const dir=await mkdtemp(join(tmpdir(),'extended-herdr-'));t.after(()=>rm(dir,{recursive:true,force:true}));return dir;};
const write=async(path,rows)=>{await mkdir(join(path,'..'),{recursive:true});await writeFile(path,jsonl(rows));};
const update=(sessionUpdate,fields={})=>({method:'session/update',timestamp:1,params:{sessionId:'s',update:{sessionUpdate,...fields}}});
const msg=(role,text,id,parentId)=>({type:'message',id,parentId,message:{role,content:[{type:'text',text}]}});
test('Grok ACP fragments coalesce; explicit native result correlates; thoughts omitted',async t=>{
  const dir=await fixture(t),path=join(dir,'updates.jsonl'),ref={format:'grok',path,session:'s',source:'open_file'};
  await write(path,[update('user_message_chunk',{content:{type:'text',text:'find '}}),
    update('user_message_chunk',{content:{type:'text',text:'needle'}}),
    update('agent_thought_chunk',{content:{type:'text',text:'hidden'}}),
    update('tool_call',{toolCallId:'a',rawInput:{command:'printf ok'},_meta:{'x.ai/tool':{name:'run_terminal_command'}}}),
    update('tool_call_update',{toolCallId:'a',status:'completed',content:[{content:{text:'ok'}}]}),
    update('agent_message_chunk',{content:{type:'text',text:'partial'}})]);
  const a=await readEvents(ref,{});
  assert.deepEqual(a.events.map(e=>e.kind),['user','tool_call','tool_result','assistant']);
  assert.equal(a.events[0].text,'find needle');assert.equal(a.events[1].tool,'Bash');assert.equal(a.events[2].call_id,'a');
  assert.ok(!JSON.stringify(a).includes('hidden'));
  const p=await readHistory(ref,{});
  assert.equal(searchPage(p,'find needle','older').hits.length,1);
  await appendFile(path,jsonl([update('agent_message_chunk',{content:{type:'text',text:' reply'}})]));
  const b=await readEvents(ref,{},a.cursor);
  assert.equal(b.reset,true);assert.equal(b.events.at(-1).text,'partial reply');
});
test('Cursor preserves explicit prompts and missing tool result semantics',()=>{
  const a=parseRecord('cursor',{role:'user',message:{content:[{type:'text',text:'<injected>context</injected>'},{type:'text',text:'<user_query>question</user_query>'}]}});
  assert.deepEqual(a.map(x=>x.text),['question']);
  const b=parseRecord('cursor',{role:'assistant',message:{content:[{type:'tool_use',name:'Shell',input:{command:'echo hi'}}]}});
  assert.equal(b[0].tool,'Bash');assert.equal(b[0].call_id,null);
});
test('Antigravity orders late records and never misattributes injected/missing tool steps',async t=>{
  const dir=await fixture(t),path=join(dir,'transcript_full.jsonl'),ref={format:'agy',path,session:'s',source:'agy_presence'};
  const step=(step_index,type,fields={})=>({step_index,type,source:'MODEL',...fields});
  await write(path,[step(0,'USER_INPUT',{content:'<USER_REQUEST>check</USER_REQUEST>'}),
    step(3,'GENERIC',{content:'first result'}),
    step(1,'PLANNER_RESPONSE',{tool_calls:[{name:'run_command',args:{CommandLine:'printf ok'}},{name:'view_file',args:{AbsolutePath:'/tmp/x'}}]}),
    step(2,'SYSTEM_MESSAGE',{content:'hidden'}),
    step(4,'GENERIC',{status:'ERROR',content:'second result'}),
    step(5,'PLANNER_RESPONSE',{content:'done'})]);
  const p=await readHistory(ref,{});
  assert.deepEqual(p.events.map(e=>e.kind),['user','tool_call','tool_call','tool_result','tool_result','assistant']);
  assert.equal(p.events[3].call_id,p.events[1].call_id);
  assert.equal(p.events[4].call_id,p.events[2].call_id);assert.equal(p.events[4].is_error,true);
  assert.ok(!JSON.stringify(p).includes('hidden'));
});
test('OMP title slot and explicit activeLeafId, native usage on selected branch',async t=>{
  const dir=await fixture(t),path=join(dir,'omp.jsonl'),ref={format:'omp',path,session:'s',source:'open_file'};
  await write(path,[{type:'title',title:'title'},{type:'session',id:'s'},
    msg('user','start','u',null),msg('assistant','A','a','u'),msg('assistant','B','b','u'),
    {type:'model_usage',id:'m',parentId:'b',activeLeafId:'a',model:'ignored',usage:{input:3}}]);
  const p=await readHistory(ref,{});
  assert.deepEqual(p.events.map(e=>e.text),['start','A']);
  await appendFile(path,jsonl([{type:'model_usage',id:'n',parentId:'a',activeLeafId:'b'}]));
  const a=await readEvents(ref,{});
  assert.deepEqual(a.events.map(e=>e.text),['start','B']);
  await appendFile(path,jsonl([{type:'model_usage',id:'clear',parentId:'b',activeLeafId:null}]));
  assert.deepEqual((await readEvents(ref,{})).events,[]);
});
test('extended resolution binds process-owned paths and refuses multiple sessions',async t=>{
  const home=await fixture(t),id={app:'grok',foreground_pid:2,created_ms:Date.now(),address:'t1',core:'c',pid:1};
  const base=join(home,'.grok/sessions'),a=join(base,'project','s1','updates.jsonl'),b=join(base,'project','s2','updates.jsonl');
  await write(a,[update('turn_completed')]);await write(b,[update('turn_completed')]);
  const r=await extendedSession(id,{cwd:home},[2],new Map(),[join(a,'..','events.jsonl')],home);
  assert.equal(r.session,'s1');
  await assert.rejects(extendedSession(id,{cwd:home},[2],new Map(),[a,b],home),e=>e.code==='ambiguous');
  await assert.rejects(extendedSession(id,{cwd:home},[2],new Map(),[],home),e=>e.code==='unresolved');
});
