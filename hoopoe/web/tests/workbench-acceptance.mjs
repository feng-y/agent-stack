import assert from 'node:assert/strict';
import { join } from 'node:path';
import { text } from 'node:stream/consumers';
import { chromium } from 'playwright-core';

const launch = (await text(process.stdin)).trim();
const [repo, worktrees] = process.argv.slice(2);
const browser = await chromium.launch({
  executablePath: process.env.CHROME || '/usr/bin/google-chrome', args: ['--no-sandbox'],
});
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  let page = await context.newPage();
  context.setDefaultTimeout(22000);
  const api = path => '/api/chief/v1/machines/local/' + path;
  const response = (path, method = 'GET') => page.waitForResponse(r =>
    new URL(r.url()).pathname === api(path) && r.request().method() === method);
  const read = async pending => {
    const actual = await pending;
    assert.equal(actual.status(), 200);
    return actual.json();
  };
  const shot = async name => {
    if (process.env.HOOPOE_TEST_SCREENSHOTS) {
      await page.screenshot({ path: join(process.env.HOOPOE_TEST_SCREENSHOTS, name + '.png') });
    }
  };

  await page.goto(new URL(launch).origin);
  const connect = page.getByRole('button', {name:'连接本机 Core'});
  await connect.waitFor();
  assert.equal(await page.getByText('hoopoe-core open').isVisible(), false);
  await page.route('**/session/open', route => route.fulfill({status:202, json:{opened:true}}));
  await connect.click();
  await page.getByText(/请查看默认浏览器/).waitFor();
  assert.equal(await connect.isVisible(), true);
  const opened = await context.newPage();
  await opened.goto(launch);
  await opened.waitForFunction(() => !location.hash);
  await opened.getByText('此工作区还没有 Channel').waitFor();
  await opened.close();
  await page.getByText('此工作区还没有 Channel').waitFor();
  assert.equal(await page.getByRole('button', { name: '交办任务', exact: true }).count(), 0);
  await shot('01-empty-workspace');

  await page.getByRole('link', { name: '设置', exact: true }).click();
  await page.getByRole('navigation', { name: '设置', exact: true }).getByRole('button', { name: '本机', exact: true }).click();
  const readingChoices = response('runtime-choices');
  await page.getByRole('button', { name: '模型与默认执行', exact: true }).click();
  const choices = await read(readingChoices);
  const provider = page.getByRole('region', { name: 'Magpie' });
  await provider.getByText('已连接', { exact: true }).waitFor();
  await provider.getByText(choices.magpieProvider.endpoint, { exact: true }).waitFor();
  assert.equal(choices.magpieProvider.models.length, 2);
  assert.equal(choices.nativeStartup, 'not-tested');
  const native = choices.choices.filter(c => c.source === 'native');
  assert.deepEqual(native.map(c => c.name).sort(), ['Claude Code', 'Codex']);
  const entries = page.getByRole('region', { name: '可用的执行入口' }).getByRole('listitem');
  for (const choice of native) {
    await entries.filter({ hasText: choice.name + '原生程序' }).getByText(choice.ready ? '可用' : '未安装', { exact: true }).waitFor();
  }
  await shot('02-owner-core-settings');
  await page.getByRole('button', {name:'添加 Provider'}).click();
  const add = page.getByRole('form', {name:'添加 Provider'});
  await add.getByLabel('名称').fill('fixture-direct');
  await add.getByLabel('协议').selectOption('anthropic');
  await add.getByLabel('Base URL').fill(choices.magpieProvider.endpoint);
  await add.getByLabel('Token').fill('fixture-token');
  await add.getByRole('button',{name:'获取模型'}).click();
  await add.getByLabel('dummy/model').check();
  assert.equal(await add.getByLabel('模型 ID').inputValue(),'dummy/model');
  await add.getByRole('button',{name:'检测协议'}).click();
  await add.getByRole('button',{name:'Anthropic Messages'}).click();
  await add.getByRole('button',{name:'测试连接'}).click();
  await add.getByText(/连接测试通过/).waitFor();
  await add.getByLabel('模型 ID').fill('org/test, other');
  const savedProvider = response('providers', 'POST');
  await add.getByRole('button', {name:'保存 Provider'}).click();
  assert.deepEqual(await read(savedProvider), {saved:'fixture-direct'});
  const chief = page.getByRole('form', {name:'主控的默认执行'});
  await chief.getByLabel('主控的Runtime').selectOption('claude-code');
  await chief.getByLabel('主控的Provider').selectOption(':direct-fixture-direct');
  await chief.getByText('请选择模型后再保存。').waitFor();
  await chief.getByLabel('主控的模型').selectOption('org/test');
  const savedDefault = response('runtime-default', 'POST');
  await chief.getByRole('button', {name:'保存', exact:true}).click();
  assert.equal((await read(savedDefault)).chief.model, 'org/test');
  await page.reload();
  await chief.getByLabel('主控的模型').locator('option:checked').filter({hasText:'org/test'}).waitFor({state:'attached'});
  await chief.getByLabel('主控的Runtime').selectOption('');
  const clear = response('runtime-default', 'POST');
  await chief.getByRole('button', {name:'保存', exact:true}).click();
  assert.equal((await read(clear)).chief, undefined);
  const direct = page.getByRole('region',{name:'直连 Provider'});
  await direct.getByRole('button',{name:'编辑 fixture-direct'}).click();
  const editing = direct.getByRole('form');
  assert.equal(await editing.getByLabel('Token').inputValue(),'');
  await editing.getByLabel('模型 ID').fill('other');
  const edited = response('providers','POST');
  await editing.getByRole('button',{name:'保存 Provider'}).click();
  assert.deepEqual(await read(edited), {saved:'fixture-direct'});
  await direct.getByText('1 个模型',{exact:true}).waitFor();
  await direct.getByRole('button',{name:'删除',exact:true}).click();
  await direct.getByRole('button',{name:'确认删除'}).click();
  await direct.getByRole('button',{name:'编辑 fixture-direct'}).waitFor({state:'detached'});
  const entry = {id:'legacy@0123456789abcdef', name:'legacy', kind:'claude-code', source:'custom',
    ready:true, models:[], modelPolicy:'hidden', configuredProvider:'dummy', configuredModel:'dummy/model'};
  await page.route('**/runtime-choices', route => route.fulfill({json:{...choices, choices:[...choices.choices, entry],
    defaults:{chief:{ref:entry.id, kind:entry.kind, source:entry.source}}}}));
  await page.reload();
  await chief.getByText(/请选择 Provider 和模型/).waitFor();
  assert.equal(await page.getByText(/legacy|已配置的入口|添加程序|沿用旧配置|由入口管理/).count(), 0);
  assert.equal(await chief.getByLabel('主控的Provider').inputValue(), '');
  await chief.getByLabel('主控的Provider').selectOption('dummy');
  const listed = async () => chief.getByLabel('主控的模型').locator('option').evaluateAll(rows => rows.map(o => o.value).filter(Boolean));
  const modelsFor = id => choices.magpieProvider.models.map(m => m.id).filter(model => model.startsWith(id + '/'));
  assert.deepEqual(await listed(), modelsFor('dummy'));
  await chief.getByLabel('主控的Provider').selectOption('auto');
  assert.equal(await chief.getByLabel('主控的模型').inputValue(), '');
  assert.deepEqual(await listed(), modelsFor('auto'));
  await chief.getByLabel('主控的模型').selectOption('auto/group');
  assert.ok(await chief.getByRole('button', {name:'保存'}).isEnabled());
  await chief.getByRole('button', {name:'取消'}).click();
  await chief.getByText(/请选择 Provider 和模型/).waitFor();
  await page.unroute('**/runtime-choices');
  await page.getByRole('button', { name: '返回工作台', exact: true }).click();

  await page.getByRole('main').getByRole('button', { name: '关联已有项目', exact: true }).click();
  await page.getByText('手动填写目录', { exact: true }).click();
  await page.getByLabel('Channel 名称').fill('fixture');
  await page.getByLabel('源 repo 路径', { exact: false }).fill(repo);
  await page.getByLabel('worktree 根目录', { exact: false }).fill(worktrees);
  const linking = response('channels', 'POST');
  await page.getByRole('button', { name: '关联', exact: true }).click();
  assert.deepEqual(await read(linking), { name: 'fixture', repo, worktreeRoot: worktrees });
  await page.getByText('fixture 还没有任务').waitFor();
  await page.getByRole('button', { name: '全部任务', exact: true }).click();
  await page.getByRole('heading', {name:'任务工作台',exact:true}).waitFor();
  assert.equal(await page.getByRole('complementary',{name:'任务详情'}).count(),0);
  await page.getByRole('button', { name: '打开 fixture 项目', exact:true }).click();
  await page.getByRole('heading', { name: 'fixture', exact: true }).waitFor();

  await shot('03-empty-channel');

  const createButton = page.getByRole('button', { name: '交办任务', exact: true });
  await context.setOffline(true);
  await page.getByText('工作区暂不可用', { exact: false }).waitFor();
  assert.equal(await createButton.isDisabled(), true);
  assert.equal(await page.getByRole('button', { name: '关联已有 repo 目录' }).isDisabled(), true);
  assert.equal(await page.getByText('fixture 还没有任务').count(), 0);
  await shot('04-channel-offline');
  await context.setOffline(false);
  await page.getByRole('button', { name: '重试', exact: true }).click();

  await page.getByRole('navigation',{name:'项目与任务'}).getByRole('button',{name:'全部任务',exact:true}).click();
  await page.getByRole('heading',{name:'任务工作台',exact:true}).waitFor();
  const readingOptions = response('task-options');
  await page.getByRole('main').getByRole('button',{name:'交办任务',exact:true}).click();
  const taskOptions = await read(readingOptions);
  const dialog = page.getByRole('dialog', { name: '交办任务 · fixture' });
  const pipeline = dialog.getByLabel('交付 Pipeline');
  assert.equal(await pipeline.inputValue(), taskOptions.defaultPipeline);
  assert.deepEqual(await pipeline.locator('option').evaluateAll(nodes =>
    nodes.map(node => ({ id: node.value, label: node.textContent }))),
  taskOptions.pipelines.map(p => ({ id: p.id, label: p.name + ' · ' + p.id })));
  const bot = taskOptions.developmentBot;
  assert.equal(await dialog.getByText('开发 Bot', { exact: false }).count(), 0); // only a Pipeline that dispatches development names one
  assert.deepEqual(Object.keys(bot).sort(), ['id', 'name', 'version']);
  await dialog.getByLabel('任务名').fill('Workbench fixture task');
  await dialog.getByLabel('交付目标').fill('Document the sample behavior');
  await dialog.getByLabel('验收条件').fill('Keep the acceptance record\nShow the current commit');
  const creating = response('tasks', 'POST');
  await dialog.getByRole('button', { name: '创建任务（不启动）' }).click();
  const created = await read(creating);
  assert.equal(created.started, false);
  assert.match(created.thread, /^task-[0-9a-f]{32}$/);
  const statePath = `goals/${created.thread}/state`;
  const heading = 'Workbench fixture task';
  await page.getByRole('heading', { name: heading, exact: true }).waitFor();
  const progress = page.getByRole('region', { name: '任务进展' });
  await progress.locator('.peer-task-strip-line').getByText(/待开始/).waitFor();
  assert.doesNotMatch(await progress.locator('.peer-task-strip-line').textContent(), /任务耗时|分钟/);
  await progress.locator('.peer-task-strip-line').getByText('已登记，未启动', { exact: true }).waitFor({ timeout: 4000 });
  await progress.locator('.peer-task-strip-next').getByText('还没有授权', { exact: false }).waitFor();
  assert.equal(await progress.getByRole('button', { name: '启动 Hoopoe', exact: true }).count(), 0);
  await progress.getByRole('button', { name: /查看 Pipeline/ }).click();
  await page.getByRole('dialog', { name: '阶段与证据' })
    .getByText(taskOptions.pipelines.find(p => p.id === taskOptions.defaultPipeline).name).waitFor();
  assert.equal(await page.getByRole('button', { name: '选择执行入口' }).count(), 0);
  await page.getByRole('button', { name: '关闭阶段与证据' }).click();
  const right = page.getByRole('complementary', { name: '任务详情' });
  await right.getByRole('region', { name: 'Pipeline 进度' }).waitFor();
  assert.equal(await page.getByRole('list', { name: '待我处理' }).count(), 0);
  await right.getByText(/Worker 与运行详情/).click();
  await right.getByRole('region', { name: '运行观察' }).waitFor();
  await right.getByText('当前没有执行中的 Agent').waitFor();
  await right.getByText(/Worker 与运行详情/).click();
  const route = new URL(page.url());
  assert.equal(route.searchParams.get('machine'), 'local');
  assert.equal(route.searchParams.get('channel'), 'fixture');
  assert.equal(route.searchParams.get('thread'), created.thread);
  await shot('05-task-thread');
  for (const [width, height] of [[1512, 945], [2560, 1440], [390, 844]]) {
    await page.setViewportSize({width, height});
    const stage = progress.locator('.peer-task-strip-line > strong');
    const pipelineButton = progress.getByRole('button', {name: /查看 Pipeline/});
    if (width === 390) await page.getByRole('button', { name: '展开任务详情' }).click();
    await pipelineButton.waitFor();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    if (width === 390) {
      await stage.evaluate(el => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      const stageBox = await stage.boundingBox();
      const buttonBox = await pipelineButton.boundingBox();
      assert.ok(stageBox && buttonBox && Math.abs(stageBox.y - buttonBox.y) <= 10);
      await pipelineButton.click();
      await page.getByRole('dialog', {name: '阶段与证据'}).waitFor();
      await page.getByRole('button', {name: '关闭阶段与证据'}).click();
    }
    await shot('05-task-thread-' + width);
    if (width === 390) await page.getByRole('button', { name: '折叠任务详情' }).click();
  }
  await page.setViewportSize({width: 1440, height: 900});


  const editor = page.getByRole('textbox', {name:'任务反馈'});
  await editor.fill('keep my draft');
  const picker = page.getByRole('dialog', {name:'任务模型'});
  await page.getByRole('button', {name:/^任务模型/}).click();
  await picker.getByRole('combobox', {name:'Runtime', exact:true}).selectOption('codex');
  await picker.getByLabel('Provider', {exact:true}).selectOption('dummy');
  await picker.getByLabel('模型', {exact:true}).selectOption('dummy/model');
  await shot('model-dialog');
  await picker.getByLabel('Provider', {exact:true}).selectOption('auto');
  assert.equal(await picker.getByLabel('模型', {exact:true}).inputValue(), '');
  assert.equal(await picker.getByRole('button', {name:'绑定到任务'}).isDisabled(), true);
  await picker.getByRole('combobox', {name:'Provider', exact:true}).selectOption(':native');
  await picker.getByRole('combobox', {name:'模型', exact:true}).selectOption('sample-model');
  await picker.getByRole('combobox', {name:'推理强度', exact:true}).selectOption('high');
  await picker.getByRole('combobox', {name:'模型', exact:true}).selectOption('simple-model');
  assert.equal(await picker.getByRole('combobox', {name:'推理强度', exact:true}).count(), 0);
  await picker.getByRole('combobox', {name:'模型', exact:true}).selectOption('sample-model');
  assert.equal(await picker.getByRole('combobox', {name:'推理强度', exact:true}).inputValue(), '');
  await picker.getByRole('combobox', {name:'推理强度', exact:true}).selectOption('high');
  const bind = response('goals/' + created.thread + '/runtime-selection', 'POST');
  await picker.getByRole('button', {name:'绑定到任务'}).click();
  assert.equal((await read(bind)).effort, 'high');
  await picker.getByRole('button', {name:'关闭执行入口'}).click();
  await page.getByRole('button', {name:/^任务模型，sample-model/}).waitFor();
  assert.equal(await editor.inputValue(), 'keep my draft');
  await page.getByRole('button', {name:/^任务模型/}).click();
  await picker.getByRole('combobox', {name:'任务角色', exact:true}).selectOption('development');
  await picker.getByRole('combobox', {name:'Runtime', exact:true}).selectOption('codex');
  await picker.getByRole('combobox', {name:'模型', exact:true}).selectOption('simple-model');
  const worker = response('goals/' + created.thread + '/runtime-selection', 'POST');
  await picker.getByRole('button', {name:'绑定到任务'}).click();
  assert.equal((await read(worker)).role,'development');
  await picker.getByRole('button', {name:'关闭执行入口'}).click();
  await page.reload();
  await page.getByRole('button', {name:/^任务模型，sample-model/}).waitFor();
  assert.equal(await editor.inputValue(), 'keep my draft');
  const skills = response('goals/' + created.thread + '/skills');
  await editor.fill('$fixture-aud');
  const catalog = await read(skills);
  assert.equal(catalog.prefix, '$');
  assert.deepEqual(catalog.skills.find(s => s.name === 'fixture-audit'), {name:'fixture-audit', description:'Check fixture evidence'});
  await page.getByRole('option', {name:/fixture-audit/}).waitFor();
  await shot('skill-picker');
  await editor.press('Enter');
  assert.equal(await editor.inputValue(), '$fixture-audit ');
  await page.locator('[data-skill-name="fixture-audit"]').waitFor();
  await page.getByRole('button', {name:'Skill fixture-audit', exact:true}).click();
  await page.getByRole('button', {name:'移除 Skill fixture-audit'}).click();
  const sent = [];
  page.on('request', request => {
    if (request.method() === 'POST' && request.url().endsWith('/messages')) sent.push(request);
  });
  await editor.fill('$no-such-fixture');
  await page.getByText('没有匹配的 Skill').waitFor();
  await editor.press('Enter');
  await editor.press('Escape');
  assert.equal(await editor.inputValue(), '$no-such-fixture');
  assert.equal(sent.length, 0);
  await editor.fill('');
  await page.getByRole('button', {name:'添加内容', exact:true}).click();
  await page.getByRole('button', {name:'引用 Skill'}).click();
  const skillSearch = page.getByRole('searchbox', {name:'搜索 Skill'});
  await skillSearch.fill('fixture evidence');
  await skillSearch.press('Enter');
  assert.equal(await editor.inputValue(), '$fixture-audit ');
  await editor.press('Backspace');
  await editor.press('Backspace');
  assert.equal(await editor.inputValue(), '');
  await editor.fill('/fixture-aud');
  await page.getByRole('option', {name:/fixture-audit/}).click();
  await editor.pressSequentially('Record this extra acceptance note.');
  const body = '$fixture-audit Record this extra acceptance note.';
  assert.equal(await editor.inputValue(), body);
  await context.setOffline(true);
  await page.getByText('任务 Core 暂不可用', { exact: false }).waitFor();
  assert.equal(await editor.inputValue(), body);
  assert.equal(await page.getByRole('button', { name: '发送到远端' }).isDisabled(), true);
  assert.equal(await page.getByRole('button', { name: '选择执行入口' }).count(), 0);
  await context.setOffline(false);
  await page.getByRole('button', { name: '重试', exact: true }).click();
  const sending = response(`goals/${created.thread}/messages`, 'POST');
  await page.getByRole('button', { name: '发送到远端' }).click();
  const receipt = await read(sending);
  assert.equal((await sending).request().postDataJSON().recipient, '@task');
  assert.equal((await sending).request().postDataJSON().body, body);
  assert.equal(receipt.state, 'received');
  assert.equal(receipt.target, 'Task');

  await page.close();
  page = await context.newPage();
  const reopening = response(statePath);
  await page.goto(route.href);
  const state = await read(reopening);
  const breadcrumb = page.getByRole('complementary', {name: '任务详情'}).getByRole('button', { name: 'fixture', exact: true });
  await breadcrumb.waitFor();
  await page.getByRole('log', { name: '监管与关键进展' }).getByText(body, { exact: true }).waitFor();
  assert.equal(state.thread.workbenchStart, 'observe');
  await page.getByRole('region', { name: '任务进展' }).locator('.peer-task-strip-line').getByText('已登记，未启动', { exact: true }).waitFor();
  const saved = state.messages.filter(m => m.id === 'input:' + receipt.messageId);
  assert.equal(saved.length, 1);
  assert.equal(state.thread.agents.length, 0);
  assert.equal(state.thread.pipeline.id, taskOptions.defaultPipeline);
  await shot('06-reopened-task');
  await page.getByRole('button', {name:'折叠任务详情'}).click();
  await page.getByRole('button', {name:'查看交付',exact:true}).click();
  await page.getByRole('dialog', {name:'任务进展详情'}).waitFor();
  await page.getByRole('button', {name:'关闭进展详情'}).click();
  await page.getByRole('button', {name:'展开任务详情'}).click();
  await breadcrumb.click();
  await page.getByRole('main').getByRole('button', { name: heading, exact: true }).waitFor();
  const tree=page.getByRole('group',{name:'fixture 的任务',exact:true});
  assert.equal(await tree.getByText('Threads',{exact:true}).count(),0);
  await tree.getByRole('button',{name:heading,exact:true}).click();
  await page.getByRole('main').getByRole('heading',{name:heading,exact:true}).waitFor();
  await page.getByRole('textbox',{name:'任务反馈'}).waitFor();
  assert.equal(new URL(page.url()).searchParams.get('thread'),created.thread);
  await page.getByRole('complementary',{name:'任务详情'}).waitFor();
  // Replay a finished Pipeline with a separate, still-open user acceptance.
  const ready = structuredClone(state);
  ready.thread.pipeline.currentId = null;
  for (const stage of ready.thread.pipeline.stages) stage.status = 'completed';
  ready.thread.workStatus = 'waiting';
  ready.thread.workbenchStart = null;
  ready.messages.push({
    id: 'long-report', speaker: 'worker', kind: 'worker_post', created: ready.served.servedAt - 1,
    body: '总览：\n\n' + '已核对测试环境和副本状态。'.repeat(60) + '\n\n报告末尾仍有失败项。',
  });
  const review = '核对实例数和副本数。'.repeat(12) + '真实部署未通过。';
  ready.thread.asks = [{
    id: 'sample-accept', kind: 'accept', state: 'open', todoId: 'work', created: ready.served.servedAt,
    question: '请验收目标（有 1 条未通过）：核对实例数。\n现状：已区分两种数据。', basis: 'Chief 说明：\n- 结论 1（实例数）：部分符合。生产部署失败，禁止上线。\n- 结论 2（副本数）：已验证。测试通过。\n- 风险：仍需复查。\n- Web 复核（实际运行）：' + review + '\n- 未测到：生产流量。', checklist: [
      'c1「构建」：命令 npm run build 通过 @0123456789ab 于 /work/fixture',
      'c2「部署」：命令 npm run verify -- --target staging --check-replicas 未通过 @0123456789ab 于 /work/fixture，副本不足',
      '注意：当前提交没有通过独立 Review',
    ], options: ['验收通过','暂不通过'],
  }, {
    id: 'another-ask', kind: 'ask', state: 'open', todoId: 'work', created: ready.served.servedAt + 1,
    question: '是否需要复查？', basis: '请核对后答复', checklist: [], options: ['复查'],
  }];
  await page.route('**/' + statePath, route => route.fulfill({json:ready}));
  await page.reload();
  await page.getByText('等待你验收', {exact:true}).first().waitFor();
  await page.locator('.peer-task-strip-line > strong').filter({hasText:'Pipeline 已完成'}).waitFor();
  await page.getByText('报告末尾仍有失败项。', {exact:true}).waitFor();
  const card = page.locator('#ask-sample-accept');
  await card.getByText('部分符合。生产部署失败，禁止上线。', {exact:true}).waitFor();
  await card.getByText(/仍需复查/).first().waitFor();
  const reviewToggle = card.getByText('Web 复核（实际运行）', {exact:true});
  assert.ok((await card.innerText()).includes(review));
  await reviewToggle.click();
  assert.ok(!(await card.innerText()).includes(review));
  assert.match(await card.innerText(), /生产流量。/);
  await reviewToggle.click();
  assert.ok((await card.innerText()).includes(review));
  assert.match(await card.innerText(), /部署」：未通过，副本不足/);
  assert.match(await card.innerText(), /当前提交没有通过独立 Review/);
  assert.doesNotMatch(await card.innerText(), /npm run|work\/fixture|现状：/);
  for (const [title, content] of [['原始任务要求', /现状：已区分两种数据/], ['查看检查命令与执行细节', /npm run verify/]]) {
    const toggle = card.getByText(title, {exact:true});
    await toggle.click();
    assert.match(await card.innerText(), content);
    await toggle.click();
  }
  assert.doesNotMatch(await card.locator(':scope > summary').innerText(), /现状/);
  const pending = page.locator('.peer-bar').getByRole('button', {name:'2 待处理', exact:true});
  assert.equal(await page.locator('.peer-compose .peer-waiting').count(), 0);
  for (const width of [1440, 390, 320]) {
    await page.setViewportSize({width, height: width === 390 ? 844 : 900});
    await card.evaluate(el => { el.open = false; });
    assert.ok(await pending.evaluate(el => {
      const {left, right, top, height} = el.getBoundingClientRect();
      return [left + 5, right - 5].every(x => document.elementFromPoint(x, top + height / 2) === el);
    }), 'both ends of the pending button are unobstructed');
    await pending.click();
    await page.locator('#ask-sample-accept[open]').waitFor();
    assert.ok(await page.locator('.peer-bar').evaluate(el => el.scrollWidth <= el.clientWidth + 1));
    for (const name of [/^关闭标签 /, /^新任务$/, /^查看交付$/]) {
      await page.locator('.peer-bar').getByRole('button', {name}).first().click({trial:true, timeout:2500});
    }
    await shot(width === 1440 ? '07-acceptance' : '07-pending-' + width);
  }
  await page.route('**/' + statePath, route => route.fulfill({status:404, json:{error:'not_found'}}));
  await page.reload();
  await page.getByText(/当前工作区找不到此任务/).waitFor();
  console.log(JSON.stringify({
    browser: browser.version(), route: route.pathname + route.search, profile: state.served.profileId,
    created, bot, pipeline: state.thread.pipeline.id, native: native.map(({ name, ready }) => ({ name, ready })),
    provider: choices.magpieProvider.state, modelCount: choices.magpieProvider.models.length,
    receipt, retainedFeedback: saved.length, offlineChecks: ['Channel writes disabled', 'Task writes disabled'],
  }));
} finally {
  await browser.close();
}
