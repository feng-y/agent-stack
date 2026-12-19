import type { ReactNode } from 'react';
import { Markdown } from '../../components/Markdown.tsx';

export interface ChatMessageProps {
  body: string;
  own?: boolean;
  timestamp: string;
  clock: string;
  receipt?: string;
  tags?: ReactNode;
  context?: ReactNode;
  children?: ReactNode;
}

// Presentational only. A host supplies the message and receipt; this does not dispatch or render raw HTML.
export function ChatMessage({ body, own, timestamp, clock, receipt, tags, context, children }: ChatMessageProps) {
  return (
    <article className="ct-msg ct-chat-message" data-own={own || undefined}
      aria-label={own ? '我的消息' : 'Hoopoe 的消息'} aria-description={receipt} title={receipt}>
      <div className="ct-msg-body">
        <header className="ct-msg-head">
          <b>{own ? '你' : 'Hoopoe'}</b>
          <time className="ct-time" dateTime={timestamp}>{clock}</time>
          {tags}
        </header>
        {context}
        <div className={own ? 'ct-user-bubble' : 'ct-chief-text'}><Markdown text={body} /></div>
        {children}
      </div>
    </article>
  );
}
