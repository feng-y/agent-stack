import { useEffect, useState, type RefObject } from 'react';
import { Mark } from '../../components/Mark.tsx';
import { ChatMessage } from '../../features/chat/ChatMessage.tsx';
import { date, dayTime } from '../model/time.ts';
import { agentRuntimeName, REPORT_LABEL, tidy, type ChatEvent, type threadReport } from '../workbench.ts';

const EVENT_LABEL: Record<ChatEvent['kind'], string> = { supervision: '监督', worker: 'Worker', pipeline: 'Pipeline' };
const LONG = 700;
const iso = (at: number) => new Date(at * 1000).toISOString();

/** A Worker's report is a turn of the conversation; a change of state is one quiet line. */
export function EventLine({ event }: { event: ChatEvent }) {
  const [open, setOpen] = useState(false);
  if (event.body) {
    // Cut only between blocks, never inside a table or code.
    const blocks = event.body.split(/\n{2,}(?![^`]*```(?:[^`]|$))/);
    let size = 0;
    const kept = open || event.body.length <= LONG ? blocks : blocks.filter((b, n) => (size += b.length) <= LONG || n === 0);
    return <ChatMessage name={agentRuntimeName(event.who)} role="Worker" body={kept.join('\n\n')} timestamp={iso(event.at)} clock={dayTime(event.at)}>
      {kept.length < blocks.length && <button type="button" className="ct-link" onClick={() => setOpen(true)}>展开全文</button>}</ChatMessage>;
  }
  const body = <><span className="peer-event-kind">{EVENT_LABEL[event.kind]}</span><span className="peer-event-text">{event.text}</span>
    <time dateTime={iso(event.at)} title={date(event.at)}>{dayTime(event.at)}</time></>;
  return event.detail.length
    ? <details className="peer-event" data-kind={event.kind}><summary>{body}</summary>{event.detail.map(x => <p key={x}>{x}</p>)}</details>
    : <div className="peer-event" data-kind={event.kind}>{body}</div>;
}

/** Hoopoe's closing turn: where the Thread stands, counted from stored records only. */
export function ProgressReport({ report, sentence, readAt, stale }: { report: ReturnType<typeof threadReport>; sentence: string; readAt: number; stale: boolean }) {
  if (!report.rows.length) return null;
  const pill = (kind: string, text: string) => <span className="peer-pill" data-state={kind}>{text}</span>;
  return <ChatMessage body={sentence} timestamp={iso(readAt)} clock={`${dayTime(readAt)} ${stale ? '上次读取' : '实时汇总'}`}>
    <section className="peer-progress-report" id="thread-report" aria-label="当前进展">
      <div className="peer-progress-card">
        <div><strong>{report.done} / {report.rows.length}</strong>{pill('done', `${report.unit}已完成 ${Math.round(report.done / report.rows.length * 100)}%`)}</div>
        <div className="peer-progress-track" aria-hidden="true">{report.segments.map(x => <i key={x.state} data-state={x.state} style={{ flexGrow: x.count }}/>)}</div>
        <ul>{report.segments.map(x => <li key={x.state}><i data-state={x.state} aria-hidden="true"/><span>{REPORT_LABEL[x.state]}</span><b>{x.count}</b></li>)}</ul>
      </div>
      {report.unit === '任务' && <table><thead><tr><th>任务</th><th>验收条件</th><th>状态</th></tr></thead>
        <tbody>{report.rows.map(r => <tr key={r.id}><td>{r.title}</td><td>{r.note || '—'}</td><td>{pill(r.state, r.text ?? REPORT_LABEL[r.state])}</td></tr>)}</tbody></table>}
      {report.criteria.length > 0 && <><h3>验收</h3><table><thead><tr><th>验收项</th><th>结果</th></tr></thead>
        <tbody>{report.criteria.map(c => <tr key={c.key}><td>{c.text}{c.goal && <small> · {c.goal}</small>}</td><td>{c.result === 'passed' ? <><Mark kind="ok"/>通过</> : c.result === 'failed' ? <><Mark kind="no"/>未通过</> : c.result === 'waived' ? <><Mark kind="check"/>你已接受未满足</> : <><Mark kind="todo"/>未验证</>}{c.why && `，${tidy(c.why)}`}</td></tr>)}</tbody></table></>}
    </section></ChatMessage>;
}

/** Short marks along the edge: where you are in a long conversation, and a way to jump. */
export function MessageMap({ log, count }: { log: RefObject<HTMLDivElement | null>; count: number }) {
  const [at, setAt] = useState(count - 1);
  const turns = () => [...(log.current?.querySelectorAll<HTMLElement>('.peer-conversation > *') ?? [])];
  useEffect(() => {
    const el = log.current;
    if (!el) return;
    const follow = () => {
      const top = el.getBoundingClientRect().top + 48;
      const seen = turns().filter(x => x.getBoundingClientRect().top <= top).length - 1;
      setAt(el.scrollHeight - el.clientHeight - el.scrollTop < 4 ? count - 1 : Math.max(0, seen));
    };
    follow();
    el.addEventListener('scroll', follow, { passive: true });
    return () => el.removeEventListener('scroll', follow);
  }, [log, count]);
  if (count < 6) return null;
  return <nav className="peer-map" aria-label="对话目录">{Array.from({ length: count }, (_, i) => <button type="button" key={i} aria-label={`第 ${i + 1} 条`} aria-current={i === at || undefined}
    onClick={() => turns()[i]?.scrollIntoView({ block: 'start' })}/>)}</nav>;
}
