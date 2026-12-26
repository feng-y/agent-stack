import assert from 'node:assert/strict';
import test from 'node:test';
import { acceptanceText, checkSummary } from '../src/features/chat/acceptanceText.ts';

test('keep every sentence of a conclusion and the original order of warnings', () => {
  const goal = '核对发布。\n1. 只读\n2. 不发布';
  const evidence = '- 风险：需要人工检查\n- 结论 1（发布）：构建通过。生产部署失败，禁止上线。';
  const result = acceptanceText('请验收目标（有 1 条未通过）：' + goal, 'Chief 说明：\n' + evidence)!;
  assert.equal(result.goal, goal);
  assert.match(result.title, /1 条未通过/);
  assert.deepEqual(result.items, [{title:'', text:'风险：需要人工检查'}, {title:'发布', text:'构建通过。生产部署失败，禁止上线。'}]);
});

test('show the complete assessment for mixed lists and code examples', () => {
  assert.equal(acceptanceText('要发布吗？', 'Chief 说明：\n- 有风险'), undefined);
  assert.equal(acceptanceText('请验收目标：任务', '普通答复'), undefined);
  for (const evidence of [
    '- 100 tests passed',
    '- 结论 1（测试）：通过。\n- **风险**：不能发布',
    '- 示例：\n```\n- 结论 1（发布）：通过。\n```\n- 实际验收失败。',
    '- 结论 1（测试）：通过。\n  生产失败。',
  ]) {
    const result = acceptanceText('请验收目标：任务', 'Chief 说明：\n' + evidence)!;
    assert.deepEqual(result.items, []);
    assert.equal(result.evidence, evidence);
  }
});

test('only command details are folded, keeping failure reasons and review warnings', () => {
  assert.equal(checkSummary('c1「构建」：命令 npm run build 通过 @0123456789ab 于 /work'), 'c1「构建」：通过');
  assert.equal(checkSummary('c2「测试」：命令 npm test 未通过 @0123456789ab 于 /work，超时'), 'c2「测试」：未通过，超时');
  for (const line of ['注意：当前提交没有通过独立 Review', 'c1「测试」：命令 npm test 没有结果', 'c2「构建」：用户接受未满足',
    'c3「测试」：命令 echo 通过 @0123456789ab 于 /work 未通过 @0123456789ab 于 /work']) assert.equal(checkSummary(line), line);
});
