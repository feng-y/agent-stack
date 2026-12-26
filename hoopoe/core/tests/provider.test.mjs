import { createServer } from 'node:http';
import { once } from 'node:events';
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, readFile, rm, stat, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { providerAction } from '../dist/provider.js';

test('provider credentials stay private and invalid input cannot replace a connection', async t => {
  const root = await mkdtemp(join(tmpdir(), 'provider-'));
  t.after(() => rm(root, {recursive:true, force:true}));
  const input = {name:'demo', url:'https://example.invalid/v1/', protocol:'responses', token:'fixture-only', models:'one, org/two'};
  for (const bad of [{url:'http://example.invalid'}, {url:'https://user@example.invalid'}, {url:input.url+'?key=bad'},
    {protocol:'chat'}, {models:'--flag'}, {token:'a\nb'}, {name:'../demo'}]) {
    assert.ok((await providerAction(root, {...input,...bad})).error);
  }
  assert.deepEqual(await providerAction(root, input), {saved:'demo'});
  assert.ok((await providerAction(root, {...input,token:'replacement'})).error);
  const dir = join(root,'.providers','demo');
  assert.equal((await stat(join(dir,'token'))).mode & 0o777, 0o600);
  assert.equal(await readFile(join(dir,'token'),'utf8'), input.token);
  const {revision,credential,...config} = JSON.parse(await readFile(join(dir,'config.json'),'utf8'));
  assert.ok(revision && credential === 'token');
  assert.deepEqual(config,
    {url:'https://example.invalid/v1',kind:'codex',models:['one','org/two']});
});


test('discover, detect, verify, edit and retire without disclosing or forwarding credentials', async t => {
  const root = await mkdtemp(join(tmpdir(),'providers-'));
  const seen = [];
  const server = createServer((req,res) => {
    seen.push([req.url, req.headers.authorization, req.headers['x-api-key']]);
    if (req.url === '/v1/models') return res.end(JSON.stringify({data:[{id:'org/m'}, {id:'--invalid'}, {id:'org/m'}]}));
    if (req.url === '/v1/responses') return res.end(JSON.stringify({object:'response',output:[{type:'message'}]}));
    if (req.url === '/v1/messages') return res.end(JSON.stringify({type:'message',content:[{type:'text'}]}));
    if (req.url === '/v1/chat/completions') res.writeHead(302,{location:'/leak'});
    res.end('{}');
  });
  server.listen(0,'127.0.0.1'); await once(server,'listening');
  t.after(async () => {server.close(); await rm(root,{recursive:true,force:true});});
  const input = {name:'demo',url:'http://127.0.0.1:'+server.address().port+'/v1/responses',protocol:'responses',token:'fixture',models:'org/m'};
  const run = (action,patch={}) => providerAction(root,{...input,action,...patch});
  assert.deepEqual(await run('list',{models:''}),{models:['org/m']});
  assert.deepEqual(await run('detect'),{protocols:['responses','anthropic']});
  assert.deepEqual(await run('detect',{models:''}),{protocols:['responses','anthropic']});
  assert.ok(!seen.some(([path]) => path==='/leak'));
  assert.ok(seen.some(([path,,key])=>path==='/v1/messages' && key==='fixture'));
  assert.deepEqual(await run('save'),{saved:'demo'});
  const config = async () => JSON.parse(await readFile(join(root,'.providers/demo/config.json'),'utf8'));
  const expect = (await config()).revision;
  assert.deepEqual(await run('test',{expect,token:''}),{tested:'org/m'});
  const before = seen.length;
  assert.ok((await run('test',{expect,token:'',url:input.url+'/changed'})).error);
  assert.equal(seen.length,before);
  assert.deepEqual(await run('save',{expect,token:'',models:'other'}),{saved:'demo'});
  assert.ok((await run('delete',{expect})).error);
  assert.deepEqual(await run('delete',{expect:(await config()).revision}),{removed:'demo'});
});

test('conversion uses the connected Magpie admin endpoint without storing its credentials', async t => {
  const root = await mkdtemp(join(tmpdir(),'gateway-'));
  let saved;
  const server = createServer(async (req,res) => {
    if (req.url === '/api/hello') return res.end('{"name":"magpie"}');
    if (req.url !== '/v1/magpie/admin/provider/save' || req.headers.authorization !== 'Bearer mock-admin'
        || req.headers['sec-fetch-mode'] || req.headers.origin) { res.writeHead(403); res.end(); return; }
    let data = '';
    for await (const chunk of req) data += chunk;
    saved = JSON.parse(data);
    res.end('{"providers":[{"name":"demo"}]}');
  });
  server.listen(0,'127.0.0.1'); await once(server,'listening');
  t.after(async () => {server.close(); await rm(root,{recursive:true,force:true});});
  await writeFile(join(root,'.magpie-gateway.json'),JSON.stringify({port:server.address().port}));
  const input = {action:'save',name:'demo',protocol:'chat',url:'https://example.invalid',token:'mock-provider',models:'org/m',admin:'mock-admin'};
  assert.deepEqual(await providerAction(root,input),{saved:'demo'});
  assert.deepEqual(saved,{new:true,id:'demo',name:'demo',key:'mock-provider',chat:'https://example.invalid/v1',baseAPI:'chat',models:['org/m']});
  await assert.rejects(stat(join(root,'.providers')), {code:'ENOENT'});
});
