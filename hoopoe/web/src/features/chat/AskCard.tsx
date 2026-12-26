import { useState } from 'react';
import { errorCode } from '../../api/error.ts';
import type { AnswerDecisionInput, ApiErrorCode, MessageDto, StateDto } from '../../api/types.ts';
import { Markdown } from '../../components/Markdown.tsx';
import { ERROR_TEXT, formatClock, label } from '../../components/ui.tsx';
import { useChief } from '../../module/context.ts';
import { acceptanceText, checkSummary } from './acceptanceText.ts';
import { decisionText } from './provenance.ts';

const RECEIPT: Record<string, string> = {
  queued: '已写入，等待 Chief 读取', delivered: 'Chief 已收到', processed: 'Chief 已处理', replied: 'Chief 已回复',
};

// The one actionable surface for an Ask. After an answer the card stays as history: resolved or superseded, never clickable.
export function AskCard({ message, decisionId }: { message: MessageDto; decisionId: string }) {
  const { api, state, route, go, refresh } = useChief();
  return <DecisionCard decisionId={decisionId} state={state} created={message.created} fallback={message}
    focused={route.focus === decisionId} disabled={state.profile.frozen} refresh={refresh}
    answer={input => api.answerDecision(input)} openReport={(id, versionId) => go({
      tab: 'artifacts', artifact: { id, versionId }, artifactFrom: 'ask', artifactReturnAsk: decisionId,
    })}/>;
}

export function DecisionCard({ decisionId, state, created, fallback, disabled, focused, compact, folded, answer: submit, refresh, openReport }: {
  decisionId: string; state: StateDto; created: number; fallback?: MessageDto; disabled?: boolean; focused?: boolean;
  compact?: boolean; // the Workbench chat: every card is a line that opens; its scope folds too
  folded?: boolean; // an open card that is not the next one to answer
  answer: (input: AnswerDecisionInput) => Promise<unknown>; refresh: () => void;
  openReport?: (id: string, versionId: string) => void;
}) {
  // An answered Ask leaves thread.asks; its history row keeps the basis and report version readable.
  const ask = state.thread.asks.find(a => a.id === decisionId)
    ?? state.thread.historyAsks.find(a => a.id === decisionId);
  const answer = state.messages.find(m => m.id === 'outbox:answer:' + decisionId);
  const agent = state.thread.agents.find(a => a.id === ask?.agentId);
  const todo = state.todos.find(t => t.id === (ask?.todoId ?? fallback?.todoId));
  const [other, setOther] = useState<string | null>(null);
  const [sending, setSending] = useState<string | null>(null);
  const [failure, setFailure] = useState<{ code: ApiErrorCode; message: string } | null>(null);
  const [fallbackQuestion, ...fallbackBasis] = (fallback?.body ?? '').split('\n');
  const asked = decisionText(ask?.question ?? fallbackQuestion ?? '');
  const explanation = decisionText(ask?.basis ?? fallbackBasis.join('\n'));
  const acceptance = compact && ask?.kind === 'accept' ? acceptanceText(asked, explanation) : undefined;
  // The question itself is the title; what follows it reads as the explanation.
  const end = compact ? asked.search(/\n|[？?](?![\w=])/) + 1 : 0;
  const question = acceptance?.title ?? (end ? asked.slice(0, end).trim() : asked);
  const basis = [end ? asked.slice(end).trim() : '', explanation].filter(Boolean).join('\n\n');

  async function reply(text: string) {
    if (!ask || !text.trim() || sending || disabled) return;
    setSending(text);
    setFailure(null);
    try {
      await submit({ todoId: ask.todoId, decisionId: ask.id, expectedRevision: ask.revision, answer: text });
      setOther(null);
    } catch (error) {
      setFailure({ code: errorCode(error), message: error instanceof Error ? error.message : String(error) });
    } finally {
      setSending(null);
      refresh();
    }
  }

  const status = ask?.state === 'answered' || answer ? 'resolved' : ask?.state === 'open' ? 'open' : 'superseded';
  const facts = todo ? (
    <dl className="ct-ask-facts">
      <dt>授权范围</dt>
      <dd>{todo.authority.length ? todo.authority.map(a => <span className="ct-chip" key={a}>{a}</span>) : '未记录'}</dd>
      <dt>验收条件</dt>
      <dd>{todo.acceptance || '未记录'}</dd>
    </dl>
  ) : null;
  const checks = ask?.checklist ?? [];
  const summaries = compact && ask?.kind === 'accept' ? checks.map(checkSummary) : checks;
  const card = (
    <section className="ct-card ct-ask" id={compact ? undefined : 'ask-' + decisionId} data-ask={decisionId} data-status={status}
      data-focused={focused || undefined} tabIndex={-1}>
      <div className="ct-row">
        {status === 'open' ? <span className="ct-pending">● 待你处理</span>
          : status === 'resolved' ? <span className="ct-done">✓ 已答复</span>
          : <span className="ct-meta">已失效</span>}
        {todo && !compact && <span className="ct-meta">类别 {todo.id}</span>}
        <span className="ct-grow" />
      </div>
      <h3>{question}</h3>
      {acceptance ? <div className="peer-acceptance">
        {acceptance.items.length ? <div className="peer-findings">
          {acceptance.items.map(({ title, text }, i) => text.length > 100
            ? <details key={i} open><summary>{title}</summary><Markdown text={text}/></details>
            : <div key={i}><strong>{title}</strong><Markdown text={text}/></div>)}
        </div> : <Markdown text={acceptance.evidence}/>}
        <details><summary>原始任务要求</summary><Markdown text={acceptance.goal}/></details>
      </div> : <div className="ct-ask-basis"><span>Chief 说明</span>{basis.trim() ? <Markdown text={basis} /> : '未记录建议'}</div>}
      {ask?.candidate ? <p className="ct-meta">候选：<b title={ask.candidate}>{compact ? ask.candidate.replace(/\b([0-9a-f]{8})[0-9a-f]{12,}\b/g, '$1') : ask.candidate}</b></p> : null}
      {checks.length ? (
        <div className="ct-ask-basis">
          {compact ? <strong>交付检查</strong> : <span>交付检查</span>}
          <ul className="ct-checklist">{summaries.map((item, i) => <li key={i}>{item}</li>)}</ul>
          {summaries.some((item, i) => item !== checks[i]) && <details className="ct-ask-scope">
            <summary>查看检查命令与执行细节</summary>
            <ul className="ct-checklist">{checks.map((item, i) => <li key={i}>{item}</li>)}</ul>
          </details>}
        </div>
      ) : null}
      {ask?.reportRef ? (
        <p className="ct-meta">
          依据报告：{state.thread.artifacts.find(a => a.id === ask.reportRef)?.title ?? ask.reportRef}
          {ask.reportVersionId
            ? openReport
              ? <button type="button" className="ct-link" onClick={() => openReport(ask.reportRef!, ask.reportVersionId!)}>打开当时版本 ›</button>
              : <span> · 版本 <code>{ask.reportVersionId}</code></span>
            : <span className="ct-warn-text"> · 未记录当时报告版本（缺口），不能定位到版本</span>}
        </p>
      ) : null}
      {compact && facts ? <details className="ct-ask-scope"><summary>授权范围和验收条件</summary>{facts}</details> : facts}
      <p className="ct-meta">
        {agent ? `${agent.handle} · ${agent.runtime}` : ask ? 'Thread 级' : ''}{agent || ask ? ' · ' : ''}{formatClock(created)}
      </p>
      {status === 'open' ? (
        <>
          <div className="ct-actions">
            {ask!.options.map(o => (
              <button key={o} type="button" className="ct-button" disabled={disabled || !!sending} onClick={() => reply(o)}>
                {sending === o ? '提交中…' : o}
              </button>
            ))}
            {other === null ? <button type="button" className="ct-link" disabled={disabled || !!sending} onClick={() => setOther('')}>其他答复</button> : null}
          </div>
          {other !== null ? (
            <form className="ct-other" onSubmit={e => { e.preventDefault(); void reply(other); }}>
              <textarea autoFocus rows={2} value={other} onChange={e => setOther(e.target.value)} aria-label="其他答复" placeholder="写下你的答复…" />
              <div className="ct-actions">
                <button type="submit" className="ct-button ct-primary" disabled={disabled || !other.trim() || !!sending}>{sending === other ? '提交中…' : '答复'}</button>
                <button type="button" className="ct-button" onClick={() => setOther(null)} disabled={disabled || !!sending}>取消</button>
              </div>
            </form>
          ) : null}
          {failure ? (
            <p className="ct-error" role="alert">
              {failure.code === 'unknown' || failure.code === 'unavailable'
                ? '答复结果待核对：视图已重新读取。若卡片仍待确认，可以再次答复。'
                : ERROR_TEXT[failure.code]}
              <span className="ct-meta">（{failure.message}）</span>
            </p>
          ) : null}
        </>
      ) : answer ? (
        <>
          <p className="ct-answer">
            我的答复：<b>{answer.body}</b>
            <span className="ct-receipt" data-state={answer.state ?? undefined}>{answer.state ? RECEIPT[answer.state] ?? label(answer.state) : 'Core 已记录'}</span>
          </p>
          {failure && (failure.code === 'unknown' || failure.code === 'unavailable') ? (
            <p className="ct-error" role="alert">答复响应丢失；重新读取后已确认写入，未重复提交。</p>
          ) : null}
        </>
      ) : <p className="ct-meta">此事项已由后续变更取代，无需处理。</p>}
    </section>
  );
  if (!compact) return card;
  return <details className="ct-ask-fold" id={'ask-' + decisionId} data-status={status} tabIndex={-1} open={status === 'open' && !folded}>
    <summary><span className={status === 'open' ? 'ct-pending' : status === 'resolved' ? 'ct-done' : 'ct-meta'}>{status === 'open' ? '待你处理' : status === 'resolved' ? '✓ 已答复' : '已失效'}</span> {question}
      {answer && <b> {answer.body}</b>}</summary>
    {card}
  </details>;
}
