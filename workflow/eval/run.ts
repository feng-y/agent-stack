// The Workflow Bot's proposals from a real model, graded by the compiler and the checks in cases.json.
//   node eval/run.ts --label NAME [--runs 3] [--model M] [--case ID] [--baseline FILE]   asks the model, writes eval/results/NAME.json
//   node eval/run.ts --regrade FILE [--baseline FILE]                                    grades stored answers again, asks nothing
// Exits 1 when a case that passed in the baseline no longer passes.
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { chat, check, WORKFLOW_ROLE } from '../dist/index.js';
import { release, world } from '../test/fixture.mjs';
import { compare, grade, passed, type Case, type Definition, type Out, type Results } from './grade.ts';

const here = import.meta.dirname, flags: Record<string, string> = {};
for (let i = 2; i < process.argv.length; i += 2) flags[process.argv[i]!.replace(/^--/, '')] = process.argv[i + 1] ?? '';
const cases = (JSON.parse(await readFile(join(here, 'cases.json'), 'utf8')) as Case[]).filter(item => !flags.case || item.id === flags.case);
const drafts: Record<string, Definition> = { release: release() };
const draftOf = (item: Case) => item.draft === null ? null : drafts[item.draft]!;
const read = async (file: string) => JSON.parse(await readFile(file, 'utf8')) as { cases: Results };

let results: Results;
if (flags.regrade) {
  const stored = (await read(flags.regrade)).cases;
  const after: (() => Promise<void>)[] = [], w = await world({ after: (fn: () => Promise<void>) => after.push(fn) });
  try {
    const { ops } = await w.service.catalog();
    results = {};
    for (const item of cases) {
      if (!stored[item.id]) {
        console.log(`skip ${item.id}: no stored answers`);
        continue;
      }
      results[item.id] = stored[item.id].map(({ out }) => {
        if (out.workflow) out.errors = check(out.workflow, ops);
        return { out, failures: grade(item.expect, out, draftOf(item)) };
      });
    }
  } finally { for (const fn of after) await fn(); }
} else {
  if (!flags.label) { console.error('usage: run.ts --label NAME [--runs 3] [--model M] [--case ID] [--baseline FILE] | --regrade FILE'); process.exit(2); }
  const after: (() => Promise<void>)[] = [], w = await world({ after: (fn: () => Promise<void>) => after.push(fn) });
  const empty = await mkdtemp(join(tmpdir(), 'workflow-eval-'));
  let used = flags.model ?? 'default';
  // shortcut: asks the CLI directly, so Bot notes and BotDesk's input fitting are not exercised; go through BotDesk.turn when the eval must cover them.
  const model = (input: string) => new Promise<string>((done, fail) => {
    const child = spawn(process.env.WORKFLOW_EVAL_CLAUDE ?? 'claude', ['-p', '--system-prompt', WORKFLOW_ROLE, '--tools', '', '--setting-sources', '', '--strict-mcp-config',
      '--disable-slash-commands', '--no-session-persistence', '--output-format', 'json', ...(flags.model ? ['--model', flags.model] : [])], { cwd: empty, stdio: ['pipe', 'pipe', 'inherit'], timeout: 300_000 });
    let text = ''; child.stdout.on('data', chunk => { text += chunk; }); child.on('error', fail);
    child.on('close', code => {
      if (code !== 0) return fail(new Error(`model exited ${code}`));
      const events = [JSON.parse(text)].flat(), said = events.find(event => event.type === 'result')?.result;
      used = events.find(event => event.type === 'system')?.model ?? used;
      typeof said === 'string' ? done(said) : fail(new Error('model gave no result'));
    });
    child.stdin.end(input);
  });
  const ask = async (_request: string, input: Record<string, unknown>, history: unknown[]) => {
    const said = await model(JSON.stringify({ ...input, history }));
    let value: any; try { value = JSON.parse(said.replace(/^\s*```(?:json)?\s*|\s*```\s*$/g, '')); } catch { /* words */ }
    return value && typeof value === 'object' && typeof value.message === 'string' ? { message: value.message as string, remembered: [], value } : { message: said, remembered: [], value: {} };
  };
  const runs = Number(flags.runs ?? 3);
  try {
    results = Object.fromEntries(await Promise.all(cases.map(async item => {
      const done: Results[string] = [];
      for (let n = 0; n < runs; n++) {
        const { message, workflow, errors } = await chat(w.service, ask, { request: `${item.id}-${n}`, text: item.text, draft: draftOf(item) as never, history: [] });
        const out: Out = { message, workflow: workflow as Definition | null, errors };
        done.push({ out, failures: grade(item.expect, out, draftOf(item)) });
      }
      return [item.id, done] as const;
    })));
  } finally { for (const fn of after) await fn(); await rm(empty, { recursive: true, force: true }); }
  await mkdir(join(here, 'results'), { recursive: true });
  await writeFile(join(here, 'results', `${flags.label}.json`), JSON.stringify({ label: flags.label, model: used, runs,
    role: createHash('sha256').update(WORKFLOW_ROLE).digest('hex'), cases: results }, null, 1) + '\n');
}

for (const [id, runs] of Object.entries(results)) {
  console.log(`${passed(runs) ? 'pass' : 'FAIL'} ${id} ${runs.filter(run => !run.failures.length).length}/${runs.length}`);
  for (const failure of new Set(runs.flatMap(run => run.failures))) console.log(`     ${failure}`);
}
if (flags.baseline) {
  const { regressed, fixed } = compare((await read(flags.baseline)).cases, results);
  console.log(`fixed: ${fixed.join(', ') || '-'}\nregressed: ${regressed.join(', ') || '-'}`);
  if (regressed.length) process.exit(1);
}
