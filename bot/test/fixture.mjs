import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';

export async function fixture(t) {
  const root = await mkdtemp(join(tmpdir(), 'bot-check-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const home = join(root, 'home');
  await mkdir(join(home, 'memory'), { recursive: true });
  const record = join(root, 'orca.json');
  // Synthetic source-shaped record, not an Orca desktop export.
  const value = { id: 'orca-id-stable', name: 'Test Bot', agent: 'codex', folder: 'test-bot',
    avatar: null, paused: false, launch: { options: {} }, hostId: 'local', members: [], chatSessionId: 'not-imported' };
  await writeFile(record, JSON.stringify(value));
  await writeFile(join(home, 'MEMORY.md'), 'Reference fact: amber\n');
  await writeFile(join(home, 'memory', 'extra.md'), 'Reference fact: sandstone\n');
  await writeFile(join(home, 'SOUL.md'), 'Initial role v1\n');
  return { root, home, record, value, state: join(root, 'state') };
}
