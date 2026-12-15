import { useEffect, useState } from 'react';
import { errorCode } from '../../api/error.ts';
import type { ApiErrorCode, ArtifactDto, ArtifactReadDto, TodoDto } from '../../api/types.ts';
import { Markdown } from '../../components/Markdown.tsx';
import { ERROR_TEXT } from '../../components/ui.tsx';
import { useChief } from '../../module/context.ts';
import { DeliveryFields, reviewState } from '../delivery/Delivery.tsx';
import { readFor, type KeyedRead } from './readGuard.ts';

const CATEGORY: Record<string, string> = {
  design: '方案', code: '代码', review: '评审', backtest: '回测',
  report: '报告', screenshot: '截图', other: '其他',
};

// References only: SQLite owns the artifact and its pinned versions; thread.json is only a cache.
export function Artifacts() {
  const { api, state, go, route } = useChief();
  const [open, setOpen] = useState<{ id: string; versionId: string } | null>(() => route.artifact ?? null);
  const [keyedRead, setKeyedRead] = useState<KeyedRead<ArtifactReadDto | { error: ApiErrorCode }> | null>(null);
  const [task, setTask] = useState('all');
  const [category, setCategory] = useState('all');
  // The Ask or management record names the exact version; open it rather than the latest.
  useEffect(() => { if (route.artifact) setOpen(route.artifact); }, [route.artifact?.id, route.artifact?.versionId]);
  useEffect(() => {
    if (!open) return;
    document.getElementById('artifact-' + open.id)?.scrollIntoView({ block: 'nearest' });
  }, [open]);
  const openKey = open ? open.id + ':' + open.versionId : '';
  // Keyed by the requested version, so a late response cannot paint a newer card.
  const read = readFor(keyedRead, openKey);
  useEffect(() => {
    if (!open) return;
    const abort = new AbortController();
    const key = open.id + ':' + open.versionId;
    setKeyedRead(null);
    api.getArtifact(open.id, open.versionId, abort.signal).then(
      value => { if (!abort.signal.aborted) setKeyedRead({ key, value }); },
      e => { if (!abort.signal.aborted) setKeyedRead({ key, value: { error: errorCode(e) } }); });
    return () => abort.abort();
  }, [api, open]);
  const all = state.thread.artifacts;
  const items = all.filter(a => (task === 'all' || a.taskId === task) && (category === 'all' || (a.category ?? 'other') === category));
  const tasks = [...new Set(all.map(a => a.taskId).filter((x): x is string => !!x))];
  const reviewed = state.todos.filter(t => t.latestReview)
    .sort((a, b) => b.latestReview!.updated - a.latestReview!.updated);
  return (
    <section className="ct-scroll ct-artifacts" aria-label="关键产出">
      <h2 className="ct-h2">交付决定</h2>
      {reviewed.length ? reviewed.map(t => <DeliveryCard key={t.id} todo={t} todos={state.todos} onChat={() => go({ tab: 'chat' })} />)
        : <p className="ct-meta">还没有交付决定。独立评审记录会以完整卡片出现在这里。</p>}
      <h2 className="ct-h2">交付产物与验收证据</h2>
      {route.artifact && route.artifactFrom ? (
        <div className="ct-row">
          <button type="button" className="ct-button" onClick={() => route.artifactFrom === 'ask'
            ? go({ tab: 'chat', focus: route.artifactReturnAsk ?? null, artifact: null, artifactFrom: null, artifactReturnAsk: null })
            : go({ tab: 'management', artifact: null, artifactFrom: null })}>
            ← {route.artifactFrom === 'ask' ? '返回原 Ask' : '返回管理记录'}
          </button>
        </div>
      ) : null}
      {!all.length ? <p className="ct-meta">还没有关联的方案或产出。可在对话输入框用 ＋ 关联本机文件或链接。</p> : null}
      {all.length ? (
        <div className="ct-filter ct-artifact-filters" role="group" aria-label="产物筛选">
          <select aria-label="按任务筛选" value={task} onChange={e => setTask(e.target.value)}>
            <option value="all">全部任务</option>
            {tasks.map(id => <option key={id} value={id}>{id}</option>)}
          </select>
          <button type="button" aria-pressed={category === 'all'} onClick={() => setCategory('all')}>全部类别</button>
          {Object.entries(CATEGORY).map(([key, name]) => (
            <button key={key} type="button" aria-pressed={category === key} onClick={() => setCategory(key)}>{name}</button>
          ))}
        </div>
      ) : null}
      {all.length && !items.length ? <p className="ct-meta">当前组合没有产物。</p> : null}
      {items.map(a => {
        const id = a.id ?? '';
        const versionId = a.versionId ?? '';
        // A thread-only citation has no SQLite id; its named thread.json ref is the read address.
        const targetId = id || a.threadRef || String(all.indexOf(a));
        // The list entry reports the latest version; an Ask or record can open an earlier one.
        const expanded = !!open && open.id === targetId;
        const shownRead = expanded && read && !('error' in read) ? read : null;
        const loading = expanded && !read;
        // While a version is loading, or its bytes changed, show no acceptance claim from another version.
        const shownState = shownRead ? (shownRead.current === false ? 'invalid' : shownRead.state ?? 'current') : undefined;
        const source = shownRead ?? a;
        return (
          <div key={(a.versionId ?? ('path' in a ? a.path : a.url)) + a.title} id={'artifact-' + targetId}
            className="ct-card" data-artifact-state={shownState ?? a.state ?? 'current'}>
            <button type="button" className="ct-link" aria-expanded={expanded}
              onClick={() => {
                setOpen(expanded ? null : { id: targetId, versionId });
                if (!expanded) go({ artifact: null, artifactFrom: null, artifactReturnAsk: null });
              }}><b>{a.title}</b></button>
            <p className="ct-meta">
              {expanded ? (loading ? <span className="ct-chip" data-tone="muted">正在读取版本…</span>
                : shownRead ? <span className="ct-chip" data-tone={stateTone(shownState)}>{stateText(shownState)}</span> : null)
                : <span className="ct-chip" data-tone={collapsedTone(a)}>{collapsedText(a)}</span>}
              <span className="ct-chip">{CATEGORY[(shownRead?.category ?? a.category) ?? 'other'] ?? (shownRead?.category ?? a.category)}</span>
              {' '}{descriptor(source)}
              {shownRead?.provenance
                ? ` · 来源 ${shownRead.provenance.sourceKind}${shownRead.provenance.sourceId ? ' · ' + shownRead.provenance.sourceId : ''}`
                : a.requests.length ? ' · 来源 ' + a.requests.join('、') : ''}
              {(shownRead?.taskId ?? a.taskId) ? ` · ${shownRead?.taskId ?? a.taskId}` : ''}{(() => {
                const shownVersion = expanded ? shownRead?.versionId : versionId;
                return shownVersion ? ` · 版本 ${shownVersion.slice(0, 8)}` : '';
              })()}
            </p>
            {expanded ? !read ? <p className="ct-meta">正在读取…</p>
              : 'error' in read ? <p className="ct-error">{ERROR_TEXT[read.error]}</p>
              : read.current === false ? <p className="ct-warn-text">文件已改变或不存在，与关联时的内容不一致；此前记录的验收不能再用于这份内容。</p>
              : read.content !== null ? <div className="ct-artifact"><Markdown text={read.content} /></div>
              : read.url ? <a href={read.url} target="_blank" rel="noreferrer">打开链接</a>
              : <p className="ct-meta">文件过大或不是文本，未在页面中显示。</p> : null}
          </div>
        );
      })}
    </section>
  );
}

// One line describes the version actually being read, not the list's latest entry.
function descriptor(x: ArtifactDto | ArtifactReadDto): string {
  if ('url' in x && x.url) return `${x.url}${x.version ? ' · ' + x.version : ''}`;
  if (!('path' in x) || !x.path) return '';
  return `${x.path} · sha256 ${(x.sha256 ?? '').slice(0, 12)}…${x.size != null ? ' · ' + x.size + ' B' : ''}`;
}

// A stored review is bound to the pinned version; until the card reads the file it cannot vouch
// for the bytes on disk, so collapsing keeps the review fact and the unverified state.
function collapsedText(a: ArtifactDto): string {
  return a.state === 'verified' && 'path' in a ? '已复审 · 当前文件待核验' : stateText(a.state);
}
function collapsedTone(a: ArtifactDto): string | undefined {
  return a.state === 'verified' && 'path' in a ? 'muted' : stateTone(a.state);
}

// Green only when a passed review is linked to this exact version. A new version does not inherit it.
function stateText(state?: string): string {
  return ({ verified: '独立复审通过', invalid: '内容已失效', pending: '已登记 · 待独立验收' } as Record<string, string>)[state ?? ''] ?? '未关联验收';
}
function stateTone(state?: string): string {
  return ({ verified: 'ok', invalid: 'warn', pending: 'warn' } as Record<string, string>)[state ?? ''] ?? 'muted';
}

function DeliveryCard({ todo, todos, onChat }: { todo: TodoDto; todos: TodoDto[]; onChat: () => void }) {
  const status = reviewState(todo.latestReview);
  const review = todo.latestReview!;
  return (
    <article className="ct-card ct-delivery-card" data-tone={status.tone}>
      <header className="ct-delivery-head">
        <b>交付决定 · {todo.id}</b>
        <span className="ct-chip" data-tone={status.tone}>{status.text}</span>
      </header>
      <DeliveryFields todo={todo} todos={todos} />
      {review.messageExcerpt ? (
        <details className="ct-review-body">
          <summary>评审回复{review.messageTruncated ? '（节选）' : ''}</summary>
          <pre>{review.messageExcerpt}</pre>
        </details>
      ) : null}
      <button type="button" className="ct-linklike" onClick={onChat}>在对话中查看 Chief 的交付结论 →</button>
    </article>
  );
}
