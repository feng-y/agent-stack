import { useState } from 'react';
import { errorCode } from '../../api/error.ts';
import type { ApiErrorCode, GoalActionInput, TodoDto } from '../../api/types.ts';
import { Mark } from '../../components/Mark.tsx';
import { Markdown } from '../../components/Markdown.tsx';
import { ERROR_TEXT, formatTime } from '../../components/ui.tsx';
import { commandText, criterionText, goalForUser } from './goal.ts';

/** Each criterion with its result and what proves it. */
export function Criteria({ todo }: { todo: TodoDto }) {
  if (!todo.criteria?.length) return null;
  return <table className="ct-criteria"><thead><tr><th>验收项</th><th>结果</th><th>依据</th></tr></thead>
    <tbody>{todo.criteria.map(c => <tr key={c.id} data-result={c.result ?? 'none'}><td>{c.text}</td>
      <td>{c.result === 'passed' ? <><Mark kind="ok"/>通过</> : c.result === 'failed' ? <><Mark kind="no"/>未通过</> : c.result === 'waived' ? <><Mark kind="check"/>已接受</> : <><Mark kind="todo"/>未验证</>}</td>
      <td title={c.check ? commandText(c.check) : c.ref ?? undefined}>{criterionText(c)}</td></tr>)}</tbody></table>;
}

/** The user's own act on a Goal: put the Chief's draft in force or drop it, or accept the proven Goal. */
export function GoalCard({ todo, disabled, act, refresh }: {
  todo: TodoDto; disabled?: boolean; act: (input: GoalActionInput) => Promise<unknown>; refresh: () => void;
}) {
  const [sending, setSending] = useState<GoalActionInput['action'] | null>(null);
  const [failure, setFailure] = useState<{ code: ApiErrorCode; message: string } | null>(null);
  const kind = goalForUser(todo);
  const draft = todo.goalDraft;
  // The state is polled: what the user is reading may be replaced under the button.
  const shown = draft ? 'draft ' + draft.revision : todo.evidenceSeen ?? '';
  const [read, setRead] = useState('');
  const reading = kind ? read || shown : '';
  if (reading !== read) setRead(reading);
  const changed = reading !== shown;
  if (!kind) return null;
  async function run(action: GoalActionInput['action'], revision: number) {
    if (sending || disabled) return;
    setSending(action);
    setFailure(null);
    try {
      await act({ todoId: todo.id, action, revision, seen: action === 'accept' ? todo.evidenceSeen ?? '' : '' });
    } catch (error) {
      setFailure({ code: errorCode(error), message: error instanceof Error ? error.message : String(error) });
    } finally {
      setSending(null);
      refresh();
    }
  }
  const button = (action: GoalActionInput['action'], revision: number, text: string) =>
    <button type="button" className={action === 'discard' ? 'ct-button' : 'ct-button ct-primary'} disabled={disabled || changed || !!sending}
      onClick={() => run(action, revision)}>{sending === action ? '提交中…' : text}</button>;
  const criterionKey = (c: NonNullable<TodoDto['criteria']>[number] | (NonNullable<TodoDto['goalDraft']>['criteria'][number])) =>
    JSON.stringify([c.text, c.check ?? null, c.workflow ?? null]);
  const kept = new Set((todo.criteria ?? []).map(criterionKey));
  const next = new Set((draft?.criteria ?? []).map(c => c.text));
  const dropped = (todo.criteria ?? []).filter(c => !next.has(c.text));
  return <section className="ct-card ct-goal-card" id={'goal-' + todo.id} data-goal-action={kind} tabIndex={-1} aria-label={kind === 'confirm' ? '确认目标' : '验收目标'}>
    <div className="ct-row"><span className="ct-pending">{kind === 'confirm' ? '对齐' : '验收'}</span><span className="ct-meta">类别 {todo.id}</span></div>
    {kind === 'confirm' && draft ? <>
      <h3>{todo.goalState === 'review' ? '确认目标后才会开工' : 'Chief 建议修改目标'}</h3>
      <div className="ct-ask-basis"><span>Chief 说明</span>{draft.basis.trim() ? <Markdown text={draft.basis}/> : '未记录理由'}</div>
      <dl className="ct-ask-facts">
        <dt>目标</dt><dd>{draft.goal}</dd>
        <dt>验收条件</dt><dd><ul className="ct-checklist">
          {draft.criteria.map(c => <li key={c.id}><span>
            {todo.goalState !== 'review' && !kept.has(criterionKey(c)) && <b>新 · </b>}{c.text}
            {c.check && <small className="ct-meta"> · Core 将运行 <code>{commandText(c.check)}</code></small>}
            {c.workflow && <small className="ct-meta" title={c.workflow.inputsSha256}> · Workflow <code>{c.workflow.version} · {c.workflow.bundleDigest.slice(0, 12)}</code></small>}</span></li>)}
          {todo.goalState !== 'review' && dropped.map(c => <li key={'-' + c.id}><s>{c.text}</s></li>)}
        </ul></dd>
        {draft.specRef && <><dt>方案</dt><dd><code>{draft.specRef}</code></dd></>}
        <dt>授权范围</dt><dd>{draft.authority.length ? draft.authority.map(a => <span className="ct-chip" key={a}>{a}</span>) : '无'}</dd>
        <dt>最终验收</dt><dd>{draft.chiefAccepts ? 'Chief 可代你验收（来自你发布的 Pipeline）' : '由你验收'}</dd>
      </dl>
      {todo.goalState !== 'review' && <p className="ct-meta">确认后，当前目标的成果不再算数，会按新目标重新开发和验收。确认前，当前目标照常推进。</p>}
      {todo.decision && <p className="ct-meta">确认后，还没回答的问题会作废：{todo.decision.question}</p>}
      <p className="ct-meta">提出于 {formatTime(draft.created)}</p>
      <div className="ct-actions">{button('confirm', draft.revision, '确认目标')}{button('discard', draft.revision, '放弃草稿')}</div>
    </> : <>
      <h3>每条验收条件都有证据，等你验收</h3>
      <p>{todo.goal}</p>
      <Criteria todo={todo}/>
      <div className="ct-actions">{button('accept', todo.revision, '验收通过')}</div>
    </>}
    {changed && <p className="ct-warn-text" role="status">{kind === 'confirm' ? 'Chief 更新了草稿' : '提交或证据有变化'}，请重新看过上面的内容。
      <button type="button" className="ct-link" onClick={() => setRead(shown)}>已看过</button></p>}
    {failure && <p className="ct-error" role="alert">{ERROR_TEXT[failure.code]}<span className="ct-meta">（{failure.message}）</span></p>}
  </section>;
}
