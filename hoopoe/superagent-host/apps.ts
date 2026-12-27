/**
 * The applications beside Hoopoe's Tasks: Bots and Workflow. Their code is in `bot/` and `workflow/`; this file only
 * puts them together behind one private Unix socket. The Core authenticates the person and says who acts (`by`) and
 * which Runtimes this machine has (`runtimes`).
 */
import { closeSync, readFileSync } from 'node:fs';
import { access, mkdir, rm } from 'node:fs/promises';
import { createServer, type IncomingMessage } from 'node:http';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { BotDesk, fitInput, readPlan } from '@feng-y/bot';
import { chat, WORKFLOW_BOT, WORKFLOW_ROLE, WorkflowReceiptStore, WorkflowService, type WorkflowProtection, type WorkflowReceipt } from '@feng-y/workflow';
import { bridgeFor } from './bridge.ts';

const [workflowDir, botDir, socket] = process.argv.slice(2);
if (!workflowDir || !botDir || !socket) { console.error('usage: apps.ts WORKFLOW_DIR BOT_DIR SOCKET'); process.exit(2); }
process.umask(0o077);
const open = async (directory: string, file: string) => { await mkdir(resolve(directory), { recursive: true, mode: 0o700 }); return new SqliteDocumentStore(join(resolve(directory), file)); };
const workflowStore = await open(workflowDir, 'workflow.db'), botStore = await open(botDir, 'bot.sqlite');
const protectionFile = join(resolve(workflowDir), 'protection.mjs');
const hasProtection = await access(protectionFile).then(() => true, error => {
  if (error.code === 'ENOENT') return false;
  throw error;
});
const protection: WorkflowProtection | undefined = hasProtection ? (await import(pathToFileURL(protectionFile).href)).default : undefined;
if (hasProtection && (typeof protection?.protected !== 'function' || typeof protection.authorize !== 'function' || typeof protection.publish !== 'function'))
  throw new Error('workflow_protection_invalid');
class NotFound extends Error { readonly status = 404; }
class Invalid extends Error { readonly status = 400; }
class Conflict extends Error { readonly status = 409; }
type GoalCheck = { profile: string; todo: string; workRevision: number; criterion: string; profileId: string; reopened: number | null; bundleDigest: string };
const goalBridge = (profile: string) => bridgeFor(resolve(workflowDir, '..', profile));
const receipts = new WorkflowReceiptStore(workflowStore);
const workflow: WorkflowService = new WorkflowService(workflowStore, resolve(workflowDir), { protection, receipts: {
  status: id => receipts.status(id),
  async record(receipt: WorkflowReceipt) {
    if (receipt.runId === receipt.threadId) {
      const run = await workflow.run(receipt.runId);
      const goal = (run.correlation as { hoopoeGoal?: GoalCheck } | undefined)?.hoopoeGoal;
      if (goal) {
        const { code } = await goalBridge(goal.profile)({
          op: 'workflow_receipt', goal, receipt, workflow: run.workflow, inputs: run.inputs, bundleDigest: run.bundleDigest,
        });
        if (code !== 0) throw new Error('workflow_goal_receipt_pending');
      }
    }
    await receipts.record(receipt);
  },
} });
const bots = new BotDesk(botStore, resolve(botDir), { [WORKFLOW_BOT]: { name: 'Workflow Bot', role: WORKFLOW_ROLE, job: '把你的做法变成可以运行的流程', face: { c: 3, s: 2, e: 1, w: 4, r: 0 } } });

async function startWorkflow(b: Parameters<WorkflowService['startRun']>[0] & { goalCheck?: unknown }, by: string) {
  const correlation = b.correlation as { hoopoeGoal?: GoalCheck; workflowRoot?: string } | undefined;
  if (correlation && Object.hasOwn(correlation, 'hoopoeGoal')) throw new Invalid('请使用已确认的 Goal 检查点');
  if (b.goalCheck !== undefined) {
    const g = b.goalCheck as Partial<GoalCheck> | null;
    if (!g || typeof g.profile !== 'string' || !/^[a-z0-9][a-z0-9_-]{0,63}$/.test(g.profile) || typeof g.todo !== 'string' ||
        !Number.isSafeInteger(g.workRevision) || typeof g.criterion !== 'string' || b.mode !== 'real' || correlation !== undefined)
      throw new Invalid('需要指定 Goal、修订和检查点，并启动真实运行');
    const { profile, todo, workRevision, criterion } = g;
    const { code, reply } = await goalBridge(profile)({
      op: 'workflow_goal_check', goal: { profile, todo, workRevision, criterion }, workflow: b.workflow,
      inputs: b.inputs ?? {}, bundleDigest: b.bundleDigest,
    });
    if (code === 2) throw new Conflict(String(reply.message));
    if (code !== 0) throw new Error('workflow_goal_check_failed');
    return workflow.startRun({ ...b, correlation: { hoopoeGoal: reply } }, by);
  }
  if (correlation?.workflowRoot) {
    const root = await workflow.threadRun(correlation.workflowRoot, correlation.workflowRoot);
    const goal = (root.correlation as { hoopoeGoal?: GoalCheck } | undefined)?.hoopoeGoal;
    if (goal) return workflow.startRun({ ...b, correlation: { ...correlation, hoopoeGoal: goal } }, by);
  }
  return workflow.startRun(b, by);
}

async function body(request: IncomingMessage): Promise<any> {
  const chunks: Buffer[] = []; let size = 0;
  for await (const chunk of request) { size += chunk.length; if (size > 4 * 1024 * 1024) throw new Invalid('请求太大'); chunks.push(chunk); }
  try { const v = JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}'); if (v && typeof v === 'object' && !Array.isArray(v)) return v; } catch { /* below */ }
  throw new Invalid('请求不是 JSON 对象');
}

async function route(method: string, [app, ...path]: string[], b: any): Promise<unknown> {
  const by = typeof b.by === 'string' && b.by ? b.by : 'unknown', runtimes = Array.isArray(b.runtimes) ? b.runtimes : [];
  if (app === 'bots') {
    const [id = '', verb] = path;
    if (method === 'POST' && path.join('/') === 'chief/import') {
      try { return await readPlan(b.url); }
      catch (error) { throw new Invalid(error instanceof Error ? error.message : '无法读取方案'); }
    }
    if (method === 'POST') await bots.seen(runtimes, b.zone, b.channels);
    switch (`${method} ${id && ':id'}${verb ? '/' + verb : ''}`) {
      case 'GET ': return bots.list();
      case 'GET :id': return bots.read(id);
      case 'GET :id/talk': return bots.talk(id);
      case 'POST ': return bots.make(b);
      case 'POST :id': return bots.save(id, b);
      case 'POST :id/activate': return bots.activate(id, b);
      case 'POST :id/say': return bots.say(id, String(b.request), b.text);
      case 'POST :id/run': return bots.run(id, String(b.request), String(b.routine));
      case 'POST :id/card': return bots.card(id, String(b.entry), b.act, b.repo);
      case 'POST :id/task': return bots.task(id, String(b.entry), b.act, b.messages);
      case 'POST :id/settle': return bots.settle(id, String(b.entry), b.keep);
      case 'POST :id/remember': return bots.remember(id, String(b.request), String(b.text ?? ''), b.everyone === true);
      case 'POST :id/forget': return bots.forget(id, String(b.note));
      case 'POST :id/remove': return bots.remove(id);
      case 'GET :id/memory-history': return bots.memoryHistory(id);
      case 'POST :id/undo': return bots.undo(id, String(b.row));
    }
  }
  // Only the Core that owns Tasks asks these; it does not pass a page's request here.
  if (app === 'bot-tasks') switch (`${method} ${path.join('/')}`) {
    case 'GET ': return bots.taskRequests();
    case 'POST bot': return bots.given(b);
    case 'POST bots': return bots.givenAre(b.ids);
    case 'POST made': return bots.taskMade(String(b.request), b);
    case 'POST report': return bots.taskReport(String(b.thread), b);
  }
  if (app === 'workflow') {
    const [area = '', id = '', verb] = path;
    if (area === 'threads' && method === 'GET' && verb === 'chat' && path.length === 3) {
      await workflow.threadRun(id, id);
      return bots.threadMessages(WORKFLOW_BOT, id);
    }
    if (area === 'threads' && verb === 'runs' && path[3]) {
      const run = await workflow.threadRun(id, path[3]);
      return route(method, [app, 'runs', run.id, ...path.slice(4)], b);
    }
    switch (`${method} ${area}${id && '/:id'}${verb ? '/' + verb : ''}`) {
      case 'GET templates': return workflow.templates();
      case 'GET catalog': return workflow.catalog();
      case 'GET definitions': return workflow.definitions();
      case 'GET definitions/:id': return workflow.definition(id);
      case 'POST definitions': return workflow.save(b.definition, b.expect);
      case 'POST bundles/:id': return workflow.exportVersion(id, b.version);
      case 'POST import/:id': { if (id !== 'preview') throw new NotFound('没有这个接口'); return workflow.previewImport(b.bundle); }
      case 'POST import': return workflow.importBundle(b.bundle, b.digest, by);
      case 'POST definitions/:id/publish': return workflow.publish(id, b.expect, by);
      case 'POST definitions/:id/default': return workflow.setDefault(id, b.version);
      case 'POST definitions/:id/remove': return workflow.remove(id, b.expect);
      case 'GET runs': return workflow.runs();
      case 'POST runs': return startWorkflow(b, by);
      case 'GET runs/:id': return workflow.run(id);
      case 'POST runs/:id/decide': return workflow.decide(id, b.node, b.attempt, b.decision, by);
      case 'POST runs/:id/cancel': return workflow.cancel(id, by);
      case 'POST runs/:id/retry': return workflow.retry(id, by);
      case 'POST runs/:id/resolve': return workflow.resolve(id, b.node, b.took === true, b.evidence, b.outputs, by);
      case 'POST chat': {
        if (Object.hasOwn(b, 'runs')) throw new Invalid('请使用运行对话标识');
        const runtime = bots.choose(runtimes, String(b.choice ?? ''), String(b.model ?? ''));
        return chat(workflow, (request, input, history) => bots.turn(WORKFLOW_BOT, request, fitInput(input, history), runtime, String(b.model ?? ''), { thread: b.threadId }), { ...b, by });
      }
    }
  }
  throw new NotFound('没有这个接口');
}

const server = createServer((request, response) => {
  void (async () => {
    const path = new URL(request.url ?? '/', 'http://apps').pathname.split('/').filter(Boolean).map(decodeURIComponent);
    return route(request.method ?? '', path, request.method === 'POST' ? await body(request) : {});
  })().then(value => [200, value] as const, error => {
    if ([400, 404, 409, 503].includes(error?.status)) return [error.status as number, { error: error.message as string }] as const;
    console.error('apps_request_failed', error);
    return [500, { error: '内部错误，结果未知，请重新读取' }] as const;
  }).then(([code, value]) => { response.writeHead(code, { 'content-type': 'application/json' }).end(JSON.stringify(value)); });
});
let ending = false;
async function end() { if (ending) return; ending = true; server.close(); await bots.stop(); await workflow.stop(); workflowStore.close(); botStore.close(); await rm(socket!, { force: true }); process.exit(0); }
await rm(socket, { force: true });
// Schedules may be due before anyone opens the page.
if (process.env.HOOPOE_APPS_RUNTIME_FD) {
  const fd = Number(process.env.HOOPOE_APPS_RUNTIME_FD);
  delete process.env.HOOPOE_APPS_RUNTIME_FD;
  try { await bots.seen(JSON.parse(readFileSync(fd, 'utf8'))); }
  finally { closeSync(fd); }
}
server.listen(socket, () => { workflow.start(); void bots.start().catch(error => console.error('bots_start_failed', error)); console.log('ready'); });
// Lives exactly as long as the Core. Runs are on disk and go on with the next start.
process.stdin.resume().on('end', () => void end()).on('error', () => void end());
process.on('SIGTERM', () => void end()); process.on('SIGINT', () => void end());
