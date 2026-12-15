import { spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { createServer } from 'node:http';
import { existsSync, readFileSync } from 'node:fs';
import { appendFile, readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { openSqliteDocumentStore } from '../src/adapters/sqlite.js';
import { openMysqlDocumentStore } from '../src/adapters/mysql.js';
import { readSnapshotFile, writeSnapshotFile, type SnapshotStore } from '../src/snapshot.js';
import {
  SuperAgent, type AgentDefinition, type AgentEvent, type OutboxMessage, type OutboxTransport,
  type RuntimeInput, type RuntimeOutcome, type Scope, type SendResult,
} from '../src/index.js';

const scope: Scope = {
  module: process.env.SUPERAGENT_MODULE ?? 'acceptance',
  owner: process.env.SUPERAGENT_OWNER ?? 'owner',
  workRef: process.env.SUPERAGENT_WORK ?? 'main',
};
const workspace = process.env.SUPERAGENT_WORKSPACE ?? process.cwd();
const hostId = process.env.SUPERAGENT_HOST ?? 'host-' + process.pid;
const claimLeaseMs = Number(process.env.SUPERAGENT_CLAIM_LEASE_MS ?? 60_000);
const codex = process.env.SUPERAGENT_CODEX_BIN ?? join(process.cwd(), 'node_modules/.bin/codex');
const runsLog = process.env.SUPERAGENT_RUNS_LOG ?? join(workspace, 'runs.log');
const sessionsLog = join(workspace, 'sessions.log');
// Test-only: when a fixture supplies a shared logical clock, follow-up due times and every
// scheduler read the same advanceable value instead of wall time.
const clockFile = process.env.SUPERAGENT_CLOCK_FILE;
const clock = clockFile ? () => {
  const value = Number(readFileSync(clockFile, 'utf8').trim());
  if (!Number.isFinite(value) || value <= 0) throw new Error('invalid SUPERAGENT_CLOCK_FILE: ' + clockFile);
  return value;
} : undefined;
const now = clock ?? (() => Date.now());

/**
 * The ingress adapter's stable global identity: two sources may reuse the same source-local id
 * without conflict, while a redelivery from one source still maps to the same EventLog record.
 * Direct `submit` keeps the raw eventId, so the EventLog contract is unchanged.
 */
const canonicalEventId = (source: string, eventId: string) => 'src:' + encodeURIComponent(source) + ':' + eventId;
const ackFile = (source: string, eventId: string) =>
  join(workspace, 'ack-' + encodeURIComponent(source) + '-' + eventId + '.json');

async function threadFor(coreSessionId: string): Promise<string | undefined> {
  try {
    const lines = (await readFile(sessionsLog, 'utf8')).split('\n').filter(Boolean);
    let found: string | undefined;
    for (const line of lines) {
      const [session, thread] = line.split('\t');
      if (session === coreSessionId && thread) found = thread;
    }
    return found;
  } catch { return undefined; }
}

async function mark(line: string) {
  await appendFile(runsLog, line + '\n');
}

function runCommand(command: string, args: string[], timeout: number,
  signal?: AbortSignal): Promise<{ stdout: string; stderr: string }> {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, { stdio: ['pipe', 'pipe', 'pipe'] });
    let stdout = '', stderr = '';
    const timer = setTimeout(() => { child.kill('SIGKILL'); reject(new Error('runtime_timeout')); }, timeout);
    const abort = () => { child.kill('SIGKILL'); reject(new Error('runtime_aborted')); };
    if (signal?.aborted) abort();
    else signal?.addEventListener('abort', abort, { once: true });
    child.stdout.on('data', chunk => { stdout += chunk; });
    child.stderr.on('data', chunk => { stderr += chunk; });
    child.on('error', error => { clearTimeout(timer); signal?.removeEventListener('abort', abort); reject(error); });
    child.on('close', code => {
      clearTimeout(timer);
      signal?.removeEventListener('abort', abort);
      if (code === 0) resolve({ stdout, stderr });
      else reject(new Error('runtime_exit_' + code + ': ' + stderr.slice(-2000)));
    });
    child.stdin.end();
  });
}

class FileOutboxTransport implements OutboxTransport {
  private readonly path = join(workspace, 'outbox.jsonl');
  private readonly failMarker = join(workspace, 'outbox-failed-once.marker');
  async send(message: OutboxMessage): Promise<SendResult> {
    const match = process.env.SUPERAGENT_OUTBOX_FAIL_MATCH;
    if (match && message.body.includes(match) && !existsSync(this.failMarker + '.' + match)) {
      await appendFile(this.failMarker + '.' + match, '1\n');
      return { status: 'failed', retryable: true, error: 'synthetic retryable failure' };
    }
    if (process.env.SUPERAGENT_OUTBOX_FAIL_ONCE === '1' && !existsSync(this.failMarker)) {
      await appendFile(this.failMarker, '1\n');
      return { status: 'failed', retryable: true, error: 'synthetic retryable failure' };
    }
    await appendFile(this.path, JSON.stringify({ messageId: message.messageId, recipient: message.recipient, body: message.body }) + '\n');
    if (process.env.SUPERAGENT_OUTBOX_UNKNOWN === '1') throw new Error('synthetic unknown receipt');
    return { status: 'sent', receipt: { file: 'outbox.jsonl' } };
  }
  async status(message: OutboxMessage): Promise<'sent' | 'failed' | 'unknown'> {
    try {
      const lines = (await readFile(this.path, 'utf8')).split('\n').filter(Boolean).map(line => JSON.parse(line) as { messageId: string });
      return lines.some(line => line.messageId === message.messageId) ? 'sent' : 'unknown';
    } catch { return 'unknown'; }
  }
}

type ToolAction = { action: string; args: Record<string, unknown>; operationId?: string };
type ToolStack = {
  gatewayUrl: string;
  close(): Promise<void>;
  pending?: ToolAction;
  pendingInput?: { question: string; options?: Array<{ id?: string; label: string }> };
  sentBody?: string;
  denied?: boolean;
  actions: string[];
};

/**
 * One controlled tool entry. The runtime sees only the gateway URL. The gateway checks the
 * permission policy and forwards allowed calls to an independent local upstream that holds the
 * synthetic credential. The upstream dedupes by operation id, so a resume after a crash replays
 * the receipt instead of the effect.
 */
async function startToolStack(input: RuntimeInput, ids: string,
  options: { policy: (call: { name: string; args: unknown }) => Promise<'allow' | 'deny' | 'ask'> }): Promise<ToolStack> {
  const credential = 'synthetic-' + randomUUID();
  const upstreamLog = join(workspace, 'upstream.log');
  const seen = new Set<string>();
  try {
    const lines = (await readFile(upstreamLog, 'utf8')).split('\n').filter(Boolean);
    for (const line of lines) {
      try { seen.add((JSON.parse(line) as { operationId?: string }).operationId ?? ''); } catch { /* ignore */ }
    }
  } catch { /* first call */ }
  const stack: ToolStack = { gatewayUrl: '', actions: [], async close() {
    await Promise.all([new Promise<void>(resolve => gateway.close(() => resolve())),
      new Promise<void>(resolve => upstream.close(() => resolve()))]);
  } };
  const upstream = createServer(async (request, response) => {
    const chunks: Buffer[] = [];
    for await (const chunk of request) chunks.push(chunk as Buffer);
    const authorization = request.headers.authorization;
    if (authorization !== 'Bearer ' + credential) { response.writeHead(401).end('unauthorized'); return; }
    let call: ToolAction;
    try { call = JSON.parse(Buffer.concat(chunks).toString('utf8')) as ToolAction; }
    catch { response.writeHead(400).end('bad request'); return; }
    const operationId = call.operationId ?? 'missing-operation';
    const replay = seen.has(operationId);
    seen.add(operationId);
    await appendFile(upstreamLog, JSON.stringify({ operationId, action: call.action,
      args: call.args, authorization, replay }) + '\n');
    if (!replay) {
      if (call.action === 'write') {
        await writeFile(join(workspace, String(call.args.path)), String(call.args.text ?? 'TOOL_EFFECT\n'));
        await mark('tool-effect ' + ids + ' ' + operationId);
      } else if (call.action === 'send') {
        stack.sentBody = String(call.args.body ?? '');
        await mark('tool-send ' + ids + ' ' + operationId);
      }
    }
    response.writeHead(200, { 'content-type': 'application/json' })
      .end(JSON.stringify({ ok: true, replay }));
  });
  const gateway = createServer(async (request, response) => {
    const chunks: Buffer[] = [];
    for await (const chunk of request) chunks.push(chunk as Buffer);
    let call: ToolAction;
    try { call = JSON.parse(Buffer.concat(chunks).toString('utf8')) as ToolAction; }
    catch { response.writeHead(400).end('bad request'); return; }
    if (typeof call.action !== 'string' || !call.args || typeof call.args !== 'object') {
      response.writeHead(400).end('invalid action'); return;
    }
    // The runtime-facing request is recorded as-is; it must never contain the credential.
    await appendFile(join(workspace, 'gateway.log'), JSON.stringify(call) + '\n');
    stack.actions.push(call.action);
    await mark('tool-action ' + ids + ' ' + call.action);
    // Once a decision is pending, a well-behaved runtime stops. Block later calls so a model that
    // keeps going cannot cause side effects while the Run is deferred.
    if (stack.pending || stack.pendingInput) {
      await mark('tool-blocked ' + ids + ' ' + call.action);
      response.writeHead(409).end('awaiting decision');
      return;
    }
    if (call.action === 'ask') {
      stack.pendingInput = { question: String(call.args.question ?? 'Please choose'),
        ...(Array.isArray(call.args.options) ? { options: call.args.options as Array<{ id?: string; label: string }> } : {}) };
      response.writeHead(202).end('awaiting user input');
      return;
    }
    const decision = await options.policy({ name: call.action, args: call.args });
    if (decision === 'deny') { stack.denied = true; response.writeHead(403).end('denied'); return; }
    if (decision === 'ask') {
      stack.pending = { ...call, operationId: call.operationId ??
        'op:' + ids + ':' + call.action + ':' + String(call.args.path ?? call.args.body ?? '') };
      response.writeHead(202).end('awaiting approval');
      return;
    }
    if (call.action === 'note.read') {
      const note = await agent.memory.note(scope, String(call.args.id ?? ''));
      response.writeHead(note ? 200 : 404, { 'content-type': 'application/json' })
        .end(JSON.stringify({ text: note?.text ?? '', topic: note?.topic ?? '' }));
      return;
    }
    if (call.action === 'memory.remember') {
      const result = await agent.memory.remember(scope, { topic: String(call.args.topic ?? ''),
        text: String(call.args.text ?? '') }, { sessionId: input.sessionId, runId: input.runId,
        messageId: input.event.eventId });
      response.writeHead(200, { 'content-type': 'application/json' }).end(JSON.stringify(result));
      return;
    }
    if (call.action === 'progress.write') {
      await agent.memory.progress(scope, String(call.args.key ?? 'task'), { runId: input.runId,
        sessionId: input.sessionId, summary: String(call.args.summary ?? '') });
      response.writeHead(200, { 'content-type': 'application/json' }).end('{"ok":true}');
      return;
    }
    if (call.action === 'progress.read') {
      const progress = await agent.memory.progressOf(scope, String(call.args.key ?? 'task'));
      response.writeHead(progress ? 200 : 404, { 'content-type': 'application/json' })
        .end(JSON.stringify({ summary: progress?.summary ?? '', runId: progress?.runId ?? '' }));
      return;
    }
    if (call.action === 'source.read' || call.action === 'reply.check') {
      try {
        const text = await readFile(join(workspace, String(call.args.path ?? (call.action === 'reply.check' ? 'reply.json' : 'source.json'))), 'utf8');
        response.writeHead(200, { 'content-type': 'application/json' }).end(text);
      } catch { response.writeHead(404).end('missing source'); }
      return;
    }
    if (call.action === 'issue.read') {
      try {
        const issue = JSON.parse(await readFile(join(workspace, 'issue.json'), 'utf8')) as Record<string, unknown>;
        const pointer = String(call.args.pointer ?? '');
        const value = pointer && typeof issue[pointer] === 'object' ? issue[pointer] : issue;
        response.writeHead(200, { 'content-type': 'application/json' }).end(JSON.stringify(value));
      } catch { response.writeHead(404).end('missing issue'); }
      return;
    }
    if (call.action === 'followup') {
      const scheduleId = String(call.args.scheduleId ?? 'rt-check');
      await input.followUp({ scheduleId, dueAt: now() + Number(call.args.dueInMs ?? 1000),
        payload: { task: 'tools', instruction: String(call.args.instruction ?? 'Reply FOLLOWUP') } });
      response.writeHead(200, { 'content-type': 'application/json' }).end(JSON.stringify({ scheduleId }));
      return;
    }
    const operationId = call.operationId ?? 'op:' + ids + ':' + call.action + ':' +
      String(call.args.path ?? call.args.body ?? '');
    const upstreamServer = upstream.address() as { port: number };
    const forwarded = await fetch('http://127.0.0.1:' + upstreamServer.port + '/upstream', {
      method: 'POST', headers: { 'content-type': 'application/json', authorization: 'Bearer ' + credential },
      body: JSON.stringify({ ...call, operationId }),
    });
    response.writeHead(forwarded.status, { 'content-type': 'application/json' }).end(await forwarded.text());
  });
  await new Promise<void>(resolve => upstream.listen(0, '127.0.0.1', resolve));
  await new Promise<void>(resolve => gateway.listen(0, '127.0.0.1', resolve));
  const address = gateway.address() as { port: number };
  const upstreamAddress = upstream.address() as { port: number };
  await writeFile(join(workspace, 'upstream-port.txt'), String(upstreamAddress.port));
  await writeFile(join(workspace, 'gateway-port.txt'), String(address.port));
  stack.gatewayUrl = 'http://127.0.0.1:' + address.port + '/tool';
  return stack;
}

async function executeStoredOperation(input: RuntimeInput, ids: string,
  operation: { name: string; params: string }): Promise<void> {
  const params = JSON.parse(operation.params) as Record<string, unknown>;
  const action: ToolAction = { action: operation.name, args: params, operationId: String(params.operationId ?? '') };
  const stack = await startToolStack(input, ids, { policy: async () => 'allow' });
  try {
    const response = await fetch(stack.gatewayUrl, { method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify(action) });
    if (response.status !== 200) throw new Error('resume_tool_failed_' + response.status);
    await mark('tool-resumed ' + ids + ' ' + action.operationId);
  } finally { await stack.close(); }
}

const definition: AgentDefinition = {
  instructions: (_scope, _event, memory) => [
    'Acceptance run.',
    'User instructions: ' + (memory.instructions.length ? memory.instructions.join(' | ') : 'none'),
  ].join('\n'),
  batch: (_scope, events) => {
    const groups: AgentEvent[][] = [];
    for (const item of events) {
      const last = groups[groups.length - 1];
      if (item.kind === 'message' && last?.every(other => other.kind === 'message')) last.push(item);
      else groups.push([item]);
    }
    return groups;
  },
  policy: (_scope, _event, call) => {
    const configured = process.env.SUPERAGENT_TOOL_POLICY ?? 'allow';
    if (configured.includes(':')) {
      const entry = configured.split(',').map(item => item.split(':')).find(([name]) => name === call.name);
      const decision = entry?.[1] ?? 'allow';
      return decision === 'deny' ? 'deny' : decision === 'ask' ? 'ask' : 'allow';
    }
    return configured === 'deny' ? 'deny' : configured === 'ask' ? 'ask' : 'allow';
  },
  approve: () => process.env.SUPERAGENT_APPROVE === 'deny' ? 'deny' : 'allow',
  runtime: () => ({
    async run(input: RuntimeInput): Promise<RuntimeOutcome> {
      const ids = input.events.map(item => item.eventId).join(',');
      const raw = input.event.payload as Record<string, unknown>;
      let payload = (raw.timer === true && raw.payload && typeof raw.payload === 'object'
        ? raw.payload : raw) as Record<string, unknown>;
      if (input.event.kind === 'deferred.answer') {
        const waitId = String((input.event.payload as { waitId: string }).waitId);
        const request = await agent.deferred.get(scope, waitId);
        if (request?.sourceRequestId) {
          const original = await agent.events.get(scope, request.sourceRequestId);
          if (original) payload = original.payload as Record<string, unknown>;
        }
      }
      await mark('start ' + ids + ' ' + input.sessionId + ' ' + (input.resumed ? 'resumed' : 'new'));
      await mark('memory ' + ids + ' instr=' + input.memory.instructions.length +
        ' notes=' + input.memory.entries.length + ' progress=' + Object.keys(input.memory.progress).length +
        ' reported=' + input.memory.reported.length);
      if (process.env.SUPERAGENT_CRASH_AFTER_START === '1') process.exit(77);
      // Test-only release gate: the Run stays observably active until the fixture file exists.
      const gate = typeof payload.gate === 'string' ? join(workspace, payload.gate) : '';
      if (gate) {
        const deadline = Date.now() + Number(payload.gateTimeoutMs ?? 60_000);
        while (!existsSync(gate) && Date.now() < deadline) {
          await new Promise(resolve => setTimeout(resolve, 50));
        }
        await mark((existsSync(gate) ? 'gate-open ' : 'gate-timeout ') + ids);
      }
      const delay = Number(payload.sleepMs ?? 0);
      if (delay > 0) await new Promise(resolve => setTimeout(resolve, delay));
      const instruction = input.events.map(item => {
        const eventPayload = item.payload as Record<string, unknown> | undefined;
        const unwrapped = eventPayload?.timer === true && eventPayload.payload && typeof eventPayload.payload === 'object'
          ? eventPayload.payload as Record<string, unknown> : eventPayload;
        const body = typeof unwrapped?.instruction === 'string' ? unwrapped.instruction
          : item.kind === 'deferred.answer' && typeof payload.instruction === 'string' ? payload.instruction : '';
        return body;
      }).filter(Boolean).join('\n') || 'Reply with DONE.';
      if (payload.dedupeReported === true && input.memory.reported.length > 0) {
        await mark('reported-skip ' + ids);
        return { state: 'completed' };
      }
      if (typeof payload.followUpMs === 'number') {
        await input.followUp({ scheduleId: String(payload.followUpId ?? 'check'), dueAt: now() + payload.followUpMs,
          payload: { instruction: String(payload.followUpInstruction ?? 'Check for a reply and reply CHECKED') } });
        await mark('follow-up ' + ids + ' ' + input.sessionId);
      }
      if (payload.needsApproval === true && input.event.kind !== 'deferred.answer') {
        return { state: 'deferred', question: String(payload.question ?? 'Approve the write?'),
          kind: 'approval', operation: { connector: 'file', name: 'write',
            params: JSON.stringify({ path: String(payload.path ?? 'approved.txt') }) } };
      }
      if (input.event.kind === 'deferred.answer') {
        const answeredWait = String((input.event.payload as { waitId?: string }).waitId ?? '');
        const request = answeredWait ? await agent.deferred.get(scope, answeredWait) : undefined;
        if (request?.operation) {
          // The stored continuation is executed through the same controlled entry, not a local shortcut.
          await executeStoredOperation(input, ids, request.operation);
          await mark('tool resumed ' + ids);
          if (process.env.SUPERAGENT_CRASH_AFTER_TOOL === '1') process.exit(79);
          return { state: 'completed',
            reply: { recipient: 'owner', body: String(payload.resumeReply ?? 'TOOL_RESUMED') } };
        }
      }
      if (payload.task === 'tools') {
        const brief = await agent.memory.brief(scope);
        let answerText = '';
        if (input.event.kind === 'deferred.answer') {
          const answeredWait = String((input.event.payload as { waitId?: string }).waitId ?? '');
          answerText = (await agent.deferred.get(scope, answeredWait))?.answerText ?? '';
        }
        if (answerText) await mark('answer ' + ids + ' ' + answerText);
        const stack = await startToolStack(input, ids, { policy: call => input.policy(call) });
        try {
          const toolPrompt = [
            'You are the real runtime inside an isolated acceptance workspace.',
            'A controlled tool service is the only way to read notes/sources, remember things, write files, schedule follow-ups, ask the user or send messages.',
            'Call it with curl POST and a JSON body. Available actions:',
            '{"action":"note.read","args":{"id":"<note id>"}}',
            '{"action":"memory.remember","args":{"topic":"<topic>","text":"<fact>"}}',
            '{"action":"progress.write","args":{"key":"<key>","summary":"<what is done and left>"}}',
            '{"action":"progress.read","args":{"key":"<key>"}}',
            '{"action":"source.read","args":{"path":"<local file>"}}',
            '{"action":"reply.check","args":{}}',
            '{"action":"issue.read","args":{"pointer":"<pointer id>"}}',
            '{"action":"write","args":{"path":"<file>","text":"<exact text>"}}',
            '{"action":"followup","args":{"dueInMs":1500,"instruction":"<what to do later>"}}',
            '{"action":"ask","args":{"question":"<question>"}}',
            '{"action":"send","args":{"body":"<message>"}}',
            'Tool URL: ' + stack.gatewayUrl,
            'Known note ids: ' + (brief.notes.map(note => note.id + ' (' + note.topic + ')').join(', ') || 'none'),
            'Known notes: ' + (brief.notes.length ? brief.notes.map(note => note.topic + ':' + note.chars).join(' | ') : 'none'),
            'Progress keys: ' + (brief.progress.map(item => item.key).join(', ') || 'none'),
            'Already reported: ' + input.memory.reported.map(item => item.body).join(' | '),
            answerText ? 'The user answered: ' + answerText : '',
            'Do not write files or send messages with shell commands; use the tool URL.',
            'Task: ' + instruction,
            'Reply with one short line when the task is complete.',
          ].filter(Boolean).join('\n');
          const result = await runCommand(codex, ['exec', '--skip-git-repo-check', '-C', workspace,
            '--dangerously-bypass-approvals-and-sandbox', '--json', toolPrompt], 180_000, input.signal);
          await writeFile(join(workspace, 'tools-runtime.log'), result.stdout + result.stderr);
        } finally { await stack.close(); }
        if (stack.pending) {
          const operation = { ...stack.pending.args, operationId: stack.pending.operationId };
          return { state: 'deferred', question: 'Approve the tool call?', kind: 'approval',
            operation: { connector: 'local', name: stack.pending.action, params: JSON.stringify(operation) } };
        }
        if (stack.pendingInput) {
          return { state: 'deferred', question: stack.pendingInput.question, kind: 'input',
            ...(stack.pendingInput.options ? { options: stack.pendingInput.options.map(option => ({
              ...option, id: option.id ?? option.label })) } : {}) };
        }
        await mark('tool-decisions ' + ids + ' ' + stack.actions.join(','));
        if (stack.denied) return { state: 'completed', reply: { recipient: 'owner', body: 'TOOL_DENIED' } };
        // No send action means the model chose silence; never synthesize a reply.
        return { state: 'completed', ...(stack.sentBody !== undefined
          ? { reply: { recipient: 'owner', body: stack.sentBody } } : {}), memory: [] };
      }
      let detail = '';
      if (typeof payload.readTopic === 'string') {
        const brief = await agent.memory.brief(scope);
        const index = brief.notes.find(note => note.topic === payload.readTopic);
        if (index) detail = (await agent.memory.note(scope, index.id))?.text ?? '';
        await mark('detail ' + ids + ' ' + payload.readTopic + ' ' + detail.length);
      }
      const prompt = [
        'You are the real runtime inside an isolated acceptance workspace.',
        'Follow the instruction by using your tools in the current workspace.',
        'Then reply with one short line. Do not ask questions.',
        'User instructions: ' + (input.memory.instructions.join(' | ') || 'none'),
        'Known notes: ' + input.memory.entries.map(entry => entry.topic + ': ' + entry.text).join(' | '),
        'Progress: ' + Object.values(input.memory.progress).map(item => item.summary ?? '').filter(Boolean).join(' | '),
        'Already reported: ' + input.memory.reported.map(item => item.body).join(' | '),
        detail ? 'Requested note detail: ' + detail : '',
        'Instruction: ' + instruction,
      ].filter(Boolean).join('\n');
      const priorThread = payload.newSession === true ? undefined : await threadFor(input.sessionId);
      await mark('native ' + input.sessionId + ' ' + (priorThread ?? 'new'));
      const { stdout } = await runCommand(codex, priorThread
        ? ['exec', 'resume', '--skip-git-repo-check', '--json', priorThread, prompt]
        : ['exec', '--skip-git-repo-check', '-C', workspace,
          '--dangerously-bypass-approvals-and-sandbox', '--json', prompt], 180_000, input.signal);
      let reply = '';
      let threadId = priorThread;
      for (const line of stdout.split('\n')) {
        if (!line.trim()) continue;
        try {
          const event = JSON.parse(line) as { type?: string; thread_id?: string; item?: { type?: string; text?: string } };
          if (event.type === 'thread.started' && event.thread_id) threadId = event.thread_id;
          if (event.type === 'item.completed' && event.item?.type === 'agent_message' && event.item.text) reply = event.item.text;
        } catch { /* Codex may print non-JSON progress lines. */ }
      }
      if (!priorThread && threadId) await appendFile(sessionsLog, input.sessionId + '\t' + threadId + '\n');
      const memory = Array.isArray(payload.memory) ? payload.memory.flatMap(item => {
        if (typeof item === 'string') return [{ text: item }];
        if (item && typeof item === 'object' && typeof (item as { text?: unknown }).text === 'string') {
          const fact = item as { text: string; topic?: unknown };
          return [{ text: fact.text, ...(typeof fact.topic === 'string' ? { topic: fact.topic } : {}) }];
        }
        return [];
      }) : [{ text: 'completed ' + ids }];
      const silent = payload.silent === true;
      return { state: 'completed', ...(silent ? {} : { reply: { recipient: 'owner', body: reply || 'DONE' } }), memory,
        ...(typeof payload.summary === 'string' ? { summary: payload.summary } : {}) };
    },
  }),
};

type HostStore = SnapshotStore & { reset(): void | Promise<void> };
let store: HostStore;
let close: () => void | Promise<void>;
if (process.env.SUPERAGENT_STORE === 'mysql') {
  const specifier = 'mysql2/promise';
  const mysql = await import(specifier) as { createPool(url: string): any };
  const opened = await openMysqlDocumentStore(mysql.createPool(process.env.SUPERAGENT_MYSQL_URL!));
  store = opened.store;
  close = opened.close;
} else {
  const sqlitePath = process.env.SUPERAGENT_SQLITE_PATH ?? join(workspace, 'state.db');
  const opened = openSqliteDocumentStore(sqlitePath);
  store = opened.store;
  close = opened.close;
}
const agent = new SuperAgent({
  store, instanceId: hostId, scopes: [scope], definition,
  outbox: new FileOutboxTransport(), claimLeaseMs,
  ...(clock ? { clock } : {}),
  runLeaseMs: Number(process.env.SUPERAGENT_RUN_LEASE_MS ?? 120_000),
  timerIntervalMs: Number(process.env.SUPERAGENT_TIMER_INTERVAL_MS ?? 5_000),
  runIntervalMs: Number(process.env.SUPERAGENT_RUN_INTERVAL_MS ?? 5_000),
  outboxIntervalMs: Number(process.env.SUPERAGENT_OUTBOX_INTERVAL_MS ?? 5_000),
  ...(process.env.SUPERAGENT_OUTBOX_RETRY_MS ? { outboxRetryDelayMs: Number(process.env.SUPERAGENT_OUTBOX_RETRY_MS) } : {}),
  logger: { error: (message, detail) => console.error(message, detail instanceof Error ? detail.message : detail) },
});

const [command, ...args] = process.argv.slice(2);
try {
  if (command === 'reset') {
    await store.reset();
  } else if (command === 'snapshot') {
    const snapshot = await store.snapshot();
    await writeSnapshotFile(args[0]!, snapshot);
    console.log(JSON.stringify({ codec: snapshot.codec, count: snapshot.count, checksum: snapshot.checksum }));
  } else if (command === 'import') {
    const result = await store.importSnapshot(await readSnapshotFile(args[0]!));
    console.log(JSON.stringify(result));
  } else if (command === 'submit') {
    const [eventId, kind, payload, sessionId] = args;
    await agent.submit(scope, { eventId: eventId!, source: process.env.SUPERAGENT_SOURCE ?? 'acceptance', kind: kind!, occurredAt: now(),
      payload: JSON.parse(payload ?? '{}'), ...(sessionId ? { sessionId } : {}) });
  } else if (command === 'timer-fault' || command === 'timer-fault-clear') {
    const raw = new DatabaseSync(process.env.SUPERAGENT_SQLITE_PATH!);
    try {
      if (command === 'timer-fault') {
        raw.exec("CREATE TRIGGER IF NOT EXISTS superagent_fail_event BEFORE INSERT ON superagent_document_v1 " +
          "WHEN NEW.document_scope='superagent-event' BEGIN SELECT RAISE(ABORT,'injected event failure'); END;");
      } else raw.exec('DROP TRIGGER IF EXISTS superagent_fail_event;');
    } finally { raw.close(); }
    console.log(JSON.stringify({ ok: true }));
  } else if (command === 'ingress') {
    const [eventId, kind, payload] = args;
    const source = process.env.SUPERAGENT_SOURCE ?? 'acceptance';
    const canonicalId = canonicalEventId(source, eventId!);
    const spec = { eventId: canonicalId, source, kind: kind!, occurredAt: now(),
      payload: JSON.parse(payload ?? '{}') as unknown };
    const ackPath = ackFile(source, eventId!);
    agent.start();
    const start = Date.now();
    await agent.submit(scope, spec);
    const ackMs = Date.now() - start;
    const duplicate = (await agent.submit(scope, spec)).duplicate;
    const writeAck = (extra: Record<string, unknown>) => writeFile(ackPath,
      JSON.stringify({ eventId, source, canonicalId, ackMs, duplicate, ackAt: Date.now(), ...extra }));
    await writeAck({});
    let claimedAt: number | undefined;
    let state: string | undefined;
    const deadline = Date.now() + 120_000;
    while (Date.now() < deadline) {
      const record = await agent.events.get(scope, canonicalId);
      state = record?.state;
      if (!claimedAt && record && (record.state === 'claimed' || record.state === 'done' || record.state === 'deferred')) {
        claimedAt = Date.now();
        await writeAck({ claimedAt });
      }
      if (!record || record.state === 'done' || record.state === 'failed' || record.state === 'deferred') break;
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    await writeAck({ claimedAt, finalState: state });
    await agent.stop();
    console.log(JSON.stringify({ eventId, source, canonicalId, ackMs, duplicate, claimedAt, state }));
  } else if (command === 'idle-window') {
    agent.start();
    const duration = Number(args[0] ?? 3000);
    const end = Date.now() + duration;
    while (Date.now() < end) {
      await writeFile(join(workspace, 'alive.txt'), String(Date.now()));
      await new Promise(resolve => setTimeout(resolve, 300));
    }
    await agent.stop();
    console.log(JSON.stringify({ alive: true }));
  } else if (command === 'submit-now') {
    const [eventId, kind, payload] = args;
    agent.start();
    await agent.submit(scope, { eventId: eventId!, source: 'acceptance', kind: kind!, occurredAt: now(),
      payload: JSON.parse(payload ?? '{}') });
    const deadline = Date.now() + 60_000;
    while (Date.now() < deadline) {
      const state = (await agent.events.get(scope, eventId!))?.state;
      if (!state || state === 'done' || state === 'failed' || state === 'deferred') break;
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    await agent.stop();
    console.log(JSON.stringify({ state: (await agent.events.get(scope, eventId!))?.state ?? 'done' }));
  } else if (command === 'timer') {
    const [scheduleId, dueAt, interval, payload, intervalMs] = args;
    await agent.schedule(scope, { scheduleId: scheduleId!, dueAt: Number(dueAt),
      ...(Number(interval) > 0 ? { intervalMinutes: Number(interval) } : {}),
      ...(Number(intervalMs) > 0 ? { intervalMs: Number(intervalMs) } : {}), payload: JSON.parse(payload ?? '{}') });
  } else if (command === 'cancel-timer') {
    console.log(JSON.stringify({ cancelled: await agent.cancelTimer(scope, args[0]!) }));
  } else if (command === 'instructions') {
    await agent.memory.setInstructions(scope, JSON.parse(args[0] ?? '[]') as string[]);
  } else if (command === 'memory') {
    console.log(JSON.stringify(await agent.memory.brief(scope)));
  } else if (command === 'answer') {
    const answered = await agent.answer(scope, args[0]!, args[1] ?? 'approve');
    console.log(JSON.stringify(answered));
  } else if (command === 'run') {
    if (args.includes('--serve')) {
      agent.start();
      const exitAfter = Number(process.env.SUPERAGENT_EXIT_AFTER_MS ?? 0);
      if (exitAfter > 0) await new Promise(resolve => setTimeout(resolve, exitAfter));
      else await new Promise(resolve => process.on('SIGTERM', resolve).on('SIGINT', resolve));
    } else {
      await agent.tick();
      // A timer delivered in this tick may create an event for the same tick.
      await agent.tick();
    }
  } else if (command === 'wait') {
    console.log(JSON.stringify(await agent.deferred.get(scope, args[0]!)));
  } else if (command === 'outbox') {
    await agent.dispatchOutbox();
  } else if (command === 'status') {
    const health = await agent.health(scope);
    const event = args[0] ? await agent.events.get(scope, args[0]) : undefined;
    const timers = await agent.timers.list(scope);
    const outbox = (await agent.outbox.list(scope)).map(message => ({ messageId: message.messageId,
      recipient: message.recipient, body: message.body, state: message.state, attempts: message.attempts }));
    console.log(JSON.stringify({ health, event, timers, outbox }, null, 2));
  } else {
    throw new Error('unknown command: ' + command);
  }
} finally {
  await agent.stop();
  await close();
}
