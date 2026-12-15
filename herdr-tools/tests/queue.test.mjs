import assert from 'node:assert/strict';
import {test} from 'node:test';
import {mkdtemp,writeFile,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {queueView,readClaudeQueue,claudeBox,clearedRows,QueueClaims} from '../dist/queue.js';
const bar='─'.repeat(60),binding='a'.repeat(64);
const screen=(items,input='Press up to edit queued messages')=>['⏺ fixture',...items.map(s=>'❯ '+s),
  '  ctrl+enter to send now','· Working…',bar,'❯ '+input,bar,'  shift+tab to cycle'].join('\n');
const op=(operation,content)=>JSON.stringify({type:'queue-operation',operation,sessionId:'s',content})+'\n';
async function fixture(t){
  const dir=await mkdtemp(join(tmpdir(),'herdr-queue-'));t.after(()=>rm(dir,{recursive:true,force:true}));
  return {dir,path:join(dir,'s.jsonl')};
}
test('queue log consumes remove/dequeue and requires current screen evidence',async t=>{
  const {path}=await fixture(t);
  await writeFile(path,op('enqueue','old')+op('enqueue','first')+op('remove','old')+op('enqueue','second'));
  const l=await readClaudeQueue({format:'claude',session:'s',path});
  assert.deepEqual(l.items.map(x=>x.text),['first','second']);assert.equal(l.complete,true);
  const q=queueView('claude-code','s',binding,1,screen(['first','second']),l);
  assert.equal(q.pullable,true);assert.ok(q.request_id);assert.equal(q.partial,false);
  assert.equal(queueView('claude-code','s',binding,1,screen(['second']),l).pullable,false);
  assert.equal(queueView('claude-code','s',binding,1,screen(['first','second'],'human draft'),l).pullable,false);
  assert.equal(queueView('claude-code','s',binding,1,'ordinary output',l).state,'unknown');
  await writeFile(path,op('enqueue','old')+op('dequeue'));
  assert.deepEqual((await readClaudeQueue({format:'claude',session:'s',path})).items,[]);
});
test('multiline Claude paste envelope still hashes the exact HC input',async()=>{
  const {inputDigest}=await import('../dist/types.js');
  const raw='first line\nsecond line';
  const wrapped='\n\n<pasted_content id="c674">\n<hc from="t1">'+raw+'</hc>\n</pasted_content id="c674">\n';
  assert.equal(inputDigest(wrapped),inputDigest(raw));
  const wrong='\n\n<pasted_content id="c674">\n<hc from="t1">'+raw+'</hc>\n</pasted_content id="other">\n';
  assert.notEqual(inputDigest(wrong),inputDigest(raw));
});
test('placeholder-only Claude queue uses the exact log and stays pullable',()=>{
  const placeholder=[...Array(10).fill('output'),bar,'❯ Press up to edit queued messages',bar,'footer'].join('\n');
  const log={items:[{text:'first',event_id:'e1'},{text:'second',event_id:'e2'}],complete:true,inode:'i'};
  const q=queueView('claude-code','s',binding,1,placeholder,log);
  assert.equal(q.state,'visible');assert.equal(q.pullable,true);assert.equal(q.source,'log');
  assert.deepEqual(q.items.map(x=>x.text),['first','second']);
  assert.equal(queueView('claude-code','s',binding,1,placeholder,{...log,complete:false}).pullable,false);
});
test('codex and grok queue are read-only when only screen text is available',()=>{
  const c=['• Queued follow-up inputs','  ↳ first','  ↳ second','    ⇧← edit last queued message','› Ask Codex to do anything','  96% left'].join('\n');
  const g=['    #1 first','    #2 second',' ╭──────╮',' │ ❯    │',' ╰──────╯',' Ctrl+;:queue'].join('\n');
  for(const [app,s] of [['codex',c],['grok',g]]){
    const q=queueView(app,'s',binding,1,s);
    assert.deepEqual(q.items.map(x=>x.text),['first','second']);assert.equal(q.pullable,false);assert.equal(q.source,'screen_only');
  }
});
test('raw composer rows and deterministic Ctrl-U transition preserve exact content',()=>{
  const box=claudeBox(['output',bar,'❯ one','  two',bar,'footer'].join('\n'));
  assert.deepEqual(box.rows,['one','two']);
  assert.deepEqual(clearedRows(box.rows),['one','']);
  assert.deepEqual(clearedRows(['one','']),['one']);
  assert.deepEqual(clearedRows(['one']),[]);
});
test('queue claim retains recovered text across callers and a lost response',async t=>{
  const {dir}=await fixture(t),id='b'.repeat(64),r={binding,request_id:id,state:'pulling',text:'one',keys_sent:0,reason:null,atomic_session_check:false};
  const a=new QueueClaims(dir),b=new QueueClaims(dir);
  assert.equal(await a.claim(r),true);assert.equal(await b.claim(r),false);
  await a.save({...r,state:'partial',keys_sent:1});
  assert.equal((await b.get(id,binding)).text,'one');
  await assert.rejects(b.get(id,'c'.repeat(64)),e=>e.code==='changed');
});

test('library withdrawal checks live identity and exact composer, stores result, never repeats keys',async t=>{
  const {dir,path}=await fixture(t);
  await writeFile(path,op('enqueue','first'));
  let current=screen(['first']),keys=[],state='working',turn=1;
  const noQueue=input=>['⏺ fixture','· Working…',bar,'❯ '+input,bar,'footer'].join('\n');
  const {HerdrClient}=await import('../dist/index.js');
  const c=new HerdrClient({queueClaimsDir:join(dir,'claims'),
    resolve:async()=>({format:'claude',session:'s',path,source:'open_file'}),
    hc:async args=>{
      if(args[0]==='server')return {core:{id:'core'}};
      if(args[0]==='get')return {state:'live',reported:true,created_ms:1,pid:11,foreground:{pid:12},
        turn,status:{app:'claude-code',state}};
      if(args[0]==='read')return {text:current,complete:true};
      if(args[0]==='keys'){
        const k=args.at(-1);keys.push(k);
        if(k==='up'){await writeFile(path,op('enqueue','first')+op('popAll','first'));current=noQueue('first');}
        else if(k==='ctrl+u')current=noQueue('');
        else throw Error('unexpected key');
        return {ok:true};
      }
      throw Error('unexpected HC call');
    }});
  const q=await c.queue('t1');
  assert.equal(q.pullable,true);assert.equal(keys.length,0);assert.equal('pullQueue' in c.readOnly(),false);
  const receipt=await c.pullQueue('t1',q.binding,q.request_id);
  assert.equal(receipt.state,'pulled');assert.equal(receipt.text,'first');
  assert.deepEqual(keys,['up','ctrl+u']);
  assert.deepEqual(await c.queueReceipt('t1',q.binding,q.request_id),receipt);
  assert.deepEqual(await c.pullQueue('t1',q.binding,q.request_id),receipt);
  assert.equal(keys.length,2);
});

test('queue withdrawal supports exact visible CJK and refuses ambiguous-width input',()=>{
  const item=text=>({text,event_id:'e'});
  const exact=queueView('claude-code','s',binding,1,screen(['检查日志']),{items:[item('检查日志')],complete:true,inode:'i'});
  assert.equal(exact.pullable,true);
  const ambiguous=queueView('claude-code','s',binding,1,screen(['test 👍']),{items:[item('test 👍')],complete:true,inode:'i'});
  assert.equal(ambiguous.pullable,false);
});
