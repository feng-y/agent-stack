import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { address, ADDRESS, HerdrError, obj, str, int } from './types.js';
import type { AgentInfo, BlockerInfo, Identity, RecordValue } from './types.js';

const exec = promisify(execFile);
export type HcCall = (args: readonly string[], timeoutMs?: number) => Promise<RecordValue>;
export function hcCall(executable = process.env.HERDR_HC || 'hc'): HcCall {
  return async (args, timeoutMs = 12000) => {
    try {
      const { stdout } = await exec(executable, [...args], { timeout: timeoutMs, maxBuffer: 8 * 1024 * 1024, encoding: 'utf8' });
      const value: unknown = JSON.parse(stdout);
      if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('invalid response');
      return obj(value);
    } catch {
      throw new HerdrError('unavailable', 'HC unavailable or returned an incomplete result');
    }
  };
}

// Verified HC 0.1.23 has different status shapes in ls and get.
export function statusOf(row: RecordValue): {app: string | null; state: string | null} {
  const status = row.status;
  return typeof status === 'string'
    ? {app: str(row.agent) ?? null, state: status}
    : {app: str(obj(status).app) ?? str(row.agent) ?? null, state: str(obj(status).state) ?? null};
}
/** Only classify reported HC kinds (0.1.23) and the observed Claude
 * workspace-trust prompt. Unknown text is evidence, not an inferred cause. */
export function blockerOf(row: RecordValue): BlockerInfo | undefined {
  const state = statusOf(row).state;
  if (state !== 'blocked' && state !== 'error') return undefined;
  const status = obj(row.status), native_kind = str(status.kind)?.slice(0, 128) ?? null;
  const message = str(status.msg)?.slice(0, 4000) ?? null;
  const kind = state === 'error' ? 'runtime_error'
    : native_kind === 'auth' ? 'authentication'
    : native_kind === 'permission' && message?.trim().toLowerCase() === 'trust this folder'
      ? 'workspace_trust'
      : native_kind === 'permission' ? 'permission'
      : native_kind === 'question' ? 'question' : 'unknown';
  return {kind, native_kind, message, source: 'hc_status',
    turn: int(row.turn) ?? null, status_ms: int(row.status_ms) ?? null};
}
export function describe(row: RecordValue, addr: string): AgentInfo {
  const s = statusOf(row);
  const labels = obj(row.labels);
  const blocker = blockerOf(row);
  return {address: addr, app: s.app, status: s.state, turn: int(row.turn) ?? null,
    status_ms: int(row.status_ms) ?? null, name: str(row.name) ?? null, title: str(row.title) ?? null,
    cwd: str(obj(row.foreground).cwd) ?? str(row.cwd) ?? null,
    managed: Boolean(labels['chief.profile'] || labels['chief.member']), ...(blocker ? {blocker} : {})};
}

export class HcClient {
  readonly call: HcCall;
  constructor(call: HcCall = hcCall()) { this.call = call; }

  async core(): Promise<string> {
    const id = str(obj((await this.call(['server', 'status'])).core).id);
    if (!id) throw new HerdrError('unresolved', 'HC core identity unavailable');
    return id;
  }
  async terminal(addr: string): Promise<RecordValue> {
    const t = await this.call(['get', address(addr), '--json']);
    if (t.state !== 'live' || !t.reported || !statusOf(t).app) {
      throw new HerdrError('not_agent', 'terminal is not a live reporting Agent');
    }
    return t;
  }
  async identity(t: RecordValue, addr: string): Promise<Identity> {
    const app = statusOf(t).app;
    const created_ms = int(t.created_ms), pid = int(t.pid), foreground_pid = int(obj(t.foreground).pid);
    if (!app || created_ms === undefined || pid === undefined || foreground_pid === undefined || pid <= 0 || foreground_pid <= 0) {
      throw new HerdrError('unresolved', 'terminal identity incomplete');
    }
    return {address: addr, core: await this.core(), created_ms, pid, foreground_pid, app};
  }
  async listAgents(local = false): Promise<{agents: AgentInfo[]; scope: 'local' | 'hc'; partial: boolean}> {
    const rows = (await this.call(['ls', '--json'])).terminals;
    if (!Array.isArray(rows)) throw new HerdrError('unavailable', 'HC did not return terminal inventory');
    const agents: AgentInfo[] = [];
    let partial = false;
    const candidates = rows.map(obj).filter(t => {
      const addr = str(t.address);
      return !!addr && ADDRESS.test(addr) && (!local || !addr.includes('/')) && t.state === 'live' && !!statusOf(t).state;
    });
    // Bounded fan-out. Full records carry labels and foreground omitted by hc ls.
    for (let i = 0; i < candidates.length; i += 4) {
      const batch = await Promise.all(candidates.slice(i, i + 4).map(async t => {
        const addr = str(t.address)!;
        try { return describe(await this.terminal(addr), addr); }
        catch { partial = true; return null; }
      }));
      for (const item of batch) if (item) agents.push(item);
    }
    return {agents, scope: local ? 'local' : 'hc', partial};
  }

  async remote(machine: string, args: string[], mutating = false): Promise<RecordValue> {
    let r: RecordValue;
    const code = mutating ? 'unconfirmed' : 'unavailable';
    try {
      r = await this.call(['exec', '--json', '--timeout', '90', '--on', machine, '--',
        'herdr-tools', ...args], 95000);
    } catch { throw new HerdrError(code, 'remote helper did not return a complete result'); }
    if (r.truncated || r.timed_out) throw new HerdrError(code, 'remote helper output incomplete');
    let value: RecordValue;
    try { value = obj(JSON.parse(Buffer.from(str(r.stdout) ?? '', 'base64').toString('utf8'))); }
    catch { throw new HerdrError(code, 'remote helper response unavailable'); }
    if (value.protocol !== 1) throw new HerdrError(code, 'remote helper version mismatch');
    if (value.ok !== true) {
      const err = obj(value.error);
      throw new HerdrError(str(err.code) ?? code, str(err.message) ?? 'remote helper failed');
    }
    if (r.code !== 0 || !value.result || typeof value.result !== 'object' || Array.isArray(value.result)) {
      throw new HerdrError(code, 'remote helper did not exit successfully');
    }
    return obj(value.result);
  }
}
