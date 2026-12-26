import ReactMarkdown, { type Components, type ExtraProps } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Mark } from './Mark.tsx';
import { CopyButton } from './ui.tsx';

type Element = NonNullable<ExtraProps['node']>;
type ElementContent = Element['children'][number];

const DIAGRAMS = new Set(['mermaid', 'plantuml', 'graphviz', 'dot', 'd2']);

const textOf = (node: ElementContent): string =>
  node.type === 'text' ? node.value : node.type === 'element' ? node.children.map(textOf).join('') : '';

function CodeBlock({ node }: { node: Element | undefined }) {
  const code = node?.children[0];
  const text = code ? textOf(code).replace(/\n$/, '') : '';
  const classes = code?.type === 'element' ? code.properties.className : undefined;
  const language = Array.isArray(classes) ? String(classes.find(c => String(c).startsWith('language-')) ?? '').slice(9) : '';
  const diagram = DIAGRAMS.has(language);
  return (
    <figure className="ct-code" data-diagram={diagram || undefined}>
      <figcaption>
        <span>{diagram ? `${language} 图（源码）` : language || '代码'}</span>
        <CopyButton text={text} label="复制代码" />
      </figcaption>
      {diagram ? <p className="ct-meta">此处不渲染图形，按原样显示源码。</p> : null}
      <pre><code>{text}</code></pre>
    </figure>
  );
}

/** A table cell that is only a state reads as a badge, whoever wrote the table. */
const CELL_STATE: [RegExp, string][] = [
  [/^(已合入|已完成|完成|通过|验收通过|已通过|已上线|已验收|pass(ed)?|done|ok|success)$/i, 'done'],
  [/^(实施中|进行中|推进中|开发中|评审中|验证中|部署中|running|in progress)$/i, 'active'],
  [/^(等你处理|待你决定|待验收|待合入|待确认|suspect)$/i, 'wait'],
  [/^(失败|未通过|受阻|阻塞|fail(ed)?|blocked)$/i, 'blocked'],
  [/^(未开始|待开始|待迁移|未验证|未覆盖|已暂停|pending|skipped|n\/a)$/i, 'idle'],
];

const CELL_MARK: Record<string, ['ok' | 'no' | 'check', string]> = { '✅': ['ok', '通过'], '❌': ['no', '未通过'], '➖': ['check', '未覆盖'] };

const components: Components = {
  td: ({ node, children }) => {
    const text = node ? textOf(node).trim() : '';
    const sign = /^(✅|❌|➖)\uFE0F?\s*/.exec(text), mark = sign && CELL_MARK[sign[1]!];
    if (mark) {
      // Only the leading sign becomes an icon; formatting in the rest of the cell stays.
      const [first, ...rest] = Array.isArray(children) ? children : [children];
      const said = typeof first === 'string' ? first.replace(/^\s*(✅|❌|➖)\uFE0F?\s*/, '') : first;
      return <td><Mark kind={mark[0]} label={text.length > sign[0].length ? mark[1] : undefined}/>{text.length > sign[0].length ? [said, ...rest] : mark[1]}</td>;
    }
    const state = CELL_STATE.find(([re]) => re.test(text))?.[1];
    return <td>{state ? <span className="ct-cell-state" data-state={state}>{children}</span> : children}</td>;
  },
  pre: ({ node }) => <CodeBlock node={node} />,
  // defaultUrlTransform already blanks unsafe schemes (javascript:, data:, ...); render those as plain text.
  a: ({ href, children }) => (href ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a> : <span className="ct-unsafe-link">{children}</span>),
  table: ({ children }) => <div className="ct-table-scroll" tabIndex={0} role="region" aria-label="表格"><table>{children}</table></div>,
  img: ({ alt }) => <span className="ct-meta">[图片：{alt || '无描述'}]</span>,
};

const reportComponents: Components = {
  ...components,
  p: ({ children }) => {
    // Only promote plain paragraph labels. Leave Markdown links, inline code and fenced examples intact.
    if (typeof children !== 'string') return <p>{children}</p>;
    if (/^(?:总览|结论|验证结果|风险|下一步)[：:]$/.test(children)) return <h3>{children}</h3>;
    const section = /^([一二三四五六七八九十]+、[^。\n]{1,48}?)(?=\s+结论[：:])/.exec(children);
    return section ? <><h3>{section[1]}</h3><p>{children.slice(section[0].length).trimStart()}</p></> : <p>{children}</p>;
  },
};

export function Markdown({ text, report = false }: { text: string; report?: boolean }) {
  return (
    <div className="ct-markdown">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={report ? reportComponents : components}>{text}</ReactMarkdown>
    </div>
  );
}
