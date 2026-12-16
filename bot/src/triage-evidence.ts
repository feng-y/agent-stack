import type { BotRoute, BotSourceEvent } from './source-event.js';

export type TriageEvidence = {
  thread: { source:'slack'; account:string; channel:string; root:string;
    messages: Array<{ ts:string; text:string; hasAttachments:boolean }> };
  duplicates: { source:'github'; repository:string; terms:string[];
    issues: Array<{ number:number; title:string; state:string; url:string }>; complete:boolean };
};
export interface TriageEvidenceProvider {
  check?(): void;
  collect(route: BotRoute, event: BotSourceEvent, signal: AbortSignal): Promise<TriageEvidence>;
}
type Http = (url: URL, init: RequestInit) => Promise<Response>;

const endpoints = { slack:'https://slack.com/api/', github:'https://api.github.com/' };
const shaLike = /^\d{8,16}\.\d{6}$/;
export const validRepository = (r: unknown): r is string =>
  typeof r === 'string' && /^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9_.-]{1,100}$/.test(r) &&
  !r.endsWith('/.') && !r.endsWith('/..');
const object = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);
const partial = new Set(['about','after','again','before','error','fails','the','and','for','from','with','this','that','when','shows']);
const bounded = (v: unknown, n: number) => typeof v === 'string' ? v.slice(0,n) : '';

/** Read only and pinned to the named upstreams. Redirects are refused, so a
 * supplied event cannot send a credential or request to a different host. */
export class SlackGitHubEvidence implements TriageEvidenceProvider {
  constructor(private readonly slackToken: string | undefined, private readonly githubToken: string | undefined,
      private readonly http: Http = fetch) {}

  check() {
    if (!this.slackToken) throw new Error('bot_evidence_slack_not_configured');
    if (!this.githubToken) throw new Error('bot_evidence_github_not_configured');
  }

  private async request(url: URL, token: string, signal: AbortSignal, domain: string, method: 'GET'|'POST' = 'GET') {
    const deadline = AbortSignal.any([signal,AbortSignal.timeout(8_000)]);
    let response: Response;
    try {
      response = await this.http(url, { method,redirect:'error',signal:deadline,
        headers:{ Authorization:'Bearer ' + token, Accept:'application/json', 'User-Agent':'agent-stack-bot' } });
    } catch { throw new Error('bot_evidence_' + domain + '_unreachable'); }
    if (!response.ok) throw new Error('bot_evidence_' + domain + '_http_' + response.status);
    const reader = response.body?.getReader();
    if (!reader) throw new Error('bot_evidence_' + domain + '_response_invalid');
    const chunks: Uint8Array[] = [];
    let bytes = 0;
    try {
      for (;;) {
        const next = await reader.read();
        if (next.done) break;
        bytes += next.value.length;
        if (bytes > 1_048_576) {
          await reader.cancel();
          throw Error();
        }
        chunks.push(next.value);
      }
      const data:unknown = JSON.parse(Buffer.concat(chunks).toString('utf8'));
      if (!object(data)) throw Error();
      return data;
    } catch { throw new Error('bot_evidence_' + domain + '_response_invalid'); }
    finally { reader.releaseLock(); }
  }

  async collect(route: BotRoute, event: BotSourceEvent, signal: AbortSignal): Promise<TriageEvidence> {
    if (!route.evidence || route.source !== 'slack' || !validRepository(route.evidence.repository) ||
        route.account !== event.account || route.channel !== event.channel || event.source !== 'slack' ||
        !event.topLevel || !shaLike.test(event.root)) throw new Error('bot_evidence_scope_invalid');
    if (!this.slackToken) throw new Error('bot_evidence_slack_not_configured');
    if (!this.githubToken) throw new Error('bot_evidence_github_not_configured');
    const identity = await this.request(new URL('auth.test',endpoints.slack),this.slackToken,signal,'slack','POST');
    if (identity.ok !== true || identity.team_id !== event.account) throw new Error('bot_evidence_slack_account_mismatch');
    const messages: TriageEvidence['thread']['messages'] = [];
    const seen = new Set<string>();
    let cursor = '';
    for (let page=0; page<4; page++) {
      const url = new URL('conversations.replies',endpoints.slack);
      url.searchParams.set('channel',event.channel);
      url.searchParams.set('ts',event.root);
      url.searchParams.set('limit','15');
      if (cursor) url.searchParams.set('cursor',cursor);
      const response = await this.request(url,this.slackToken,signal,'slack');
      if (response.ok !== true || !Array.isArray(response.messages) || !response.messages.length) {
        throw new Error('bot_evidence_source_thread_unverified');
      }
      // A first page rooted at a reply or a different thread is not admissible.
      if (page === 0 && (!object(response.messages[0]) || response.messages[0].ts !== event.root ||
          (response.messages[0].thread_ts !== undefined && response.messages[0].thread_ts !== event.root))) {
        throw new Error('bot_evidence_source_thread_unverified');
      }
      for (const raw of response.messages) {
        if (!object(raw) || typeof raw.ts !== 'string' || !shaLike.test(raw.ts) ||
            (raw.ts !== event.root && raw.thread_ts !== event.root)) throw new Error('bot_evidence_source_thread_unverified');
        if (seen.has(raw.ts)) continue;
        if (messages.length >= 30 || typeof raw.text !== 'string' || raw.text.length > 4_000) {
          throw new Error('bot_evidence_source_thread_too_large');
        }
        seen.add(raw.ts);
        messages.push({ts:raw.ts,text:raw.text,hasAttachments:
          (Array.isArray(raw.files) && raw.files.length > 0) || (Array.isArray(raw.attachments) && raw.attachments.length > 0)});
      }
      const next = object(response.response_metadata) ? response.response_metadata.next_cursor : undefined;
      if (!next && response.has_more !== true) { cursor = ''; break; }
      if (typeof next !== 'string' || !next || next.length > 512 || next === cursor) throw new Error('bot_evidence_source_thread_incomplete');
      cursor = next;
    }
    if (cursor || !messages.length) throw new Error('bot_evidence_source_thread_incomplete');
    // Derive keywords from the verified root, never forward caller qualifiers.
    const repo = route.evidence.repository;
    const access = await this.request(new URL('repos/' + repo,endpoints.github),this.githubToken,signal,'github');
    if (typeof access.full_name !== 'string' || access.full_name.toLowerCase() !== repo.toLowerCase()) {
      throw new Error('bot_evidence_github_repository_mismatch');
    }
    const normalized = messages[0].text.replace(/<[^>]*>/g,' ').normalize('NFKC').toLowerCase();
    const words = new Intl.Segmenter(undefined,{granularity:'word'}).segment(normalized);
    const terms = [...new Set([...words].flatMap(({segment,isWordLike}) =>
      isWordLike && /^[\p{L}\p{N}]{2,24}$/u.test(segment) && !partial.has(segment) &&
      (!/^[a-z0-9]+$/.test(segment) || segment.length >= 4) ? [segment] : []))].slice(0,3);
    if (!terms.length) throw new Error('bot_evidence_duplicate_search_no_terms');
    const search = new URL('search/issues',endpoints.github);
    search.searchParams.set('q','repo:' + repo + ' is:issue ' + terms.map(s => '"' + s + '"').join(' '));
    search.searchParams.set('per_page','15');
    const result = await this.request(search,this.githubToken,signal,'github');
    if (!Array.isArray(result.items) || !Number.isSafeInteger(result.total_count) || typeof result.incomplete_results !== 'boolean') {
      throw new Error('bot_evidence_duplicate_search_invalid');
    }
    const issues = result.items.map(raw => {
      if (!object(raw) || raw.pull_request || typeof raw.repository_url !== 'string' ||
          raw.repository_url.toLowerCase() !== ('https://api.github.com/repos/' + repo).toLowerCase() ||
          typeof raw.number !== 'number' || !Number.isSafeInteger(raw.number) || raw.number <= 0 ||
          (raw.state !== 'open' && raw.state !== 'closed')) throw new Error('bot_evidence_duplicate_search_scope_mismatch');
      return {number:raw.number,title:bounded(raw.title,300),state:raw.state,url:'https://github.com/' + repo + '/issues/' + raw.number};
    });
    return {thread:{source:'slack',account:event.account,channel:event.channel,root:event.root,messages},
      duplicates:{source:'github',repository:repo,terms,issues,
        complete: result.incomplete_results === false && Number(result.total_count) <= issues.length}};
  }
}
