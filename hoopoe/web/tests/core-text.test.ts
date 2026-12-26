import assert from 'node:assert/strict';
import { test } from 'node:test';
import { conclusionText, nextActionText, recordText, speakerText, summaryText, threadName, checkingText } from '../src/components/coreText.ts';

test('core next actions and record speakers read in Chinese; anything else is shown as written', () => {
  assert.equal(nextActionText('await user decision'), '等待用户决定');
  assert.equal(nextActionText('apply user decision'), '执行用户决定');
  assert.equal(nextActionText('核对 report 后完成'), '核对 report 后完成');
  assert.equal(speakerText('Chief record'), 'Chief 记录');
  assert.equal(speakerText('t1h7'), 't1h7');
  assert.equal(conclusionText('normal exit'), '正常退出');
  assert.equal(conclusionText('worker crashed twice'), 'worker crashed twice');
});

test('templated core records are rendered; user and Chief text is never rewritten', () => {
  assert.equal(recordText({ id: 'outbox:retired:a1', body: 'Worker exited normally and was archived: t1h7' }), 'Worker t1h7 已正常退出并归档');
  assert.equal(recordText({ id: 'outbox:superseded:d1', body: 'Decision superseded by a user change: Ship it?' }), 'Todo 已被用户修改，原决策失效：Ship it?');
  assert.equal(recordText({ id: 'input:x', body: 'Worker exited normally and was archived: t1h7' }), 'Worker exited normally and was archived: t1h7');
  assert.equal(recordText({ id: 'outbox:wake:w1', body: 'apply user decision' }), 'apply user decision');
});

test('Thread display names stay human while the raw id remains the fallback', () => {
  assert.equal(threadName('rook-work'), 'Rook Work 交付');
  assert.equal(threadName('chief-local-web'), 'Chief 管理能力建设');
  assert.equal(threadName('custom-thread', 'Human title'), 'Human title');
  assert.equal(threadName('custom-thread'), 'custom-thread');
});

test('overview summaries drop markdown and native paths without leaving gaps', () => {
  assert.equal(summaryText('**Chat-first** 两个 MR 已验收，可以合入。'), 'Chat-first 两个 MR 已验收，可以合入');
  assert.equal(summaryText('Chief 复核 work-v31-closeout 的独立发布交接计时器。'), 'Chief 复核 work-v31-closeout 的独立发布交接计时器');
  assert.equal(summaryText('原因是在 /tmp/rook-ap-nyxpkg.IMqh 里 cd 后 rm 相对路径。'), '原因是在该路径里 cd 后 rm 相对路径');
  assert.equal(summaryText('timer check-t1f4-stop1：仍停在同一个 Hook 确认。'), '仍停在同一个 Hook 确认');
  assert.equal(summaryText(''), '与 Chief 的协作记录');
});

test('a running check says which one it is and for how long', () => {
  assert.equal(checkingText({ index: 2, total: 3, since: 0 }, 59), '正在跑检查 2/3');
  assert.equal(checkingText({ index: 1, total: 1, since: 0 }, 720), '正在跑检查，已 12 分');
  assert.equal(checkingText({ index: 1, total: 1, since: 0 }, 3_900), '正在跑检查，已 1 小时 5 分');
});
