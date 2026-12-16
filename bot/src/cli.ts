#!/usr/bin/env node
import { mkdir, readFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { BotHost, CodexBotRuntime, loadOrcaBundle, versionOf } from './index.js';

const usage = 'usage: agent-stack-bot STATE_DIR inspect RECORD HOME | install RECORD HOME [PREVIOUS_VERSION] | send BOT WORK EVENT TEXT | answer BOT WORK WAIT TEXT | drain BOT WORK | status BOT WORK EVENT | bind-skills BOT CHECKOUT COMMIT [REFERENCE_PATH ...] | bind-mcp BOT ALIAS TOOL [TOOL ...] | derive-readonly SOURCE NEW_BOT SKILL [SKILL ...] | readiness BOT | pause BOT | enable BOT | export BOT';

async function main([directory, command, ...args]: string[]) {
  const [a, b, c, d] = args;
  if (!directory || !command) throw new Error(usage);
  if (command === 'inspect' && args.length === 2) {
    const bundle = await loadOrcaBundle(a, b);
    return { botId: bundle.bot.id, format: bundle.format, dependencies: bundle.dependencies, version: versionOf(bundle), preserves: Object.keys(bundle.bot), files: Object.keys(bundle.files), launchSelection: bundle.bot.launch ?? null, needsReview: bundle.review };
  }
  const root = resolve(directory);
  await mkdir(root, { recursive: true, mode: 0o700 });
  const store = new SqliteDocumentStore(join(root, 'bot.sqlite'));
  const bot = new BotHost(store, new CodexBotRuntime(join(root, 'work'), process.env.BOT_CODEX_BIN, process.env.BOT_MCP_CATALOG));
  let text = d;
  if ((command === 'send' || command === 'answer') && d === '-') text = await readFile('/dev/stdin', 'utf8');
  try {
    switch (command) {
      case 'install': if (args.length === 2 || args.length === 3) {
        const bundle = await loadOrcaBundle(a, b);
        return { ...(await bot.install(bundle, c)), botId: bundle.bot.id, format: bundle.format, dependencies: bundle.dependencies, needsReview: bundle.review };
      } break;
      case 'send': if (args.length === 4 && text !== undefined) {
        const receipt = await bot.submit(a, b, c, text);
        return { eventId: receipt.record.eventId, state: receipt.record.state, duplicate: receipt.duplicate };
      } break;
      case 'answer': if (args.length === 4 && text !== undefined) return await bot.answer(a, b, c, text); break;
      case 'drain': if (args.length === 2) return { runs: await bot.drain(a, b) }; break;
      case 'status': if (args.length === 3) return await bot.status(a, b, c); break;
      case 'derive-readonly': if (args.length >= 3) return await bot.deriveReadOnly(a, b, args.slice(2)); break;
      case 'readiness': if (args.length === 1) return await bot.readiness(a); break;
      case 'bind-mcp': if (args.length >= 3) return await bot.bindMcp(a, process.env.BOT_MCP_CATALOG, b, args.slice(2)); break;
      case 'bind-skills': if (args.length >= 3) return await bot.bindSkills(a, b, c, args.slice(3)); break;
      case 'pause':
      case 'enable': if (args.length === 1) {
        return await bot.setPaused(a, command === 'pause');
      } break;
      case 'export': if (args.length === 1) return await bot.installed(a); break;
    }
    throw new Error(usage);
  } finally { store.close(); }
}

main(process.argv.slice(2)).then(result => console.log(JSON.stringify(result)), (error: unknown) => {
  console.error(error instanceof Error ? error.message : 'bot_error');
  process.exitCode = 1;
});
