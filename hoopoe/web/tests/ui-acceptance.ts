// Browser acceptance for the corrected Thread UI on the named fixture `chief-ui-fixture-v1`.
// Each run builds a fresh fixture catalog, serves it with the candidate CLI on an ephemeral loopback port,
// drives real Chrome at one fixed viewport and saves screenshots plus scenes.json. The launch capability
// stays in memory: routes are recorded without the URL hash.
//
//   node tests/ui-acceptance.ts --cli <venv>/bin/chief-time --python <venv>/bin/python --out DIR --viewport desktop|mobile
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { execFile, spawn, type ChildProcess } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { mkdir, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { parseArgs, promisify } from 'node:util';
import { chromium, type Locator, type Page } from 'playwright-core';

const exec = promisify(execFile);
const { values: args } = parseArgs({ options: {
  cli: { type: 'string' }, python: { type: 'string' }, out: { type: 'string' }, viewport: { type: 'string' },
  chrome: { type: 'string', default: '/usr/bin/google-chrome' },
} });
assert.ok(args.cli && args.python && args.out && (args.viewport === 'desktop' || args.viewport === 'wide' || args.viewport === 'mobile'), 'pass --cli --python --out --viewport desktop|wide|mobile');
assert.ok(!process.env.HC_TERMINAL_ID, 'run from a user shell outside hc');
const VIEWPORT = args.viewport === 'desktop' ? { width: 1440, height: 900 }
  : args.viewport === 'wide' ? { width: 1672, height: 941 } : { width: 390, height: 844 };
const mobile = args.viewport === 'mobile';
const out = resolve(args.out, args.viewport);
const catalog = join(out, 'fixture', 'catalog');
const fixture = resolve(import.meta.dirname, '../../tests/ui_fixture.py');
const git = (...a: string[]) => exec('git', a, { cwd: import.meta.dirname }).then(r => r.stdout.trim());
const commit = await git('rev-parse', '--short', 'HEAD');
// Untracked candidate source also makes the tree dirty; only known build/runtime
// output is ignored, so a new untracked file cannot hide behind this gate.
const generated = /(^|\/)(node_modules|__pycache__|build|dist|venv|\.venv)(\/|$)|(^|\/)chief_time\.egg-info(\/|$)/;
const changed = (await git('status', '--porcelain', '--', '..')).split('\n').filter(Boolean)
  .filter(line => !generated.test(line.slice(3).replace(/^"|"$/g, '')));
const dirty = changed.length > 0;

await mkdir(out, { recursive: true });
await exec(args.python, [fixture, 'build', catalog]);
const scenes: { id: string; file: string; route: string; checks: string[] }[] = [];

function serve(): Promise<{ url: string; child: ChildProcess }> {
  const child = spawn(args.cli!, ['serve', '--port', '0'], { stdio: ['ignore', 'pipe', 'inherit'],
    // No hc executable here: a Chief start fails at the transport and must say so; nothing real is launched.
    env: { ...process.env, CHIEF_TIME_CATALOG: catalog, CHIEF_TIME_CHIEF_ARGV: '["false"]', CHIEF_HC: join(out, 'no-hc') } });
  return new Promise((ok, fail) => {
    child.once('exit', code => fail(new Error('serve exited ' + code)));
    createInterface({ input: child.stdout! }).once('line', url => ok({ url, child }));
  });
}

const { url: launch, child } = await serve();
const origin = new URL(launch).origin;
const browser = await chromium.launch({ executablePath: args.chrome });
const page = await browser.newPage({ viewport: VIEWPORT, deviceScaleFactor: 1, locale: 'zh-CN', colorScheme: 'light' });
const errors: string[] = [];
const expectedErrors: string[] = [];
const serverErrors: { url: string; status: number }[] = [];
page.on('pageerror', e => errors.push(e.message));
// This fixture deliberately drops /decisions and /goals and requests the unavailable native
// terminal, so those failures are expected; any other console/request failure fails H31.
const expectedNetwork = (url: string, error: string) =>
  (url.includes('/decisions') && error.includes('ERR_CONNECTION_RESET')) ||
  (url.includes('/api/chief/v1/goals') && error.includes('ERR_ABORTED')) ||
  (url.includes('/api/chief/v1/session') && error.includes('ERR_ABORTED'));
page.on('console', m => {
  if (m.type() !== 'error') return;
  if (/^(Failed to load resource: (the server responded with a status of 503|net::ERR_CONNECTION_RESET|net::ERR_ABORTED))/.test(m.text()))
    expectedErrors.push('console: ' + m.text());
  else errors.push('console: ' + m.text());
});
page.on('requestfailed', r => {
  const url = r.url().replace(/#.*/, '');
  const error = r.failure()?.errorText ?? '';
  if (expectedNetwork(url, error)) expectedErrors.push('requestfailed: ' + url + ' ' + error);
  else errors.push('requestfailed: ' + url + ' ' + error);
});
page.on('response', r => {
  if (r.status() >= 500) serverErrors.push({ url: r.url().replace(/#.*/, ''), status: r.status() });
});

async function shot(id: string, checks: string[]) {
  const file = `${id}.png`;
  await page.waitForTimeout(250);
  await page.screenshot({ path: join(out, file) });
  scenes.push({ id, file, route: page.url().replace(/#.*/, ''), checks });
  console.log(`${args.viewport} ${id}: ${checks.join('; ')}`);
}
const text = (l: Locator) => l.innerText();
const counts = () => text(page.getByTestId('thread-counts'));
const stat = (label: string) => page.locator('.ct-stat', { hasText: label });
const waitStat = (label: string, value: number) => stat(label).locator('b').filter({ hasText: new RegExp(`^${value}$`) }).waitFor();
const openCards = () => page.locator('[data-ask][data-status="open"]').count();
async function appliedAnswers(question: string) {
  const db = join(catalog, 'main', 'chief.db');
  const { stdout } = await exec(args.python!, ['-c', `import sqlite3,sys
c=sqlite3.connect(sys.argv[1])
print(c.execute("select count(*) from outbox o join decisions d on o.id='answer:'||d.id where d.question=?",(sys.argv[2],)).fetchone()[0])`, db, question]);
  return Number(stdout.trim());
}
const railRow = (title: string) => page.locator('.host-thread', { hasText: title });
async function noOverflow() {
  const [w, inner] = await page.evaluate(() => [document.documentElement.scrollWidth, innerWidth]);
  assert.ok(w <= inner, `horizontal overflow ${w} > ${inner}`);
}
async function railOpen(fn: () => Promise<void>) {
  if (mobile) await page.getByRole('button', { name: '打开项目列表' }).first().click();
  await fn();
}
async function agentsOpen() {
  if (!(await page.locator('#ct-agents').count())) await page.getByRole('button', { name: /^Agents/ }).click();
}
async function pendingAgent(handle: string) {
  return page.locator('#ct-pending .ct-pending-agent', { hasText: handle });
}
async function answer(question: string, option: string) {
  const card = page.locator('[data-ask]', { has: page.getByRole('heading', { name: question }) });
  await card.getByRole('button', { name: option, exact: true }).click();
  await card.locator('.ct-answer').waitFor();
  return card;
}
const settle = () => exec(args.python!, [fixture, 'settle', catalog, 'main']);

try {
  // Login with the capability, then land on the stable route the CLI hands out.
  await page.goto(launch);
  await page.waitForURL(u => !u.hash);
  await page.goto(`${origin}/`);

  // V01: overview groups work by display project, never by worktree path, and navigates.
  await page.getByRole('heading', { name: '需要你关注的 Thread' }).waitFor();
  assert.equal(await page.locator('.ct-overview').getByRole('button', { name: /^(批准实施|要求修改|通过复核|退回修复|正常退出|保留会话|答复)$/ }).count(), 0);
  const folders = await page.locator('.host-project > summary').allInnerTexts();
  assert.deepEqual(folders.map(s => s.replace(/\s+/g, ' ').replace(/^▱\s*/, '').replace(/\d+$/, '').trim()), ['Chief Time', 'Rook', 'DaVinci']);
  assert.equal(await page.locator('.host-rail').getByText(/\/tmp\/|\/code\/b\//).count(), 0);
  assert.match(await text(railRow('空白协作')), /未开始 · 0 个活跃 Agent · 0 个待处理 Agent/);
  assert.match(await text(railRow('暂停中的交付')), /已暂停 · 0 个活跃 Agent · 0 个待处理 Agent/);
  assert.doesNotMatch(await text(railRow('暂停中的交付')), /长时间未推进/);
  const mainRow = page.locator('.ct-workrow', { hasText: 'Chief 管理能力建设' });
  assert.match(await text(mainRow), /3 活跃[\s\S]*2 待处理/);
  assert.match(await text(mainRow), /进度[\s\S]*1\/6[\s\S]*Watch 方案实施/);
  assert.match(await text(mainRow), /决策[\s\S]*3 个待决策[\s\S]*是否批准 Watch 方案进入实施/);
  assert.match(await text(page.locator('.ct-summary').first()), /6 个活跃 Agent · 2 个待处理 Agent/);
  await noOverflow();
  await shot('V01-overview', ['overview lists live Threads under Chief Time/Rook/DaVinci', 'no raw worktree paths', 'no decision controls']);
  // The product brand is Hoopoe; Chief stays a role and the project name stays Chief Time.
  assert.equal(await page.title(), 'Hoopoe');
  if (mobile) await page.getByRole('button', { name: '打开项目列表' }).first().click();
  assert.equal((await text(page.locator('.host-brand-name'))).trim(), 'Hoopoe');
  await shot('V01a-brand', ['the rail brand and page title read Hoopoe; the project group still reads Chief Time']);
  if (mobile) await page.getByRole('button', { name: '关闭项目列表' }).click();

  // V02: a new Thread is a blank conversation; the first message creates it; the Chief start blocker is shown, not hidden.
  await railOpen(() => page.getByRole('button', { name: '在 Chief Time 新建 Thread' }).click());
  await page.getByRole('heading', { name: '开始与 Chief 协作' }).waitFor();
  assert.equal(await page.locator('textarea').count(), 1, 'only the composer');
  assert.equal(await page.locator('#ct-agents').count(), 0);
  await shot('V02-new-blank', ['blank chat, optional title and context, single composer, no Agents']);
  await page.getByRole('button', { name: '关联已有上下文（可选）' }).click();
  await page.getByLabel('关联上下文').fill(join(out, 'fixture', 'fixture-artifacts', 'watch-plan.md'));
  await page.getByLabel('发给 Hoopoe 的消息').fill('先讨论一下 Watch 方案的验收口径。');
  await page.getByRole('button', { name: '发送' }).click();
  await page.locator('.ct-notice', { hasText: 'Chief 未就绪' }).waitFor();
  assert.match(page.url(), /\?thread=t-[0-9a-f]{10}/);
  assert.equal(await page.getByLabel('发给 Hoopoe 的消息').inputValue(), '先讨论一下 Watch 方案的验收口径。');
  await page.getByRole('button', { name: '重新检查' }).click();
  await page.locator('.ct-notice', { hasText: '阻塞' }).waitFor();
  assert.match(await text(page.locator('.ct-baseline')), /尚无 Agent[\s\S]*尚未记录计划/);
  await shot('V02b-first-message', ['first message created the Thread and started its Chief',
    'start blocked for real (fixture points CHIEF_HC at a missing hc): blocker shown, text kept in the composer, nothing claimed as sent']);

  // V03: the main Thread: four status cards, four tabs, progress strip, timeline Chat, four Agent blocks.
  await page.route('**/api/chief/v1/goals/main/state?*', async r => {
    await new Promise(resolve => setTimeout(resolve, 600));
    await r.continue();
  }, { times: 1 });
  await page.goto(`${origin}/?thread=main`);
  await page.locator('.ct-skeleton').waitFor();
  await page.locator('.ct-skeleton').waitFor({ state: 'detached' });
  await page.unroute('**/api/chief/v1/goals/main/state?*');
  await page.getByTestId('thread-counts').waitFor();
  assert.match(await counts(), /活跃 Agent[\s\S]*3[\s\S]*待处理 Agent[\s\S]*2/);
  assert.deepEqual(await page.locator('.ct-stat span').allInnerTexts(), ['活跃 Agent', '待处理 Agent', '待退出', '最近更新']);
  assert.equal(await page.locator('.ct-stat').count(), 4);
  const baseline = page.locator('.ct-baseline');
  if (!(await baseline.evaluate(e => (e as HTMLDetailsElement).open))) await baseline.locator('summary').click();
  assert.match(await text(baseline), /分工[\s\S]*watch-impl → Watch 方案实施[\s\S]*ui-review → 管理界面复核/);
  assert.match(await text(baseline), /计划[\s\S]*方案与评审[\s\S]*双 Agent 独立清单[\s\S]*独立复核[\s\S]*交付与发布[\s\S]*1\/4 已完成[\s\S]*0 个阻塞/);
  assert.match(await text(baseline), /当前与阻塞[\s\S]*Watch 方案实施[\s\S]*3 个待决策/);
  assert.doesNotMatch(await text(baseline), /授权/, 'authority is per Todo, not a Thread union');
  if (await baseline.evaluate(e => (e as HTMLDetailsElement).open)) await baseline.locator('summary').click();
  const recent = page.locator('.ct-stat-when');
  assert.match(await text(recent), /刚刚|分钟前|小时前|天前|\d{2}\/\d{2}/);
  assert.match((await recent.getAttribute('title')) ?? '', /\d{2}\/\d{2}/);
  assert.equal(await page.locator('.ct-strip-node').count(), 4, 'one node per recorded phase');
  assert.equal(await page.locator('.ct-strip-connector').count(), 3, 'one connector between adjacent phases');
  assert.equal(await page.locator('.ct-strip-step[data-status="completed"] .ct-strip-node svg').count(), 1);
  assert.deepEqual((await page.locator('.ct-tabs button').allInnerTexts()), ['对话', '进度时间轴', '关键产出', '管理记录']);
  assert.match(await text(page.locator('.ct-progress-strip')), /本 Thread 进度[\s\S]*当前：双 Agent 独立清单[\s\S]*1\/4 已完成[\s\S]*查看完整时间轴/);
  assert.equal(await openCards(), 3);
  if (!mobile) {
    assert.equal(await text(railRow('Chief 管理能力建设').locator('.host-badge')), '2');
    assert.match(await text(page.locator('#ct-pending > summary')), /待处理 Agent\s*2/);
    const panels = await page.locator('.ct-panel > summary').allInnerTexts();
    assert.equal(panels.length, 4);
    assert.match(panels[0]!, /待处理 Agent\s*2/);
    assert.match(panels[1]!, /活跃 Agent\s*3/);
    assert.match(panels[2]!, /选中 Agent/);
    assert.match(panels[3]!, /待退出\s*0/);
    assert.equal(await page.locator('#ct-pending .ct-pending-agent').count(), 2);
    assert.equal(await page.locator('#ct-pending').getByRole('button', { name: '定位到主对话' }).count(), 2);
    assert.equal(await page.locator('#ct-pending .ct-button.ct-primary.ct-locate').count(), 2);
    assert.match(await text(await pendingAgent('t-fixture-a')), /t-fixture-a[\s\S]*claude-code[\s\S]*待批准/);
    assert.match(await text(await pendingAgent('t-fixture-b')), /t-fixture-b[\s\S]*claude-code[\s\S]*待复核/);
    const overlap = await page.evaluate(() => {
      const count = document.querySelector('.host-project .host-folder-count')!.getBoundingClientRect();
      const plus = document.querySelector('.host-project .host-plus')!.getBoundingClientRect();
      return count.right > plus.left;
    });
    assert.equal(overlap, false, 'folder count and plus do not overlap');
    for (const option of ['批准实施', '要求修改', '通过复核', '退回修复', '正常退出', '保留会话', '其他答复']) {
      assert.equal(await page.locator('#ct-agents').getByRole('button', { name: option, exact: true }).count(), 0, 'no approval controls in the panel');
    }
  }
  assert.ok(await page.getByLabel('发给 Hoopoe 的消息').isVisible());
  const chatInput = page.getByLabel('发给 Hoopoe 的消息');
  await chatInput.fill('');
  await page.getByRole('button', { name: '引用 Skill' }).click();
  assert.equal(await chatInput.inputValue(), '$');
  assert.equal(await page.locator('.ct-composer').getByRole('combobox').count(), 0);
  await chatInput.fill('');
  assert.ok(await page.getByRole('button', { name: '关联文件或链接' }).isVisible());
  await noOverflow();
  await shot('V03-main-thread', ['four equal status cards from one snapshot', 'four tabs', 'Thread progress strip from the recorded phases',
    'ordinary conversation with timestamps; no model control', 'right rail has four collapsible blocks', 'composer pinned']);

  // V04: pending Agent -> its canonical inline card.
  await agentsOpen();
  await (await pendingAgent('t-fixture-b')).getByRole('button', { name: '定位到主对话' }).click();
  const review = page.locator('[data-ask][data-focused]');
  await review.waitFor();
  assert.match(await text(review), /复核管理界面的实际交互/);
  // A long Ask may exceed the log viewport; locating must put its head in view, not force all content to fit.
  assert.ok(await review.evaluate(e => { const r = e.getBoundingClientRect(); return r.top >= 0 && r.top < innerHeight; }));
  await shot('V04-pending-to-card', ['clicking 定位到主对话 on ui-review focuses its single actionable card in the Chat']);

  // V05: answers. Failure first: the request is dropped, the card stays actionable and counts do not move.
  const first = '是否批准 Watch 方案进入实施？';
  await page.locator('[data-ask]', { has: page.getByRole('heading', { name: first }) }).locator('..').scrollIntoViewIfNeeded();
  const firstCard = page.locator('[data-ask]', { has: page.getByRole('heading', { name: first }) });
  assert.match(await text(firstCard), /Chief 说明/);
  assert.match(await text(firstCard), /授权范围[\s\S]*send[\s\S]*worktree[\s\S]*accept/);
  assert.match(await text(firstCard), /验收条件[\s\S]*测试、Check、Build、E2E 通过/);
  assert.match(await text(firstCard), /候选：\s*candidate-abc1234/);
  assert.match(await text(firstCard), /交付检查[\s\S]*测试通过[\s\S]*独立复核通过/);
  assert.match(await text(firstCard), /依据报告：[\s\S]*Watch 方案与评审报告/);
  assert.equal(await firstCard.locator('.ct-suggest').count(), 0, 'no recommendation inferred from option order');
  await shot('V05a-pre-answer', ['watch-impl has 2 open Asks, ui-review 1', 'Ask shows its own authority scopes, acceptance, and the Chief basis verbatim']);

  // V05m: the Ask opens the exact report version it was written against, and returns to the Ask.
  const v1Sha = createHash('sha256').update(readFileSync(join(catalog, '..', 'fixture-artifacts', 'watch-plan.md'))).digest('hex');
  const reportButton = firstCard.getByRole('button', { name: /打开当时版本/ });
  await page.route('**/artifacts/*?version=*', async r => { await new Promise(f => setTimeout(f, 500)); await r.continue(); }, { times: 1 });
  await reportButton.click();
  const askCard = page.locator('.ct-card', { hasText: 'Watch 方案与评审报告' });
  await askCard.locator('.ct-chip', { hasText: '正在读取版本' }).waitFor();
  assert.doesNotMatch(await text(askCard), /独立复审通过/, 'while a version loads, no other version state is claimed');
  const askReport = askCard.locator('.ct-artifact');
  await askReport.waitFor();
  assert.match(await text(askReport), /实施范围/);
  assert.doesNotMatch(await text(askCard), /第二版/, 'the Ask keeps its own version, not the latest');
  assert.match(await text(askCard), /待独立验收/, 'v1 has only the Ask link, not the review linked to v2');
  assert.match(await text(askCard), new RegExp(`sha256 ${v1Sha.slice(0, 12)}`), 'the shown hash is the version read');
  assert.doesNotMatch(await text(askCard), /独立复审通过/);
  await page.getByRole('button', { name: '返回原 Ask' }).click();
  const returnedAsk = page.locator('[data-ask][data-focused]');
  await returnedAsk.waitFor();
  assert.match(await text(returnedAsk), /是否批准 Watch 方案进入实施？/);
  await shot('V05m-ask-report-version', ['Ask report opens the version it was asked against', 'returning focuses the original Ask']);
  await page.route('**/decisions', r => r.abort('connectionreset'), { times: 1 });
  await page.locator('[data-ask]', { has: page.getByRole('heading', { name: first }) }).getByRole('button', { name: '批准实施' }).click();
  await page.getByText('答复结果待核对').waitFor();
  assert.equal(await openCards(), 3);
  await waitStat('待处理 Agent', 2);
  await shot('V05b-failure', ['injected network drop: card stays open, result shown as 待核对, counts unchanged']);
  const c1 = await answer(first, '批准实施');
  assert.match(await text(c1), /我的答复：\s*批准实施/);
  assert.equal(await c1.getByRole('button', { name: '批准实施' }).count(), 0, 'an answered Ask has no answer controls');
  const keepReport = c1.getByRole('button', { name: /打开当时版本/ });
  assert.equal(await keepReport.count(), 1, 'an answered Ask keeps its report version entry');
  await keepReport.click();
  const historyReport = page.locator('.ct-artifact');
  await historyReport.waitFor();
  assert.match(await text(historyReport), /实施范围/);
  await page.getByRole('button', { name: '返回原 Ask' }).click();
  const returnedHistory = page.locator('[data-ask][data-focused]');
  await returnedHistory.waitFor();
  assert.match(await text(returnedHistory), /我的答复：\s*批准实施/);
  await waitStat('待处理 Agent', 2);
  assert.equal(await openCards(), 2);
  const echo = page.locator('[aria-label="我的消息"]', { hasText: '答复：' + first });
  assert.match(await text(echo), /批准实施[\s\S]*|Chief 待读取/);
  await echo.scrollIntoViewIfNeeded();
  await shot('V05c-first-answer-queued', ['answer is a user message in the main Chat with receipt Chief 待读取',
    'card resolved, not actionable', 'watch-impl still pending (1 Ask left): 2 待处理']);
  // H18: the server applies the answer, then the response is lost. The card must stay open until a
  // readback, and the reload must show exactly one applied answer, not a duplicate or a lost write.
  const second = '交付后是否让 watch-impl 正常退出？';
  assert.equal(await appliedAnswers(second), 0);
  let forwarded = false;
  await page.route('**/decisions', async route => {
    const request = route.request();
    const response = await fetch(request.url(), {
      method: request.method(), headers: await request.allHeaders(), body: request.postData() ?? undefined,
    });
    forwarded = response.ok;
    // The server applied the answer; the browser request is dropped before any response reaches it.
    await route.abort('connectionreset');
  }, { times: 1 });
  await page.locator('[data-ask]', { has: page.getByRole('heading', { name: second }) })
    .getByRole('button', { name: '正常退出' }).click();
  await page.getByText('答复响应丢失；重新读取后已确认写入，未重复提交。').waitFor();
  assert.ok(forwarded, 'the decision reached the server before the response was dropped');
  assert.equal(await openCards(), 1, 'readback shows the applied answer, not a phantom open card');
  await waitStat('待处理 Agent', 1);
  assert.equal(await appliedAnswers(second), 1, 'one applied answer after the lost response');
  await shot('V05d-unknown-applied', ['server applied the answer; the lost response is stated and readback resolves the card']);
  await page.reload();
  await page.getByTestId('thread-counts').waitFor();
  await waitStat('待处理 Agent', 1);
  assert.equal(await openCards(), 1);
  assert.equal(await appliedAnswers(second), 1, 'reload does not duplicate the applied answer');
  await shot('V05e-unknown-recovered', ['reload after the lost response: one answer row, counts 2 -> 1']);
  if (!mobile) assert.equal(await text(railRow('Chief 管理能力建设').locator('.host-badge')), '1');
  await shot('V05f-agent-resolved-2to1', ['all watch-impl Asks answered: 2 -> 1 in header, tree and Agents']);
  // H17: the overview row uses the open Thread's last snapshot, so an answer shows immediately even when the list poll is down.
  await page.route('**/api/chief/v1/goals', r => r.abort());
  await railOpen(() => page.getByRole('button', { name: '工作台' }).click());
  await page.locator('.ct-overview').waitFor();
  const liveRow = page.locator('.ct-workrow', { hasText: 'Chief 管理能力建设' });
  assert.match(await text(liveRow), /1 待处理/);
  await page.goBack();
  await page.getByTestId('thread-counts').waitFor();
  await page.unroute('**/api/chief/v1/goals');
  await settle();
  await page.locator('[aria-label="我的消息"] .ct-receipt[data-state="replied"]').first().waitFor({ timeout: 10_000 });
  await page.locator('.ct-msg[aria-label="Hoopoe 的消息"]').last().scrollIntoViewIfNeeded();
  await shot('V05g-processed', ['fixture Chief settled the answers: receipts now Chief 已回复, Chief reply in Chat']);
  const card = page.locator('[data-ask]', { has: page.getByRole('heading', { name: '复核管理界面的实际交互' }) });
  await card.getByRole('button', { name: '其他答复' }).click();
  await card.getByLabel('其他答复').fill('通过，但请把退回路径的截图补进报告。');
  await card.getByRole('button', { name: '答复', exact: true }).click();
  await waitStat('待处理 Agent', 0);
  assert.equal(await openCards(), 0);
  if (!mobile) assert.equal(await railRow('Chief 管理能力建设').locator('.host-badge').count(), 0);
  await shot('V05h-all-resolved-1to0', ['custom reply resolves ui-review: 1 -> 0, no badge']);
  await page.reload();
  await page.getByTestId('thread-counts').waitFor();
  assert.equal(await openCards(), 0);
  assert.equal(await page.locator('[data-ask][data-status="resolved"]').count(), 4);
  await shot('V05i-reload', ['after reload: 4 resolved cards, none actionable, 0 待处理']);
  // H19: a superseded Ask remains as history with an explicit state and no action.
  const stale = page.locator('[data-ask]', { has: page.getByRole('heading', { name: '旧的授权问题是否继续？' }) });
  await stale.scrollIntoViewIfNeeded();
  assert.equal(await stale.getAttribute('data-status'), 'superseded');
  assert.match(await text(stale), /已失效[\s\S]*此事项已由后续变更取代，无需处理。/);
  assert.equal(await stale.getByRole('button').count(), 0, 'a superseded Ask is never actionable');
  await shot('V05j-superseded-ask', ['superseded Ask shows 已失效 and disappears from counts and actions']);
  await shot('V05k-delivery-digest', ['inline delivery summary uses the review body fields', 'no field is inferred when absent']);
  // The merge checklist is carried by the existing Chat Ask, not a new page: per-item state,
  // candidate version, evidence links and the actual executor/verifier; non-Rook gates are N/A.
  const mergeAsk = page.locator('[data-ask]', { has: page.getByRole('heading', { name: '是否批准合入 ship-flow 候选 abc1234？' }) });
  await mergeAsk.scrollIntoViewIfNeeded();
  assert.equal(await mergeAsk.getAttribute('data-status'), 'resolved');
  assert.match(await text(mergeAsk), /交付检查（候选 abc1234）/);
  assert.match(await text(mergeAsk), /同步最新 main[\s\S]*通过[\s\S]*Chief 执行/);
  assert.match(await text(mergeAsk), /Multica 部署回测[\s\S]*N\/A[\s\S]*非 Rook 项目/);
  assert.match(await text(mergeAsk), /UI 截图[\s\S]*N\/A[\s\S]*无 UI 影响/);
  const reportLink = mergeAsk.getByRole('link', { name: '审核报告' });
  assert.equal(await reportLink.getAttribute('href'), 'https://example.invalid/review');
  assert.equal(await reportLink.getAttribute('target'), '_blank');
  await shot('V05l-merge-checklist', ['merge Ask is history in Chat, checklist states and links rendered', 'non-Rook deployment gate is N/A']);

  // H13/H14: the Chat delivery summary reads the real review fields; missing fields stay 未记录.
  const delivery = page.locator('.ct-delivery', { hasText: '交付决定 · ship-flow' });
  await delivery.waitFor();
  await delivery.scrollIntoViewIfNeeded();
  assert.match(await text(delivery), /交付决定 · ship-flow/);
  const deliveryWake = page.locator('.ct-msg[aria-label="Hoopoe 的消息"]', { hasText: 'ship-flow 已通过独立复核' });
  assert.equal(await deliveryWake.locator('.ct-delivery').count(), 1, 'the digest sits at the Chief wake that settled the review');
  const settledLater = page.locator('.ct-msg[aria-label="Hoopoe 的消息"]', { hasText: '已收到你的答复，按答复继续推进。' });
  assert.equal(await settledLater.locator('.ct-delivery', { hasText: '交付决定 · ship-flow' }).count(), 0,
    'a later settle message does not inherit the ship-flow digest');
  assert.match(await text(delivery), /已通过 · 当前目标/);
  const labels = await delivery.locator('dt').allInnerTexts();
  assert.deepEqual(labels, ['改动', '理由', '测试人 / 方法', '结果', '遗漏', '风险', '建议', '后续']);
  const deliveryFacts = await delivery.locator('dd').allInnerTexts();
  assert.match(deliveryFacts[0]!, /功能实现与浏览器回测[\s\S]*group\/chief-time!458[\s\S]*aaaaaaaaaaaa/);
  assert.equal(deliveryFacts[1], '回测记录齐全');
  assert.match(deliveryFacts[2]!, /ui-review · browser regression plus unit tests\./);
  assert.match(deliveryFacts[3]!, /verify and build passed; 12\/12 tests\./);
  assert.equal(deliveryFacts[4], 'mobile 390 not re-run.');
  assert.equal(deliveryFacts[5], 'none.');
  assert.equal(deliveryFacts[6], 'merge.');
  assert.equal(deliveryFacts[7], 'mr-report');

  // V06: progress and two different Agent timelines.
  await page.getByRole('button', { name: '进度时间轴', exact: true }).click();
  const phaseSteps = await page.locator('.ct-phase b').allInnerTexts();
  assert.deepEqual(phaseSteps, ['方案与评审', '双 Agent 独立清单', '独立复核', '交付与发布']);
  assert.equal(await page.locator('.ct-phase[data-status="completed"]').count(), 1);
  const steps = await page.locator('.ct-step b').allInnerTexts();
  assert.equal(steps.length, 7);
  assert.deepEqual([...steps].sort(), ['Multica 候选发布及回测', 'Watch 方案实施', '功能实现与浏览器回测', '更新 MR 与报告', '待派单的后续项', '管理界面复核', '旧决策：是否继续旧方案？'].sort());
  assert.match(await text(page.locator('.ct-goal')), /目标[\s\S]*把 Chat 变成用户与 Chief 的管理协作面/);
  assert.match(await text(page.locator('.ct-progress')), /工作状态：进行中/);
  assert.match(await text(page.locator('.ct-progress')), /长时间未推进：backlog（等待已到期/);
  assert.match(await text(railRow('Chief 管理能力建设')), /进行中 · 3 个活跃 Agent · 0 个待处理 Agent/);
  assert.match(await text(railRow('Chief 管理能力建设')), /长时间未推进：backlog（等待已到期/);
  const doneRow = page.locator('.ct-step', { hasText: '功能实现与浏览器回测' });
  assert.match(await text(doneRow), /验收：回测记录齐全/);
  assert.match(await text(doneRow), /方案未记录/);
  assert.match(await text(doneRow), /已有成果：功能验证记录/);
  assert.match(await text(doneRow), /结案归属：[\s\S]*独立评审/);
  const planRow = page.locator('.ct-step', { hasText: 'Watch 方案实施' });
  assert.match(await text(planRow), /方案未记录[\s\S]*打开方案 Artifact：Watch 方案与评审报告/);
  assert.ok((await page.locator('.ct-progress .ct-h2').allInnerTexts()).includes('已完成'));
  assert.ok((await page.locator('.ct-progress .ct-h2').allInnerTexts()).includes('已取消'));
  await shot('V06a-progress', ['goal from the Thread summary', 'work state from Todos, HC observation, Asks and waits',
    'stalled Todos listed separately with last real progress', 'plan reference and existing results are explicit',
    'closure attribution only from recorded actions', 'current/blocked/next/completed/cancelled sections', 'no percentage']);
  await page.getByRole('button', { name: '对话', exact: true }).click();
  await agentsOpen();
  const select = page.getByLabel('选择 Agent');
  const value = await select.locator('option', { hasText: 't-fixture-b' }).getAttribute('value');
  await select.selectOption(value!);
  await page.locator('.ct-timeline').waitFor();
  const facts = page.locator('.ct-agent-facts');
  assert.match(await text(facts), /运行[\s\S]*claude-code/);
  assert.match(await text(facts), /Agent 自报[\s\S]*未独立验证/);
  assert.equal(await facts.locator('dt', { hasText: '独立验证' }).locator('xpath=following-sibling::dd[1]').innerText(), '未独立验证 · 下一步：安排独立复审');
  assert.match(await facts.locator('dt', { hasText: '本人审核' }).locator('xpath=following-sibling::dd[1]').innerText(), /已通过 · 当前目标 · 针对 ship-flow/);
  assert.equal(await facts.locator('dt', { hasText: '事项状态' }).count(), 1);
  const chiefJudgment = await facts.locator('dt', { hasText: 'Chief 判断' })
    .locator('xpath=following-sibling::dd[1]').innerText();
  assert.match(chiefJudgment, /本 Thread 最近结算/);
  assert.doesNotMatch(chiefJudgment, /交付后是否让 watch-impl 正常退出/);
  assert.deepEqual(await facts.locator('.ct-agent-state small').allInnerTexts(), ['连接', '中断', '切换', '退出']);
  assert.equal(await facts.locator('.ct-agent-state > span').count(), 4);
  const nativeButton = page.getByRole('button', { name: '查看原生显示（只读）' });
  await nativeButton.focus();
  await nativeButton.click();
  const native = page.getByRole('dialog', { name: /t-fixture-b 原生显示/ });
  await native.waitFor();
  assert.equal(await page.evaluate(() => document.activeElement?.getAttribute('aria-label')), '关闭原生显示',
    'opening the viewer moves focus to its close control');
  await native.locator('[role="alert"]').waitFor();
  assert.equal(await native.locator('textarea, input').count(), 0, 'native view has no input surface');
  assert.match(await text(native), /原生终端暂时不可达/);
  await shot('V06c-native-unavailable', ['native view is read-only and reports an unavailable terminal with retry', 'no input or send control']);
  await page.keyboard.press('Escape');
  assert.equal(await native.count(), 0);
  assert.equal(await nativeButton.evaluate(e => e === document.activeElement), true,
    'closing the viewer returns focus to its trigger');
  await shot('V06d-agent-facts', ['structured Agent facts split self-report from independent review', 'transition strip 连接/中断/切换/退出']);
  const reviewEvents = await page.locator('.ct-event').count();
  const reviewTitles = await page.locator('.ct-event strong').allInnerTexts();
  assert.ok(reviewEvents >= 4);
  assert.ok(reviewTitles.includes('Agent · 回报'));
  assert.ok(reviewTitles.includes('Chief · 提出决定'));
  await page.locator('.ct-event details > summary').first().click();
  await page.locator('.ct-event .ct-raw').first().waitFor();
  const value2 = await select.locator('option', { hasText: 't-fixture-a' }).getAttribute('value');
  await select.selectOption(value2!);
  await page.waitForTimeout(500);
  const implEvents = await page.locator('.ct-event').count();
  assert.notEqual(implEvents, reviewEvents);
  await page.locator('[aria-label="Agents"]').scrollIntoViewIfNeeded();
  await shot('V06b-agent-timelines', ['Agent dropdown switches between ui-review and watch-impl timelines',
    'different event counts per Agent', 'each event expands to its raw evidence']);

  // V06e: two Agents on one Todo with one runtime are told apart by their HC handle before switching.
  const activeList = page.locator('#ct-agents details.ct-panel').nth(1);
  const pairRows = activeList.locator('.ct-agent-row').filter({ hasText: /t-fixture-[bc]/ });
  assert.equal(await pairRows.count(), 2);
  const pairTexts = await pairRows.allInnerTexts();
  assert.ok(pairTexts.some(t => /t-fixture-b[\s\S]*claude-code/.test(t)));
  assert.ok(pairTexts.some(t => /t-fixture-c[\s\S]*claude-code/.test(t)));
  const optionTexts = await select.locator('option').allInnerTexts();
  assert.ok(optionTexts.some(t => /^t-fixture-b · claude-code · (活跃|待处理)$/.test(t)), JSON.stringify(optionTexts));
  assert.ok(optionTexts.some(t => /^t-fixture-c · claude-code · (活跃|待处理)$/.test(t)), JSON.stringify(optionTexts));
  assert.ok(optionTexts.includes('ui-review · unknown · 已结束'),
    'a historical record without a stored address gets no invented handle');
  const selectByHandle = async (address: string) => {
    const option = select.locator('option', { hasText: address });
    assert.equal(await option.count(), 1);
    const id = (await option.getAttribute('value'))!;
    await select.selectOption(id);
    await page.waitForTimeout(300);
    return id;
  };
  const handleB = await selectByHandle('t-fixture-b');
  assert.equal(await activeList.locator('.ct-agent-row[data-selected]').filter({ hasText: 't-fixture-b' }).count(), 1);
  const handleC = await selectByHandle('t-fixture-c');
  assert.notEqual(handleB, handleC, 'the Worker ID routes the choice, not the handle');
  assert.equal(await activeList.locator('.ct-agent-row[data-selected]').filter({ hasText: 't-fixture-c' }).count(), 1);
  assert.equal(await select.inputValue(), handleC);
  await shot('V06e-agent-handles', ['same-Todo same-runtime Agents show distinct HC handles in the active list and selector',
    'a record without a stored address shows no invented handle']);
  if (mobile && await page.getByRole('button', { name: '关闭 Agents' }).isVisible()) await page.getByRole('button', { name: '关闭 Agents' }).click();

  // V07: management records default to Chief -> Agent actions; raw evidence is a separate view.
  await page.getByRole('button', { name: '管理记录', exact: true }).click();
  assert.ok(await page.locator('.ct-record').count() >= 2);
  assert.match(await text(page.locator('.ct-management-head')), /Chief → Agent 的派发、跟进、评审、验收与退出/);
  assert.doesNotMatch(await text(page.locator('.ct-management')), /w-[0-9a-f]{12}/, 'management names handles, not raw worker ids');
  await page.locator('.ct-record > summary').first().click();
  await page.locator('.ct-record .ct-raw').first().waitFor();
  assert.ok(await page.getByRole('button', { name: /复制(管理动作|原始记录|管理记录)/ }).count() >= 1);
  await shot('V07-management', ['default view lists structured management actions with receipt/effect', 'action body expanded and copyable']);

  // V07d: a management-record artifact ref opens that exact version; returning keeps the filter and open row,
  // including after leaving the Thread and coming back.
  const agentFilter = page.getByLabel('按 Agent 筛选');
  const watchValue = await agentFilter.locator('option', { hasText: 'watch-impl' }).getAttribute('value');
  await agentFilter.selectOption(watchValue!);
  assert.equal(await page.locator('.ct-fact').count(), 1);
  await page.locator('.ct-fact > summary').first().click();
  await page.locator('.ct-fact .ct-raw').first().waitFor();
  await page.getByRole('button', { name: /打开当时版本/ }).click();
  const factArtifact = page.locator('.ct-artifact');
  await factArtifact.waitFor();
  assert.match(await text(factArtifact), /实施范围/);
  assert.doesNotMatch(await text(factArtifact), /第二版/, 'the record keeps the version it cited');
  await page.getByRole('button', { name: '返回管理记录' }).click();
  await page.locator('.ct-fact .ct-raw').first().waitFor();
  assert.equal(await page.getByLabel('按 Agent 筛选').inputValue(), watchValue);
  assert.equal(await page.locator('.ct-fact').count(), 1);
  assert.equal(await page.locator('.ct-fact[open]').count(), 1);
  await shot('V07d-management-artifact', ['management artifact ref opens the cited version', 'return keeps the Agent filter and expanded row']);
  await railOpen(() => page.getByRole('button', { name: '工作台' }).click());
  await page.locator('.ct-overview').waitFor();
  await page.locator('.ct-workrow', { hasText: 'Chief 管理能力建设' }).click();
  await page.getByTestId('thread-counts').waitFor();
  await page.getByRole('button', { name: '管理记录', exact: true }).click();
  assert.equal(await page.getByLabel('按 Agent 筛选').inputValue(), watchValue, 'Agent filter survives leaving the Thread');
  assert.equal(await page.locator('.ct-fact').count(), 1);
  assert.equal(await page.locator('.ct-fact[open]').count(), 1, 'expanded row survives leaving the Thread');
  await shot('V07e-management-restored', ['returning after leaving the Thread restores Agent filter and expanded row']);
  await page.getByRole('button', { name: '原始证据', exact: true }).click();
  assert.ok(await page.locator('.ct-record').count() >= 2);
  await page.locator('.ct-record > summary').first().click();
  assert.ok(await page.getByRole('button', { name: '复制原始记录' }).count() >= 1);
  await shot('V07b-raw', ['raw evidence is a separate explicit view', 'exact body stays copyable']);
  await page.getByRole('button', { name: '对话', exact: true }).click();
  assert.equal(await page.locator('.ct-record').count(), 0);

  // V07c: the canonical delivery card and an artifact without a proven acceptance link.
  await page.getByRole('button', { name: '关键产出', exact: true }).click();
  const deliveryCard = page.locator('.ct-delivery-card', { hasText: '交付决定 · ship-flow' });
  await deliveryCard.waitFor();
  assert.match(await text(deliveryCard), /交付决定 · ship-flow[\s\S]*已通过 · 当前目标/);
  assert.match(await text(deliveryCard), /测试人 \/ 方法[\s\S]*ui-review · browser regression plus unit tests\./);
  assert.equal(await deliveryCard.locator('.ct-delivery-fields dt').count(), 8);
  assert.match(await text(deliveryCard), /后续[\s\S]*mr-report/, 'a completed reviewed Todo keeps its dependent');
  assert.match(await text(page.locator('.ct-delivery-card', { hasText: /交付决定 · release/ })), /独立复审未通过/);
  assert.match(await text(page.locator('.ct-delivery-card', { hasText: /交付决定 · mr-report/ })), /评审已过期/);
  assert.match(await text(page.locator('.ct-artifacts')), /未关联验收/);
  const collapsedPlan = page.locator('.ct-card', { hasText: 'Watch 方案与评审报告' });
  assert.match(await text(collapsedPlan), /已复审 · 当前文件待核验/, 'a collapsed card does not claim the current file is accepted');
  assert.doesNotMatch(await text(collapsedPlan), /独立复审通过/);
  await page.getByRole('button', { name: 'Watch 方案与评审报告' }).click();
  const latestReport = page.locator('.ct-card', { hasText: 'Watch 方案与评审报告' });
  await latestReport.locator('.ct-warn-text').waitFor();
  assert.match(await text(latestReport.locator('.ct-warn-text')), /文件已改变或不存在/,
    'the latest version no longer matches its pinned bytes; the Ask and the record still open their own version');
  assert.match(await text(latestReport.locator('.ct-chip').first()), /内容已失效/,
    'a changed file is never shown as passed, even when a review is linked to that version');
  // The user CLI registered a same-Todo review for a version whose bytes still match: that one is green.
  const reviewedEvidence = page.locator('.ct-card', { hasText: 'Watch 复核证据' });
  assert.match(await text(reviewedEvidence), /已复审 · 当前文件待核验/);
  await reviewedEvidence.getByRole('button', { name: 'Watch 复核证据' }).click();
  await reviewedEvidence.locator('.ct-artifact').waitFor();
  assert.match(await text(reviewedEvidence.locator('.ct-chip').first()), /独立复审通过/,
    'after reading the unchanged bytes, the same-Todo review is shown as passed');
  assert.match(await text(reviewedEvidence.locator('.ct-artifact')), /Watch 复核证据（fixture）/, 'the reviewed version reads its own body');
  await shot('V07c-artifacts', ['canonical delivery card has all eight required fields', 'artifact without an exact evidence+passed-review link is 未关联验收', 'a changed latest version is invalid, not accepted', 'a CLI-registered same-Todo review marks its version green']);
  // V07f: a Thread-level citation from the Web write entry opens by its own reference, next to SQLite artifacts.
  const threadCard = page.locator('.ct-card', { hasText: 'Thread 级证据引用' });
  assert.equal(await threadCard.count(), 1);
  assert.ok(await page.locator('.ct-card', { hasText: 'Watch 方案与评审报告' }).count(), 'a SQLite artifact is in the same list');
  const threadButton = threadCard.getByRole('button', { name: 'Thread 级证据引用' });
  await threadButton.click();
  assert.equal(await threadButton.getAttribute('aria-expanded'), 'true');
  const threadBody = threadCard.locator('.ct-artifact');
  await threadBody.waitFor();
  assert.match(await text(threadBody), /Thread 级证据（fixture）/);
  await shot('V07f-thread-artifact', ['a Thread-only citation opens its own content', 'SQLite artifact and thread-only citation coexist']);
  await threadButton.click();
  // V07g: a late response for the card just left must never paint the newly opened card.
  await page.route('**/artifacts/thread:*', async r => {
    await new Promise(f => setTimeout(f, 800));
    try { await r.continue(); } catch { /* the client already switched away */ }
  }, { times: 1 });
  await threadButton.click();
  await page.getByRole('button', { name: 'Watch 方案与评审报告' }).click();
  const rapid = page.locator('.ct-card', { hasText: 'Watch 方案与评审报告' });
  await rapid.locator('.ct-warn-text').waitFor();
  await page.waitForTimeout(1000);
  assert.doesNotMatch(await text(rapid), /Thread 级证据（fixture）/, 'a late read never paints the card opened next');
  await shot('V07g-rapid-switch', ['a slow read for the previous artifact never appears on the card switched to']);
  await page.getByRole('button', { name: '对话', exact: true }).click();

  // V08: narrow layout drawers, restore and keyboard.
  if (mobile) {
    await page.getByRole('button', { name: /^Agents/ }).click();
    await page.locator('#ct-agents .ct-panel').first().waitFor();
    assert.equal(await page.locator('#ct-agents .ct-panel').count(), 4);
    await shot('V08a-agents-drawer', ['Agents opens as a drawer with all four blocks']);
    await page.getByRole('button', { name: '关闭 Agents' }).click();
    await noOverflow();
    await page.getByRole('button', { name: '打开项目列表' }).click();
    await page.locator('.host-rail').getByText('Chief 管理能力建设').waitFor();
    await shot('V08b-rail-drawer', ['project tree opens as a drawer over the Thread']);
    await page.getByRole('button', { name: '关闭项目列表' }).click();
    await page.reload();
    await page.getByTestId('thread-counts').waitFor();
    assert.match(page.url(), /thread=main/);
    await page.getByLabel('发给 Hoopoe 的消息').focus();
    await page.keyboard.type('键盘输入可达');
    assert.ok(await page.getByLabel('发给 Hoopoe 的消息').isVisible());
    await noOverflow();
    await shot('V08c-restore-keyboard', ['reload restores the selected Thread', 'composer reachable and visible', 'no horizontal overflow']);
  }
  // H17b: after leaving a Thread, its last in-Thread snapshot must not mask a later external decision.
  await railOpen(() => page.getByRole('button', { name: '工作台' }).click());
  await page.locator('.ct-overview').waitFor();
  const mainDb = join(catalog, 'main', 'chief.db');
  await exec(args.python!, ['-c', `import sqlite3,sys,time
c=sqlite3.connect(sys.argv[1]); n=time.time()
c.execute("INSERT OR REPLACE INTO decisions(id,todo_id,question,basis,options,created,state,updated,agent_id) VALUES(?,?,?,?,?,?,'open',?,(SELECT worker_id FROM workers WHERE todo_id='watch-impl' LIMIT 1))",
          ('d'*32,'watch-impl','离开 Thread 后的新问题','过期快照回归','[]',n,n))
c.commit()`, mainDb]);
  const freshRow = page.locator('.ct-workrow', { hasText: 'Chief 管理能力建设' });
  await freshRow.filter({ hasText: /1 待处理/ }).waitFor({ timeout: 10_000 });
  await shot('V09-overview-fresh-after-leave', ['the overview replaces the last in-Thread snapshot once a list poll succeeds',
    'a decision created after leaving the Thread becomes visible']);
  await exec(args.python!, ['-c', `import sqlite3,sys
c=sqlite3.connect(sys.argv[1]); c.execute("DELETE FROM decisions WHERE id=?",('d'*32,)); c.commit()`, mainDb]);
  // The fixture injects a 503 on the read-only native endpoint; any other 5xx (including a real 500 there) fails.
  const unexpectedServer = serverErrors.filter(e => !(e.status === 503 && /\/agents\/[^/]+\/native$/.test(new URL(e.url).pathname)));
  assert.deepEqual(unexpectedServer, []);
  assert.deepEqual(errors, []);
} finally {
  await writeFile(join(out, 'scenes.json'), JSON.stringify({ fixture: 'chief-ui-fixture-v1', viewport: VIEWPORT, commit, dirty,
    errors, expectedErrors, serverErrors, scenes }, null, 2));
  await browser.close();
  child.kill('SIGINT');
}
