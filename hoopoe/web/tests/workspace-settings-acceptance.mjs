import assert from 'node:assert/strict';
import { join } from 'node:path';
import { text } from 'node:stream/consumers';
import { chromium } from 'playwright-core';
import { WORKBENCH_PANELS } from '../src/host/workbenchLayout.ts';

const launch = (await text(process.stdin)).trim();
const [worktreeRoot, port, existingTask] = process.argv.slice(2);
const browser = await chromium.launch({
  executablePath: process.env.CHROME || '/usr/bin/google-chrome', args: ['--no-sandbox'],
});
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  context.setDefaultTimeout(20000);
  let page = await context.newPage();
  const button = name => page.getByRole('button', { name, exact: true });
  const read = async (path, click, method = 'POST') => {
    const pending = page.waitForResponse(r => r.request().method() === method
      && new URL(r.url()).pathname.endsWith('/machines/fixture-host/' + path));
    await click();
    const response = await pending;
    assert.equal(response.status(), 200, await response.text());
    return response.json();
  };
  const shot = async file => {
    if (process.env.HOOPOE_TEST_SCREENSHOTS) await page.screenshot({ path: join(process.env.HOOPOE_TEST_SCREENSHOTS, file + '.png') });
  };
  const sidebar = () => page.getByRole('navigation', { name: '项目与任务' });
  const workspace = () => page.getByRole('combobox', { name: '工作区', exact: true });
  const assertWorkspace = async id => {
    await workspace().locator(`option[value="${id}"]:checked`).waitFor({ state: 'attached' });
    await page.getByRole('banner').getByText('已连接').waitFor();
  };
  const role = 'Review the sample changes and record the exact verification evidence.';
  const common = 'Always include the fixture test result.';
  const project = 'For this repo, keep the acceptance note in the fixture evidence.';

  await page.goto(launch);
  await page.waitForFunction(() => !location.hash);
  await assertWorkspace('local');
  await workspace().selectOption('fixture-host');
  await assertWorkspace('fixture-host');
  await page.getByRole('link', { name: '设置', exact: true }).click();
  await button('默认打开 Fixture Core').click();
  const binding = page.getByRole('region', { name: '已登记工作区' });
  assert.equal(await binding.getByLabel('Core ID').isVisible(), false);
  await binding.getByRole('list', { name: '工作区' }).getByText(/fixture-ssh · 已连接.*默认打开/).waitFor();
  await shot('settings-01-workspace');

  await button('返回工作台').click();
  await button('打开 fixture 项目').click();
  const taskDialog = page.getByRole('dialog', { name: '交办任务 · fixture' });
  await button('交办任务').click();
  await taskDialog.getByLabel('任务名').fill('Authorized startup fixture');
  await taskDialog.getByLabel('交付目标').fill('Verify task startup admission');
  await taskDialog.getByLabel('验收条件').fill('Use the owning Core default');
  await taskDialog.getByLabel('范围').selectOption('develop');
  const authorized = await read('tasks', () => button('创建任务（不启动）').click());
  assert.equal(authorized.started, false);
  const progress = () => page.getByRole('region', { name: '任务进展' });
  await progress().locator('.peer-task-strip-next').getByText('所属工作区未配置默认主控执行入口。', { exact: false }).waitFor();
  const authorizedUrl = page.url();
  assert.equal(new URL(authorizedUrl).searchParams.get('thread'), authorized.thread);
  assert.equal(await progress().getByRole('button', { name: '启动 Hoopoe', exact: true }).count(), 0);
  await shot('task-start-01-missing-default');
  await progress().getByRole('button', { name: '打开默认执行设置' }).click();
  assert.equal(new URL(page.url()).searchParams.get('thread'), authorized.thread);
  await button('手动填写端口').click();
  await page.getByRole('spinbutton', { name: 'Magpie 端口' }).fill(port);
  const probe = await read('magpie-config', () => button('检查连接').click());
  assert.deepEqual(probe, { saved: false, port: Number(port), modelCount: 2 });
  assert.equal((await read('magpie-config', () => button('保存').click())).saved, true);
  const defaults = name => page.getByRole('form', { name: name + '的默认执行' });
  const assertDefault = async name => {
    await defaults(name).getByLabel(name + '的Runtime').locator('option[value="claude-code"]:checked').waitFor({ state: 'attached' });
    assert.equal(await defaults(name).getByLabel(name + '的Provider').inputValue(), 'dummy');
    assert.equal(await defaults(name).getByLabel(name + '的模型').inputValue(), 'dummy/model');
    assert.equal(await defaults(name).getByRole('button', { name: '保存' }).count(), 0);
  };
  const saveRuntime = async (role, name) => {
    const row = defaults(name);
    await row.getByLabel(name + '的Runtime').selectOption('claude-code');
    await row.getByLabel(name + '的Provider').selectOption('auto');
    assert.equal(await row.getByRole('button', { name: '保存' }).isDisabled(), true);
    const providerField = row.getByLabel(name + '的Provider');
    const modelField = row.getByLabel(name + '的模型');
    await modelField.selectOption('auto/group');
    await providerField.selectOption('dummy');
    assert.equal(await modelField.inputValue(), '');
    assert.equal(await modelField.locator('option[value="auto/group"]').count(), 0);
    assert.equal(await row.getByRole('button', { name: '保存' }).isDisabled(), true);
    await modelField.selectOption('dummy/model');
    const saved = (await read('runtime-default', () => row.getByRole('button', { name: '保存' }).click()))[role];
    await row.getByText('已保存，下一个新任务生效。').waitFor();
    await assertDefault(name);
    assert.equal(saved.source, 'magpie');
    assert.equal(saved.model, 'dummy/model');
    return saved;
  };
  const chief = await saveRuntime('chief', '主控');
  const runtime = await saveRuntime('development', '开发');
  await button('返回工作台').click();
  assert.equal(page.url(), authorizedUrl);
  const start = progress().getByRole('button', { name: '启动 Hoopoe', exact: true });
  await start.waitFor();
  await button('查看 Pipeline ↗').click();
  assert.equal(await button('选择执行入口').count(), 0);
  await button('关闭阶段与证据').click();
  await shot('task-start-02-authorized');
  const started = await read(`goals/${authorized.thread}/start-chief`, () => start.click());
  assert.equal(started.state, 'blocked'); // CHIEF_HC points to /usr/bin/false in this fixture.
  assert.ok(started.reason);
  await page.reload();
  await progress().locator('.peer-task-strip-line').getByText('启动受阻', { exact: true }).waitFor();
  await progress().getByRole('status').filter({ hasText: started.reason }).waitFor();

  await page.getByRole('link', { name: '设置', exact: true }).click();
  await page.getByRole('navigation', { name: '设置', exact: true }).getByRole('button', { name: 'Fixture Core', exact: true }).click();
  await button('模型与默认执行').click();
  const executionUrl = page.url();
  await assertDefault('主控');
  await assertDefault('开发');
  await shot('settings-02-execution');

  await button('Pipeline').click();
  await page.getByRole('button', { name: /rook-delivery@1/ }).click();
  const pipeline = await read('pipeline-default', () => button('保存默认 Pipeline').click());
  assert.equal(pipeline.defaultPipeline, 'rook-delivery@1');

  await page.getByRole('link', { name: 'Bots', exact: true }).click();
  await page.getByRole('navigation', { name: 'Bot 列表' }).getByRole('button', { name: /^开发 Bot/ }).click();
  await button('编辑').click();
  const files = page.getByRole('navigation', { name: '文件' });
  await page.getByRole('textbox', { name: '职责', exact: true }).fill(role);
  assert.equal((await read('bot-settings', () => button('保存').click())).text, role);
  await button('编辑').click();
  await files.getByRole('button', { name: /^记忆/ }).click();
  await page.getByRole('textbox', { name: '记忆', exact: true }).fill(common);
  assert.equal((await read('bot-settings', () => button('保存').click())).text, common);

  await page.getByRole('link', { name: '任务', exact: true }).click();
  if (await button('返回工作台').count()) await button('返回工作台').click();
  await button('打开 fixture 项目').click();
  await button('项目设置').click();
  await button('编辑 fixture 目录').click();
  await page.getByRole('dialog', { name: '编辑 fixture 目录' })
    .getByLabel('worktree 根目录（已有目录）').fill(worktreeRoot);
  const channel = await read('channels', () => button('保存目录绑定').click());
  assert.equal(channel.worktreeRoot, worktreeRoot);
  const projectRegion = () => page.getByRole('region', { name: '项目目录' });
  await projectRegion().getByText(worktreeRoot, { exact: true }).waitFor();
  await button('修改项目记忆').click();
  await page.getByRole('textbox', { name: '项目记忆' }).fill(project);
  const memory = await read('channels/fixture/bot-settings', () => button('保存项目记忆').click());
  assert.equal(memory.text, project);
  const projectUrl = page.url();

  await page.close();
  page = await context.newPage();
  await page.goto(new URL('/', launch).href);
  await assertWorkspace('fixture-host');
  await page.goto(projectUrl);
  await projectRegion().getByText(worktreeRoot, { exact: true }).waitFor();
  await button('修改项目记忆').click();
  const projectMemory = () => page.getByRole('textbox', { name: '项目记忆', exact: true });
  await projectMemory().waitFor();
  assert.equal(await projectMemory().inputValue(), project);
  await shot('settings-03-project-readback');
  const assertNarrowSettings = async () => {
    await projectMemory().waitFor();
    assert.equal(await projectMemory().inputValue(), project);
    assert.ok((await projectMemory().boundingBox()).width > 280);
    assert.equal(await page.locator('.peer-bar:visible').count(), 1);
    assert.equal(await page.getByRole('heading', { name: '项目设置', level: 1, exact: true }).count(), 1);
  };
  await page.setViewportSize({ width: 390, height: 844 });
  await assertNarrowSettings();
  await shot('settings-03-project-readback-narrow');
  await page.reload();
  await button('修改项目记忆').click();
  await assertNarrowSettings();
  await page.setViewportSize({ width: 1440, height: 900 });

  await page.goto(executionUrl);
  await page.getByRole('region', { name: 'Magpie' }).getByText('已连接', { exact: true }).waitFor();
  await page.getByText('http://127.0.0.1:' + port, { exact: true }).waitFor();
  await assertDefault('主控');
  await assertDefault('开发');
  await button('Pipeline').click();
  await page.getByRole('list', { name: '模板阶段' }).getByText('Review', { exact: true }).waitFor();
  assert.equal(await page.getByRole('button', { name: /rook-delivery@1 · 当前默认/ }).getAttribute('aria-pressed'), 'true');
  await shot('settings-04-pipeline-readback');
  for (const width of [1512, 2560, 390]) {
    await page.setViewportSize({width, height: 900});
    for (const section of ['工作区', '项目', '模型与默认执行', 'Pipeline']) {
      if (section === '项目') await page.getByRole('navigation', { name: '设置', exact: true }).getByRole('button', { name: 'Fixture Core', exact: true }).click();
      await button(section).click();
      const panel = page.locator('.peer-settings-v4');
      await panel.getByRole('heading', {level: 1}).waitFor();
      assert.equal(await panel.evaluate(el => el.scrollWidth <= el.clientWidth + 1), true, section + ' at ' + width);
    }
  }
  await page.setViewportSize({width:1440, height:900});
  await page.getByRole('link', { name: 'Bots', exact: true }).click();
  await page.getByRole('navigation', { name: 'Bot 列表' }).getByRole('button', { name: /^开发 Bot/ }).click();
  await button('编辑').click();
  assert.equal(await page.getByRole('textbox', { name: '职责', exact: true }).inputValue(), role);
  await page.getByRole('navigation', { name: '文件' }).getByRole('button', { name: /^记忆/ }).click();
  assert.equal(await page.getByRole('textbox', { name: '记忆', exact: true }).inputValue(), common);
  // The list of Tasks comes late: a project the person has opened by then stays open.
  let listed, held = 0;
  const release = new Promise(done => { listed = done; });
  const slow = async route => { held += 1; await release; await route.continue(); };
  await page.route(/\/machines\/fixture-host\/goals$/, slow);
  await page.getByRole('link', { name: '任务', exact: true }).click();
  const back = button('返回工作台');
  await back.or(button('打开 fixture 项目')).first().waitFor();
  if (await back.count()) await back.click();

  await button('打开 fixture 项目').click();
  await button('项目设置').waitFor();
  assert.ok(held > 0, 'the list of Tasks was read again');
  await read('goals', async () => listed(), 'GET');
  await button('交办任务').click();
  const task = page.getByRole('dialog', { name: '交办任务 · fixture' });
  await task.getByText('Rook 研发交付 · rook-delivery@1', { exact: true }).waitFor({ state: 'attached' });
  assert.equal(await task.getByLabel('交付 Pipeline').inputValue(), 'rook-delivery@1');
  await task.getByLabel('任务名').fill('Remote settings fixture');
  await task.getByLabel('交付目标').fill('Observe the sample behavior');
  await task.getByLabel('验收条件').fill('Keep evidence from the fixture');
  const created = await read('tasks', () => button('创建任务（不启动）').click());
  assert.equal(created.started, false);
  await page.getByRole('heading', { name: 'Remote settings fixture' }).waitFor();
  const route = new URL(page.url());
  assert.equal(route.searchParams.get('machine'), 'fixture-host');
  assert.equal(route.searchParams.get('thread'), created.thread);
  const state = await page.evaluate(async id => (await fetch(
    `/api/chief/v1/machines/fixture-host/goals/${id}/state`)).json(), created.thread);
  assert.equal(state.thread.pipeline.id, pipeline.defaultPipeline);
  assert.equal(state.thread.runtimeBindings.development.ref, runtime.ref);
  assert.equal(state.thread.runtimeBindings.chief.ref, chief.ref);
  const chiefEditor = page.getByRole('textbox', {name:'任务反馈'});
  const chiefSkills = await read('goals/' + created.thread + '/skills', () => chiefEditor.fill('$fixture-claude'), 'GET');
  assert.equal(chiefSkills.prefix, '/');
  await page.getByRole('option', {name:/fixture-claude/}).click();
  assert.equal(await chiefEditor.inputValue(), '/fixture-claude ');
  await chiefEditor.fill('');
  assert.ok(state.thread.developmentBot.version);
  assert.equal(state.thread.workbenchStart, 'observe');
  await progress().locator('.peer-task-strip-line').getByText('已登记，未启动', { exact: true }).waitFor();
  assert.equal(await progress().getByRole('button', { name: '启动 Hoopoe', exact: true }).count(), 0);
  const denied = await page.evaluate(async ({ id, profile }) => (await fetch(
    `/api/chief/v1/machines/fixture-host/goals/${id}/start-chief`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ profile }),
    })).status, { id: created.thread, profile: state.served.profileId });
  assert.equal(denied, 403);
  await shot('settings-05-adopted-defaults');
  const writes = [];
  context.on('request', request => {
    if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(request.method()) && new URL(request.url()).pathname.startsWith('/api/chief/v1/')) {
      writes.push(new URL(request.url()).pathname);
    }
  });
  assert.equal(await sidebar().getByText('本机操作者', { exact: true }).count(),0);
  assert.equal(await sidebar().getByRole('button', { name: '开发 Bot', exact: true }).count(), 0);
  assert.equal(await sidebar().getByRole('button', { name: /工作区设置|新增工作区/ }).count(), 0);
  assert.equal(await sidebar().locator('footer').count(), 0);
  await page.getByRole('link', { name: '设置', exact: true }).waitFor();
  const folder = name => sidebar().getByRole('button', { name, exact: true });
  // A project without Threads has nothing to unfold: its name opens it.
  await folder('other').click();
  await page.getByRole('heading', { name: 'other', exact: true }).waitFor();
  if (await folder('fixture').getAttribute('aria-expanded') === 'false') await folder('fixture').click();
  await folder('置顶 other').click();
  assert.equal(await folder('置顶 other').getAttribute('aria-pressed'), 'true');
  assert.equal(await sidebar().getByRole('button', { name: /^(other|fixture)$/ }).first().getAttribute('aria-label'), 'other');

  const original = await page.evaluate(async id => {
    const response = await fetch(`/api/chief/v1/machines/fixture-host/goals/${id}/state`);
    return response.json();
  }, existingTask);
  const control = () => sidebar().getByRole('group', { name: 'fixture 的任务' }).getByRole('button', { name: 'Control task' });
  await control().click();
  await page.getByRole('heading', { name: 'Control task', exact: true }).waitFor();
  assert.equal(new URL(page.url()).searchParams.get('thread'), existingTask);
  const sameTask = page.url();
  await button('折叠侧栏').click();
  await sidebar().waitFor({ state: 'hidden' });
  await page.close();
  page = await context.newPage();
  await page.goto(sameTask);
  await sidebar().waitFor({ state: 'hidden' });
  await button('展开侧栏').click();
  await assertWorkspace('fixture-host');
  assert.equal(await folder('置顶 other').getAttribute('aria-pressed'), 'true');
  assert.equal(await control().getAttribute('aria-current'), 'page');
  await page.getByRole('heading', { name: 'Control task', exact: true }).waitFor();
  await shot('workflow-step1-desktop');

  const twoFrames = () => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const box = selector => page.locator(selector).boundingBox();
  const {navigation:navPanel,details:detailsPanel}=WORKBENCH_PANELS;
  for (const [width, height] of [[1512, 945], [2560, 1440]]) {
    const left=navPanel.initial,right=detailsPanel.initial,rail=60;
    await page.setViewportSize({width, height});
    await twoFrames();
    const header = await box('header.peer-bar');
    const thread = await box('.peer-thread');
    assert.deepEqual(header, {x: rail, y: 0, width: width - rail, height: 48});
    assert.deepEqual(thread, {x: rail + left, y: 48, width: width - rail - left - right, height: height - 48});
    assert.equal((await box('.peer-tasks')).width, left);
    assert.equal((await box('.peer-agents')).width, right);
    // One centred column: the composer and the messages above.
    const composer = await box('.peer-compose');
    const log = await box('.peer-log');
    assert.ok(log.height >= thread.height * 0.9, JSON.stringify({log,thread}));
    assert.ok(composer.height <= 56, JSON.stringify(composer));
    const messages = await box('.peer-conversation');
    for (const part of [composer, messages]) assert.equal(part.x + part.width / 2, thread.x + thread.width / 2);
    const column = width >= 2000 ? 960 : 720; // ui/controls.css
    assert.deepEqual([composer.width, messages.width], [column + 32, column]);
    assert.equal(composer.y + composer.height, height - 12);
    await shot(`workflow-task-${width}`);
  }

  await page.setViewportSize({ width: 390, height: 844 });
  await twoFrames();
  const draft = '未发送的任务反馈';
  const composer = page.getByRole('textbox', {name:'任务反馈'});
  const skills = await read('goals/' + existingTask + '/skills', () => composer.fill('$fixture-aud'), 'GET');
  assert.ok(skills.skills.some(s => s.name === 'fixture-audit'));
  await page.getByRole('option', {name:/fixture-audit/}).waitFor();
  await composer.press('Escape');
  await composer.fill(draft);
  const sheet = { x: 48, y: 48, width: 342, height: 796 }; // beside the rail
  await button('展开任务详情').click();
  assert.deepEqual(await box('.peer-agents'), sheet);
  assert.equal(await page.locator('.peer-thread').getAttribute('inert'), '');
  await shot('workflow-task-phone-details');
  await button('折叠任务详情').click();
  assert.equal(await composer.inputValue(), draft);
  await button('展开侧栏').click();
  await assertWorkspace('fixture-host');
  assert.deepEqual(await box('.peer-tasks'), sheet);
  assert.equal(await page.locator('.peer-thread').getAttribute('inert'), '');
  assert.equal(await control().getAttribute('aria-current'), 'page');
  await shot('workflow-step1-narrow-sidebar');
  await control().click();
  await sidebar().waitFor({ state: 'hidden' });
  assert.equal(page.url(), sameTask);
  assert.equal(await composer.inputValue(), draft);
  await composer.clear();
  await shot('workflow-step1-narrow-task');

  await button('展开侧栏').click();
  await workspace().selectOption('local');
  await page.getByRole('main').getByRole('button', { name: '关联已有项目', exact: true }).waitFor();
  await button('展开侧栏').click();
  await assertWorkspace('local');
  assert.equal(await folder('fixture').count(), 0);
  assert.equal(new URL(page.url()).searchParams.get('thread'), null);
  await workspace().selectOption('fixture-host');
  await button('展开侧栏').click();
  await assertWorkspace('fixture-host');
  assert.equal(await folder('置顶 other').getAttribute('aria-pressed'), 'true');
  // Entering a Workspace opens the Thread that needs the user most, so its project is already unfolded.
  await control().click();
  await page.getByRole('heading', { name: 'Control task', exact: true }).waitFor();
  assert.equal(page.url(), sameTask);
  assert.deepEqual(writes, []);
  const navigation = { task: existingTask, profile: original.served.profileId, workspaces: ['local', 'fixture-host'], navigationWrites: writes.length };

  // Complete one real workspace template lifecycle without touching the existing task.
  await page.setViewportSize({width:1512,height:900});
  await page.getByRole('link', { name: '设置', exact: true }).click();
  await page.getByRole('navigation', { name: '设置', exact: true }).getByRole('button', { name: 'Fixture Core', exact: true }).click();
  await button('Pipeline').click();
  const defaultChoice = page.getByRole('button',{name:/rook-delivery@1/});
  assert.match(await defaultChoice.textContent(), /当前默认/);
  const catalog = page.getByRole('region',{name:'工作区 Pipeline 生命周期'});
  await catalog.getByRole('button',{name:'新建 Pipeline'}).click();
  const pipelineDraft = catalog.getByRole('form',{name:'Pipeline 草稿'});
  await pipelineDraft.getByLabel('模板标识').fill('fixture-delivery');
  await pipelineDraft.getByLabel('模板名称').fill('Fixture delivery');
  await pipelineDraft.getByLabel('阶段标识').fill('verify');
  await pipelineDraft.getByLabel('阶段名称').fill('Verification');
  await pipelineDraft.getByLabel('验收条件').fill('Link verification artifact');
  await pipelineDraft.getByRole('checkbox',{name:/允许 Chief 代为验收/}).check();
  const saved = await read('pipeline-templates',()=>button('保存草稿').click());
  assert.equal(saved.draft.chiefAccepts,true);
  assert.equal(saved.draft.name,'Fixture delivery');
  assert.equal(saved.versions.length,0);
  assert.equal(await page.getByRole('list',{name:'模板列表'}).getByText('Fixture delivery').count(),0);
  await catalog.getByText('Fixture delivery · fixture-delivery',{exact:true}).click();
  await button('发布草稿').click();
  const published = await read('pipeline-templates',()=>button('确认发布').click());
  const version=published.versions[0];
  assert.equal(version.id,'workspace-fixture-delivery@1');
  assert.equal(version.state,'published');
  await page.getByRole('button',{name:/workspace-fixture-delivery@1/}).first().waitFor();
  assert.match(await defaultChoice.textContent(), /当前默认/);
  const choice = () => page.getByRole('list',{name:'模板列表'}).getByRole('button',{name:/workspace-fixture-delivery@1/});
  await choice().click();
  await page.getByRole('list',{name:'模板阶段'}).getByText('Link verification artifact').waitFor();
  await page.getByText('最终验收：Chief 可代为验收').first().waitFor();
  assert.equal((await read('pipeline-default',()=>button('保存默认 Pipeline').click())).defaultPipeline,version.id);
  await page.reload();
  await page.getByRole('button',{name:/workspace-fixture-delivery@1 · 当前默认/}).waitFor();
  await defaultChoice.click();
  assert.equal((await read('pipeline-default',()=>button('保存默认 Pipeline').click())).defaultPipeline,'rook-delivery@1');
  await catalog.getByText('Fixture delivery · fixture-delivery',{exact:true}).click();
  await button('停用 '+version.id).click();
  const retired = await read('pipeline-templates',()=>button('确认停用').click());
  assert.equal(retired.versions[0].state,'retired');
  await choice().waitFor({state:'detached'});
  await catalog.getByText(version.id+' · 已停用',{exact:true}).waitFor();
  const unchanged = await page.evaluate(async id => (await fetch(`/api/chief/v1/machines/fixture-host/goals/${id}/state`)).json(),existingTask);
  assert.equal(unchanged.thread.pipeline.id,original.thread.pipeline.id);
  await shot('settings-05-pipeline-lifecycle');

  console.log(JSON.stringify({
    browser: browser.version(), channel, pipeline: state.thread.pipeline.id,
    bot: state.thread.developmentBot, runtime: state.thread.runtimeBindings,
    startup: { task: authorized.thread, receipt: started, observeDenied: denied },
    task: created.thread, profile: state.served.profileId, role, common, project,
    navigation, templateLifecycle:{version:version.id, state:retired.versions[0].state}, provider: { port: Number(port), modelCount: probe.modelCount }, route: route.pathname + route.search,
  }));
} finally {
  await browser.close();
}
