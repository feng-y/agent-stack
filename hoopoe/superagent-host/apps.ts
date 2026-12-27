/**
 * The applications beside Hoopoe's Tasks: Bots and Workflow. Their code is in `bot/` and `workflow/`; this file only
 * puts them together behind one private Unix socket. The Core authenticates the person and says who acts (`by`) and
 * which Runtimes this machine has (`runtimes`).
 */
import { closeSync, readFileSync } from 'node:fs';
import { mkdir, rm } from 'node:fs/promises';
import { createServer, type IncomingMessage } from 'node:http';
import { join, resolve } from 'node:path';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { BotDesk, fitInput, readPlan } from '@feng-y/bot';
import { chat, WORKFLOW_BOT, WORKFLOW_ROLE, WorkflowService } from '@feng-y/workflow';

const [workflowDir, botDir, socket] = process.argv.slice(2);
if (!workflowDir || !botDir || !socket) { console.error('usage: apps.ts WORKFLOW_DIR BOT_DIR SOCKET'); process.exit(2); }
process.umask(0o077);
const open = async (directory: string, file: string) => { await mkdir(resolve(directory), { recursive: true, mode: 0o700 }); return new SqliteDocumentStore(join(resolve(directory), file)); };
const workflowStore = await open(workflowDir, 'workflow.db'), botStore = await open(botDir, 'bot.sqlite');
const workflow = new WorkflowService(workflowStore, resolve(workflowDir)), bots = new BotDesk(botStore, resolve(botDir), { [WORKFLOW_BOT]: { name: 'Workflow Bot', role: WORKFLOW_ROLE, job: '把你的做法变成可以运行的流程', face: { c: 3, s: 2, e: 1, w: 4, r: 0 } } });

class NotFound extends Error { readonly status = 404; }
class Invalid extends Error { readonly status = 400; }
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
    switch (`${method} ${area}${id && '/:id'}${verb ? '/' + verb : ''}`) {
      case 'GET catalog': return workflow.catalog();
      case 'GET definitions': return workflow.definitions();
      case 'GET definitions/:id': return workflow.definition(id);
      case 'POST definitions': return workflow.save(b.definition, b.expect);
      case 'POST definitions/:id/publish': return workflow.publish(id, b.expect, by);
      case 'POST definitions/:id/default': return workflow.setDefault(id, b.version);
      case 'POST definitions/:id/remove': return workflow.remove(id, b.expect);
      case 'GET runs': return workflow.runs();
      case 'POST runs': return workflow.startRun(b, by);
      case 'GET runs/:id': return workflow.run(id);
      case 'POST runs/:id/decide': return workflow.decide(id, b.node, b.attempt, b.decision, by);
      case 'POST runs/:id/cancel': return workflow.cancel(id, by);
      case 'POST runs/:id/retry': return workflow.retry(id, by);
      case 'POST runs/:id/resolve': return workflow.resolve(id, b.node, b.took === true, b.evidence, b.outputs, by);
      case 'POST chat': {
        const runtime = bots.choose(runtimes, String(b.choice ?? ''), String(b.model ?? ''));
        return chat(workflow, (request, input, history) => bots.turn(WORKFLOW_BOT, request, fitInput(input, history), runtime, String(b.model ?? ''), { remember: b.runs === undefined }), b);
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
