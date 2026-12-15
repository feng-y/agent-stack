import type { DeliveryReviewDto, TodoDto } from '../../api/types.ts';

export function reviewState(review: DeliveryReviewDto | null): { text: string; tone: string } {
  if (!review) return { text: '未记录', tone: 'muted' };
  if (review.state === 'passed' && review.current) return { text: '已通过 · 当前目标', tone: 'ok' };
  if (review.state === 'passed') return { text: '评审已过期', tone: 'warn' };
  if (review.state === 'failed') return { text: '独立复审未通过', tone: 'bad' };
  if (review.state === 'invalidated') return { text: '已失效，需重新审查', tone: 'warn' };
  return { text: '待复核', tone: 'warn' };
}

// The one field projection shared by the Chat summary and the canonical Artifacts card.
// Missing data is `未记录`; nothing is inferred from a verdict or from the review prose.
export function DeliveryFields({ todo, todos }: { todo: TodoDto; todos: TodoDto[] }) {
  const review = todo.latestReview!;
  const followups = todos.filter(t => t.dependsOn.includes(todo.id)).map(t => t.id);
  return (
    <dl className="ct-delivery-fields">
      <dt>改动</dt><dd>{todo.goal}{review.target ? ` · ${review.target.project}!${review.target.mr}` : ''}{review.headSha ? ` · ${review.headSha.slice(0, 12)}` : ''}</dd>
      <dt>理由</dt><dd>{todo.acceptance || '未记录'}</dd>
      <dt>测试人 / 方法</dt><dd>{review.reviewerHandle || '未记录'}{review.method ? ` · ${review.method}` : ' · 方法未记录'}</dd>
      <dt>结果</dt><dd>{review.result || '未记录'}</dd>
      <dt>遗漏</dt><dd>{review.omissions || '未记录'}</dd>
      <dt>风险</dt><dd>{review.risks || '未记录'}</dd>
      <dt>建议</dt><dd>{review.recommendation || '未记录'}</dd>
      <dt>后续</dt><dd>{followups.length ? followups.join('、') : '无'}</dd>
    </dl>
  );
}
