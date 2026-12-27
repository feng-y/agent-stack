#!/usr/bin/env node
import { mkdir, mkdtemp, readFile, open, rm, writeFile } from 'node:fs/promises';
import { constants } from 'node:fs';
import { join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { tuiGuide, tuiProtocol } from './tui-guide.js';
import { SlackGitHubEvidence } from './triage-evidence.js';
import { BotHost, BotRuntimeRegistry, ClaudeBotRuntime, CodexBotRuntime, PiBotRuntime, codexCallerNeedsHost, loadOrcaBundle, loadOrcaShare, versionOf } from './index.js';
import { orcaFileMemory, prepareOrcaPackage, readOrcaPackage } from './orca-share.js';

const usage = 'usage: agent-stack-bot STATE_DIR guide | doctor | list | ask BOT WORK REQUEST TEXT | reply BOT WORK WAIT TEXT | inspect RECORD HOME | inspect-share ORCA_LINK | install-share ORCA_LINK ARCHIVE_SHA256 [PREVIOUS_VERSION] | install RECORD HOME [PREVIOUS_VERSION] | send BOT WORK EVENT TEXT | answer BOT WORK WAIT TEXT | drain BOT WORK | status BOT WORK EVENT | bind-skills BOT CHECKOUT COMMIT [REFERENCE_PATH ...] | bind-toolkit BOT NAME CHECKOUT COMMIT SKILL [SKILL ...] [--references PATH ...] | bind-mcp BOT ALIAS TOOL [TOOL ...] | derive-readonly SOURCE NEW_BOT SKILL [SKILL ...] | dispatch BOT WORK EVENT WORKER TASK_KEY TASK_TEXT | worker-status BOT DISPATCH_ID | bind-route BOT SOURCE ACCOUNT CHANNEL KIND SKILL [GITHUB_OWNER/REPO] | ingest BOT EVENT_FILE|- | memory BOT | remember BOT WORK EVENT TEXT | forget BOT NOTE | readiness BOT | pause BOT | enable BOT | export BOT';

const packageCommands = '\ndistill-preview BOT SOURCE_FILE… | preview-package BOT [--memory ID | --skill NAME]… | export-package BOT FILE VERSION_ID [--memory ID | --skill NAME]… | inspect-package FILE | install-package FILE ARCHIVE_SHA256 [PREVIOUS_VERSION]';

async function readBotFile(path: string, limit: number, error: string) {
  const fh = await open(path === '-' ? '/dev/stdin' : path,
    path === '-' ? constants.O_RDONLY : constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  try {
    if (path !== '-' && !(await fh.stat()).isFile()) throw new Error(error);
    const buf = Buffer.alloc(limit + 1);
    let offset = 0;
    while (offset < buf.length) {
      const r = await fh.read(buf, offset, buf.length - offset, null);
      if (!r.bytesRead) break;
      offset += r.bytesRead;
    }
    if (offset === buf.length) throw new Error(error);
    return buf.subarray(0, offset);
  } finally { await fh.close(); }
}

const packageFile = (path: string, sha?: string) => readBotFile(path, 8 * 1024 * 1024, 'invalid_bot_package_file')
  .then(archive => readOrcaPackage(archive, sha));

function packageSelection(args: string[]) {
  const selection = { memory: [] as string[], skills: [] as string[] };
  for (let i = 0; i < args.length; i += 2) {
    const option = args[i], value = args[i + 1];
    if (!value || (option !== '--memory' && option !== '--skill')) throw new Error(packageCommands.trim());
    selection[option === '--memory' ? 'memory' : 'skills'].push(value);
  }
  return selection;
}

async function main([directory, command, ...args]: string[]) {
  const [a, b, c, d] = args;
  if (!directory || !command) throw new Error(usage + packageCommands);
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
    return { bot: bundle.bot, purpose: bundle.purpose, shareId, versionId, archiveSha256, files: Object.keys(bundle.files),
      dependencies: bundle.dependencies, boundSkills: bundle.skillSnapshot?.names ?? [], needsReview: bundle.review };
  }
  if (command === 'inspect-package' && args.length === 1) {
    const { bundle, archiveSha256, versionId } = await packageFile(a);
    return { name: bundle.bot.name, purpose: bundle.purpose, soul: bundle.files['SOUL.md'], archiveSha256, versionId,
      memory: Object.entries(bundle.files).filter(([file]) => file.startsWith('memory/')),
      dependencies: bundle.dependencies, boundSkills: bundle.skillSnapshot?.names ?? [], needsReview: bundle.review };
  }
  const root = resolve(directory);
  await mkdir(root, { recursive: true, mode: 0o700 });
  const store = new SqliteDocumentStore(join(root, 'bot.sqlite'));
  const runtimes = (work: string) => new BotRuntimeRegistry({
    codex: new CodexBotRuntime(work, process.env.BOT_CODEX_BIN, process.env.BOT_MCP_CATALOG),
    claude: new ClaudeBotRuntime(work, process.env.BOT_CLAUDE_BIN),
    pi: new PiBotRuntime(work, process.env.BOT_PI_BIN),
  });
  const bot = new BotHost(store, runtimes(join(root, 'work')),
    new SlackGitHubEvidence(process.env.BOT_SLACK_READ_TOKEN,process.env.BOT_GITHUB_READ_TOKEN));
  let text = d;
  try {
    if (['send','answer','ask','reply','remember'].includes(command) && d === '-') {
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
      case 'install-package': if (args.length === 2 || args.length === 3) {
        const { bundle, archiveSha256, versionId } = await packageFile(a, b);
        return { ...(await bot.install(bundle, c)), botId: bundle.bot.id, format: bundle.format, archiveSha256, orcaVersionId: versionId };
      } break;
      case 'distill-preview': if (args.length >= 2) {
        const materials = [];
        let remaining = 128 * 1024;
        for (const file of args.slice(1)) {
          const bytes = await readBotFile(file, remaining, 'invalid_memory_material');
          remaining -= bytes.length;
          materials.push(new TextDecoder('utf-8', { fatal: true }).decode(bytes));
        }
        const temp = await mkdtemp(join(tmpdir(), 'bot-memory-preview-'));
        try { return await new BotHost(store, runtimes(temp)).previewMemory(a, materials); }
        finally { await rm(temp, { recursive: true, force: true }); }
      } break;
      case 'preview-package':
      case 'export-package': {
        const exporting = command === 'export-package';
        if (!a || (exporting && (!b || !c))) break;
        const selection = packageSelection(args.slice(exporting ? 3 : 1));
        const { archive, archiveSha256, preview } = prepareOrcaPackage(await bot.installed(a), await bot.notes(a), selection);
        if (!exporting) return preview;
        if (preview.versionId !== c) throw new Error('orca_package_review_changed');
        await writeFile(b, archive, { flag: 'wx', mode: 0o600 });
        return { packageId: preview.packageId, versionId: preview.versionId, packageDigest: preview.packageDigest,
          archiveSha256 };
      }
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
        const src = await readBotFile(b, 65_536, 'invalid_bot_source_event');
        return await bot.ingest(a, JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(src)) as unknown);
      } break;
      case 'memory': if (args.length === 1) return { notes: await bot.notes(a), files: orcaFileMemory((await bot.installed(a)).bundle) }; break;
      case 'remember': if (args.length === 4 && text !== undefined) return await bot.remember(a, b, c, text); break;
      case 'forget': if (args.length === 2) return await bot.forget(a, b); break;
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
    throw new Error(usage + packageCommands);
  } finally { store.close(); }
}

main(process.argv.slice(2)).then(result => console.log(JSON.stringify(result)), (error: unknown) => {
  console.error(error instanceof Error ? error.message : 'bot_error');
  process.exitCode = 1;
});
