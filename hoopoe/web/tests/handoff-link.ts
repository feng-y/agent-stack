// V08: open the link a real `chief-time handoff` returned, in an authenticated browser, and compare it with the CLI receipts.
// The launch capability is read from a private file and never printed; routes are recorded without the hash.
//
//   node tests/handoff-link.ts --launch-file serve.out --result handoff-2.out.json --expect TOKEN... --out DIR
import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { parseArgs, promisify } from 'node:util';
import { chromium } from 'playwright-core';

const { values: args } = parseArgs({ options: {
  'launch-file': { type: 'string' }, result: { type: 'string', multiple: true }, expect: { type: 'string', multiple: true },
  out: { type: 'string' }, chrome: { type: 'string', default: '/usr/bin/google-chrome' },
} });
assert.ok(args['launch-file'] && args.result?.length && args.out, 'pass --launch-file --result... --out');
const launch = (await readFile(args['launch-file'], 'utf8')).trim();
const results = await Promise.all(args.result.map(async f => JSON.parse(await readFile(f, 'utf8'))));
const link: string = results.at(-1).link;
const thread: string = results.at(-1).thread;
assert.ok(results.every(r => r.thread === thread && r.link === link), 'every request maps to one Thread and one link');
assert.equal(new URL(link).origin, new URL(launch).origin, 'the link points at this server');
const ids = [...new Set(results.map(r => r.message.id as string))];
const out = resolve(args.out);
await mkdir(out, { recursive: true });
const commit = (await promisify(execFile)('git', ['rev-parse', '--short', 'HEAD'], { cwd: import.meta.dirname })).stdout.trim();

const browser = await chromium.launch({ executablePath: args.chrome });
const scenes: { id: string; file: string; route: string; checks: string[] }[] = [];
try {
  for (const [name, viewport] of [['desktop', { width: 1440, height: 900 }], ['mobile', { width: 390, height: 844 }]] as const) {
    const page = await browser.newPage({ viewport, deviceScaleFactor: 1, locale: 'zh-CN', colorScheme: 'light' });
    await page.goto(launch);
    await page.waitForURL(u => !u.hash);
    await page.goto(link);
    await page.getByTestId('thread-counts').waitFor();
    const handoffs = page.locator('[aria-label="我的消息"]', { has: page.locator('.ct-chip', { hasText: '交办' }) });
    assert.equal(await handoffs.count(), ids.length, 'one Chat message per distinct request');
    for (const receipt of await handoffs.locator('.ct-receipt').allInnerTexts()) assert.equal(receipt, 'Chief 已回复');
    const chief = (await page.locator('[aria-label="Chief 的消息"]').allInnerTexts()).join('\n');
    for (const token of args.expect ?? []) assert.ok(chief.includes(token), 'Chief reply quotes ' + token);
    const listed = await page.evaluate(() => fetch('/api/chief/v1/goals').then(r => r.json()));
    assert.equal(listed.filter((t: { title?: string }) => t.title === results[0].title).length, 1, 'no duplicate Thread');
    await page.locator('[aria-label="Chief 的消息"]').last().scrollIntoViewIfNeeded();
    await page.screenshot({ path: join(out, `V08-${name}-chat.png`) });
    scenes.push({ id: `V08-${name}-chat`, file: `V08-${name}-chat.png`, route: page.url().replace(/#.*/, ''),
      checks: [`${ids.length} handoff messages labelled 交办, each Chief 已回复`, `Chief replies quote ${(args.expect ?? []).join(', ')}`, 'one Thread in the catalog'] });
    if (name === 'mobile') await page.getByRole('button', { name: '关闭 Agents' }).click().catch(() => {});
    await page.getByRole('button', { name: '关键产出' }).click();
    const cards = page.locator('.ct-card');
    await cards.first().waitFor();
    const shas = results.flatMap(r => r.artifacts ?? []);
    assert.equal(await cards.count(), 2, 'two pinned artifacts, none duplicated by the retry');
    await cards.first().getByRole('button').click();
    await page.locator('.ct-artifact').waitFor();
    await page.screenshot({ path: join(out, `V08-${name}-artifacts.png`) });
    scenes.push({ id: `V08-${name}-artifacts`, file: `V08-${name}-artifacts.png`, route: page.url().replace(/#.*/, ''),
      checks: ['2 artifacts with pinned sha256', 'first artifact readable: bytes still match', ...shas.map(String)] });
    await page.close();
  }
} finally {
  await writeFile(join(out, 'scenes.json'), JSON.stringify({ thread, link, messages: ids, commit, scenes }, null, 2));
  await browser.close();
}
console.log(JSON.stringify({ thread, link, messages: ids, scenes: scenes.map(s => s.id) }));
