// A workspace saved with an old Hoopoe, or one that is gone. One click connects it to the Hoopoe its machine runs now.
import assert from 'node:assert/strict';
import { readFile, writeFile } from 'node:fs/promises';
import { text } from 'node:stream/consumers';
import { chromium } from 'playwright-core';
const launch = (await text(process.stdin)).trim();
const browser = await chromium.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome', args: ['--no-sandbox'] });
try {
  const page = await browser.newPage({ viewport: { width: 1512, height: 860 } });
  page.setDefaultTimeout(15000);
  const button = name => page.getByRole('button', { name, exact: true });
  const shot = async name => { if (process.env.HOOPOE_TEST_SCREENSHOTS) await page.screenshot({ path: process.env.HOOPOE_TEST_SCREENSHOTS + '/' + name + '.png' }); };
  await page.goto(launch);
  await page.waitForFunction(() => !location.hash);
  if (process.argv[2] === 'old') {
    await page.goto(new URL('/?machine=dev', launch).href);
    await page.getByRole('heading', { name: 'Task of the old one' }).waitFor();
    // The whole row of the list opens the Task, not only its name.
    await button('全部任务').click();
    await page.locator('.peer-thread-table tbody td').last().click();
    await page.getByRole('heading', { name: 'Task of the old one' }).waitFor();
  }
  await page.getByRole('link', { name: '设置', exact: true }).click();
  if (process.argv[2] === 'old') {
    await page.getByRole('list', { name: '工作区' }).getByText('Hoopoe 0.1.0rc8').waitFor();
    const manifest = process.argv[3], release = await readFile(manifest, 'utf8');
    await button('更新 Dev 到 v9.0.0').waitFor();
    await writeFile(manifest, '{}');
    await button('检查更新').click();
    await page.getByText('检查更新失败，请稍后重试。').waitFor();
    await writeFile(manifest, release);
    await button('检查更新').click();
    await page.getByText('最新正式版 v9.0.0').waitFor();
    await button('更新 Dev 到 v9.0.0').click();
    await shot('update-1-ask');
    await button('确认更新').click();
  } else {
    await button('重新连接 Dev').waitFor();
    await shot('update-2-gone');
    await button('重新连接 Dev').click();
  }
  await page.getByRole('heading', { name: 'Task of the new one' }).waitFor();
  assert.equal(await page.getByText('Task of the old one').count(), 0);
  assert.equal(new URL(page.url()).searchParams.get('machine'), 'dev');
  await shot('update-3-new');
} finally { await browser.close(); }
