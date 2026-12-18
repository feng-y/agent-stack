// Invoked by test_delivery_continuation against the isolated Core with pending diff_refs.
import assert from 'node:assert/strict';
import { text } from 'node:stream/consumers';
import { chromium } from 'playwright-core';

const launch = (await text(process.stdin)).trim();
const origin = new URL(launch).origin;
const browser = await chromium.launch({
  executablePath: process.env.CHROME || '/usr/bin/google-chrome', args: ['--no-sandbox'],
});
try {
  const page = await browser.newPage({viewport: {width: 1440, height: 900}});
  page.setDefaultTimeout(10000);
  await page.goto(launch);
  await page.waitForFunction(() => !location.hash);
  await page.goto(origin + '/?machine=local&thread=task');
  const progress = page.getByRole('complementary', {name: '任务进展'});
  const local = progress.getByText(/本地独立复审通过/);
  await local.waitFor();
  assert.match(await local.getAttribute('title'), /^[a-f0-9]{40}$/);
  const formal = progress.getByRole('listitem').filter({hasText: 'Review'});
  assert.equal(await formal.getAttribute('data-state'), 'pending');
  assert.equal(await progress.locator('.peer-progress-bar .peer-status').getAttribute('data-state'), 'active');
  await progress.getByText(/waiting for the known GitLab MR/).waitFor();
  console.log('PASS Workbench browser: local Review, pending formal Review, active Todo');
} finally {
  await browser.close();
}
