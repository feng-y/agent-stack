import assert from 'node:assert/strict';
import {test} from 'node:test';
import {mkdtemp,writeFile,readFile,copyFile,rm} from 'node:fs/promises';
import {join,basename} from 'node:path';
import {tmpdir} from 'node:os';
import {stageFiles} from '../dist/attachments.js';
const binding='a'.repeat(64);
test('HC attachment preparation returns stable target references and no message is typed',async t=>{
  const dir=await mkdtemp(join(tmpdir(),'herdr-attachment-test-'));t.after(()=>rm(dir,{recursive:true,force:true}));
  const file=join(dir,'report.md');await writeFile(file,'report');
  let puts=0,checks=0;
  const hc=async args=>{
    assert.deepEqual(args.slice(0,3),['put','--json','t1']);
    const dst=join(dir,basename(args[3]));await copyFile(args[3],dst);puts++;
    return {path:dst,bytes:(await readFile(dst)).length};
  };
  const a=await stageFiles(hc,'t1',binding,'Read the report',[file],async()=>{checks++;});
  const b=await stageFiles(hc,'t1',binding,'Read the report',[file],async()=>{checks++;});
  assert.equal(a.native_delivery,'not_sent');assert.equal(a.prepared_message,b.prepared_message);
  assert.equal(a.attachments[0].destination_hash_verified,true);
  assert.equal(puts,2);assert.equal(checks,4);
});
test('invalid or changed target refuses before put; unknown transfer never types text',async t=>{
  const dir=await mkdtemp(join(tmpdir(),'herdr-attachment-test-'));t.after(()=>rm(dir,{recursive:true,force:true}));
  const file=join(dir,'file.txt');await writeFile(file,'sample');
  let puts=0;
  const hc=async()=>{puts++;throw Error('lost transport');};
  await assert.rejects(stageFiles(hc,'t1',binding,'x',[file],async()=>{throw Error('changed');}));
  assert.equal(puts,0);
  await assert.rejects(stageFiles(hc,'t1',binding,'x',[file],async()=>{}),e=>e.code==='unconfirmed');
  assert.equal(puts,1);
  await assert.rejects(stageFiles(hc,'t1',binding,'x',[file,join(dir,'missing')],async()=>{}));
  assert.equal(puts,1);
});
