// A saved workspace is an old Hoopoe; its machine also runs a newer one. The person moves over from the page.
import assert from 'node:assert/strict';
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
  await page.goto(new URL('/?machine=dev', launch).href);
  await page.getByRole('heading', { name: 'Task of the old one' }).waitFor();
  await page.getByRole('link', { name: '设置', exact: true }).click();
  await page.getByRole('list', { name: '工作区' }).getByText('Hoopoe 0.1.0rc8').waitFor();
  await button('更新 Dev 到 v9.0.0').click();
  await shot('update-1-ask');
  await button('确认更新').click();
  await button('改用那一个').waitFor();
  await shot('update-2-other');
  await button('改用那一个').click();
  await page.getByRole('heading', { name: 'Task of the new one' }).waitFor();
  assert.equal(await page.getByText('Task of the old one').count(), 0);
  assert.equal(new URL(page.url()).searchParams.get('machine'), 'dev');
  await shot('update-3-new');
} finally { await browser.close(); }
