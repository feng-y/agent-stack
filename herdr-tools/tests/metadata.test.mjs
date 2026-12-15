import assert from 'node:assert/strict';
import {test} from 'node:test';
import {mkdtemp,mkdir,writeFile,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {metadataFacts,discoverCapabilities,readNativeMetadata} from '../dist/metadata.js';
const mk=async t=>{const p=await mkdtemp(join(tmpdir(),'herdr-meta-'));t.after(()=>rm(p,{recursive:true,force:true}));return p;};
const put=async(p,s)=>{await mkdir(join(p,'..'),{recursive:true});await writeFile(p,s);};
const agent=(app,cwd)=>({address:'t1',app,status:'idle',turn:0,status_ms:0,name:null,title:null,cwd,managed:false});
const id={address:'t1',core:'core',created_ms:1,pid:11,foreground_pid:12,app:'claude-code'};
test('usage scopes come from native metadata, not inferred costs',()=>{
  const c=metadataFacts('claude',[{type:'assistant',message:{role:'assistant',model:'m',usage:{input_tokens:10,output_tokens:3}}}]);
  assert.equal(c.model,'m');assert.equal(c.usage.scope,'last_response');assert.equal(c.usage.cost,null);
  const d=metadataFacts('codex',[{type:'turn_context',payload:{model:'x',effort:'high'}},
    {type:'event_msg',payload:{type:'token_count',info:{total_token_usage:{input_tokens:20,total_tokens:30},model_context_window:1000}}}]);
  assert.equal(d.model,'x');assert.equal(d.usage.scope,'session_total');assert.equal(d.context_window,1000);
  const p=metadataFacts('pi',[{type:'message',message:{role:'assistant',model:'p',provider:'local',usage:{input:4,output:5,totalTokens:9,cost:{total:0.01}}}}]);
  assert.equal(p.usage.cost,0.01);assert.equal(p.usage.currency,'USD');
});
test('status uses Pi active branch, not sibling model or usage',async t=>{
  const dir=await mk(t),path=join(dir,'s.jsonl');
  await writeFile(path,[{type:'session',id:'s'},
    {type:'model_change',id:'a',parentId:null,modelId:'a',provider:'p'},
    {type:'model_change',id:'b',parentId:'a',modelId:'b'},
    {type:'model_change',id:'c',parentId:'a',modelId:'c'}].map(JSON.stringify).join('\n')+'\n');
  const s=await readNativeMetadata({format:'pi',session:'s',path,leaf:'b',source:'pi_live_ref'},agent('pi',dir));
  assert.equal(s.model,'b');assert.equal(s.source,'native_log');
});
test('capability inventory labels references and respects native skill invocation config',async t=>{
  const home=await mk(t),cwd=join(home,'repo');await mkdir(join(cwd,'.git'),{recursive:true});
  const pi=join(home,'.pi/agent');
  await put(join(pi,'settings.json'),JSON.stringify({enableSkillCommands:false,enabledModels:['p/m']}));
  await put(join(pi,'skills/example/SKILL.md'),'---\nname: example\ndescription: Example Skill\n---\n');
  await put(join(pi,'skills/private/SKILL.md'),'---\nname: private\nuser-invocable: false\n---\n');
  await put(join(pi,'prompts/plan.md'),'---\ndescription: Plan a task\n---\n');
  const result=await discoverCapabilities(agent('pi',cwd),id,{home,env:{PI_CODING_AGENT_DIR:pi}});
  assert.ok(result.commands.some(x=>x.name==='model'&&x.opens_screen&&x.availability==='reference'));
  assert.ok(result.commands.some(x=>x.name==='example'&&x.invocation==='skill'&&x.availability==='configured_candidate'));
  assert.ok(result.commands.some(x=>x.name==='plan'&&x.kind==='prompt'));
  assert.ok(!result.commands.some(x=>x.name==='private'));
  assert.ok(result.models.some(x=>x.id==='p/m'));
});
test('Codex skills are not misrepresented as slash commands',async t=>{
  const home=await mk(t),cwd=join(home,'repo');await mkdir(join(cwd,'.git'),{recursive:true});
  const codex=join(home,'.codex');
  await put(join(cwd,'.agents/skills/build/SKILL.md'),'---\nname: build\ndescription: build\n---\n');
  await put(join(codex,'models_cache.json'),JSON.stringify({models:[{slug:'model-x',display_name:'X'}]}));
  const r=await discoverCapabilities(agent('codex',cwd),id,{home,env:{CODEX_HOME:codex}});
  assert.ok(r.commands.some(x=>x.name==='build'&&x.invocation==='skill'));
  assert.ok(r.models.some(x=>x.id==='model-x'&&x.source==='native_cache'));
  assert.equal(r.interactions.adapter,'codex');
  assert.equal(r.interactions.current_card_required,true);
  assert.ok(r.interactions.question_variants.includes('choice_with_note'));
  assert.ok(!r.interactions.question_variants.includes('multi_select'));
  assert.deepEqual(r.interactions.approval_tools,['exec']);
  const claude=await discoverCapabilities(agent('claude-code',cwd),id,{home,env:{CLAUDE_CONFIG_DIR:join(home,'.claude')}});
  assert.ok(claude.interactions.question_variants.includes('multi_select'));
  assert.deepEqual(claude.interactions.approval_actions,['allow_once','deny']);
  assert.ok(claude.interactions.approval_tools.includes('Bash'));
  assert.ok(!claude.interactions.question_variants.includes('choice_with_note'));
});
