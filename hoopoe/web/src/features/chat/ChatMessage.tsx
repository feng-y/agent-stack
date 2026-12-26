import type { ReactNode } from 'react';
import { CodeXml } from 'lucide-react';
import { Markdown } from '../../components/Markdown.tsx';

export interface ChatMessageProps {
  body: string;
  own?: boolean;
  name?: string; // who speaks when it is neither the user nor Hoopoe
  role?: string; // what that speaker does here
  timestamp: string;
  clock: string;
  receipt?: string;
  tags?: ReactNode;
  context?: ReactNode;
  children?: ReactNode;
}

// Presentational only. A host supplies the message and receipt; this does not dispatch or render raw HTML.
export function ChatMessage({ body, own, name, role, timestamp, clock, receipt, tags, context, children }: ChatMessageProps) {
  return (
    <article className="ct-msg ct-chat-message" data-own={own || undefined}
      aria-label={own ? '我的消息' : `${name ?? 'Hoopoe'} 的消息`} aria-description={receipt} title={receipt}>
      <div className="ct-msg-body">
        <header className="ct-msg-head">
          {!own && <i className="ct-speaker" data-who={name ? 'worker' : 'hoopoe'} aria-hidden="true">{name ? <CodeXml size={13}/> : 'H'}</i>}
          <b>{own ? '你' : name ?? 'Hoopoe'}</b>
          {role && <span className="ct-role">{role}</span>}
          <time className="ct-time" dateTime={timestamp}>{clock}</time>
          {tags}
        </header>
        {context}
        <div className={own ? 'ct-user-bubble' : 'ct-chief-text'}><Markdown text={body} report={role === 'Worker'} /></div>
        {children}
      </div>
    </article>
  );
}
