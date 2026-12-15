import ReactMarkdown, { type Components, type ExtraProps } from 'react-markdown';
import remarkGfm from 'remark-gfm';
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

const components: Components = {
  pre: ({ node }) => <CodeBlock node={node} />,
  // defaultUrlTransform already blanks unsafe schemes (javascript:, data:, ...); render those as plain text.
  a: ({ href, children }) => (href ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a> : <span className="ct-unsafe-link">{children}</span>),
  table: ({ children }) => <div className="ct-table-scroll" tabIndex={0} role="region" aria-label="表格"><table>{children}</table></div>,
  img: ({ alt }) => <span className="ct-meta">[图片：{alt || '无描述'}]</span>,
};

export function Markdown({ text }: { text: string }) {
  return (
    <div className="ct-markdown">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>{text}</ReactMarkdown>
    </div>
  );
}
