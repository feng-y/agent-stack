import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdtemp, writeFile, readFile, rm } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { promisify } from 'node:util';

const [checkout, binary] = process.argv.slice(2);
assert.ok(checkout, 'usage: node benny-share-toolkit.mjs PSTACK_REPO [CODEX_BINARY]');
const exec = promisify(execFile);
const cli = new URL('../dist/cli.js',import.meta.url).pathname;
const link = 'https://share.orca.dev/bots/share/03b503a21cd344f6930caaca5799adf5';
const revision = 'df524d4913a05759fe058f2b3201cfb0b2c1b24b';
const alias = 'pstack-orca';
const root = await mkdtemp(join(tmpdir(),'benny-share-'));
const audit = join(root,'native.jsonl');
const env = {...process.env};
try {
  if (binary) {
    const wrapper=join(root,'codex-audit');
    await writeFile(wrapper,'#!/usr/bin/env bash\nset -euo pipefail\n'+
      'for arg in "$@"; do if [[ "$arg" == exec ]]; then "$BOT_TEST_REAL_CODEX" "$@" | tee "$BOT_TEST_LOG"; exit; fi; done\n'+
      'exec "$BOT_TEST_REAL_CODEX" "$@"\n',{mode:0o700});
    Object.assign(env,{BOT_CODEX_BIN:wrapper,BOT_TEST_REAL_CODEX:resolve(binary),BOT_TEST_LOG:audit});
  }
  const call = async (...args) => JSON.parse((await exec(process.execPath,[cli,join(root,'state'),...args],
    {env,timeout:165_000})).stdout);
  const seen = await call('inspect-share',link);
  const installed = await call('install-share',link,seen.archiveSha256);
  const id = installed.botId;
  const before = await call('readiness',id);
  assert.equal(before.paused,true);
  assert.deepEqual(before.blockers,[{dependency:'toolkit:'+alias,code:'toolkit_not_bound'}]);
  assert.equal(before.loadedSkills.length,4);
  const {version} = await call('bind-toolkit',id,alias,checkout,revision,'poteto-mode','architect','--references','docs/harness');
  assert.notEqual(version,installed.version);
  const stored = await call('export',id);
  assert.ok(stored.bundle.files['SOUL.md'].includes('/blob/'+revision+'/skills/poteto-mode/SKILL.md'));
  const expected = ['skills/poteto-mode/SKILL.md','docs/harness/runtime.md','skills/architect/SKILL.md'];
  for (const path of expected) {
    const {stdout} = await exec('git',['--no-replace-objects','-C',checkout,'show',revision+':'+path]);
    assert.equal(stored.bundle.toolkits[0].files['vendor/toolkits/'+alias+'/'+path],stdout);
  }
  assert.equal((await call('readiness',id)).canEnable,true);
  if (binary) {
    await call('enable',id);
    await call('send',id,'offline-sample','benny-e1','For offline acceptance, follow the local poteto-mode path now given by your role. '+
      'Actually read that file, the linked runtime adapter, and the architect Skill with read-only commands. '+
      'Which Skill applies across a function boundary? Answer with its name only. Do not run any workflow or connect to anything.');
    assert.equal((await call('drain',id,'offline-sample')).runs,1);
    const done = await call('status',id,'offline-sample','benny-e1');
    assert.equal(done.event.state,'done',JSON.stringify(done));
    assert.match(done.reply.text,/architect/i);
    assert.equal((await call('drain',id,'offline-sample')).runs,0);
    const rows=(await readFile(audit,'utf8')).split('\n').flatMap(line=>{
      try { const r=JSON.parse(line); return r.type==='item.completed' && r.item?.type==='command_execution' && r.item.exit_code===0 ? [r.item] : []; }
      catch { return []; }
    });
    for (const path of expected) assert.ok(rows.some(row=>row.command.includes(path) && row.aggregated_output?.length>100),path);
  }
  console.log(JSON.stringify({bot:'Benny',share:true,revision,byteVerifiedFiles:expected.length,nativeRead:Boolean(binary)}));
} finally { await rm(root,{recursive:true,force:true}); }
