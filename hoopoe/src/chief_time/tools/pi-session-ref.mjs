// Reports live Pi identity; the native JSONL remains the Session source.
// Adapted from Rook's scripts/pi-hc-session-ref.mjs (MR !450).
import { rename, rm, writeFile } from 'node:fs/promises';
import { isAbsolute } from 'node:path';

export default function sessionRef(pi) {
  const path = process.env.CHIEF_PI_SESSION_REF;
  if (!path || !isAbsolute(path)) throw new Error('Set CHIEF_PI_SESSION_REF to an absolute path');
  const invalidate = () => rm(path, { force: true });
  for (const event of ['session_before_switch', 'session_before_fork', 'session_before_tree', 'session_shutdown']) {
    pi.on(event, invalidate);
  }
  const publish = async (_event, ctx) => {
    const sessionFile = ctx.sessionManager.getSessionFile();
    if (!sessionFile) return invalidate();
    const temp = path + '.' + process.pid;
    await writeFile(temp, JSON.stringify({ pid: process.pid, sessionFile,
      id: ctx.sessionManager.getSessionId(), leafId: ctx.sessionManager.getLeafId() }), { mode: 0o600 });
    await rename(temp, path);
  };
  for (const event of ['session_start', 'session_tree', 'agent_settled']) pi.on(event, publish);
}
