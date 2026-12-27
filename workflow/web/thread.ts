import type { Run } from '../src/types.ts';

export type ThreadEntry = { run: Run; depth: number };

/** A host supplies the root runs it has linked to this conversation. Each round has its own approval. */
export async function readThread(ids: readonly string[], read: (id: string) => Promise<Run>) {
  const entries: ThreadEntry[] = [];
  const seen = new Set<string>();
  async function visit(id: string, depth: number) {
    if (seen.has(id)) return;
    seen.add(id);
    const run = await read(id);
    entries.push({ run, depth });
    for (const node of run.definition.nodes) {
      const step = run.nodes[node.id];
      for (const round of step?.rounds ?? []) await visit(round, depth + 1);
      if (step?.childRun) await visit(step.childRun, depth + 1);
    }
  }
  for (const id of ids) await visit(id, 0);
  return entries;
}

export function threadEvents(entries: ThreadEntry[]) {
  return entries.flatMap(({ run }) => run.trail.map((event, index) => ({
    ...event, key: run.id + '/' + index, title: run.title, id: run.id,
  }))).sort((a, b) => a.at - b.at);
}
