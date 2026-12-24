// Boots the real Rook Kanban API from a Rook checkout on a disposable rook_test_ MySQL database.
// Run from the Rook checkout: node --import tsx <this file> USER... ; prints one JSON ready line.
// Never points at Multica: the preload maps only the rook-chat script's fixed origin to this loopback server.
import { createServer, type Server } from 'node:http';
import { randomBytes } from 'node:crypto';
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const rook = process.cwd();
const load = (path: string) => import(pathToFileURL(join(rook, path)).href);
const { createTestPool } = await load('tests/mysql-fixture.ts');
const { ChatStore } = await load('src/chat/store.ts');
const { ConfigurationStore } = await load('src/configuration-store.ts');
const { Kanban } = await load('src/kanban.ts');
const { KanbanViews } = await load('src/kanban-views.ts');
const { createRookServer } = await load('src/server.ts');
const { CompanySso } = await load('src/sso.ts');
const { UserAdmission } = await load('src/user-admission.ts');

// A stand-in for the real server; the preload points the script at it, so nothing here names a company.
const multica = 'https://rook.example';
const users = process.argv.slice(2);
// The checkout's own rule for turning a username into an address.
const domain = /'(@[^']+)'/.exec(readFileSync(join(rook, 'src/sso.ts'), 'utf8'))![1]!;
const listen = (server: Server) => new Promise<string>(resolve => server.listen(0, '127.0.0.1', () => {
  const address = server.address();
  resolve('http://127.0.0.1:' + (address && typeof address === 'object' ? address.port : 0));
}));

const pool = await createTestPool();
// The fixture SSO accepts a session whose value is the username, like the Rook rook-chat-kanban test.
const verifier = createServer(async (request, response) => {
  let raw = '';
  for await (const chunk of request) raw += chunk.toString();
  const username = new URLSearchParams(raw).get('session_id');
  response.end(JSON.stringify({ code: username && users.includes(username) ? 0 : -101, username }));
});
const verifyOrigin = await listen(verifier);
const documents = new ConfigurationStore(pool, randomBytes(32).toString('base64'));
const admission = new UserAdmission(documents, new Set(), users.map(user => user + domain));
const views = new KanbanViews(documents, new ChatStore(pool));
const project = await views.createProject('Chief Time 隔离 ' + randomBytes(3).toString('hex'));
const kanban = new Kanban(pool, multica, undefined, undefined, false, views);
kanban.setCollaboration('1');
const outer = createServer();
const base = await listen(outer);
const sso = new CompanySso({ appOrigin: base, verifyOrigin, caller: 'rook', apiKey: 'fixture-key' });
const server = createRookServer(undefined, { sso, userAdmission: admission, kanban });
outer.on('request', (request, response) => server.emit('request', request, response));

// CHIEF_ROOK_FAULT=dns | lose-before:METHOD | lose-after:METHOD affects the first matching request of one script process.
const preload = join(mkdtempSync(join(tmpdir(), 'chief-rook-preload-')), 'preload.mjs');
writeFileSync(preload, `
process.env.ROOK_APP_ORIGIN = ${JSON.stringify(multica)};
const real = globalThis.fetch;
const fault = process.env.CHIEF_ROOK_FAULT || '';
let used = false;
globalThis.fetch = async (url, options = {}) => {
  const method = options.method ?? 'GET';
  if (fault === 'dns') throw new TypeError('fetch failed', { cause: { code: 'ENOTFOUND' } });
  const [when, lose] = fault.split(':');
  const drop = !used && lose === method;
  if (drop) used = true;
  if (drop && when === 'lose-before') throw new TypeError('fetch failed');
  if (options.headers?.Origin === ${JSON.stringify(multica)}) options.headers.Origin = ${JSON.stringify(base)};
  const response = await real(String(url).replace(${JSON.stringify(multica)}, ${JSON.stringify(base)}), options);
  if (drop) { await response.arrayBuffer(); throw new TypeError('fetch failed'); }
  return response;
};
`);
process.stdout.write(JSON.stringify({ base, preload, projectId: project.id }) + '\n');
process.on('SIGTERM', async () => { outer.close(); verifier.close(); await pool.end(); process.exit(0); });
