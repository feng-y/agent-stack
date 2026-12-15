import assert from 'node:assert/strict';
import {test} from 'node:test';
import {mkdtemp,writeFile,rm,stat} from 'node:fs/promises';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {readHistory} from '../dist/history.js';
import {readPicture} from '../dist/picture.js';
import {parseRecord} from '../dist/transcript.js';
const png='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aWQAAAABJRU5ErkJggg==';
const block={type:'image',source:{type:'base64',media_type:'image/png',data:png}};
const row={type:'user',uuid:'u',message:{role:'user',content:[{type:'text',text:'photo'},block]}};
test('native image is a compact reference and not raw image data in transcript',()=>{
  const e=parseRecord('claude',row);
  assert.equal(e[1].kind,'media');assert.equal(e[1].media.mime,'image/png');
  assert.ok(!JSON.stringify(e).includes(png));
  assert.equal(parseRecord('claude',{...row,isSidechain:true}).length,0);
  const c=parseRecord('codex',{type:'response_item',payload:{type:'function_call_output',call_id:'c',
    output:[{type:'input_image',image_url:'data:image/png;base64,'+png}]}});
  assert.equal(c[1].media.mime,'image/png');assert.ok(!JSON.stringify(c).includes(png));
});
test('picture lookup proves exact event, current log inode and fingerprint',async t=>{
  const dir=await mkdtemp(join(tmpdir(),'herdr-image-'));t.after(()=>rm(dir,{recursive:true,force:true}));
  const path=join(dir,'s.jsonl'),ref={format:'claude',session:'s',path,source:'open_file'};
  await writeFile(path,JSON.stringify(row)+'\n');
  const p=await readHistory(ref,{},{}),e=p.events[1],s=await stat(path,{bigint:true}),inode=s.dev+':'+s.ino;
  const q={session:'s',event_id:e.event_id,sha256:e.media.sha256};
  assert.equal((await readPicture(ref,q,inode)).data,png);
  await assert.rejects(readPicture(ref,{...q,sha256:'0'.repeat(64)},inode),e=>e.code==='changed');
  await assert.rejects(readPicture({...ref,session:'other'},q,inode),e=>e.code==='changed');
});
