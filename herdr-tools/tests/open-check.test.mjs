import assert from 'node:assert/strict';
import {test} from 'node:test';
import {mkdtemp,writeFile,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {resourceRefs} from '../dist/facts.js';
import {checkResource} from '../dist/open-check.js';
test('resource check uses an actual reference, not caller supplied path',async t=>{
  const dir=await mkdtemp(join(tmpdir(),'herdr-resource-'));t.after(()=>rm(dir,{recursive:true,force:true}));
  await writeFile(join(dir,'report.md'),'report');
  const events=[{kind:'assistant',event_id:'e',native_id:'e',timestamp:null,truncated:false,text:'See '+join(dir,'report.md')+' and https://example.test/report'}];
  const page={session:'s',events},resources=resourceRefs(events);
  const q=r=>({session:'s',source_event:r.source_event,resource_id:r.id});
  const file=resources.find(r=>r.kind==='document'),url=resources.find(r=>r.kind==='url');
  const result=await checkResource(page,q(file),dir);assert.equal(result.state,'available');assert.equal(result.bytes,6);
  assert.equal((await checkResource(page,q(url),dir)).state,'reference_only');
  await assert.rejects(checkResource(page,{...q(file),source_event:'other'},dir),e=>e.code==='changed');
});
