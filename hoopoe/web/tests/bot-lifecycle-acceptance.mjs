import assert from 'node:assert/strict';
import { spawn, execFileSync } from 'node:child_process';
import { mkdtemp, mkdir, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';

// Build the Web bundle before running. This starts real Core HTTP and isolated storage, never a deployed workspace.
const base = await mkdtemp(join(tmpdir(), 'hoopoe-bot-acceptance-'));
const home = join(base, 'home');
const repo = join(base, 'fixture-repo');
const worktrees = join(base, 'worktrees');
const src = fileURLToPath(new URL('../../src', import.meta.url));
await Promise.all([home, repo, worktrees].map(dir => mkdir(dir)));
const orcaBot = join(home, '.orca/bots/keeper');
await mkdir(join(orcaBot, 'memory'), {recursive:true});
await Promise.all([['SOUL.md','Keep the storage layer simple.'],['MEMORY.md','- Orders: see memory/orders.md'],['memory/orders.md','Split by month.'],['bot.json','{}']]
  .map(([file, text]) => writeFile(join(orcaBot, file), text)));
execFileSync('git', ['init', '-q', repo]);
const env = { PATH: process.env.PATH, HOME: home, PYTHONPATH: src, HOOPOE_APPS_HOST: join(src, "../superagent-host/apps.ts"), XDG_STATE_HOME: join(home,'state'), XDG_CONFIG_HOME: join(home,'config') };
const core = spawn('python3', ['-u', '-c', `
import sys
from pathlib import Path
from chief_time import channels, web_api
base, repo, worktrees = [Path(v) for v in sys.argv[1:]]
from chief_time import execution_choices
sys.path.insert(0, str(Path(web_api.__file__).resolve().parents[2] / "tests"))
from test_apps import FAKE_CLAUDE
claude = base / "claude"
claude.write_text(FAKE_CLAUDE.replace("channel: 'shop'", "channel: 'fixture'"))
claude.chmod(0o700)
execution_choices.executable = lambda kind, inventory=None: str(claude) if kind == "claude-code" else None
catalog = base / "goals"
channels.link(catalog, "fixture", str(repo), str(worktrees))
web_api.Handler.log_message = lambda *args: None
server = web_api.make_server(catalog, port=0)
server.bot_tasks.start()
print("http://127.0.0.1:%d/#cap=%s" % (server.server_address[1], server.capability), flush=True)
server.serve_forever()
`, base, repo, worktrees], {env, stdio: ['ignore','pipe','inherit']});
let browser;
try {
  const lines = createInterface({input:core.stdout});
  const launch = await new Promise((resolve,reject)=>{
    lines.once('line',resolve);
    core.once('error',reject);
    core.once('exit',code=>reject(Error('Fixture Core exited: '+code)));
  });
  browser=await chromium.launch({executablePath:process.env.CHROME||'/usr/bin/google-chrome',args:['--no-sandbox']});
  const page=await browser.newPage({viewport:{width:1512,height:900}});
  page.setDefaultTimeout(10000);
  const button=name=>page.getByRole('button',{name,exact:true});
  const action=async (endpoint,name)=>{
    const req=page.waitForResponse(r=>r.request().method()==='POST' && r.url().endsWith('/machines/local/'+endpoint));
    await button(name).click();
    const response=await req;
    assert.ok(response.ok(), await response.text());
    return {json:await response.json(),body:response.request().postDataJSON()};
  };
  await page.goto(launch);
  await page.getByRole('banner').getByText('已连接').waitFor();
  const shot=async name=>{ if (process.env.SHOTS) { await page.waitForTimeout(250); await page.screenshot({path:join(process.env.SHOTS,name+'.png')}); } };
  const field=name=>page.getByRole('textbox',{name,exact:true});
  const bots=page.getByRole('navigation',{name:'Bot 列表'}), row=name=>bots.getByRole('button',{name:new RegExp('^'+name)});
  const openBots=async ()=>{ await page.getByRole('link',{name:'Bots',exact:true}).click(); await row('开发 Bot').waitFor(); };
  await openBots();
  // A name is enough; nobody is asked for an identifier.
  await button('载入已有的 Bot').click();
  await shot('1-load');
  await field('名字').fill('Fixture developer');
  await page.getByText('写下它的职责。').waitFor();
  assert.equal(await button('发布').isDisabled(),true);
  const job='Inspect the isolated repository and report the focused test result.';
  await field('职责').fill(job);
  assert.deepEqual((await action('bot-templates','存草稿')).json.draft,{name:'Fixture developer',job});
  await page.getByText('草稿已保存，还没有发布。').waitFor();
  const id=(await action('bot-templates','发布')).json.versions[0].id;
  assert.equal(id,'workspace-bot-fixture-developer@1');
  await page.getByText('已发布，新建任务时可以选它。').waitFor();
  await button('复制为新 Bot').click();
  assert.equal(await field('职责').inputValue(),job);
  await button('取消').click();

  // A whole folder, one more note, and a publish that saves first.
  await button('载入已有的 Bot').click();
  await page.getByLabel('Bot 文件夹').setInputFiles(orcaBot);
  await page.getByText('没有用到：bot.json').waitFor();
  assert.equal(await field('名字').inputValue(),'keeper');
  await page.getByRole('navigation',{name:'文件'}).getByRole('button',{name:/^记忆/}).click();
  assert.equal(await field('记忆').inputValue(),'- Orders: see memory/orders.md');
  await button('添加笔记').click();
  await field('笔记内容').fill('Only a text');
  await page.getByText('每条笔记都需要主题和内容。').waitFor();
  assert.equal(await button('发布').isDisabled(),true);
  await field('笔记主题').fill('风格');
  await shot('2-edit');
  await button('取消').click();
  await page.getByText('放弃没保存的改动？').waitFor();
  await button('继续编辑').click();
  await button('存草稿').waitFor(); // it goes on, and publishes nothing
  await button('发布').click();
  await page.getByText('已发布，新建任务时可以选它。').waitFor();
  const get=endpoint=>page.evaluate(async path=>(await fetch('/api/chief/v1/machines/local/'+path)).json(),endpoint);
  const keeper=(await get('bot-templates')).templates.find(t=>t.slug==='keeper').versions[0];
  assert.deepEqual([keeper.job,keeper.files],['Keep the storage layer simple.',
    {'MEMORY.md':'- Orders: see memory/orders.md','memory/orders.md':'Split by month.','memory/风格.md':'Only a text'}]);
  await page.getByRole('button',{name:/memory\/orders\.md/}).click();
  await page.getByText('Split by month.').waitFor();
  await shot('3-bot');
  // Published, it can be talked to; the page stays where the person is until they turn to it.
  const turn=name=>page.getByRole('group',{name:'看什么'}).getByRole('button',{name,exact:true});
  await turn('对话').waitFor({timeout:20000});
  assert.equal(await turn('职责与版本').getAttribute('aria-pressed'),'true');
  await page.getByText('Split by month.').waitFor();
  await turn('对话').click();
  await page.getByText(/我是keeper/).waitFor();
  await page.getByRole('main',{name:'keeper'}).getByRole('button',{name:'记忆与设置',exact:true}).waitFor();
  await turn('职责与版本').click();
  await page.getByRole('button',{name:/memory\/orders\.md/}).waitFor();
  // Every Bot has its own row, and none is inside another.
  for (const name of ['总管','开发 Bot','keeper','Fixture developer']) assert.equal(await row(name).count(),1,name);

  // Leaving the built-in role as it is keeps it the built-in one.
  await row('开发 Bot').click();
  await shot('4-default');
  assert.equal(await page.getByRole('main').getByText('keeper').count(),0);
  await button('编辑').click();
  await page.getByRole('navigation',{name:'文件'}).getByRole('button',{name:/^记忆/}).click();
  await field('记忆').fill('Report the exact command.');
  await button('保存').click();
  await page.getByText('已保存，之后新建的任务会用到。').waitFor();
  const own=(await get('bot-settings')).fields;
  assert.deepEqual([own.soul.text,own.memory.text],['','Report the exact command.']);
  await button('载入已有的 Bot').click();
  await button('载入 keeper').click();
  assert.equal(await field('职责').inputValue(),'Keep the storage layer simple.');
  await button('取消').click();
  // The address it had in Settings still finds it.
  await page.goto(new URL('/?machine=local&settings=bot',launch).href);
  await page.getByRole('main',{name:'开发 Bot'}).waitFor();

  await page.getByRole('link',{name:'任务',exact:true}).click();
  await button('打开 fixture 项目').click();
  await button('交办任务').click();
  const task=page.getByRole('dialog',{name:'交办任务 · fixture'});
  await task.getByLabel('交付 Pipeline').selectOption('standard-delivery@1');
  assert.equal(await task.getByLabel('由谁来做').count(),0);
  await task.getByLabel('范围').selectOption('develop');
  await task.getByLabel('由谁来做').selectOption(id);
  await task.getByLabel('任务名').fill('Pinned bot fixture');
  await task.getByLabel('交付目标').fill('Run the work in an isolated worktree');
  await task.getByLabel('验收条件').fill('Keep this exact Bot version');
  const created=await action('tasks','创建任务（不启动）');
  assert.equal(created.body.bot,id);
  assert.equal(created.json.started,false);
  await page.getByRole('heading',{name:'Pinned bot fixture'}).waitFor();

  await openBots();
  await row('Fixture developer').click();
  await turn('职责与版本').click();
  // A second browser loads choices before the first retires the version.
  const stale=await browser.newPage({viewport:{width:1512,height:900}});
  await stale.goto(launch.split('#')[0]);
  await stale.context().addCookies(await page.context().cookies());
  await stale.reload();
  await stale.getByRole('button',{name:'打开 fixture 项目',exact:true}).click();
  await stale.getByRole('button',{name:'交办任务',exact:true}).click();
  const late=stale.getByRole('dialog',{name:'交办任务 · fixture'});
  await late.getByLabel('范围').selectOption('develop');
  await late.getByLabel('由谁来做').selectOption(id);
  await button('停用').click();
  const retired=(await action('bot-templates','确认停用')).json;
  assert.equal(retired.versions[0].state,'retired');
  await late.getByLabel('任务名').fill('Retired Bot race');
  await late.getByLabel('交付目标').fill('Check a stale selector does not send the wrong Bot');
  await late.getByLabel('验收条件').fill('Core rejects retired versions');
  const wasRejected=stale.waitForResponse(r=>r.request().method()==='POST' && r.url().endsWith('/machines/local/tasks'));
  await late.getByRole('button',{name:'创建任务（不启动）'}).click();
  assert.equal((await wasRejected).status(),409);
  await late.getByText('该 Bot 版本已不可选。任务未创建，请重新选择或改用开发 Bot。').waitFor();
  await stale.close();
  assert.ok(!(await get('task-options')).developmentBotVersions.some(v=>v.id===id));
  assert.equal((await get('goals/'+created.json.thread+'/state')).thread.developmentBot.id,id);
  await page.goto(new URL('/?machine=local', launch).href);
  await button('找总管').click();
  const plan = '按这份方案排查结算超时。只登记，暂时不要启动。';
  const draft = page.locator('.bot-write textarea');
  await draft.fill('先评估');
  const html = '<article data-role="user">旧讨论</article><article data-role="assistant"><header>昨天</header><p>结算防重</p><pre>  retry()</pre><script>window.importRan=true</script><img src="https://asset.invalid/private"></article>';
  let requested = false;
  await page.route('https://asset.invalid/**', route => { requested = true; return route.abort(); });
  await button('导入方案').click();
  await page.getByLabel('选择方案文件').setInputFiles({name:'chat.html',mimeType:'text/html',buffer:Buffer.from(html)});
  const choose = page.getByRole('checkbox',{name:/结算防重/});
  await choose.waitFor();
  assert.ok(await button('加入草稿').isDisabled());
  await choose.check();
  await shot('import');
  await button('加入草稿').click();
  assert.equal(await draft.inputValue(),'先评估\n\n结算防重\n  retry()');
  assert.equal(await page.evaluate(()=>window.importRan),undefined);
  assert.equal(requested,false);
  await button('导入方案').click();
  const fileInput = page.getByLabel('选择方案文件');
  await fileInput.setInputFiles({name:'login.html',mimeType:'text/html',buffer:Buffer.from('<form>登录</form>')});
  await page.getByText(/没有找到对话正文/).waitFor();
  await fileInput.setInputFiles({name:'long.txt',mimeType:'text/plain',buffer:Buffer.from('字'.repeat(20000))});
  await page.getByText(/合并后超过/).waitFor();
  await field('分享链接').fill('https://127.0.0.1/');
  await button('读取').click();
  await page.getByRole('dialog').getByRole('alert').filter({hasText:/公开/}).waitFor();
  await page.route('**/apps/bots/chief/import', route => route.fulfill({json:{html:true,body:html}}));
  await field('分享链接').fill('https://example.org/share');
  await button('读取').click();
  await choose.check();
  await page.setViewportSize({width:390,height:844});
  await shot('import-mobile');
  await button('取消').click();
  assert.equal(await draft.inputValue(),'先评估\n\n结算防重\n  retry()');
  await page.setViewportSize({width:1512,height:900});
  await draft.fill('');
  await button('导入方案').click();
  await page.getByLabel('选择方案文件').setInputFiles({name:'plan.md',mimeType:'text/markdown',buffer:Buffer.from(plan)});
  await page.waitForFunction(text => document.querySelector('.bot-write textarea')?.value === text, plan);
  await button('发送').click();
  await button('仅登记').waitFor();
  assert.equal((await get('goals')).length, 1);
  await shot('handoff');
  await page.setViewportSize({width:390,height:844});
  await page.getByText(/随任务发送 1 条消息/).click();
  assert.ok(await page.getByRole('checkbox', {name:plan}).isChecked());
  await button('仅登记').evaluate(el => el.scrollIntoView({block:'end'}));
  await shot('handoff-mobile');
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.setViewportSize({width:1512,height:900});
  await button('仅登记').click();
  const card = page.getByRole('region', {name:'查超时'});
  await card.getByText('追加要求').waitFor({timeout:25000});
  const link = card.getByRole('link',{name:'打开任务'});
  const thread = new URL(await link.getAttribute('href'),page.url()).searchParams.get('thread');
  const state = await get('goals/'+thread+'/state');
  assert.ok(state.todos[0].goal.endsWith(plan));
  assert.deepEqual(state.todos[0].authority, []);
  await card.getByText('追加要求').click();
  await card.getByRole('textbox',{name:'任务反馈'}).fill('补充一个无效输入的反例');
  const receipt=page.waitForResponse(r=>r.request().method()==='POST' && r.url().endsWith('/goals/'+thread+'/messages'));
  await card.getByRole('button',{name:'发送到远端'}).click();
  assert.equal((await (await receipt).json()).state,'received');
  await card.getByText(/Hoopoe 已收件/).waitFor();
  assert.equal((await get('goals')).length,2);
  await shot('follow');
  await page.setViewportSize({width:390,height:844});
  await card.evaluate(el => el.scrollIntoView({block:'center'}));
  await shot('follow-mobile');
  assert.ok(await card.evaluate(el=>el.scrollWidth<=el.clientWidth));
  await page.setViewportSize({width:1512,height:900});
  await link.click();
  await page.getByRole('heading',{name:'查超时'}).waitFor();
  await page.getByText('补充一个无效输入的反例',{exact:true}).first().waitFor();
  await button('找总管').click();
  await field('发给 总管').fill('另开一项任务，按新方案排查。');
  await button('发送').click();
  await button('开始执行').click();
  await page.getByText('派出的 Task 没有启动').waitFor({timeout:25000});
  assert.equal((await get('goals')).length,3);
  console.log(JSON.stringify({startRefusal:true,handoff:true,follow:true,realCore:true, publish:true, folder:true, orca:true, default:true, taskPinned:id, retire:true, rejectedStaleSelection:true}));
} finally {
  await browser?.close();
  core.kill();
  await rm(base,{recursive:true,force:true});
}
