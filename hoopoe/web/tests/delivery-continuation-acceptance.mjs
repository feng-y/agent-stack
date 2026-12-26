// Invoked by test_delivery_continuation against the isolated Core with pending diff_refs.
import assert from 'node:assert/strict';
import { join } from 'node:path';
import { text } from 'node:stream/consumers';
import { chromium } from 'playwright-core';

const launch = (await text(process.stdin)).trim();
const origin = new URL(launch).origin;
const args = process.argv.slice(2);
const option = flag => args.includes(flag) ? args[args.indexOf(flag) + 1] : undefined;
const goal = option('--task') ?? 'task';
const channel = option('--channel');
const feedback = option('--feedback');
const browser = await chromium.launch({
  executablePath: process.env.CHROME || '/usr/bin/google-chrome', args: ['--no-sandbox'],
});
try {
  const page = await browser.newPage({viewport: {width: 1440, height: 900}});
  page.setDefaultTimeout(10000);
  await page.goto(launch);
  await page.waitForFunction(() => !location.hash);
  const shot = async file => {
    if (process.env.HOOPOE_TEST_SCREENSHOTS) await page.screenshot({path: join(process.env.HOOPOE_TEST_SCREENSHOTS, file + '.png')});
  };
  const button = name => page.getByRole('button', { name, exact: true });
  const sidebar = page.getByRole('navigation', { name: '项目与任务' });
  const readPost = async (suffix, click) => {
    const response = page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname.endsWith(suffix));
    await click();
    const result = await response;
    assert.equal(result.status(), 200, await result.text());
    return result.json();
  };
  if (args.includes('--admit')) {
    const [repo, trees] = args.slice(1);
    const workspace = page.getByRole('combobox', { name: '工作区', exact: true });
    await workspace.selectOption('fixture-host');
    const connected = page.getByRole('banner').getByText('已连接', { exact: true });
    await connected.waitFor();
    assert.match(await connected.getAttribute('title'), /^Core v\S+/);
    await page.getByText('此工作区还没有 Channel', { exact: true }).waitFor();
    assert.equal(new URL(page.url()).searchParams.get('machine'), 'fixture-host');
    await shot('workflow-01-first-visit');
    await workspace.selectOption('local');
    await page.getByRole('main').getByRole('button', { name: '关联已有项目', exact: true }).click();
    await page.getByText('手动填写目录', { exact: true }).click();
    await page.getByLabel('Channel 名称').fill('fixture');
    await page.getByLabel('源 repo 路径').fill(repo);
    await page.getByLabel('worktree 根目录').fill(trees);
    assert.deepEqual(await readPost('/machines/local/channels', () => button('关联').click()),
      { name: 'fixture', repo, worktreeRoot: trees });
    await page.getByRole('link', { name: '设置', exact: true }).click();
    await page.getByRole('navigation', { name: '设置', exact: true }).getByRole('button', { name: '本机', exact: true }).click();
    await button('Pipeline').click();
    await page.getByRole('button', { name: /rook-delivery@1/ }).click();
    assert.equal((await readPost('/machines/local/pipeline-default', () => button('保存默认 Pipeline').click())).defaultPipeline, 'rook-delivery@1');
    await page.reload();
    await page.getByRole('list', { name: '模板阶段' }).getByText('Review', { exact: true }).waitFor();
    await page.getByRole('button', { name: /rook-delivery@1 · 当前默认/ }).waitFor();
    await button('返回工作台').click();
    await button('打开 fixture 项目').click();
    await button('交办任务').click();
    const form = page.getByRole('dialog', { name: '交办任务 · fixture' });
    await form.getByText('Rook 研发交付 · rook-delivery@1', { exact: true }).waitFor({ state: 'attached' });
    assert.equal(await form.getByLabel('交付 Pipeline').inputValue(), 'rook-delivery@1');
    await form.getByLabel('任务名').fill('Delivery workspace fixture');
    await form.getByLabel('交付目标').fill('repair');
    await form.getByLabel('验收条件').fill('Check the exact candidate');
    await form.getByLabel('范围').selectOption('develop');
    const task = await readPost('/machines/local/tasks', () => button('创建任务（不启动）').click());
    assert.equal(task.started, false);
    await page.getByRole('heading', { name: task.title, exact: true }).waitFor();
    const route = new URL(page.url());
    assert.equal(route.searchParams.get('thread'), task.thread);
    assert.equal(route.searchParams.get('channel'), 'fixture');
    await page.getByRole('textbox', { name: '任务反馈' }).fill('Retain the exact candidate and verification evidence.');
    const receipt = await readPost(`/goals/${task.thread}/messages`, () => button('发送到远端').click());
    assert.equal(receipt.target, 'Task');
    assert.equal(receipt.taskId, task.thread);
    await page.getByRole('log', { name: '监管与关键进展' })
      .getByText('Retain the exact candidate and verification evidence.', { exact: true }).waitFor();
    await shot('workflow-02-admitted-task');
    console.log(JSON.stringify({ task: task.thread, profile: receipt.profileId,
      feedback: receipt.messageId, channel: 'fixture', pipeline: 'rook-delivery@1', workspaces: ['fixture-host', 'local'] }));
  } else {
    const taskState = page.waitForResponse(response =>
      response.ok() && response.url() === origin + `/api/chief/v1/machines/local/goals/${goal}/state`);
    if (channel) {
      // Entering the Workspace opens its only Thread and unfolds the project; acting earlier would race with that.
      await page.waitForURL(url => url.searchParams.get('thread') === goal);
      await sidebar.getByRole('button', { name: 'Delivery workspace fixture', exact: true }).click();
      assert.equal(new URL(page.url()).searchParams.get('thread'), goal);
    } else await page.goto(origin + `/?machine=local&thread=${goal}`);
    const snapshot = await (await taskState).json();
    if (feedback) {
      assert.equal(snapshot.messages.filter(message => message.id === 'input:' + feedback).length, 1);
      await page.getByRole('log', { name: '监管与关键进展' })
        .getByText('Retain the exact candidate and verification evidence.', { exact: true }).waitFor();
    }
    const strip = page.getByRole('region', {name: '任务进展'});
    const context = page.getByRole('complementary', {name: '任务详情'});
    const supervision = context.getByRole('region', {name: '后台监督'});
    if (process.argv.includes('--verified')) {
      const stage = snapshot.thread.pipeline.stages.find(item => item.id === 'review');
      assert.equal(stage.status, 'completed');
      const delivery = page.getByRole('button', {name: '查看交付', exact: true});
      const output = page.getByRole('dialog', {name: '任务进展详情'}).getByRole('region', {name: '阶段回执'});
      const openReceipt = async () => {
        await delivery.click();
        await output.getByText(`Review · Core 回执 · ${stage.receipt.candidate.slice(0, 10)}`, { exact: true }).click();
        await output.getByText(stage.receipt.candidate, { exact: true }).last().waitFor();
      };
      await openReceipt();
      await page.reload();
      const pipeline = snapshot.thread.pipeline;
      const current = pipeline.stages.find(item => item.id === pipeline.currentId);
      const nextStage = current ?? pipeline.stages.find(item => item.status === 'pending');
      await strip.locator('.peer-task-strip-line strong').filter({hasText: current ? current.title : '待开始 · ' + nextStage.title}).waitFor();
      await openReceipt();
      await shot('workflow-review-recovered');
      console.log(`PASS Workbench browser: Review receipt ${stage.receipt.candidate} retained after reopen`);
    } else if (process.argv.includes('--paused')) {
      await supervision.getByText('后台监督 · 已暂停').waitFor();
      assert.equal(await supervision.getByText('上次核对').locator('time').count(), 1);
      assert.equal(await supervision.getByText('下次核对').count(), 0);
      assert.equal(snapshot.thread.supervision.nextCheckAt, undefined);
      console.log('PASS Workbench browser: paused supervision retains the last check');
    } else {
      await strip.locator('.peer-task-strip-line strong').filter({hasText: 'Review'}).waitFor();
      await supervision.getByText('后台监督 · 等待核对').waitFor();
      await shot('workflow-review-waiting');
      await strip.getByRole('button', { name: /查看 Pipeline/ }).click();
      const progress = page.getByRole('dialog', { name: '阶段与证据' });
      const local = progress.getByText(/本地独立复审通过/);
      await local.waitFor();
      assert.match(await local.getAttribute('title'), /^[a-f0-9]{40}$/);
      const formal = progress.getByRole('listitem').filter({hasText: 'Review'});
      assert.equal(await formal.getAttribute('data-state'), 'pending');
      assert.equal(await progress.locator('.peer-progress-bar .peer-status').getAttribute('data-state'), 'active');
      await progress.getByText(/waiting for the known GitLab MR/).waitFor();
      await progress.getByRole('button', { name: '关闭阶段与证据' }).click();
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
      await page.setViewportSize({ width: 390, height: 844 });
      await strip.locator('.peer-task-strip-line strong').filter({hasText: 'Review'}).waitFor();
      await shot('workflow-review-waiting-narrow');
      await page.getByRole('button', { name: '展开任务详情' }).click();
      await supervision.getByText('下次核对').waitFor();
      console.log(`PASS Workbench browser: local Review, pending formal Review, active Todo, timer ${due} due`);
    }
  }
} finally {
  await browser.close();
}
