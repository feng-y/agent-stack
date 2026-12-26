import assert from 'node:assert/strict';
import { test } from 'node:test';
import { join } from 'node:path';
import { mkdir, mkdtemp, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { gather, isPublic, nextAt, readFrom, readPage, readPlan, readSource, sayWhen } from '../dist/index.js';

const utc = t => new Date(t).toISOString().slice(0, 16), signal = AbortSignal.timeout(5000);

test('a schedule follows the wall clock of the person, over midnight, weekends and the change to summer time', () => {
  const work = { days: [1, 2, 3, 4, 5], at: ['18:30', '09:00'] }, at = (zone, from, when = work) => utc(nextAt(when, zone, Date.parse(from)));
  assert.equal(at('Asia/Shanghai', '2026-12-25T01:00:00Z'), '2026-12-25T10:30'); // Friday 09:00 has just been
  assert.equal(at('Asia/Shanghai', '2026-12-25T11:00:00Z'), '2026-12-28T01:00'); // on to Monday
  assert.equal(at('America/Los_Angeles', '2026-12-25T01:00:00Z'), '2026-12-25T02:30');
  const daily = { days: [0, 1, 2, 3, 4, 5, 6], at: ['09:00'] };
  assert.deepEqual([at('America/New_York', '2026-03-07T00:00:00Z', daily), at('America/New_York', '2026-03-08T00:00:00Z', daily)], ['2026-03-07T14:00', '2026-03-08T13:00']);
  assert.equal(at('Asia/Shanghai', '2026-12-25T01:00:00Z', { days: [5], at: ['09:00'] }), '2027-01-01T01:00');
  assert.deepEqual([sayWhen(work), sayWhen(daily), sayWhen({ days: [0, 5], at: ['15:00'] })], ['工作日 9:00、18:30', '每天 9:00', '每周五、日 15:00']);
});

test('only GitHub names, public https pages and Markdown paths are sources', () => {
  for (const bad of [{ kind: 'github', repo: '-R/x', read: 'open' }, { kind: 'github', repo: 'o/r', read: 'rm' }, { kind: 'web', url: 'http://a.example/' }, { kind: 'web', url: 'https://u:p@a.example/' }, { kind: 'web', url: 'https://a.example:8443/' }, { kind: 'files', path: 'etc' }, null]) assert.equal(readSource(bad), null);
  for (const inside of ['127.0.0.1', '10.1.2.3', '169.254.169.254', '192.168.1.1', '100.64.0.1', '0.0.0.0', '::1', '::ffff:10.0.0.1', 'fd00::1', 'fe80::1', '2002:7f00:1::', 'localhost']) assert.equal(isPublic(inside), false, inside);
  assert.ok(isPublic('140.82.112.3') && isPublic('2606:50c0:8000::153'));
});

test('an address inside the network is refused, also behind a name', async () => {
  await assert.rejects(readFrom({ kind: 'web', url: 'https://127.0.0.1/', name: '' }, signal), /公开的/); await assert.rejects(readFrom({ kind: 'web', url: 'https://localhost/', name: '' }, signal), /公开的/);
});

test('a feed becomes its latest items and a page its words', () => {
  const feed = readPage('<feed><entry><title>A &amp; B</title><link href="https://a.example/1"/><updated>2026-12-01</updated><content type="html">&lt;p&gt;hi&lt;script&gt;x()&lt;/script&gt;&lt;/p&gt;</content></entry></feed>');
  assert.deepEqual(feed, { note: '最近 1 条', text: '2026-12-01\nA & B\nhttps://a.example/1\nhi' });
  assert.equal(readPage('<html><style>p{}</style><p>one</p><p>two</p>').text, 'one two');
});

test('files: Markdown only, also through links; secrets are hidden, long text is cut and says so', async t => {
  const root = await mkdtemp(join(tmpdir(), 'bot-files-')); t.after(() => rm(root, { recursive: true, force: true }));
  await mkdir(join(root, 'a')); await writeFile(join(root, 'a/SKILL.md'), '---\nname: a\ndescription: >\n  use ghp_abcdefghijklmnopqrstuv now\n---\n'); await writeFile(join(root, 'a/more.md'), 'crowds'); await writeFile(join(root, 'b.md'), 'note'); await writeFile(join(root, 'key.pem'), 'private'); await symlink(join(root, 'key.pem'), join(root, 'key.md')); await symlink(root, join(root, 'loop'));
  const [folder, link, gone] = await gather([{ kind: 'files', path: root }, { kind: 'files', path: join(root, 'key.md') }, { kind: 'files', path: '/nowhere.md' }], readFrom, 10_000);
  assert.deepEqual([folder.text, folder.note], ['- a/SKILL.md use ［已隐去］ now\n## b.md\nnote', '2 个文件']); assert.deepEqual([link.ok, link.note, gone.ok], [false, '只读 .md 文件', false]);
  const [small, large] = await gather([{ kind: 'web', url: 'https://a.example/s', name: '' }, { kind: 'web', url: 'https://a.example/l', name: '' }], async s => ({ note: '', text: s.url.endsWith('s') ? '短' : '长'.repeat(1000) }), 1000);
  assert.equal(small.text, '短'); assert.match(large.text, /^长{332}\n［后面的内容太长，没有读］$/);
});

test('import only reads an explicit public HTTPS source without credentials', async () => {
  for (const url of [null, ['https://example.org'], 'file:///plan', 'http://example.org', 'https://user:pass@example.org', 'https://127.0.0.1/', 'https://[::1]/', 'https://localhost/', 'https://example.org/#private']) {
    await assert.rejects(readPlan(url), /公开|登录/);
  }
});
