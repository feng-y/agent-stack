#!/usr/bin/env node
import { mkdir, rm } from 'node:fs/promises';
import { createServer, type IncomingMessage } from 'node:http';
import { join, resolve } from 'node:path';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { Refused, WorkflowService } from './service.js';

/** The API is a private Unix socket. Its caller authenticates people and names them in `by`. */
const [directory, socket] = process.argv.slice(2);
if (!directory || !socket) { console.error('usage: agent-stack-workflow STATE_DIR SOCKET'); process.exit(2); }
const root = resolve(directory);
await mkdir(root, { recursive: true, mode: 0o700 });
const store = new SqliteDocumentStore(join(root, 'workflow.db')), service = new WorkflowService(store, root);

async function body(request: IncomingMessage): Promise<any> {
  const chunks: Buffer[] = []; let size = 0;
  for await (const chunk of request) { size += chunk.length; if (size > 256 * 1024) throw new Refused(400, '请求太大'); chunks.push(chunk); }
  try { const v = JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}'); if (v && typeof v === 'object' && !Array.isArray(v)) return v; } catch { /* below */ }
  throw new Refused(400, '请求不是 JSON 对象');
}
async function route(method: string, path: string[], b: any): Promise<unknown> {
  const [area, id, verb] = path, by = typeof b.by === 'string' && b.by ? b.by : 'unknown', at = method + ' ' + [area, id && ':id', verb].filter(Boolean).join('/');
  switch (at) {
    case 'GET catalog': return service.catalog();
    case 'POST compile': return service.compile(b.definition);
    case 'GET definitions': return service.definitions();
    case 'GET definitions/:id': return service.definition(id!);
    case 'POST definitions': return service.save(b.definition, b.expect);
    case 'POST definitions/:id/publish': return service.publish(id!, b.expect, by);
    case 'POST definitions/:id/default': return service.setDefault(id!, b.version);
    case 'GET runs': return service.runs();
    case 'POST runs': return service.startRun(b, by);
    case 'GET runs/:id': return service.run(id!);
    case 'POST runs/:id/decide': return service.decide(id!, b.node, b.attempt, b.decision, by);
    case 'POST runs/:id/cancel': return service.cancel(id!, by);
    case 'POST runs/:id/retry': return service.retry(id!, by);
    case 'POST runs/:id/resolve': return service.resolve(id!, b.node, b.took === true, b.evidence, b.outputs, by);
    default: throw new Refused(404, '没有这个接口');
  }
}
const server = createServer((request, response) => {
  void (async () => {
    const path = new URL(request.url ?? '/', 'http://workflow').pathname.split('/').filter(Boolean).map(decodeURIComponent);
    return route(request.method ?? '', path, request.method === 'POST' ? await body(request) : {});
  })().then(value => [200, value] as const, error => {
    if (error instanceof Refused) return [error.status, { error: error.message }] as const;
    console.error('workflow_request_failed', error);
    return [500, { error: '内部错误，结果未知，请重新读取' }] as const;
  }).then(([code, value]) => { response.writeHead(code, { 'content-type': 'application/json' }).end(JSON.stringify(value)); });
});
let ending = false;
async function end() { if (ending) return; ending = true; server.close(); await service.stop(); store.close(); await rm(socket!, { force: true }); process.exit(0); }
await rm(socket, { force: true });
process.umask(0o077);
server.listen(socket, () => { service.start(); console.log('ready'); });
// Lives exactly as long as its host. Runs are on disk and go on with the next start.
process.stdin.resume().on('end', () => void end()).on('error', () => void end());
process.on('SIGTERM', () => void end()); process.on('SIGINT', () => void end());
