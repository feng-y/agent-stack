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
  const taskState = page.waitForResponse(response =>
    response.ok() && response.url() === origin + '/api/chief/v1/machines/local/goals/task/state');
  await page.goto(origin + '/?machine=local&thread=task');
  const snapshot = await (await taskState).json();
  const progress = page.getByRole('complementary', {name: '任务进展'});
  const supervision = progress.getByRole('region', {name: '后台监督'});
  if (process.argv.includes('--paused')) {
    await supervision.getByText('后台监督 · 已暂停').waitFor();
    assert.equal(await supervision.getByText('上次核对').locator('time').count(), 1);
    assert.equal(await supervision.getByText('下次核对').count(), 0);
    assert.equal(snapshot.thread.supervision.nextCheckAt, undefined);
    console.log('PASS Workbench browser: paused supervision retains the last check');
  } else {
    const local = progress.getByText(/本地独立复审通过/);
    await local.waitFor();
    assert.match(await local.getAttribute('title'), /^[a-f0-9]{40}$/);
    const formal = progress.getByRole('listitem').filter({hasText: 'Review'});
    assert.equal(await formal.getAttribute('data-state'), 'pending');
    assert.equal(await progress.locator('.peer-progress-bar .peer-status').getAttribute('data-state'), 'active');
    await progress.getByText(/waiting for the known GitLab MR/).waitFor();
    await supervision.getByText('后台监督 · 等待核对').waitFor();
    assert.equal(await supervision.getByText('上次核对').locator('time').count(), 1);
    const [due, profile] = process.argv.slice(2);
    const next = supervision.getByText('下次核对').locator('time');
    await next.waitFor();
    assert.equal(snapshot.profile.id, profile);
    assert.ok(snapshot.todos.some(todo => todo.id === 'work'));
    assert.equal(snapshot.thread.supervision.nextCheckAt, Number(due) / 1000);
    assert.equal(snapshot.thread.supervision.nextCheckDue, true);
    assert.equal(Date.parse(await next.getAttribute('datetime')), Number(due));
    await supervision.getByText('已到期').waitFor();
    console.log(`PASS Workbench browser: local Review, pending formal Review, active Todo, timer ${due} due`);
  }
} finally {
  await browser.close();
}
