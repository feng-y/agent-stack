import assert from 'node:assert/strict';
import { writeFile, mkdir, mkdtemp, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import ts from 'typescript';

const [repo] = process.argv.slice(2);
if (!repo) throw new Error('usage: node bot/acceptance/shotai-static.mjs SHOTAI_CHECKOUT');
const cli = new URL('../dist/cli.js', import.meta.url).pathname;
const exec = promisify(execFile);
const git = async (...args) => (await exec('git', ['-C', repo, ...args])).stdout;
assert.equal((await git('rev-parse', 'HEAD')).trim(), 'e6ffa899a01577c4c6b35f2df9429162fe1623bd');
// Parse the publisher's string literals as data. Do not load its plugin or execute the generator.
const src = ts.createSourceFile('templates.ts', await git('show', 'HEAD:src/templates.ts'), ts.ScriptTarget.Latest, true);
const list = src.statements.filter(ts.isVariableStatement).flatMap(s => s.declarationList.declarations)
  .find(x => x.name.getText(src) === 'BOT_TEMPLATES').initializer;
assert.ok(ts.isArrayLiteralExpression(list));
const fields = x => Object.fromEntries(x.properties.filter(ts.isPropertyAssignment).map(p => [p.name.getText(src), p.initializer]));
const literal = x => { assert.ok(ts.isStringLiteral(x)); return x.text; };
const strings = x => { assert.ok(ts.isArrayLiteralExpression(x)); return x.elements.map(literal); };
const scratch = await mkdtemp(join(tmpdir(), 'orca-shotai-check-'));
try {
  const picked = list.elements.map(fields).filter(x => ['shot-scout', 'roughcut-assembler'].includes(literal(x.id)));
  assert.equal(picked.length, 2);
  for (const t of picked) {
    const slug = literal(t.id);
    const name = literal(t.defaultName);
    const dir = join(scratch, slug);
    const state = join(scratch, 'state');
    await mkdir(dir);
    const record = join(scratch, slug + '.json');
    await writeFile(record, JSON.stringify({ id: 'shotai-' + slug, name, folder: slug, agent: 'codex',
      avatar: null, paused: true, toolRequirements: strings(t.tools) }));
    const soul = [name, literal(t.purpose), ...strings(t.workflowSteps), ...strings(t.neverRules)].join('\n') + '\n';
    const memory = strings(t.memoryNotes).join('\n') + '\n';
    await writeFile(join(dir, 'SOUL.md'), soul);
    await writeFile(join(dir, 'MEMORY.md'), memory);
    const marker = 'MUST_NOT_ENTER_CONFIG_' + slug;
    await writeFile(join(dir, '.mcp.json'), JSON.stringify({ mcpServers: {
      shotai: { url: 'http://127.0.0.1:9', headers: { Authorization: marker } }
    } }));
    const call = async (...args) => JSON.parse((await exec(process.execPath, [cli, state, ...args])).stdout);
    const result = await call('install', record, dir);
    assert.ok(result.needsReview.includes('home:.mcp.json'));
    assert.ok(result.needsReview.includes('toolRequirements'));
    assert.ok(result.dependencies.required.includes('mcp:config'));
    assert.ok(strings(t.tools).every(tool => result.dependencies.required.includes('tool:' + tool)));
    await assert.rejects(call('enable', 'shotai-' + slug), /bot_dependencies_missing/);
    await assert.rejects(call('status', 'shotai-' + slug, 'case', 'e1'), /bot_work_not_found/);
    const saved = await call('export', 'shotai-' + slug);
    assert.equal(saved.bundle.files['SOUL.md'], soul);
    assert.equal(saved.bundle.files['MEMORY.md'], memory);
    assert.ok(!JSON.stringify(saved).includes(marker));
    assert.equal(saved.bundle.bot.paused, true);
    console.log(slug, 'STATIC_ROLE_IMPORT_OK; .mcp.json reported, content excluded; enable blocked on required tools');
  }
} finally {
  await rm(scratch, { recursive: true, force: true });
}
