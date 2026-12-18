#!/usr/bin/env node
import { mkdir, readFile, open } from 'node:fs/promises';
import { constants } from 'node:fs';
import { join, resolve } from 'node:path';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { tuiGuide, tuiProtocol } from './tui-guide.js';
import { SlackGitHubEvidence } from './triage-evidence.js';
import { BotHost, BotRuntimeRegistry, ClaudeBotRuntime, CodexBotRuntime, PiBotRuntime, codexCallerNeedsHost, loadOrcaBundle, loadOrcaShare, versionOf } from './index.js';

const usage = 'usage: agent-stack-bot STATE_DIR guide | doctor | list | ask BOT WORK REQUEST TEXT | reply BOT WORK WAIT TEXT | inspect RECORD HOME | inspect-share ORCA_LINK | install-share ORCA_LINK ARCHIVE_SHA256 [PREVIOUS_VERSION] | install RECORD HOME [PREVIOUS_VERSION] | send BOT WORK EVENT TEXT [--cwd WORKTREE [--model MODEL]] | set BOT [--agent AGENT] [--model MODEL] [--effort EFFORT] | resume BOT WORK EVENT TEXT | answer BOT WORK WAIT TEXT | drain BOT WORK | status BOT WORK EVENT | bind-skills BOT CHECKOUT COMMIT [REFERENCE_PATH ...] | bind-toolkit BOT NAME CHECKOUT COMMIT SKILL [SKILL ...] [--references PATH ...] | bind-mcp BOT ALIAS TOOL [TOOL ...] | derive-readonly SOURCE NEW_BOT SKILL [SKILL ...] | dispatch BOT WORK EVENT WORKER TASK_KEY TASK_TEXT | worker-status BOT DISPATCH_ID | bind-route BOT SOURCE ACCOUNT CHANNEL KIND SKILL [GITHUB_OWNER/REPO] | ingest BOT EVENT_FILE|- | readiness BOT | pause BOT | enable BOT | export BOT';

async function readSourceFile(path: string) {
  const fh = await open(path === '-' ? '/dev/stdin' : path,
    path === '-' ? constants.O_RDONLY : constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  try {
    if (path !== '-' && !(await fh.stat()).isFile()) throw new Error('invalid_bot_source_event');
    const buf = Buffer.alloc(65_537);
    let offset = 0;
    while (offset < buf.length) {
      const r = await fh.read(buf, offset, buf.length - offset, null);
      if (!r.bytesRead) break;
      offset += r.bytesRead;
    }
    if (offset === buf.length) throw new Error('invalid_bot_source_event');
    return JSON.parse(new TextDecoder('utf-8', { fatal:true }).decode(buf.subarray(0,offset))) as unknown;
  } finally { await fh.close(); }
}

function flagsOf(rest: string[], names: string[]) {
  const flags = new Map<string, string>();
  for (let i = 0; i < rest.length; i += 2) {
    if (!names.includes(rest[i]) || !rest[i + 1] || flags.has(rest[i])) throw new Error(usage);
    flags.set(rest[i].slice(2), rest[i + 1]);
  }
  return Object.fromEntries(flags);
}

function workerFlags(rest: string[]) {
  if (!rest.length) return undefined;
  const { cwd, model } = flagsOf(rest, ['--cwd', '--model']);
  if (!cwd) throw new Error(usage);
  return { cwd, ...(model ? { model } : {}) };
}

async function main([directory, command, ...args]: string[]) {
  const [a, b, c, d] = args;
  if (!directory || !command) throw new Error(usage);
  if ((command === 'inspect-share' || command === 'install-share') && await codexCallerNeedsHost()) {
    throw new Error('bot_share_requires_host_execution:codex_home_not_writable');
  }
  if (args.length === 0 && command === 'guide') return {protocol:tuiProtocol,guide:tuiGuide};
  if (args.length === 0 && command === 'doctor') {
    const {version} = JSON.parse(await readFile(new URL('../package.json', import.meta.url),'utf8')) as {version:string};
    return {ok:true,protocol:tuiProtocol,version,node:process.version,scope:'local-bot-host',runtimeLogin:'not_checked',
      codexCallerNeedsHost:await codexCallerNeedsHost()};
  }
  if (command === 'inspect' && args.length === 2) {
    const bundle = await loadOrcaBundle(a, b);
    return { botId: bundle.bot.id, format: bundle.format, dependencies: bundle.dependencies, version: versionOf(bundle), preserves: Object.keys(bundle.bot), files: Object.keys(bundle.files), launchSelection: bundle.bot.launch ?? null, needsReview: bundle.review };
  }
  if (command === 'inspect-share' && args.length === 1) {
    const { bundle, archiveSha256, shareId, versionId } = await loadOrcaShare(a);
    return { bot: bundle.bot, shareId, versionId, archiveSha256, files: Object.keys(bundle.files),
      dependencies: bundle.dependencies, boundSkills: bundle.skillSnapshot?.names ?? [], needsReview: bundle.review };
  }
  const root = resolve(directory);
  await mkdir(root, { recursive: true, mode: 0o700 });
  const store = new SqliteDocumentStore(join(root, 'bot.sqlite'));
  const bot = new BotHost(store, new BotRuntimeRegistry({
    codex: new CodexBotRuntime(join(root, 'work'), process.env.BOT_CODEX_BIN, process.env.BOT_MCP_CATALOG),
    claude: new ClaudeBotRuntime(join(root, 'work'), process.env.BOT_CLAUDE_BIN),
    pi: new PiBotRuntime(join(root, 'work'), process.env.BOT_PI_BIN),
  }),
    new SlackGitHubEvidence(process.env.BOT_SLACK_READ_TOKEN,process.env.BOT_GITHUB_READ_TOKEN));
  let text = d;
  try {
    if (['send','answer','ask','reply','resume'].includes(command) && d === '-') {
      const chunks: Buffer[] = [];
      let length = 0;
      for await (const chunk of process.stdin) {
        const bytes = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
        length += bytes.length;
        if (length > 32_768) throw new Error('invalid_bot_text');
        chunks.push(bytes);
      }
      text = new TextDecoder('utf-8',{fatal:true}).decode(Buffer.concat(chunks));
    }
    switch (command) {
      case 'list': if (args.length === 0) return {bots:await bot.listInstalled()}; break;
      case 'ask': if (args.length === 4 && text !== undefined) {
        await bot.submit(a,b,c,text);
        const saved = await bot.status(a,b,c);
        if (!saved.blocked && saved.event?.state === 'pending') await bot.drain(a,b);
        return {botId:a, workRef:b, eventId:c, ...(await bot.status(a,b,c))};
      } break;
      case 'reply': if (args.length === 4 && text !== undefined) {
        const accepted = await bot.answer(a,b,c,text);
        if (!('eventId' in accepted)) throw new Error('bot_input_wait_not_found');
        const saved = await bot.status(a,b,accepted.eventId);
        if (!saved.blocked && saved.event?.state === 'pending') await bot.drain(a,b);
        return {botId:a, workRef:b, eventId:accepted.eventId, ...(await bot.status(a,b,accepted.eventId))};
      } break;
      case 'install-share': if (args.length === 2 || args.length === 3) {
        const { bundle, archiveSha256, versionId } = await loadOrcaShare(a, b);
        return { ...(await bot.install(bundle, c)), botId: bundle.bot.id, format: bundle.format, archiveSha256,
          orcaVersionId: versionId, boundSkills: bundle.skillSnapshot?.names ?? [], dependencies: bundle.dependencies, needsReview: bundle.review };
      } break;
      case 'install': if (args.length === 2 || args.length === 3) {
        const bundle = await loadOrcaBundle(a, b);
        return { ...(await bot.install(bundle, c)), botId: bundle.bot.id, format: bundle.format, dependencies: bundle.dependencies, needsReview: bundle.review };
      } break;
      case 'send': if (args.length >= 4 && text !== undefined) {
        const receipt = await bot.submit(a, b, c, text, workerFlags(args.slice(4)));
        return { eventId: receipt.record.eventId, state: receipt.record.state, duplicate: receipt.duplicate };
      } break;
      case 'resume': if (args.length === 4 && text !== undefined) {
        const receipt = await bot.resume(a, b, c, text);
        return { eventId: receipt.record.eventId, state: receipt.record.state, duplicate: receipt.duplicate };
      } break;
      case 'set': if (args.length >= 3) return await bot.setLaunch(a, flagsOf(args.slice(1), ['--agent', '--model', '--effort'])); break;
      case 'answer': if (args.length === 4 && text !== undefined) return await bot.answer(a, b, c, text); break;
      case 'drain': if (args.length === 2) return { runs: await bot.drain(a, b) }; break;
      case 'status': if (args.length === 3) return await bot.status(a, b, c); break;
      case 'derive-readonly': if (args.length >= 3) return await bot.deriveReadOnly(a, b, args.slice(2)); break;
      case 'dispatch': if (args.length === 6) {
        const [parent, work, event, worker, taskKey, body] = args;
        return await bot.dispatchWorker(parent,work,event,worker,taskKey,body === '-' ? await readFile('/dev/stdin','utf8') : body);
      } break;
      case 'worker-status': if (args.length === 2) return await bot.workerStatus(a,b); break;
      case 'bind-route': if (args.length === 6 || args.length === 7) {
        const [id, source, account, channel, kind, skill, repository] = args;
        return await bot.bindRoute(id, { source, account, channel, kind, skill, ...(repository ? { evidence:{repository} } : {}) });
      } break;
      case 'ingest': if (args.length === 2) {
        return await bot.ingest(a, await readSourceFile(b));
      } break;
      case 'readiness': if (args.length === 1) return await bot.readiness(a); break;
      case 'bind-toolkit': if (args.length >= 5) {
        const choices = args.slice(4);
        const separator = choices.indexOf('--references');
        if (separator === choices.length - 1) throw new Error(usage);
        return await bot.bindToolkit(a, b, c, d, separator < 0 ? choices : choices.slice(0, separator),
          separator < 0 ? [] : choices.slice(separator + 1));
      } break;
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
