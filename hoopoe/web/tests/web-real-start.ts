// Web success path against a real catalog and real hc: project + 新建, the first message starts a real Chief, and the
// native reply survives a reload. Two phases share one persistent browser profile, because a Chief that stops on a
// native dialog (hooks review) waits for the user; the user answers it in Herdr/hc between the phases.
//
//   node tests/web-real-start.ts --phase send  --launch-file serve.out --dir DIR --token WEB-REAL-…
//   node tests/web-real-start.ts --phase check --launch-file serve.out --dir DIR --token WEB-REAL-…
// The launch capability is read from a private file and never printed; recorded routes drop the hash.
import assert from 'node:assert/strict';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { parseArgs } from 'node:util';
import { chromium, type Page } from 'playwright-core';

const { values: args } = parseArgs({ options: {
  phase: { type: 'string' }, 'launch-file': { type: 'string' }, dir: { type: 'string' }, token: { type: 'string' },
  project: { type: 'string', default: 'Chief Time 验收' }, chrome: { type: 'string', default: '/usr/bin/google-chrome' },
} });
assert.ok(args.phase && args['launch-file'] && args.dir && args.token, 'pass --phase --launch-file --dir --token');
const launch = (await readFile(args['launch-file'], 'utf8')).trim();
const dir = resolve(args.dir);
await mkdir(dir, { recursive: true });
const stateFile = join(dir, 'web-real.state.json');
const log: { at: string; scene: string; route: string; checks: string[] }[] =
  JSON.parse(await readFile(join(dir, 'scenes.json'), 'utf8').catch(() => '[]'));
const desktop = { width: 1440, height: 900 };
const context = await chromium.launchPersistentContext(join(dir, 'browser-profile'),
  { executablePath: args.chrome, viewport: desktop, deviceScaleFactor: 1, locale: 'zh-CN', colorScheme: 'light' });

async function shot(page: Page, scene: string, checks: string[]) {
  await page.screenshot({ path: join(dir, scene + '.png') });
  log.push({ at: new Date().toISOString(), scene, route: page.url().replace(/#.*/, ''), checks });
}

try {
  const page = context.pages()[0] ?? await context.newPage();
  await page.goto(launch);
  await page.waitForURL(u => !u.hash);
  if (args.phase === 'send') {
    await page.getByRole('button', { name: '在 ' + args.project + ' 新建 Thread' }).click();
    await page.getByRole('heading', { name: '开始与 Chief 协作' }).waitFor();
    assert.equal(await page.getByRole('textbox', { name: '项目', exact: true }).inputValue(), args.project, 'the project + button fills the project');
    const body = `请只回复一行：${args.token} 已收到。`;
    await page.getByLabel('发给 Chief 的消息').fill(body);
    await shot(page, 'W1-new-thread', ['project + 新建: blank Thread, single composer', 'first message typed']);
    await page.getByRole('button', { name: '发送' }).click();
    await page.waitForURL(/\?thread=t-[0-9a-f]{10}/, { timeout: 60_000 });
    const thread = new URL(page.url()).searchParams.get('thread')!;
    // Either the Chief came up and the message went out, or the composer names what the Chief waits on.
    const sent = page.locator('[aria-label="我的消息"]', { hasText: args.token! });
    const waiting = page.locator('.ct-notice', { hasText: 'Chief 未就绪' });
    await sent.or(waiting).first().waitFor({ timeout: 60_000 });
    const notice = await waiting.count() ? await waiting.innerText() : null;
    if (notice) assert.equal(await page.getByLabel('发给 Chief 的消息').inputValue(), body, 'draft kept beside the blocker');
    await shot(page, 'W2-first-send', notice ? ['Thread created, Chief started for real', 'blocker: ' + notice, 'draft kept']
      : ['Thread created, Chief started for real', 'first message sent']);
    await writeFile(stateFile, JSON.stringify({ thread, body, notice }, null, 2));
  } else {
    const { thread } = JSON.parse(await readFile(stateFile, 'utf8'));
    await page.goto(new URL('/?thread=' + thread, launch).href);
    await page.getByTestId('thread-counts').waitFor();
    const recheck = page.getByRole('button', { name: '重新检查' });
    if (await recheck.count()) await recheck.click();
    const reply = page.locator('[aria-label="Chief 的消息"]', { hasText: args.token! });
    await reply.first().waitFor({ timeout: 300_000 });
    const mine = page.locator('[aria-label="我的消息"]', { hasText: args.token! });
    await mine.locator('.ct-receipt', { hasText: 'Chief 已回复' }).waitFor({ timeout: 120_000 });
    await shot(page, 'W3-native-reply', ['message delivered after the Chief became ready', 'receipt Chief 已回复', 'native Chief reply quotes ' + args.token]);
    await page.reload();
    await reply.first().waitFor();
    assert.equal(await mine.count(), 1, 'one user message after reload');
    assert.equal(await mine.locator('.ct-receipt').innerText(), 'Chief 已回复');
    assert.equal(await page.locator('.ct-notice', { hasText: 'Chief 未就绪' }).count(), 0, 'no blocker once bound');
    await shot(page, 'W4-after-reload', ['reload: same user message, receipt and native reply read back from the catalog']);
    await page.setViewportSize({ width: 390, height: 844 });
    await page.reload();
    await reply.first().waitFor();
    await reply.first().scrollIntoViewIfNeeded();
    await shot(page, 'W5-mobile', ['390x844: same Thread, reply persisted']);
    await writeFile(join(dir, 'reply.txt'), await reply.first().innerText());
  }
} finally {
  await writeFile(join(dir, 'scenes.json'), JSON.stringify(log, null, 2));
  await context.close();
}
