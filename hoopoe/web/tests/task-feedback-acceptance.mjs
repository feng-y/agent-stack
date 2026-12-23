import assert from 'node:assert/strict';
import { text } from 'node:stream/consumers';
import { chromium } from 'playwright-core';

const launch = (await text(process.stdin)).trim();
const browser = await chromium.launch({
  executablePath: process.env.CHROME || '/usr/bin/google-chrome', args: ['--no-sandbox'],
});
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(15000);
  await page.goto(launch);
  await page.waitForFunction(() => !location.hash);
  await page.goto(new URL('/?machine=local&thread=task', launch).href);
  const conversation = page.getByRole('log', { name: '监管与关键进展' });
  if (process.argv.includes('--received')) {
    const dispatch = process.argv[process.argv.indexOf('--received')+1];
    const observation=page.getByRole('region',{name:'运行观察',exact:true});
    await page.getByText(/Worker 与运行详情/).click();
    await observation.getByText(/Worker 已接手/).waitFor();
    await observation.getByText(dispatch,{exact:true}).waitFor();
    await observation.getByText(/Pipeline/).waitFor();
    assert.equal(await observation.getByText(/Worker 已结束/).count(),0);
    console.log('Browser shows exact worker input receipt without calling it task completion.');
  } else if (process.argv.includes('--verified')) {
    const candidate = process.argv[process.argv.indexOf('--verified') + 1];
    assert.match(candidate, /^[a-f0-9]{40}$/);
    const feedback = conversation.getByRole('article', { name: '我的消息' })
      .filter({ has: page.getByText('Correct the fixture output', { exact: true }) });
    await feedback.locator('code').getByText(candidate, { exact: true }).waitFor();
    assert.equal(await feedback.getAttribute('aria-description'), '新候选已验证');
  } else {
    await page.getByRole('textbox', { name: '任务反馈' }).fill('Keep the local check in the acceptance evidence.');
    const posted = page.waitForResponse(
      response => response.url().endsWith('/goals/task/messages') && response.request().method() === 'POST');
    await page.getByRole('button', { name: '发送到远端' }).click();
    const response = await posted;
    assert.equal(response.status(), 200);
    const receipt = await response.json();
    assert.equal(receipt.state, 'received');
    await conversation.getByText('Keep the local check in the acceptance evidence.').waitFor();
    console.log(JSON.stringify(receipt));
  }
} finally {
  await browser.close();
}
