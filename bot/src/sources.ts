import { execFile } from 'node:child_process';
import { lookup } from 'node:dns';
import { readdir, readFile, realpath, stat } from 'node:fs/promises';
import { get } from 'node:https';
import { BlockList, isIP } from 'node:net';
import { homedir } from 'node:os';
import { isAbsolute, join, normalize } from 'node:path';
import { promisify } from 'node:util';
import { GITHUB_READS, sourceLabel, type BotSource } from './view.js';

/**
 * What the host reads for a Bot before a turn. A person agreed to each source. The model gets the text and has no tools,
 * so nothing written in a page, an Issue or a file can make it send, open or change anything.
 */
export type SourceText = { label: string; ok: boolean; note: string; text: string };
export type SourceReader = (source: BotSource, signal: AbortSignal) => Promise<{ note: string; text: string }>;

const repo = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9._-]{1,100}$/;
/** Null when `raw` is not a source. A GitHub source may still miss its repository. */
export function readSource(raw: any): BotSource | null {
  if (raw?.kind === 'bots') return { kind: 'bots' };
  if (raw?.kind === 'github') return Object.hasOwn(GITHUB_READS, raw.read) && typeof raw.repo === 'string' && (raw.repo === '' || repo.test(raw.repo)) ? { kind: 'github', repo: raw.repo, read: raw.read } : null;
  if (raw?.kind === 'web') { try { const u = new URL(raw.url); return u.protocol === 'https:' && !u.username && !u.password && !u.port && raw.url.length <= 500 ? { kind: 'web', url: u.href, name: String(raw.name ?? '').slice(0, 60) } : null; } catch { return null; } }
  if (raw?.kind === 'files') return typeof raw.path === 'string' && raw.path.length <= 300 && !/[\x00-\x1f]/.test(raw.path) && (raw.path.startsWith('~/') || isAbsolute(raw.path)) ? { kind: 'files', path: normalize(raw.path) } : null;
  return null;
}

/** Cuts at whole characters and says that it did. */
export function cut(text: string, bytes: number): string {
  const b = Buffer.from(text);
  return b.length <= bytes ? text : b.subarray(0, bytes).toString('utf8').replace(/\uFFFD+$/, '') + '\n［后面的内容太长，没有读］';
}
const secret = /\b(?:gh[pousr]_|github_pat_|glpat-|sk-|xox[abprs]-|AKIA)[A-Za-z0-9_-]{12,}/g;

const run = promisify(execFile);
async function gh(args: string[], signal: AbortSignal): Promise<string> {
  try { return (await run('gh', args, { signal, timeout: 25_000, maxBuffer: 8 << 20, env: { ...process.env, GH_PROMPT_DISABLED: '1', NO_COLOR: '1' } })).stdout; }
  catch (error) {
    const e = error as { code?: unknown; stderr?: string };
    throw new Error(e.code === 'ENOENT' ? '这台机器没有 gh' : /auth login|HTTP 401/.test(e.stderr ?? '') ? 'gh 还没有登录' : /Could not resolve|HTTP 404/.test(e.stderr ?? '') ? '找不到这个仓库，或没有权限' : 'GitHub 没有读到');
  }
}
const weekAgo = () => new Date(Date.now() - 7 * 864e5).toISOString().slice(0, 10);
async function github({ repo: r, read }: Extract<BotSource, { kind: 'github' }>, signal: AbortSignal) {
  if (!r) throw new Error('还没有填仓库');
  const prs = async (search: string, fields: string, limit = 40, state = 'all') => JSON.parse(await gh(['pr', 'list', '-R', r, '--state', state, '--limit', String(limit), '--search', search, '--json', fields], signal)) as any[];
  const brief = (v: any[]) => v.map(p => ({ ...p, author: p.author?.login, ...(p.body !== undefined ? { body: cut(p.body, 600) } : {}) }));
  const withDiffs = async (v: any[], most: number) => {
    const parts = await Promise.all(v.slice(0, most).map(async p => `#${p.number} ${p.title}（${p.author?.login}）${p.url}\n${cut(await gh(['pr', 'diff', String(p.number), '-R', r], signal).catch(() => '改动没有读到'), Math.floor(80_000 / Math.min(v.length, most)))}`));
    return parts.join('\n\n') + (v.length > most ? `\n\n另有 ${v.length - most} 个没有读改动：${v.slice(most).map(p => '#' + p.number).join(' ')}` : '');
  };
  const list = 'number,title,author,url', count = (v: any[]) => `${v.length} 个`;
  switch (read) {
    case 'reviews': { const v = await prs('review-requested:@me', list, 20, 'open'); return { note: count(v), text: v.length ? await withDiffs(v, 4) : '现在没有等你评审的 PR。' }; }
    case 'diffs': { const v = await prs('merged:>=' + weekAgo(), list, 30, 'merged'); return { note: count(v), text: v.length ? await withDiffs(v, 8) : '最近 7 天没有合入。' }; }
    case 'merged': { const v = await prs('merged:>=' + weekAgo(), list + ',mergedAt,body,files', 50, 'merged'); return { note: count(v), text: JSON.stringify(brief(v).map(p => ({ ...p, files: p.files?.map((f: any) => f.path).slice(0, 15) }))) }; }
    case 'mine': { const v = await prs('author:@me updated:>=' + weekAgo(), list + ',state,mergedAt,updatedAt,reviewDecision', 40); return { note: count(v), text: JSON.stringify(brief(v)) }; }
    case 'open': {
      const [v, blockers] = await Promise.all([prs('', list + ',isDraft,createdAt,reviewDecision,statusCheckRollup', 40, 'open'), gh(['issue', 'list', '-R', r, '--state', 'open', '--limit', '40', '--json', 'number,title,labels,url,createdAt,assignees'], signal).catch(() => '[]')]);
      return { note: count(v), text: JSON.stringify({ pulls: brief(v).map(({ statusCheckRollup: c = [], ...p }) => ({ ...p, checks: c.length, failing: c.filter((x: any) => ['FAILURE', 'ERROR', 'TIMED_OUT'].includes(x.conclusion ?? x.state)).map((x: any) => x.name ?? x.context) })), issues: JSON.parse(blockers).map((i: any) => ({ ...i, labels: i.labels.map((l: any) => l.name), assignees: i.assignees.map((a: any) => a.login) })) }) };
    }
    case 'unreleased': {
      const last = JSON.parse(await gh(['release', 'list', '-R', r, '--limit', '1', '--json', 'tagName,publishedAt'], signal))[0], v = await prs(last ? 'merged:>' + last.publishedAt : '', list + ',mergedAt,body', 80, 'merged');
      return { note: count(v), text: JSON.stringify({ lastRelease: last ?? '还没有发布过', merged: brief(v) }) };
    }
    case 'checks': {
      const runs = JSON.parse(await gh(['run', 'list', '-R', r, '--limit', '60', '--json', 'databaseId,workflowName,headBranch,event,conclusion,createdAt,displayTitle,url,attempt'], signal)) as any[], bad = runs.filter(x => x.conclusion === 'failure');
      const logs = await Promise.all(bad.slice(0, 3).map(async x => `${x.workflowName} ${x.url}\n${(await gh(['run', 'view', String(x.databaseId), '-R', r, '--log-failed'], signal).catch(() => '日志没有读到')).slice(-7000)}`));
      return { note: `${bad.length} 次失败`, text: JSON.stringify(runs) + '\n\n' + logs.join('\n\n') };
    }
    case 'issues': {
      const [v, labels] = await Promise.all([gh(['issue', 'list', '-R', r, '--state', 'all', '--limit', '40', '--search', 'created:>=' + weekAgo(), '--json', 'number,title,body,labels,author,url,state'], signal), gh(['label', 'list', '-R', r, '--limit', '80', '--json', 'name,description'], signal).catch(() => '[]')]), issues = JSON.parse(v) as any[];
      return { note: count(issues), text: JSON.stringify({ labels: JSON.parse(labels), issues: issues.map(i => ({ ...i, author: i.author?.login, labels: i.labels.map((l: any) => l.name), body: cut(i.body ?? '', 1500) })) }) };
    }
  }
}

const inside = new BlockList();
for (const [net, bits] of [['0.0.0.0', 8], ['10.0.0.0', 8], ['100.64.0.0', 10], ['127.0.0.0', 8], ['169.254.0.0', 16], ['172.16.0.0', 12], ['192.0.0.0', 24], ['192.168.0.0', 16], ['198.18.0.0', 15], ['224.0.0.0', 3]] as const) inside.addSubnet(net, bits);
/** Only the public IPv6 range, and never an IPv4 address written as IPv6. */
export const isPublic = (address: string) => isIP(address) === 4 ? !inside.check(address) : isIP(address) === 6 && /^[23]/.test(address) && !/^2002:|^2001:0?:/i.test(address);
/** Connects only to public addresses, also after a redirect. The check is on the address that is then used. */
function page(url: string, signal: AbortSignal, hops = 3): Promise<{ type: string; body: string }> {
  return new Promise((ok, fail) => {
    const u = new URL(url), no = (why: string) => fail(new Error(why)), host = u.hostname.replace(/^\[|\]$/g, '');
    if (u.protocol !== 'https:' || u.port || u.username || u.password || (isIP(host) && !isPublic(host))) return no('只能读公开的 https 网页');
    const request = get(u, { signal, headers: { 'user-agent': 'feed-reader', accept: 'application/atom+xml, application/rss+xml, text/html, text/plain, application/json' },
      lookup: (name, options, done) => lookup(name, { ...options, all: true }, (error, found) => {
        const open = error ? [] : found.filter(a => isPublic(a.address));
        if (!open.length) return done(error ?? Object.assign(new Error('not public'), { code: 'EPRIVATE' }), '', 4);
        return (options as { all?: boolean }).all ? (done as unknown as (e: null, a: typeof open) => void)(null, open) : done(null, open[0]!.address, open[0]!.family);
      }) }, response => {
      const { statusCode = 0, headers } = response;
      if (statusCode >= 300 && statusCode < 400 && headers.location) {
        response.resume();
        if (!hops || !URL.canParse(headers.location, u)) return no('网页跳转不可用');
        return page(new URL(headers.location, u).href, signal, hops - 1).then(ok, fail);
      }
      if (statusCode !== 200) { response.resume(); return no(`网页返回 ${statusCode}`); }
      const chunks: Buffer[] = []; let size = 0, done = false;
      const end = () => { if (!done) { done = true; ok({ type: headers['content-type'] ?? '', body: Buffer.concat(chunks).toString('utf8') }); } };
      response.on('aborted', () => no('网页没有读完'));
      response.on('data', (c: Buffer) => { chunks.push(c); size += c.length; if (size > 3 << 20) { end(); response.destroy(); } }).on('end', end).on('error', () => no('网页没有读完'));
    });
    request.on('error', (e: NodeJS.ErrnoException) => no(e.code === 'EPRIVATE' ? '只能读公开的 https 网页' : '网页没有读到'));
  });
}
// A preview requested by the person. No Bot source, conversation or credential is saved here.
export async function readPlan(url: unknown) {
  const source = typeof url === 'string' && readSource({ kind: 'web', url });
  if (!source || source.kind !== 'web' || new URL(source.url).hash) throw Error('请选择无需登录的公开 HTTPS 链接');
  const { body, type } = await page(source.url, AbortSignal.timeout(15_000));
  if (Buffer.byteLength(body) > 3 << 20) throw Error('原文过大，请导出需要的消息');
  const mime = type.split(';')[0]!.trim().toLowerCase();
  if (!['text/plain', 'text/markdown', 'text/html'].includes(mime) || body.includes('\uFFFD') || body.includes('\0'))
    throw Error('请使用 UTF-8 文本、Markdown 或对话分享页');
  return { body, html: mime === 'text/html' };
}

const plain = (html: string) => html.replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, '$1').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/<(script|style|svg|noscript)\b[\s\S]*?<\/\1\s*>/gi, ' ').replace(/<[^>]*>/g, ' ')
  .replace(/&(?:quot|#34);/g, '"').replace(/&(?:#39|#x27|apos);/gi, "'").replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&').replace(/\s+/g, ' ').trim();
export function readPage(body: string): { note: string; text: string } {
  const items = body.match(/<(entry|item)\b[\s\S]*?<\/\1>/g);
  if (!items) return { note: '网页', text: cut(plain(body), 14_000) };
  const of = (item: string, ...names: string[]) => { for (const n of names) { const m = new RegExp(`<${n}\\b[^>]*>([\\s\\S]*?)</${n}>`).exec(item); if (m) return plain(m[1]!); } return ''; };
  return { note: `最近 ${Math.min(items.length, 15)} 条`, text: items.slice(0, 15).map((i, n) => [of(i, 'published', 'updated', 'pubDate', 'dc:date'), of(i, 'title'), /<link\b[^>]*href="([^"]+)"/.exec(i)?.[1] ?? of(i, 'link'), cut(of(i, 'content', 'content:encoded', 'summary', 'description'), n < 4 ? 3500 : 700)].filter(Boolean).join('\n')).join('\n\n') };
}

const skill = (text: string) => { const d = /^description:\s*(?:[>|][+-]?\s*\n)?\s*(.+)/m.exec(text.slice(0, 4000))?.[1] ?? ''; return d.length > 110 ? d.slice(0, 110) + '…' : d; };
/** Markdown only, by the name of the real file. A folder gives the head of each file, enough to see what is there. */
async function files(path: string) {
  const root = path.startsWith('~/') ? join(homedir(), path.slice(2)) : path, markdown = (p: string) => /\.md$/i.test(p);
  const info = await stat(root).catch(() => null);
  if (!info) throw new Error('没有这个文件或目录');
  if (!info.isDirectory()) { if (!markdown(await realpath(root)) || info.size > 2 << 20) throw new Error('只读 .md 文件'); return { note: '1 个文件', text: await readFile(root, 'utf8') }; }
  const seen = new Set<string>(), found: string[] = [], most = 400;
  const walk = async (at: string, shown: string, depth: number): Promise<void> => {
    const real = await realpath(at).catch(() => '');
    if (!real || seen.has(real)) return;
    seen.add(real);
    const listed = (await readdir(at, { withFileTypes: true }).catch(() => [])).sort((a, b) => a.name.localeCompare(b.name));
    // A Skill is its SKILL.md: what it is called and when it is used. The rest of its folder would crowd out the other Skills.
    if (listed.some(e => e.name === 'SKILL.md')) { found.push(`- ${shown}SKILL.md ${skill(await readFile(join(at, 'SKILL.md'), 'utf8').catch(() => ''))}`); return; }
    for (const e of listed) {
      if (found.length >= most) return;
      if (e.name.startsWith('.') || e.name === 'node_modules') continue;
      const child = join(at, e.name), kind = e.isSymbolicLink() ? await stat(child).catch(() => null) : e;
      if (kind?.isDirectory()) { if (depth) await walk(child, shown + e.name + '/', depth - 1); }
      else if (kind?.isFile() && markdown(e.name) && markdown(await realpath(child).catch(() => ''))) found.push(`## ${shown}${e.name}\n${cut((await readFile(child, 'utf8').catch(() => '')).trim(), 700)}`);
    }
  };
  await walk(root, '', 2);
  return { note: `${found.length} 个文件${found.length >= most ? '，更多的没有读' : ''}`, text: found.join('\n') };
}

export const readFrom: SourceReader = async (s, signal) => {
  if (s.kind === 'github') return github(s, signal);
  if (s.kind === 'web') return readPage((await page(s.url, signal).catch(() => page(s.url, signal))).body);
  if (s.kind === 'files') return files(s.path);
  throw new Error('读不到');
};

/** All sources at once, sharing `bytes`. One that fails says so and does not stop the others. */
export async function gather(sources: BotSource[], read: SourceReader, bytes: number): Promise<SourceText[]> {
  const signal = AbortSignal.timeout(60_000);
  const all = await Promise.all(sources.map(async s => { const label = sourceLabel(s); try { return { label, ok: true, ...await read(s, signal) }; } catch (error) { return { label, ok: false, note: (error as Error).name === 'Error' ? (error as Error).message : '没有读到', text: '' }; } }));
  // The short ones leave their share to the long ones.
  let left = bytes, waiting = all.length; const share = new Map<SourceText, number>();
  for (const s of [...all].sort((a, b) => Buffer.byteLength(a.text) - Buffer.byteLength(b.text))) { const n = Math.min(Buffer.byteLength(s.text), Math.floor(left / waiting--)); share.set(s, n); left -= n; }
  return all.map(s => ({ ...s, text: cut(s.text.replace(secret, '［已隐去］'), share.get(s)!) }));
}
