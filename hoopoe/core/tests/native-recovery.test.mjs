import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { appendFileSync, chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { connect, createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { test as nodeTest } from 'node:test';
import { fileURLToPath } from 'node:url';
import { claudeInputId } from '../dist/native/claude-receipt.js';
import { openClaude } from '../dist/native/claude.js';
import { openCodex } from '../dist/native/codex.js';
import { NativeRuntimeHost } from '../dist/native/host.js';
import { identify, processGone } from '../dist/native/process.js';

const cli=fileURLToPath(new URL('../dist/peer-cli.js',import.meta.url));
const openers={claude:openClaude,codex:openCodex};
const test=(name,run,options)=>nodeTest(name,{timeout:20000,...options},run);
const linux={skip:process.platform!=='linux' && 'needs an unreaped child'};
const realTimeout=setTimeout;
const pause=ms=>new Promise(done=>realTimeout(done,ms));
async function until(check,ms=15000) {
  for (const end=Date.now()+ms;;) {
    const found=await check();
    if (found) return found;
    if (Date.now()>end) throw Error('condition not observed: '+check);
    await pause(10);
  }
}

// Both fakes outlive a lost parent when told to hold, and leave once their directory is removed.
const shared=`
import {appendFileSync,existsSync,readFileSync,writeFileSync} from 'node:fs';
import {createInterface} from 'node:readline';
import {join} from 'node:path';
const [dir,...args]=process.argv.slice(2);
const at=name=>join(dir,name);
const note=(name,value)=>appendFileSync(at(name),JSON.stringify(value)+'\\n');
const send=value=>process.stdout.write(JSON.stringify(value)+'\\n');
process.stdout.on('error',()=>{});
setInterval(()=>{if(!existsSync(dir))process.exit();},50);
const released=async()=>{while(!existsSync(at('release')))await new Promise(done=>setTimeout(done,10));};
let holding=false;
const input=createInterface({input:process.stdin});
input.on('close',()=>{if(!holding)process.exit();});
`;
// Like Claude Code 2.1: an id is taken once initialized, and resumable once the input was echoed.
const claude=shared+`
const resume=args.indexOf('--resume'),session=args[(resume<0?args.indexOf('--session-id'):resume)+1];
note('launches',{pid:process.pid,parent:process.ppid,session,resumed:resume>=0,marked:process.env.HOOPOE_NATIVE_WORKER});
if(resume>=0 ? !existsSync(at('talk-'+session)) : existsSync(at('taken-'+session)))process.exit(1);
const say=value=>send({session_id:session,...value});
input.on('line',async line=>{
  const p=JSON.parse(line);
  if(p.type==='control_request')say({type:'control_response',response:{request_id:p.request_id,subtype:'success'}});
  if(p.type!=='user')return;
  const text=p.message.content[0].text;
  note('inputs',text);
  if(text.startsWith('stubborn'))process.on('SIGTERM',()=>{});
  holding=/^(hold|stubborn)/.test(text);
  say({type:'system',subtype:'init'});
  writeFileSync(at('taken-'+session),'');
  if(text.startsWith('silent'))process.exit(1);
  writeFileSync(at('talk-'+session),'');
  say({type:'user',uuid:p.uuid});
  if(text.startsWith('die'))setTimeout(()=>process.exit(1),20);
  else{
    if(holding)await released();
    say({type:'result',subtype:'success',result:existsSync('marker')?'in the rebuilt worktree':'done'});
    if(holding)process.stdout.write('',()=>process.exit());
  }
});
`;
const codex=shared+`
const broken=existsSync(at('broken'))?Number(readFileSync(at('broken'),'utf8')):0;
note('launches',{pid:process.pid,marked:process.env.HOOPOE_NATIVE_WORKER});
if(broken){writeFileSync(at('broken'),String(broken-1));process.exit(1);}
let thread;
const record=status=>writeFileSync(at(thread),JSON.stringify(status));
input.on('line',async line=>{
  const {id,method,params}=JSON.parse(line);
  const reply=result=>send({id,result});
  if(method==='initialize')reply({});
  if(method==='thread/start'){thread='thread-'+process.pid;reply({thread:{id:thread}});}
  if(method==='thread/resume'){
    if(!existsSync(at(params.threadId)))send({id,error:{message:'no rollout found for thread id'}});
    else{thread=params.threadId;reply({thread:{id:thread}});}
  }
  if(method==='thread/read'){
    note('reads',thread);
    if(existsSync(at('slow')))await released();
    const status=JSON.parse(readFileSync(at(thread),'utf8'));
    reply({thread:{id:thread,turns:[{id:'native',status,items:[{type:'agentMessage',text:'read back'}]}]}});
  }
  if(method!=='turn/start')return;
  const text=params.input[0].text;
  note('inputs',text);
  holding=text.startsWith('hold');
  if(text.startsWith('mute'))return;
  if(text.startsWith('refuse')){send({id,error:{message:'refused'}});return;}
  if(text.startsWith('crash-start'))process.exit(1);
  if(text.startsWith('crash-early')){reply({turn:{id:'native'}});setTimeout(()=>process.exit(1),20);return;}
  record('inProgress');
  reply({turn:{id:'native'}});
  if(text.startsWith('crash-late'))setTimeout(()=>process.exit(1),20);
  else if(holding){await released();process.exit();}
  else{
    const status=text.startsWith('odd')?'paused':'completed';
    record(status);
    send({method:'turn/completed',params:{threadId:thread,turn:{id:'native',status}}});
  }
});
`;

function world(t) {
  const dir=realpathSync(mkdtempSync(join(tmpdir(),'hoopoe-recovery-')));
  const cwd=join(dir,'worktree'), programs={}, closing=[];
  mkdirSync(cwd);
  for (const [name,source] of Object.entries({claude,codex})) {
    const script=join(dir,name+'.mjs');
    writeFileSync(script,source);
    programs[name]={executable:process.execPath,args:[script,dir]};
  }
  const w={dir,cwd,programs,db:join(dir,'state.db'),socket:join(dir,'host.sock'),config:join(dir,'config.json'),
    at:name=>join(dir,name),
    lines:name=>existsSync(join(dir,name)) ? readFileSync(join(dir,name),'utf8').trim().split('\n').map(line=>JSON.parse(line)) : [],
    sql:statement=>{const db=new DatabaseSync(w.db);try{db.exec(statement);}finally{db.close();}},
    release:()=>writeFileSync(w.at('release'),''),
    /** A host inside this test, so its timers can be shortened. */
    open(open=openers) {
      const host=new NativeRuntimeHost(w.db,programs,open);
      closing.push(()=>host.close());
      return host;
    },
    /** The installed command, so it can be killed. */
    start(env={}) {
      writeFileSync(w.config,JSON.stringify(programs),{mode:0o600});
      const child=spawn(process.execPath,[cli,'native-host',w.db,w.config,w.socket],{stdio:'ignore',env:{...process.env,...env}});
      const exit=once(child,'exit').then(([code,signal])=>code ?? signal);
      closing.push(()=>{child.kill('SIGKILL');return exit;});
      const ready=until(async()=>{
        if (child.exitCode!==null) throw Error('host exited with '+child.exitCode);
        return w.call('instance').catch(()=>undefined);
      });
      ready.catch(()=>{}); // Some tests expect the start to fail and only read `exit`.
      return {child,exit,ready};
    },
    call:(op,body={})=>new Promise((resolve,reject)=>{
      const client=connect(w.socket,()=>client.write(JSON.stringify({id:'1',op,task:'work',...body})+'\n'));
      let reply='';
      client.on('error',reject).on('data',data=>{
        reply+=data;
        if (!reply.endsWith('\n')) return;
        client.destroy();
        const {ok,data:value,error}=JSON.parse(reply);
        if (ok) resolve(value); else reject(Error(error));
      });
    })};
  t.after(async()=>{
    const pids=w.lines('launches').map(x=>x.pid);
    try { for (const close of closing.reverse()) await close(); }
    finally {
      rmSync(dir,{recursive:true,force:true});
      await until(()=>pids.every(pid=>processGone(pid,null)));
    }
  });
  return w;
}
const last=host=>host.inspect('work').turns.at(-1);
/** Submits one turn and waits for how it ended, whatever the transport reported. */
async function run(host,id,text) {
  await host.submit('work',id,text,1).catch(()=>{});
  return until(()=>last(host)?.id===id && last(host).state==='settled' && last(host));
}
/** Runs the pauses between recovery reads fifty times faster; every other timeout keeps its length. */
function hurry(t,...pauses) {
  const seen=[];
  t.mock.method(globalThis,'setTimeout',(callback,ms,...rest)=>{
    if (!pauses.includes(ms)) return realTimeout(callback,ms,...rest);
    seen.push(ms);
    return realTimeout(callback,ms/50,...rest);
  });
  return seen;
}
const codexPauses=[350,700,1000,3000,7000,10000,15000];
async function crash(host,...others) {
  for (const pid of others) process.kill(pid,'SIGKILL');
  host.child.kill('SIGKILL');
  assert.equal(await host.exit,'SIGKILL');
}

test('a Claude turn whose host was killed is interrupted after the grace, and its session continues',async t=>{
  const w=world(t), first=w.start({HOOPOE_CLAUDE_GRACE_MS:'200'});
  const instance=await first.ready;
  await w.call('register',{worktree:w.cwd,runtime:'claude'});
  await w.call('submit',{turn:'one',text:'hold',epoch:1});
  await until(async()=>(await w.call('state')).pending[0]?.state==='received');
  await crash(first);
  assert.ok(existsSync(w.socket),'the killed host left its socket');
  w.sql('DELETE FROM runtime_writer'); // Leaves the relay's receipt as the only evidence.
  const second=w.start();
  assert.equal(await second.ready,instance);
  const settled=await until(async()=>(await w.call('state')).turns.find(x=>x.state==='settled'));
  assert.equal(settled.outcome,'interrupted');
  await w.call('submit',{turn:'two',text:'go on',epoch:1});
  await until(async()=>(await w.call('state')).turns.at(-1).outcome==='succeeded');
  const [before,after]=w.lines('launches');
  assert.deepEqual([after.session,after.resumed],[before.session,true]);
  assert.deepEqual(w.lines('inputs'),['hold','go on']);
});

for (const runtime of ['claude','codex']) test(`a ${runtime} Worker knows that a native host runs it, so human commands can refuse it`,async t=>{
  delete process.env.HOOPOE_NATIVE_WORKER; // Set when a native Worker runs this test.
  const w=world(t), host=w.open();
  host.register('work',w.cwd,{runtime});
  assert.equal((await run(host,'one','go')).outcome,'succeeded');
  assert.equal(w.lines('launches')[0].marked,'1');
  assert.equal(process.env.HOOPOE_NATIVE_WORKER,undefined);
});

test('a Claude turn stays unknown for as long as Claude outlives its host and relay',async t=>{
  const w=world(t), first=w.start();
  await first.ready;
  await w.call('register',{worktree:w.cwd,runtime:'claude'});
  await w.call('submit',{turn:'one',text:'hold',epoch:1});
  await until(async()=>(await w.call('state')).pending[0]?.state==='received');
  assert.equal((await w.call('state')).writer,null,'a running turn needs no process check');
  const [worker]=w.lines('launches');
  await crash(first,worker.parent);
  const pauses=hurry(t,700,1000,3000,7000,10000,15000,30000);
  const host=w.open();
  await until(()=>pauses.filter(ms=>ms===30000).length>=2);
  const state=host.inspect('work');
  assert.equal(state.pending[0].state,'unknown');
  assert.deepEqual([state.writer.processes.map(p=>p.pid),state.writer.alive],[[worker.parent,worker.pid],true]);
  w.release();
  assert.equal((await until(()=>last(host).state==='settled' && last(host))).outcome,'interrupted');
  assert.equal(host.inspect('work').writer,null);
  assert.deepEqual(w.lines('inputs'),['hold']);
});

test('losing only the relay is noticed while Claude still runs',async t=>{
  const w=world(t), host=w.open();
  host.register('work',w.cwd,{runtime:'claude'});
  await host.submit('work','one','hold',1);
  await until(()=>last(host).state==='received');
  process.kill(w.lines('launches')[0].parent,'SIGKILL');
  await until(()=>last(host).state==='unknown');
  assert.equal(await host.reconcile('work','one'),'unknown');
  assert.equal(host.inspect('work').writer.alive,true);
  w.release();
  await until(()=>last(host).outcome==='interrupted');
});

test('Claude continues a session only if it confirmed an input there',async t=>{
  const w=world(t), host=w.open();
  host.register('work',w.cwd,{runtime:'claude'});
  const sessions=()=>w.lines('launches').map(x=>x.session);
  assert.equal((await run(host,'a','silent')).outcome,'interrupted');
  assert.equal(host.inspect('work').task.session,null);
  assert.equal((await run(host,'b','remember 7')).outcome,'succeeded');
  assert.notEqual(sessions()[1],sessions()[0]);
  assert.equal((await run(host,'c','die')).outcome,'interrupted');
  assert.equal((await run(host,'d','hello')).outcome,'succeeded');
  assert.equal(sessions()[2],sessions()[1]);
  // The conversation is deleted: one failed start may be an accident, two are not.
  rmSync(w.at('talk-'+sessions()[1]));
  process.kill(w.lines('launches').at(-1).pid,'SIGKILL');
  assert.equal((await run(host,'e','lost')).outcome,'interrupted');
  assert.equal(host.inspect('work').task.session,sessions()[1]);
  assert.equal((await run(host,'f','lost')).outcome,'interrupted');
  assert.equal(host.inspect('work').task.session,null);
  assert.equal((await run(host,'g','fresh start')).outcome,'succeeded');
  assert.match(w.lines('inputs').at(-1),/remember 7.*fresh start/s,'the new session is given the earlier conversation');
  assert.deepEqual(readdirSync(w.db+'.claude-receipts'),[]);
});

test('a Claude turn admitted just before its host died, without a session, is interrupted',async t=>{
  const w=world(t);
  writeFileSync(w.at('dies.mjs'),`
    import {NativeRuntimeHost} from ${JSON.stringify(new URL('../dist/native/host.js',import.meta.url).href)};
    const host=new NativeRuntimeHost(process.argv[2],{claude:{executable:'claude'}},{claude:()=>process.kill(process.pid,'SIGKILL')});
    host.register('work',process.argv[3],{runtime:'claude'});
    host.submit('work','one','hello',1);
  `);
  const [,signal]=await once(spawn(process.execPath,[w.at('dies.mjs'),w.db,w.cwd],{stdio:'ignore'}),'exit');
  assert.equal(signal,'SIGKILL');
  w.sql('DELETE FROM runtime_claude_session_intent');
  const host=w.open();
  await until(()=>last(host).outcome==='interrupted');
  assert.equal(host.inspect('work').events.at(-1).event.detail,'The Worker did not start');
  assert.equal((await run(host,'two','hello')).outcome,'succeeded');
});

test('a receipt written before `received` existed still counts as a confirmed input',async t=>{
  const w=world(t), session='daddefac-0000-4000-8000-000000000001';
  const host=w.open({claude:async(_,emit)=>{
    emit({kind:'session',sessionId:session});
    return {submit:async()=>{},close:async()=>{},isConnected:()=>false};
  }});
  host.register('work',w.cwd,{runtime:'claude'});
  await host.submit('work','one','hello',1);
  const uuid=claudeInputId('one');
  writeFileSync(join(w.db+'.claude-receipts',session+'.'+uuid+'.json'),JSON.stringify({session,uuid,outcome:'succeeded',text:'13'}));
  assert.equal(await host.reconcile('work','one'),'succeeded');
  assert.deepEqual([last(host).response,host.inspect('work').task.session],['13',session]);
});

test('Codex lost before it accepted the turn is interrupted, and the next turn gets a new thread',async t=>{
  const w=world(t), first=w.start();
  await first.ready;
  await w.call('register',{worktree:w.cwd,runtime:'codex'});
  void w.call('submit',{turn:'one',text:'mute',epoch:1}).catch(()=>{});
  await until(()=>w.lines('inputs').length===1);
  await crash(first);
  const host=w.open();
  await until(()=>last(host).outcome==='interrupted');
  assert.equal((await run(host,'two','hello')).outcome,'succeeded');
  assert.equal((await run(host,'three','crash-start')).outcome,'interrupted');
  assert.equal((await run(host,'four','hello')).outcome,'succeeded');
  assert.deepEqual(w.lines('inputs'),['mute','hello','crash-start','hello']);
});

test('a Codex program that cannot start leaves an interrupted turn that says so',async t=>{
  const w=world(t), {executable,args}=w.programs.codex, wrapper=w.at('codex');
  w.programs.codex={executable:wrapper};
  const host=w.open();
  host.register('work',w.cwd,{runtime:'codex'});
  assert.equal((await run(host,'one','hello')).outcome,'interrupted');
  assert.equal(host.inspect('work').events.at(-1).event.detail,'The Worker did not start');
  writeFileSync(wrapper,'#!/bin/sh\nexec "'+[executable,...args].join('" "')+'" "$@"\n');
  chmodSync(wrapper,0o700);
  assert.equal((await run(host,'two','hello')).outcome,'succeeded');
});

test('Codex that never recorded an accepted turn is interrupted on the seventh read, then starts a new thread',async t=>{
  const w=world(t), pauses=hurry(t,...codexPauses), host=w.open();
  host.register('work',w.cwd,{runtime:'codex'});
  const lost=await run(host,'one','crash-early');
  assert.equal(lost.outcome,'interrupted');
  assert.deepEqual(pauses,codexPauses);
  assert.equal(w.lines('launches').length,8,'the Worker and seven attempts to read it back');
  assert.equal(host.inspect('work').task.session,null);
  assert.equal((await run(host,'two','hello')).outcome,'succeeded');
  assert.equal(host.inspect('work').task.session,'thread-'+w.lines('launches').at(-1).pid);
  // With an earlier answer in the thread, losing one turn does not cost the conversation.
  const {session}=host.inspect('work').task;
  assert.equal((await run(host,'three','crash-late')).outcome,'interrupted');
  assert.equal(host.inspect('work').task.session,session);
});

test('a thread whose only turn Codex refused is closed and replaced',async t=>{
  const w=world(t), host=w.open();
  host.register('work',w.cwd,{runtime:'codex'});
  assert.equal((await run(host,'one','refuse')).outcome,'failed');
  assert.equal((await run(host,'two','hello')).outcome,'succeeded');
  const [refused,next]=w.lines('launches').map(x=>x.pid);
  assert.ok(processGone(refused,null));
  assert.equal(host.inspect('work').task.session,'thread-'+next);
});

test('Codex that cannot open for a while still yields the real result',async t=>{
  const w=world(t);
  hurry(t,...codexPauses);
  const host=w.open();
  host.register('work',w.cwd,{runtime:'codex'});
  await host.submit('work','one','crash-late',1);
  writeFileSync(w.at('broken'),'4');
  writeFileSync(w.at(host.inspect('work').task.session),'"completed"');
  const turn=await until(()=>last(host).state==='settled' && last(host));
  assert.deepEqual([turn.outcome,turn.response],['succeeded','read back']);
  assert.equal(readFileSync(w.at('broken'),'utf8'),'0');
});

test('a turn settled by hand does not cost the next one its recovery',async t=>{
  const w=world(t), host=w.open();
  host.register('work',w.cwd,{runtime:'codex'});
  await host.submit('work','one','crash-late',1);
  await until(()=>w.lines('reads').length===1);
  writeFileSync(w.at(host.inspect('work').task.session),'"completed"');
  await until(()=>host.reconcile('work','one').then(outcome=>outcome==='succeeded',()=>false));
  assert.equal((await run(host,'two','crash-start')).outcome,'interrupted');
});

test('Codex that reports an unrecognized end is closed after seven reads and the turn is interrupted',async t=>{
  const w=world(t);
  hurry(t,...codexPauses);
  const host=w.open();
  host.register('work',w.cwd,{runtime:'codex'});
  assert.equal((await run(host,'one','odd')).outcome,'interrupted');
  assert.equal(w.lines('reads').length,7);
  assert.ok(processGone(w.lines('launches')[0].pid,null));
  assert.equal((await run(host,'two','hello')).outcome,'succeeded');
});

test('another Codex process cannot call a turn interrupted while its writer lives',async t=>{
  const w=world(t), first=w.start();
  await first.ready;
  await w.call('register',{worktree:w.cwd,runtime:'codex'});
  await w.call('submit',{turn:'one',text:'hold',epoch:1});
  const thread=(await w.call('state')).task.session;
  await crash(first);
  writeFileSync(w.at(thread),'"interrupted"');
  hurry(t,...codexPauses);
  const host=w.open();
  await until(()=>w.lines('reads').length===7);
  const settled=await until(()=>host.reconcile('work','one').catch(()=>undefined));
  assert.equal(settled,'unknown');
  assert.deepEqual([last(host).state,host.inspect('work').writer.alive],['unknown',true]);
  w.release();
  await until(()=>!host.inspect('work').writer?.alive);
  assert.equal(await until(()=>host.reconcile('work','one').catch(()=>undefined)),'interrupted');
});

test('a turn admitted before processes were recorded is never declared over without a result',async t=>{
  const w=world(t), first=w.start();
  await first.ready;
  await w.call('register',{worktree:w.cwd,runtime:'codex'});
  await w.call('submit',{turn:'one',text:'crash-late',epoch:1});
  await until(async()=>(await w.call('state')).pending[0]?.state==='unknown');
  const thread=(await w.call('state')).task.session;
  await w.call('register',{task:'other',worktree:w.cwd,runtime:'claude'});
  await w.call('submit',{task:'other',turn:'two',text:'hold',epoch:1});
  await until(async()=>(await w.call('state',{task:'other'})).pending[0]?.state==='received');
  const claude=w.lines('launches').at(-1);
  await crash(first,claude.parent,claude.pid);
  w.sql('DROP TABLE runtime_writer');
  rmSync(w.at('reads'),{force:true});
  hurry(t,...codexPauses);
  const host=w.open();
  await until(()=>w.lines('reads').length===7);
  assert.equal(await until(()=>host.reconcile('work','one').catch(()=>undefined)),'unknown');
  assert.deepEqual([last(host).state,host.inspect('work').writer],['unknown',null]);
  assert.equal(host.inspect('other').turns[0].state,'unknown');
  writeFileSync(w.at(thread),'"interrupted"');
  assert.equal(await until(()=>host.reconcile('work','one').catch(()=>undefined)),'interrupted');
});

for (const runtime of ['claude','codex']) test('reconciling a running '+runtime+' turn leaves it alone',async t=>{
  const w=world(t), host=w.open();
  host.register('work',w.cwd,{runtime});
  await host.submit('work','one','hold',1);
  await until(()=>last(host).state==='received');
  if (runtime==='codex') writeFileSync(w.at(host.inspect('work').task.session),'"interrupted"');
  assert.equal(await host.reconcile('work','one'),'unknown');
  assert.equal(last(host).state,'received');
  assert.equal(processGone(w.lines('launches')[0].pid,null),false);
});

test('a host stopped during a background read exits cleanly and starts again',async t=>{
  const w=world(t), first=w.start();
  await first.ready;
  await w.call('register',{worktree:w.cwd,runtime:'codex'});
  writeFileSync(w.at('slow'),'');
  await w.call('submit',{turn:'one',text:'crash-late',epoch:1});
  await until(()=>w.lines('reads').length===1);
  first.child.kill('SIGTERM');
  await until(()=>!existsSync(w.socket));
  w.release();
  assert.equal(await first.exit,0);
  assert.equal(existsSync(w.db+'.owner'),false);
  await w.start().ready;
});

test('one Worker that ignores the stop neither keeps the others nor the host',async t=>{
  const w=world(t), first=w.start();
  await first.ready;
  for (const [task,text] of [['stuck','stubborn'],['work','hold']]) {
    await w.call('register',{task,worktree:w.cwd,runtime:'claude'});
    await w.call('submit',{task,turn:task,text,epoch:1});
    await until(async()=>(await w.call('state',{task})).pending[0]?.state==='received');
  }
  const [stuck,other]=w.lines('launches');
  first.child.kill('SIGTERM');
  assert.equal(await first.exit,1);
  assert.deepEqual([processGone(stuck.pid,null),processGone(other.pid,null)],[false,true]);
  assert.ok(existsSync(w.db+'.owner'));
  await w.start().ready;
  const state=await until(async()=>{const s=await w.call('state',{task:'stuck'});return s.writer && s;});
  assert.deepEqual([state.pending[0].state,state.writer.alive],['unknown',true]);
});

test('a socket path is taken over only from a listener that is gone',async t=>{
  const w=world(t), other=createServer(client=>client.on('error',()=>{}).end('mine'));
  await new Promise(done=>other.listen(w.socket,done));
  t.after(()=>other.close());
  assert.equal(await w.start().exit,1);
  const [answer]=await once(connect(w.socket),'data');
  assert.equal(String(answer),'mine');
  w.socket=w.at('notes.txt');
  writeFileSync(w.socket,'keep');
  assert.equal(await w.start().exit,1);
  assert.equal(readFileSync(w.socket,'utf8'),'keep');
});

test('a lease is taken over from an earlier process with the same pid, not from a running one',async t=>{
  const w=world(t), owner=w.db+'.owner';
  writeFileSync(owner,process.pid+' an earlier boot');
  const host=new NativeRuntimeHost(w.db,w.programs,openers);
  assert.throws(()=>new NativeRuntimeHost(w.db,w.programs,openers),/already_running/);
  assert.deepEqual(readdirSync(w.dir).filter(name=>name.startsWith('state.db.owner')),['state.db.owner']);
  await host.close();
  writeFileSync(owner,String(process.pid));
  assert.throws(()=>new NativeRuntimeHost(w.db,w.programs,openers),/already_running/,'an older host wrote only its pid');
});

/** A killed child whose parent never collects it. */
async function unreaped(t,command,args,env) {
  const parent=spawn('sh',['-c','"$@" >/dev/null 2>&1 & echo $!; exec sleep 600','sh',command,...args],{stdio:['ignore','pipe','ignore'],env});
  t.after(()=>{parent.kill('SIGKILL');});
  return Number(String((await once(parent.stdout,'data'))[0]));
}
test('a killed host that nobody reaped does not block the next one',async t=>{
  const w=world(t);
  writeFileSync(w.config,JSON.stringify(w.programs),{mode:0o600});
  const pid=await unreaped(t,process.execPath,[cli,'native-host',w.db,w.config,w.socket]);
  await until(()=>w.call('instance').catch(()=>undefined));
  process.kill(pid,'SIGKILL');
  await until(()=>/^\d+ \(.*\) Z /.test(readFileSync('/proc/'+pid+'/stat','utf8')));
  await w.start().ready;
},linux);

test('a Worker is over once its process is a zombie or its pid belongs to another process',async t=>{
  const w=world(t), pid=await unreaped(t,'sleep',['600']), zombie=identify(pid);
  assert.equal(processGone(pid,zombie.started),false);
  process.kill(pid,'SIGKILL');
  await until(()=>processGone(pid,zombie.started));
  let worker;
  const host=w.open({codex:async(options,emit)=>{
    options.onSpawn([worker]);
    emit({kind:'session',sessionId:'thread'});
    throw Error('lost');
  }});
  const self=identify(process.pid);
  for (const [task,process_,state] of [['zombie',zombie,'settled'],['reused',{...self,started:'an earlier boot'},'settled'],
    ['running',self,'unknown'],['unreadable',{...self,started:null},'unknown']]) {
    worker=process_;
    host.register(task,w.cwd,{runtime:'codex'});
    await assert.rejects(host.submit(task,task,'hello',1),/lost/);
    await host.reconcile(task,task);
    assert.equal(host.inspect(task).turns[0].state,state,task);
  }
},linux);

test('a worktree rebuilt at the same path gets a new process and keeps the session',async t=>{
  const w=world(t), host=w.open();
  host.register('work',w.cwd,{runtime:'claude'});
  assert.equal((await run(host,'one','hello')).response,'done');
  rmSync(w.cwd,{recursive:true});
  mkdirSync(w.cwd);
  writeFileSync(join(w.cwd,'marker'),'');
  assert.equal((await run(host,'two','hello')).response,'in the rebuilt worktree');
  const [before,after]=w.lines('launches');
  assert.deepEqual([after.session,after.resumed],[before.session,true]);
  assert.ok(processGone(before.pid,null));
});
