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
const env = { PATH: process.env.PATH, HOME: home, PYTHONPATH: src, XDG_STATE_HOME: join(home,'state'), XDG_CONFIG_HOME: join(home,'config') };
const core = spawn('python3', ['-u', '-c', `
import sys
from pathlib import Path
from chief_time import channels, web_api
base, repo, worktrees = [Path(v) for v in sys.argv[1:]]
catalog = base / "goals"
channels.link(catalog, "fixture", str(repo), str(worktrees))
web_api.Handler.log_message = lambda *args: None
server = web_api.make_server(catalog, port=0)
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
  await page.getByRole('navigation',{name:'项目与任务'}).getByText('已连接').waitFor();
  const openBot=async ()=>{
    await page.getByRole('link', { name: '设置', exact: true }).click();
    await page.getByRole('navigation', { name: '设置', exact: true }).getByRole('button', { name: '本机', exact: true }).click();
    await button('Bot 与记忆').click();
    await page.getByRole('region',{name:'Bot 模板与版本'}).waitFor();
  };
  await openBot();
  await button('新建 Bot').click();
  await page.getByLabel('模板标识').fill('fixture-bot');
  await page.getByLabel('Bot 名称').fill('Fixture developer');
  assert.equal(await button('校验并保存 Bot 草稿').isDisabled(),true);
  const job='Inspect the isolated repository and report the focused test result.';
  await page.getByLabel('SOUL.md · 职责').fill(job);
  const draft=(await action('bot-templates','校验并保存 Bot 草稿')).json;
  assert.deepEqual(draft.draft,{name:'Fixture developer',job});
  await page.getByText('草稿已保存并通过 Core 校验，可发布。').waitFor();
  const published=(await action('bot-templates','发布 Bot 草稿')).json;
  const id=published.versions[0].id;
  assert.equal(id,'workspace-bot-fixture-bot@1');
  await page.getByText('版本已发布，可在支持的任务中选用。').waitFor();
  await page.locator('summary').filter({hasText:id}).click();
  await button('复制为新 Bot').click();
  assert.equal(await page.getByLabel('SOUL.md · 职责').inputValue(),job);
  await page.getByLabel('模板标识').fill('fixture-copy');
  await action('bot-templates','校验并保存 Bot 草稿');
  await button('新建 Bot').click();
  await page.getByLabel(/^载入 Bot 文件夹/).setInputFiles(orcaBot);
  await page.getByText('已载入。没有用到：bot.json。').waitFor();
  assert.equal(await page.getByLabel('MEMORY.md · 记忆索引（可选）').inputValue(),'- Orders: see memory/orders.md');
  await page.getByLabel('模板标识').fill('keeper');
  await page.getByLabel('Bot 名称').fill('Keeper');
  await button('添加笔记').click();
  await page.getByLabel('内容').last().fill('Only a text');
  await page.getByText('每条笔记都需要主题和内容。').waitFor();
  assert.equal(await button('校验并保存 Bot 草稿').isDisabled(),true);
  await page.getByLabel('主题').last().fill('风格');
  if (process.env.SHOTS) await page.getByRole('form',{name:'Bot 草稿'}).screenshot({path:join(process.env.SHOTS,'bot-files-edit.png')});
  const withFiles=(await action('bot-templates','校验并保存 Bot 草稿')).json;
  assert.deepEqual(withFiles.draft,{name:'Keeper',job:'Keep the storage layer simple.',
    files:{'MEMORY.md':'- Orders: see memory/orders.md','memory/orders.md':'Split by month.','memory/风格.md':'Only a text'}});
  await action('bot-templates','发布 Bot 草稿');
  await page.locator('summary').filter({hasText:'workspace-bot-keeper@1'}).click();
  await page.getByText('Split by month.').waitFor();
  if (process.env.SHOTS) await page.screenshot({path:join(process.env.SHOTS,'bot-files-page.png'),fullPage:true});
  await page.getByRole('combobox',{name:'Bot 模板',exact:true}).selectOption('fixture-bot');
  await button('返回工作台').click();
  await button('打开 fixture 项目').click();
  await button('交办任务').click();
  const task=page.getByRole('dialog',{name:'交办任务 · fixture'});
  await task.getByLabel('交付 Pipeline').selectOption('standard-delivery@1');
  assert.equal(await task.getByLabel('开发 Bot 版本').count(),0);
  await task.getByLabel('范围').selectOption('develop');
  await task.getByLabel('开发 Bot 版本').selectOption(id);
  await task.getByLabel('任务名').fill('Pinned bot fixture');
  await task.getByLabel('交付目标').fill('Run the work in an isolated worktree');
  await task.getByLabel('验收条件').fill('Keep this exact Bot version');
  const created=await action('tasks','创建任务（不启动）');
  assert.equal(created.body.bot,id);
  assert.equal(created.json.started,false);
  await page.getByRole('heading',{name:'Pinned bot fixture'}).waitFor();
  await openBot();
  await page.getByRole('combobox',{name:'Bot 模板',exact:true}).selectOption('fixture-bot');
  await page.locator('summary').filter({hasText:id}).click();
  await button('停用版本…').click();
  // A second browser loads choices before the first retires the version.
  const stale=await browser.newPage({viewport:{width:1512,height:900}});
  await stale.goto(launch.split('#')[0]);
  await stale.context().addCookies(await page.context().cookies());
  await stale.reload();
  await stale.getByRole('button',{name:'打开 fixture 项目',exact:true}).click();
  await stale.getByRole('button',{name:'交办任务',exact:true}).click();
  const late=stale.getByRole('dialog',{name:'交办任务 · fixture'});
  await late.getByLabel('交付 Pipeline').selectOption('rook-delivery@1');
  await late.getByLabel('范围').selectOption('develop');
  await late.getByLabel('开发 Bot 版本').selectOption(id);
  const retired=(await action('bot-templates','确认停用版本')).json;
  await late.getByLabel('任务名').fill('Retired Bot race');
  await late.getByLabel('交付目标').fill('Check a stale selector does not send the wrong Bot');
  await late.getByLabel('验收条件').fill('Core rejects retired versions');
  const wasRejected=stale.waitForResponse(r=>r.request().method()==='POST' && r.url().endsWith('/machines/local/tasks'));
  await late.getByRole('button',{name:'创建任务（不启动）'}).click();
  assert.equal((await wasRejected).status(),409);
  await late.getByText('该 Bot 版本已不可选。任务未创建，请重新选择或改用默认 Bot。').waitFor();
  assert.equal(await late.getByLabel('任务名').isEnabled(),true);
  await stale.close();
  assert.equal(retired.versions[0].state,'retired');
  const get=endpoint=>page.evaluate(async path=>(await fetch('/api/chief/v1/machines/local/'+path)).json(),endpoint);
  const options=await get('task-options');
  assert.ok(!options.developmentBotVersions.some(v=>v.id===id));
  const pinned=await get('goals/'+created.json.thread+'/state');
  assert.equal(pinned.thread.developmentBot.id,id);
  await page.getByRole('button',{name:'共用记忆',exact:true}).click();
  await page.getByRole('button',{name:'修改共用记忆',exact:true}).click();
  await page.getByRole('textbox',{name:'共用记忆',exact:true}).waitFor();
  console.log(JSON.stringify({realCore:true, draft:true, publish:true, clone:true, taskPinned:id, retire:true, rejectedStaleSelection:true, sharedMemory:true}));
} finally {
  await browser?.close();
  core.kill();
  await rm(base,{recursive:true,force:true});
}
