import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdir, symlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { promisify } from 'node:util';
import { test } from 'node:test';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { BotHost, loadOrcaBundle } from '../dist/index.js';
import { fixture } from './fixture.mjs';
const exec = promisify(execFile);

test('a requested toolkit binds only exact-commit Markdown; pauses and pinned work protect updates', async t => {
  const { root,record,home } = await fixture(t);
  const raw = await loadOrcaBundle(record,home);
  const bundle = { ...raw, bot:{...raw.bot,paused:true}, files:{ ...raw.files, 'SOUL.md':'Read <sample>/skills/start/SKILL.md' },
    dependencies:{ required:['toolkit:sample'], inactiveAutomations:['nightly'] } };
  const workspace = join(root,'repo');
  const leaf = join(workspace,'skills/start');
  await mkdir(leaf,{recursive:true});
  const file = join(leaf,'SKILL.md');
  await writeFile(file,'---\nname: start\n---\nv1 fixture\n');
  await writeFile(join(leaf,'run.js'),'throw new Error("should never stage");\n');
  const git = async (...args) => (await exec('git',['-C',workspace,...args])).stdout.trim();
  await git('init','-q');
  const commit = async () => {
    await git('add','.');
    await git('-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','fixture');
    return git('rev-parse','HEAD');
  };
  const v1 = await commit();
  await writeFile(file,'---\nname: start\n---\nv2 fixture\n');
  const v2 = await commit();
  const db = new SqliteDocumentStore(join(root,'state.db'));
  t.after(() => db.close());
  const seen=[];
  const host=new BotHost(db,{ supportsNativeSkills:true, check(){}, async turn(input) {
    seen.push(input);
    return {kind:'reply',thread:'thread-' + input.key,text:'ok'};
  } });
  const id=bundle.bot.id;
  await host.install(bundle);
  await assert.rejects(host.setPaused(id,false),/toolkit:sample/);
  await assert.rejects(host.bindToolkit(id,'foreign',workspace,v1,['start']),/not_requested/);
  await assert.rejects(host.bindToolkit(id,'sample',workspace,v1,['absent']),/toolkit_skill_not_found/);
  await assert.rejects(host.bindToolkit(id,'sample',workspace,'HEAD',['start']),/invalid_bot_toolkit_binding/);
  await host.bindToolkit(id,'sample',workspace,v1,['start']);
  const state=await host.readiness(id);
  assert.equal(state.canEnable,true);
  assert.deepEqual(state.inactiveAutomations,['nightly']);
  assert.deepEqual(state.boundToolkits,[{name:'sample',revision:v1,skills:['start']}]);
  await host.setPaused(id,false);
  await assert.rejects(host.bindToolkit(id,'sample',workspace,v2,['start']),/requires_paused/);
  await host.submit(id,'A','input','read fixture');
  await host.setPaused(id,true);
  await host.bindToolkit(id,'sample',workspace,v2,['start']);
  await host.setPaused(id,false);
  await host.submit(id,'B','input','read fixture');
  await host.drain(id,'A');
  await host.drain(id,'B');
  assert.equal(seen.length,2);
  for(const [i,input] of seen.entries()) {
    assert.match(input.instructions,/Read vendor\/toolkits\/sample\/skills\/start\/SKILL\.md/);
    assert.deepEqual(Object.keys(input.skillSnapshot.files),['vendor/toolkits/sample/skills/start/SKILL.md']);
    assert.equal(input.skillSnapshot.files['vendor/toolkits/sample/skills/start/SKILL.md'].trimEnd().split('\n').at(-1), 'v'+(i+1)+' fixture');
  }
  await symlink('SKILL.md',join(leaf,'linked.md'));
  const unsafe = await commit();
  await host.setPaused(id,true);
  await assert.rejects(host.bindToolkit(id,'sample',workspace,unsafe,['start']),/invalid_toolkit_asset/);
});

test('published role links require exactly their pinned commit and only then rewrite to local', async () => {
  const { roleToolkitReferences, checkToolkitEntrypoints, toolkitInstructions } = await import('../dist/toolkit.js');
  const sha = 'a'.repeat(40), path = 'skills/first/SKILL.md';
  const role = 'Read https://github.com/owner/method/blob/' + sha + '/' + path + ' now.';
  const ref = roleToolkitReferences(role)[0];
  assert.deepEqual([ref.name,ref.revision,ref.path],['method',sha,path]);
  const file = 'vendor/toolkits/method/' + path;
  const bound = {name:'method',revision:sha,skills:['first'],files:{[file]:'reference'}};
  assert.throws(()=>checkToolkitEntrypoints(role,{...bound,revision:'b'.repeat(40)}),/toolkit_role_revision_mismatch/);
  assert.doesNotThrow(()=>checkToolkitEntrypoints(role,bound));
  assert.match(toolkitInstructions(role,[bound]),/^Read vendor\/toolkits\/method\/skills\/first\/SKILL\.md now/);
  assert.equal(roleToolkitReferences(role.replace('/blob/'+sha,'/blob/main')).length,0);
});
