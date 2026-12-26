import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, readFile, rm, stat } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { addProvider } from '../dist/provider.js';

test('provider credentials stay private and invalid input cannot replace a connection', async t => {
  const root = await mkdtemp(join(tmpdir(), 'provider-'));
  t.after(() => rm(root, {recursive:true, force:true}));
  const input = {name:'demo', url:'https://example.invalid/v1/', protocol:'responses', token:'fixture-only', models:'one, org/two'};
  for (const bad of [{url:'http://example.invalid'}, {url:'https://user@example.invalid'}, {url:input.url+'?key=bad'},
    {protocol:'chat'}, {models:'--flag'}, {token:'a\nb'}, {name:'../demo'}]) {
    assert.ok((await addProvider(root, {...input,...bad})).error);
  }
  assert.deepEqual(await addProvider(root, input), {saved:'demo'});
  assert.ok((await addProvider(root, {...input,token:'replacement'})).error);
  const dir = join(root,'.providers','demo');
  assert.equal((await stat(join(dir,'token'))).mode & 0o777, 0o600);
  assert.equal(await readFile(join(dir,'token'),'utf8'), input.token);
  assert.deepEqual(JSON.parse(await readFile(join(dir,'config.json'),'utf8')),
    {url:'https://example.invalid/v1',kind:'codex',models:['one','org/two']});
});
