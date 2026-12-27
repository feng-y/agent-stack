import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { spawn } from 'node:child_process';
import { readFile } from 'node:fs/promises';
import { dirname, isAbsolute, resolve } from 'node:path';
import type { EffectProbe, EffectRecord, EffectResult } from '@superagent/core';
import { OPS, type Catalog, type Contract } from './definition.js';
import { hash } from './engine.js';

export type Call = { op: string; node: string; attempt: number; args: Record<string, unknown> };
export type Adapters = { catalog: Catalog; commands: Record<string, string[]>; files?: Record<string, string[]>; hosted?: string[]; protected?: string[]; problem?: string };
export type AdapterRequest = { operationId: string; op: string; args: Record<string, unknown> };
export type AdapterAnswer = { status?: string; outputs?: unknown; error?: string };
type InvokeAdapter = (verb: 'execute' | 'status', request: AdapterRequest) => Promise<AdapterAnswer>;
const INTERNAL = /^(control\.|tool\.report@)/, NAME = /^[a-z0-9][a-z0-9.-]{0,60}@\d{1,4}$/, limit = 256 * 1024;
export const BUILT_IN = 'git.checkout@1';

/**
 * ops.json: {"ops": {"release.deploy@1": {"command": ["/abs/program", "arg"]}, "my.op@1": {"command": [...], "title", "does", "in", "out", ...}}}
 * A built-in op takes only a command; its contract is fixed. A new op brings its contract along.
 */
export async function readAdapters(file: string): Promise<Adapters> {
  let raw: string;
  try { raw = await readFile(file, 'utf8'); } catch { return { catalog: {}, commands: {} }; }
  const catalog: Catalog = {}, commands: Record<string, string[]> = {}, files: Record<string, string[]> = {}, hosted: string[] = [], protectedOps: string[] = [];
  const words = (v: unknown) => v !== null && typeof v === 'object' && !Array.isArray(v) && Object.values(v).every(x => typeof x === 'string' && x);
  try {
    for (const [key, value] of Object.entries((JSON.parse(raw) as { ops: Record<string, Record<string, unknown>> }).ops)) {
      const { command, title, does, required = [], config = {}, in: input, out, approved, files: sources = [], hosted: hostedOp = false, protected: protectedOp = false } = value, fresh = !Object.hasOwn(OPS, key);
      if (!NAME.test(key) || INTERNAL.test(key) || !Array.isArray(command) || !command.length || command.some(c => typeof c !== 'string') ||
          !isAbsolute(command[0]) && !(hostedOp === true && command[0].startsWith('./'))) throw Error(key + ': 需要绝对路径的 command 或 hosted 模块路径');
      if (!fresh && (input || out || approved)) throw Error(key + ': 内置 op 的契约不能改');
      if (fresh) {
        if (typeof title !== 'string' || !words(input) || !words(out) || !Array.isArray(required) || typeof config !== 'object' || (approved && (!Array.isArray(approved) || !approved.every(k => k in (input as object)) || (input as Record<string, string>).approvalReceipt !== 'Approval'))) throw Error(key + ': 契约不完整');
        catalog[key] = { title, does: String(does ?? title), required, config, in: input, out, ...(approved ? { approved } : {}) } as Contract;
      }
      if (!Array.isArray(sources) || !sources.every(path => typeof path === 'string' && isAbsolute(path))) throw Error(key + ': files 需要绝对路径');
      if (typeof hostedOp !== 'boolean') throw Error(key + ': hosted 需要布尔值');
      if (typeof protectedOp !== 'boolean') throw Error(key + ': protected 需要布尔值');
      if (hostedOp) hosted.push(key);
      if (protectedOp) protectedOps.push(key);
      commands[key] = isAbsolute(command[0]) ? command as string[] : [resolve(dirname(file), command[0]), ...command.slice(1)];
      files[key] = sources as string[];
    }
  } catch (error) { return { catalog: {}, commands: {}, problem: 'ops.json 不可用：' + (error as Error).message }; }
  return { catalog, commands, files, hosted, protected: protectedOps };
}

async function fileDigest(path: string) {
  const digest = createHash('sha256');
  for await (const chunk of createReadStream(path)) digest.update(chunk);
  return digest.digest('hex');
}

/** An adapter revision pins the contract, arguments, executable and declared program dependencies. */
export async function adapterDigest(op: string, command: string[] | undefined, contract: Contract, files: string[] = [], hosted = false) {
  if (!command) return op === BUILT_IN ? 'built-in' : '';
  try {
    const programs = await Promise.all([command[0]!, ...files].map(fileDigest));
    return hosted ? hash(command.slice(1), programs, contract, 'hosted') : hash(command.slice(1), programs, contract);
  } catch { return ''; }
}

class NotStarted extends Error {}
function program(argv: string[], input: string, timeout: number, env: NodeJS.ProcessEnv = process.env): Promise<{ code: number | null; out: string }> {
  return new Promise((resolve, reject) => {
    const child = spawn(argv[0]!, argv.slice(1), { stdio: ['pipe', 'pipe', 'ignore'], timeout, killSignal: 'SIGKILL', env });
    let out = '';
    child.once('error', error => reject((error as NodeJS.ErrnoException).syscall?.startsWith('spawn') ? new NotStarted('适配器无法启动') : error));
    child.stdin.on('error', () => {});
    child.stdout.setEncoding('utf8').on('data', chunk => { out += chunk; if (out.length > limit) child.kill('SIGKILL'); });
    child.once('close', code => resolve({ code, out }));
    child.stdin.end(input);
  });
}

async function ask(command: string[], verb: 'execute' | 'status', effect: EffectRecord, timeout: number, invoke?: InvokeAdapter) {
  const call = effect.input as Call;
  const request = { operationId: effect.operationId, op: call.op, args: call.args };
  if (invoke) return invoke(verb, request);
  const { code, out } = await program([...command, verb], JSON.stringify(request), timeout);
  try { const v = JSON.parse(out) as AdapterAnswer; if (code === 0 && v && typeof v === 'object') return v; } catch { /* unreadable: unknown */ }
  return { status: 'unknown' } as AdapterAnswer;
}

/** Only an answer that names the outcome settles it. A crash, a timeout or noise throws, which records the outcome as unknown. */
export async function execute(effect: EffectRecord, command: string[] | undefined, invoke?: InvokeAdapter): Promise<EffectResult> {
  const call = effect.input as Call;
  if (!command) return call.op === BUILT_IN ? resolveBranch(call.args) : { status: 'failed', retryable: false, error: '这个 op 还没有配置适配器' };
  try {
    const answer = await ask(command, 'execute', effect, 100_000, invoke);
    if (answer.status === 'confirmed') return { status: 'confirmed', receipt: { outputs: answer.outputs ?? {} } };
    if (answer.status === 'failed') return { status: 'failed', retryable: false, error: String(answer.error ?? '外部平台报告失败').slice(0, 500) };
    throw new Error(answer.status === 'running' ? 'op_running' : 'op_outcome_unknown');
  } catch (error) {
    if (error instanceof NotStarted) return { status: 'failed', retryable: false, error: error.message };
    throw error;
  }
}

export async function status(effect: EffectRecord, command: string[] | undefined, invoke?: InvokeAdapter): Promise<EffectProbe> {
  if (!command) return (effect.input as Call).op === BUILT_IN ? { status: 'absent' } : { status: 'unknown' };
  const answer = await ask(command, 'status', effect, 20_000, invoke).catch(() => ({ status: 'unknown' } as AdapterAnswer));
  if (answer.status === 'confirmed') return { status: 'confirmed', receipt: { outputs: answer.outputs ?? {} } };
  // The outcome is known, and it is a failure: settled, not absent, so nothing sends it again.
  if (answer.status === 'failed') return { status: 'confirmed', receipt: { failed: String(answer.error ?? '外部平台报告失败').slice(0, 500) } };
  return { status: answer.status === 'absent' ? 'absent' : 'unknown' };
}

async function resolveBranch({ repo, branch }: Record<string, unknown>): Promise<EffectResult> {
  const { code, out } = await program(['git', 'ls-remote', '--exit-code', '--', String(repo), 'refs/heads/' + String(branch)], '', 60_000,
    { ...process.env, GIT_TERMINAL_PROMPT: '0', GIT_ALLOW_PROTOCOL: 'file:git:http:https:ssh', GIT_SSH_COMMAND: 'ssh -o BatchMode=yes' });
  const sha = /^([0-9a-f]{40,64})\t/.exec(out)?.[1];
  return code === 0 && sha ? { status: 'confirmed', receipt: { outputs: { candidateSha: sha } } }
    : { status: 'failed', retryable: false, error: code === 2 ? `${repo} 没有分支 ${branch}` : `读不到仓库 ${repo}` };
}

/** Same shapes as the real thing and no call anywhere. */
export function simulated(effect: EffectRecord, contract: Contract): EffectResult {
  const seed = hash(effect.operationId);
  const value = (type: string, name: string): unknown => type === 'ImageDigest' ? 'sha256:' + seed : type === 'CommitSha' ? seed.slice(0, 40)
    : type === 'Measurements' ? { value: 0, samples: 1 }
    : ['Receipt', 'Approval'].includes(type) ? { simulated: true } : `模拟-${name}-${seed.slice(0, 6)}`;
  return { status: 'confirmed', receipt: { outputs: Object.fromEntries(Object.entries(contract.out).map(([k, type]) => [k, value(type, k)])) } };
}
