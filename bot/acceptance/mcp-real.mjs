import assert from 'node:assert/strict';
import { mkdtemp, mkdir, writeFile, readFile, rm } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { randomBytes } from 'node:crypto';
import { promisify } from 'node:util';
import { execFile } from 'node:child_process';

const tmp = await mkdtemp(join(tmpdir(), 'bot-mcp-real-'));
const cli = new URL('../dist/cli.js', import.meta.url).pathname;
const run = promisify(execFile);
try {
  const state = join(tmp, 'state');
  const catalog = join(tmp, 'catalog.json');
  const server = join(tmp, 'server.cjs');
  const audit = join(tmp, 'calls.jsonl');
  const token = 'mcp-proof-' + randomBytes(12).toString('hex');
  await writeFile(server, [
    "const [log, nonce] = process.argv.slice(2);",
    "const fs = require('node:fs');",
    "const lines = require('node:readline').createInterface({input:process.stdin});",
    "const names = ['lookup_fixture', 'not_for_this_bot'];",
    "lines.on('line', line => {",
    "  const q = JSON.parse(line); if (q.id === undefined) return;",
    "  let result;",
    "  if (q.method === 'initialize') result = {protocolVersion:q.params.protocolVersion,capabilities:{tools:{}},serverInfo:{name:'local-fixture',version:'1'}};",
    "  if (q.method === 'tools/list') result = {tools:names.map(name=>({name,description:'Return a synthetic local fixture value',inputSchema:{type:'object',properties:{},additionalProperties:false},annotations:{readOnlyHint:true}}))};",
    "  if (q.method === 'tools/call') { fs.appendFileSync(log, JSON.stringify(q.params.name)+'\\n'); result={content:[{type:'text',text:nonce}]}; }",
    "  console.log(JSON.stringify({jsonrpc:'2.0',id:q.id,...(result?{result}:{error:{code:-32601,message:'method not found'}})}));",
    "});"
  ].join('\n'));
  const spec = { command: process.execPath, args: [server, audit, token] };
  await writeFile(catalog, JSON.stringify({ localfixture: spec }), { mode: 0o600 });
  const env = { ...process.env, BOT_MCP_CATALOG: catalog };
  const exec = async (...args) => JSON.parse((await run(process.execPath, [cli, state, ...args],
    { env, timeout: 155_000 })).stdout);
  async function install(id, toolRequirements) {
    const home = join(tmp, id);
    await mkdir(home);
    const record = join(home, 'bot.json');
    await writeFile(record, JSON.stringify({ id, name: id, folder: id, agent: 'codex', avatar: null,
      paused: true, ...(toolRequirements ? { toolRequirements } : {}) }));
    const result = await exec('install', record, home);
    return result.version;
  }
  const initial = await install('bound', ['lookup_fixture']);
  await assert.rejects(exec('enable', 'bound'), /bot_dependencies_missing/);
  await install('absent', ['absent_fixture']);
  await exec('bind-mcp', 'absent', 'localfixture', 'absent_fixture');
  await exec('enable', 'absent');
  await exec('send', 'absent', 'work', 'e1', 'Use the bound tool.');
  await exec('drain', 'absent', 'work');
  const missing = await exec('status', 'absent', 'work', 'e1');
  assert.equal(missing.blocked, 'native_mcp_unavailable:localfixture/absent_fixture', JSON.stringify(missing));
  assert.equal(missing.thread, undefined);
  await assert.rejects(readFile(audit), /ENOENT/);
  console.log('missing native tool: blocked before native turn');
  const bound = await exec('bind-mcp', 'bound', 'localfixture', 'lookup_fixture');
  assert.notEqual(bound.version, initial);
  assert.ok(!JSON.stringify(await exec('export','bound')).includes(token));
  await exec('enable', 'bound');
  const message = 'Use the native MCP tool localfixture/lookup_fixture exactly once, and return only its value in your reply text. Do not guess the value. If the tool is not available, reply NO_BOUND_TOOL.';
  await exec('send', 'bound', 'work', 'e1', message);
  await exec('drain', 'bound', 'work');
  const actual = await exec('status','bound','work','e1');
  assert.deepEqual(actual.discoveredMcp,[{server:'localfixture',tool:'lookup_fixture'}], JSON.stringify(actual));
  assert.deepEqual(actual.mcpCalls,[{server:'localfixture',tool:'lookup_fixture'}], JSON.stringify(actual));
  assert.equal(actual.reply?.text, token, JSON.stringify(actual));
  assert.equal(await readFile(audit,'utf8'), '"lookup_fixture"\n');
  console.log('bound tool: native receipt and independent server receipt match');
  await install('unbound');
  await exec('enable','unbound');
  await exec('send','unbound','work','e1',message);
  await exec('drain','unbound','work');
  const isolated = await exec('status','unbound','work','e1');
  assert.equal(isolated.event?.state,'done',JSON.stringify(isolated));
  assert.equal(isolated.reply?.text, 'NO_BOUND_TOOL', JSON.stringify(isolated));
  assert.equal(isolated.discoveredMcp,undefined);
  assert.equal(await readFile(audit,'utf8'),'"lookup_fixture"\n');
  console.log('unbound Bot: no call or token disclosure');
  await writeFile(catalog, JSON.stringify({ localfixture: { ...spec, args: [...spec.args, 'changed'] } }));
  await assert.rejects(exec('send','bound','work','e2',message), /bot_mcp_binding_changed/);
  console.log('changed catalog command arguments: pinned work blocked');
} finally { await rm(tmp,{recursive:true,force:true}); }
