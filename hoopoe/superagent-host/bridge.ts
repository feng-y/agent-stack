import { spawn } from 'node:child_process';

export type BridgeReply = { code: number; reply: Record<string, any> };

export function bridgeFor(root: string) {
  return (request: Record<string, unknown>): Promise<BridgeReply> => new Promise((done, fail) => {
    const child = spawn(process.env.CHIEF_PYTHON ?? 'python3', ['-m', 'chief_time.superagent_bridge'],
      { stdio: ['pipe', 'pipe', 'inherit'] });
    let out = '';
    child.stdout.on('data', chunk => { out += chunk; });
    child.on('error', fail);
    child.stdin.on('error', fail);
    child.on('close', code => {
      try { done({ code: code ?? 1, reply: JSON.parse(out) }); }
      catch { fail(new Error('bridge reply is not JSON: ' + out.slice(0, 200))); }
    });
    child.stdin.end(JSON.stringify({ ...request, root }));
  });
}
