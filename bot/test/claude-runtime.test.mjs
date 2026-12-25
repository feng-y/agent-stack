import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, writeFile, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { ClaudeBotRuntime, BotRuntimeRegistry, BotHost } from '../dist/index.js';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';

const bot = { id:'claude-bot', name:'Claude Bot', folder:'claude-bot', paused:true, agent:'claude', avatar:null,
  launch:{model:'sonnet',options:{effort:'high'}} };
const fixtureSource = `#!/usr/bin/env node
import { readFileSync, appendFileSync } from 'node:fs';
const args = process.argv.slice(2);
if (args[0] === '--help') { console.log('--restricted --safe-mode --strict-mcp-config --session-id --resume --tools --json-schema --setting-sources --output-format'); process.exit(0); }
function arg(k) { return args[args.indexOf(k) + 1]; }
const resume = args.includes('--resume'), id = resume ? arg('--resume') : arg('--session-id');
if (!args.includes('--restricted') || !args.includes('--safe-mode') || !args.includes('--strict-mcp-config') ||
    arg('--tools') !== '' || arg('--setting-sources') !== '' || arg('--model') !== 'sonnet' || arg('--effort') !== 'high' ||
    process.env.BOT_SLACK_READ_TOKEN || process.env.BOT_GITHUB_READ_TOKEN) process.exit(42);
const input = readFileSync(0,'utf8');
appendFileSync('native.log',JSON.stringify({id,resume})+'\\n');
const emit = row => console.log(JSON.stringify({session_id:id,...row}));
emit({type:'system',subtype:'init',tools:input.includes('unexpected') ? ['Bash'] : ['StructuredOutput'],mcp_servers:[]});
emit({type:'result',subtype:'success',is_error:input.includes('provider-failure') || input.includes('expired-login'),permission_denials:[],
 ...(input.includes('expired-login') ? {result:'Failed to authenticate: test credential not printed'} : {}),
 structured_output:{kind:resume?'reply':'ask',text:resume?'native-confirmed':'need value'},
 ...(input.includes('mismatch') ? {session_id:'0a5fb000-3234-437c-bde3-1d31e7ff0939'} : {})});
`;

test('Claude adapter selects by Bot agent and resumes the exact native session; ambiguous or expanded capability fails closed', async () => {
  const root = await mkdtemp(join(tmpdir(),'claude-bot-test-'));
  const store = new SqliteDocumentStore(join(root,'bot.sqlite'));
  try {
    const cli = join(root,'mock-claude.mjs');
    await writeFile(cli,fixtureSource,{mode:0o700});
    const runtime = new ClaudeBotRuntime(root,cli);
    const registry = new BotRuntimeRegistry({claude:runtime});
    const host = new BotHost(store,registry);
    await host.install({bot,files:{'SOUL.md':'Validate the work.'},review:[]});
    assert.equal((await host.readiness(bot.id)).canEnable,true);
    const input = {bot,key:'a'.repeat(64),signal:new AbortController().signal,instructions:'Validate.',
      data:'Start'};
    const ask = await registry.select(bot).turn(input);
    assert.equal(ask.kind,'ask');
    const fresh = new ClaudeBotRuntime(root,cli);
    const result = await fresh.turn({...input,data:'Answer',thread:ask.thread});
    assert.deepEqual(result,{kind:'reply',text:'native-confirmed',thread:ask.thread});
    const lines = (await readFile(join(root,'claude',input.key,'native.log'),'utf8')).trim().split('\n').map(JSON.parse);
    assert.deepEqual(lines,[{id:ask.thread,resume:false},{id:ask.thread,resume:true}]);
    for (const data of ['provider-failure','mismatch','unexpected']) {
      await assert.rejects(fresh.turn({...input,data,thread:ask.thread}),/claude_turn_unconfirmed/);
    }
    await assert.rejects(fresh.turn({...input,data:'expired-login',thread:ask.thread}),/native_runtime_auth_unavailable:claude/);
    await assert.rejects(fresh.turn({...input,key:'b'.repeat(64),thread:ask.thread}),/invalid_native_binding/);
    assert.throws(()=>registry.select({...bot,agent:'pi'}),/bot_runtime_unsupported:pi/);
    await assert.rejects(fresh.turn({...input,mcpBindings:[{}]}),/claude_bot_tools_unsupported/);
    await assert.rejects(fresh.check({...bot,launch:{options:{permissionMode:'bypass'}}}),/bot_launch_option_unsupported/);
  } finally { store.close(); await rm(root,{recursive:true,force:true}); }
});

test('a Bot reaches the model the way this machine does, and gets nothing else of the person\'s settings', async t => {
  const root = await mkdtemp(join(tmpdir(), 'claude-bot-machine-')), before = process.env.CLAUDE_CONFIG_DIR;
  t.after(async () => { if (before === undefined) delete process.env.CLAUDE_CONFIG_DIR; else process.env.CLAUDE_CONFIG_DIR = before; await rm(root, { recursive: true, force: true }); });
  process.env.CLAUDE_CONFIG_DIR = root;
  const cli = join(root, 'mock-claude.mjs');
  await writeFile(cli, `#!/usr/bin/env node
import { readFileSync } from 'node:fs';
const args = process.argv.slice(2), arg = k => args[args.indexOf(k) + 1];
if (args[0] === '--help') { console.log('--restricted --safe-mode --strict-mcp-config --session-id --resume --tools --json-schema --setting-sources --output-format'); process.exit(0); }
readFileSync(0);
const emit = row => console.log(JSON.stringify({ session_id: arg('--session-id'), ...row }));
emit({ type: 'system', subtype: 'init', tools: ['StructuredOutput'], mcp_servers: [] });
emit({ type: 'result', subtype: 'success', is_error: false, permission_denials: [], structured_output: { kind: 'reply', text: JSON.stringify([process.env.ANTHROPIC_BASE_URL ?? '', process.env.MY_SETTING ?? '', args.includes('--model') ? arg('--model') : '', arg('--setting-sources')]) } });
`, { mode: 0o700 });
  const say = async (key, launch) => JSON.parse((await new ClaudeBotRuntime(root, cli).turn({ bot: { ...bot, launch }, key: key.repeat(64), signal: new AbortController().signal, instructions: 'x', data: 'x' })).text);
  await writeFile(join(root, 'settings.json'), JSON.stringify({ model: 'opus', env: { ANTHROPIC_BASE_URL: 'http://127.0.0.1:1', MY_SETTING: 'x' }, hooks: { Stop: [] } }));
  assert.deepEqual(await say('a', {}), ['http://127.0.0.1:1', '', 'opus', '']);
  assert.equal((await say('b', { model: 'haiku' }))[2], 'haiku');
});
