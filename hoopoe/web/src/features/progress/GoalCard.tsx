import { useState } from 'react';
import { errorCode } from '../../api/error.ts';
import type { ApiErrorCode, GoalActionInput, TodoDto } from '../../api/types.ts';
import { Markdown } from '../../components/Markdown.tsx';
import { ERROR_TEXT, formatTime } from '../../components/ui.tsx';
import { criterionText, goalForUser } from './goal.ts';

export function Criteria({ todo }: { todo: TodoDto }) {
  if (!todo.criteria?.length) return null;
  return <ul className="ct-checklist" aria-label="逐条验收">
    {todo.criteria.map(c => <li key={c.id} data-result={c.result ?? 'none'}>
      <span>{c.text}<small className="ct-meta"> · {criterionText(c)}</small></span>
    </li>)}
  </ul>;
}

/** The user's own act on a Goal: put the Chief's draft in force or drop it, or accept the proven Goal. */
export function GoalCard({ todo, disabled, act, refresh }: {
  todo: TodoDto; disabled?: boolean; act: (input: GoalActionInput) => Promise<unknown>; refresh: () => void;
}) {
  const [sending, setSending] = useState<GoalActionInput['action'] | null>(null);
  const [failure, setFailure] = useState<{ code: ApiErrorCode; message: string } | null>(null);
  const kind = goalForUser(todo);
  const draft = todo.goalDraft;
  if (!kind) return null;
  async function run(action: GoalActionInput['action'], revision: number) {
    if (sending || disabled) return;
    setSending(action);
    setFailure(null);
    try {
      await act({ todoId: todo.id, action, revision });
    } catch (error) {
      setFailure({ code: errorCode(error), message: error instanceof Error ? error.message : String(error) });
    } finally {
      setSending(null);
      refresh();
    }
  }
  const button = (action: GoalActionInput['action'], revision: number, text: string) =>
    <button type="button" className={action === 'discard' ? 'ct-button' : 'ct-button ct-primary'} disabled={disabled || !!sending}
      onClick={() => run(action, revision)}>{sending === action ? '提交中…' : text}</button>;
  const kept = new Set((todo.criteria ?? []).map(c => c.text + JSON.stringify(c.check ?? null)));
  const next = new Set((draft?.criteria ?? []).map(c => c.text));
  const dropped = (todo.criteria ?? []).filter(c => !next.has(c.text));
  return <section className="ct-card ct-goal-card" id={'goal-' + todo.id} data-goal-action={kind} tabIndex={-1} aria-label={kind === 'confirm' ? '确认目标' : '验收目标'}>
    <div className="ct-row"><span className="ct-pending">● 待你处理</span><span className="ct-meta">类别 {todo.id}</span></div>
    {kind === 'confirm' && draft ? <>
      <h3>{todo.goalState === 'review' ? '确认目标后才会开工' : 'Chief 建议修改目标'}</h3>
      <div className="ct-ask-basis"><span>Chief 说明</span>{draft.basis.trim() ? <Markdown text={draft.basis}/> : '未记录理由'}</div>
      <dl className="ct-ask-facts">
        <dt>目标</dt><dd>{draft.goal}</dd>
        <dt>验收条件</dt><dd><ul className="ct-checklist">
          {draft.criteria.map(c => <li key={c.id}><span>
            {todo.goalState !== 'review' && !kept.has(c.text + JSON.stringify(c.check ?? null)) && <b>新 · </b>}{c.text}
            {c.check && <small className="ct-meta"> · Core 将运行 <code>{c.check.join(' ')}</code></small>}</span></li>)}
          {todo.goalState !== 'review' && dropped.map(c => <li key={'-' + c.id}><s>{c.text}</s></li>)}
        </ul></dd>
        {draft.specRef && <><dt>方案</dt><dd><code>{draft.specRef}</code></dd></>}
        <dt>授权范围</dt><dd>{draft.authority.length ? draft.authority.map(a => <span className="ct-chip" key={a}>{a}</span>) : '无'}</dd>
      </dl>
      {todo.goalState !== 'review' && <p className="ct-meta">确认后，当前目标的成果不再算数，会按新目标重新开发和验收。确认前，当前目标照常推进。</p>}
      <p className="ct-meta">提出于 {formatTime(draft.created)}</p>
      <div className="ct-actions">{button('confirm', draft.revision, '确认目标')}{button('discard', draft.revision, '放弃草稿')}</div>
    </> : <>
      <h3>每条验收条件都有证据，等你验收</h3>
      <p>{todo.goal}</p>
      <Criteria todo={todo}/>
      <div className="ct-actions">{button('accept', todo.revision, '验收通过')}</div>
    </>}
    {failure && <p className="ct-error" role="alert">{ERROR_TEXT[failure.code]}<span className="ct-meta">（{failure.message}）</span></p>}
  </section>;
}
