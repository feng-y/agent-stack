import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { gzipSync } from 'node:zlib';
import { loadOrcaShare, prepareOrcaPackage, readOrcaPackage, versionOf } from '../dist/index.js';

const shareId = 'share-fixture';
const link = 'https://share.orca.dev/bots/share/' + shareId;
const sha = x => createHash('sha256').update(x).digest('hex');
const manifestPath = 'dev.orca.bot-sharing/manifest.json';
const metaPath = 'dev.orca.bot-sharing/bot.json';

function entry(path, payload, type = '0') {
  const header = Buffer.alloc(512);
  header.write(path, 0, 100);
  header.write('0000644', 100);
  header.write(payload.length.toString(8).padStart(11, '0'), 124);
  header.fill(32, 148, 156);
  header.write(type, 156);
  header.write('ustar', 257);
  const sum = header.reduce((a, b) => a + b, 0);
  header.write(sum.toString(8).padStart(6, '0') + '\0 ', 148);
  return Buffer.concat([header, payload, Buffer.alloc((512 - payload.length % 512) % 512)]);
}

function fixture(opts = {}) {
  const meta = { schemaVersion: 1, name: 'Example', purpose: 'Check release notes.', agentHint: 'codex', avatar: { mascot: 'cat' },
    skills: [{ name: 'demo-skill' }], memory: [{ topic: 'project' }], tools: [{ name: 'lookup' }],
    connectors: [{ kind: 'github' }], schedules: [{ name: 'Daily' }], eventSuggestions: [{ name: 'Issue opened' }] };
  const rows = [
    ['SOUL.md', 'I am a test bot.\r\n', 'soul'],
    [metaPath, JSON.stringify(meta), 'manifest'],
    ['memory/project.md', opts.secret ?? 'A note', 'memory'],
    ['skills/demo-skill/SKILL.md', '---\nname: demo-skill\n---\nInstructions' +
      (opts.missingRef ? ' [missing](../missing.md)' : ''), 'skill:demo-skill']
  ];
  if (opts.extraAsset) rows.push(['skills/demo-skill/run.sh', 'echo test', 'skill:demo-skill']);
  const files = rows.map(([path, body, role]) => ({ path, role, size: Buffer.byteLength(body), executable: false, classification: 'text',
    sha256: sha(body), identitySha256: sha(body.replace(/\r\n?/g, '\n')) }));
  if (opts.badFile) files[0].sha256 = '0'.repeat(64);
  const botDigest = sha(JSON.stringify(files.map(({path, role, executable, classification, identitySha256}) =>
    ({path, role, executable, classification, identitySha256}))));
  const versionFields = { packageId: 'pack', versionId: opts.version ?? 'one', name: 'bot-pack', displayName: 'Example' };
  const transport = { schemaVersion: 1, kind: 'bot', ...versionFields, files, botDigest };
  const archive = gzipSync(Buffer.concat([
    entry(manifestPath, Buffer.from(JSON.stringify(transport))),
    ...rows.map(([path, body], i) => entry(opts.traverse && i === 0 ? '../bad' : path, Buffer.from(body), opts.symlink && i === 0 ? '2' : '0')),
    Buffer.alloc(1024)
  ]));
  const version = { ...versionFields, manifest: { displayName: versionFields.displayName },
    packageDigest: botDigest, archiveSha256: opts.badArchive ? '0'.repeat(64) : sha(archive), compressedBytes: archive.length };
  const calls = [];
  const fetcher = async (url, init) => {
    calls.push(url);
    assert.equal(init.redirect, 'error');
    assert.equal(init.credentials, 'omit');
    const base = 'https://share.onorca.dev/v1/bot-shares/' + shareId;
    if (url === base) return Response.json({ share: { id: shareId, version } });
    if (url === base + '/download-grants') {
      assert.equal(init.method, 'POST');
      assert.deepEqual(JSON.parse(init.body), { versionId: version.versionId });
      return opts.moved ? new Response(null, {status: 409}) :
        Response.json({ grant: { url: opts.grant ?? 'https://storage.googleapis.com/onorca-cloud-skill-packages/packages/test?signature=opaque',
          expiresAt: new Date(Date.now() + (opts.expired ? -1 : 60000)).toISOString() },
          version: opts.changed ? {...version, versionId: 'moved'} : version });
    }
    assert.match(url, /^https:\/\/storage\.googleapis\.com\/onorca-cloud-skill-packages\/packages\//);
    return new Response(archive);
  };
  return { fetcher, calls, version };
}

test('Orca link imports the exact reviewed archive paused, with text, skills, and inert dependency metadata', async () => {
  const f = fixture();
  const { bundle, archiveSha256 } = await loadOrcaShare(link, f.version.archiveSha256, f.fetcher);
  assert.equal(f.calls.length, 3);
  assert.equal(archiveSha256, f.version.archiveSha256);
  assert.equal(bundle.bot.paused, true);
  assert.equal(bundle.bot.avatar, null);
  assert.equal(bundle.files['SOUL.md'], 'I am a test bot.\r\n');
  assert.equal(bundle.files['memory/project.md'], 'A note');
  assert.deepEqual(bundle.skillSnapshot.names, ['demo-skill']);
  assert.deepEqual(bundle.dependencies, { required: ['connector:github', 'skill:demo-skill', 'tool:lookup'],
    inactiveAutomations: ['Daily', 'Issue opened'] });
  assert.equal(bundle.mcpBindings, undefined);
  assert.equal(bundle.routes, undefined);
  const alternate = await loadOrcaShare('orca://bots/share/' + shareId, archiveSha256, f.fetcher);
  assert.equal(versionOf(alternate.bundle), versionOf(bundle));
  const next = fixture({ version: 'two' });
  const updated = await loadOrcaShare(link, next.version.archiveSha256, next.fetcher);
  assert.equal(updated.bundle.bot.id, bundle.bot.id);
  assert.notEqual(versionOf(updated.bundle), versionOf(bundle));
});

test('Orca import rejects non-Orca links, version moves, expired grants, and grant origins without fetching attacker URLs', async () => {
  const f = fixture();
  for (const bad of ['http://share.orca.dev/bots/share/a', link + '?id=x', 'https://share.orca.dev.example.com/bots/share/a',
    'https://user@share.orca.dev/bots/share/a', 'orca://bots/share/../a', link + '\n']) {
    await assert.rejects(loadOrcaShare(bad, undefined, f.fetcher), /invalid_link/);
  }
  assert.equal(f.calls.length, 0);
  await assert.rejects(loadOrcaShare(link, '0'.repeat(64), f.fetcher), /review_digest_changed/);
  assert.equal(f.calls.length, 1);
  for (const [opts, error] of [[{ moved: true }, /moved/], [{ changed: true }, /grant_version_mismatch/],
    [{ grant: 'https://127.0.0.1/x' }, /grant_origin_rejected/],
    [{ grant: 'https://storage.googleapis.com/another-bucket/x' }, /grant_origin_rejected/],
    [{ expired: true }, /invalid_grant/]]) {
    const test = fixture(opts);
    await assert.rejects(loadOrcaShare(link, undefined, test.fetcher), error);
    assert.equal(test.calls.length, 2);
  }
});

test('Orca import rejects tampered payload and per-file hash, symlink entries and traversal', async () => {
  for (const [opts, error] of [[{ badArchive: true }, /archive_digest_mismatch/],
    [{ badFile: true }, /file_digest_mismatch/], [{ symlink: true }, /archive_entry/], [{ traverse: true }, /archive_path/]]) {
    const f = fixture(opts);
    await assert.rejects(loadOrcaShare(link, undefined, f.fetcher), error);
  }
});

test('Orca import does not bind a Skill with missing relative Markdown or a non-text-document asset', async () => {
  for (const opts of [{ missingRef: true }, { extraAsset: true }]) {
    const f = fixture(opts);
    const { bundle } = await loadOrcaShare(link, undefined, f.fetcher);
    assert.equal(bundle.skillSnapshot, undefined);
    assert.ok(bundle.dependencies.required.includes('skill:demo-skill'));
    assert.ok(bundle.review.some(entry => /skill:(references_not_bound|not_bound):demo-skill/.test(entry)));
  }
});

test('Orca archive exports only reviewed Memory and Skills, with dependencies inert', async () => {
  const f = fixture(), { bundle } = await loadOrcaShare(link, f.version.archiveSha256, f.fetcher);
  const installed = { bundle, version: versionOf(bundle) };
  const kept = { id: 'kept', text: 'Keep long-running tasks visible.' };
  const omitted = { id: 'omitted', text: 'Never include this note.' };
  const selected = { memory: [kept.id], skills: ['demo-skill'] };
  const { archive, preview } = prepareOrcaPackage(installed, [omitted, kept], selected);
  const result = readOrcaPackage(archive, sha(archive));
  assert.equal(result.bundle.bot.paused, true);
  assert.equal(result.bundle.purpose, 'Check release notes.');
  assert.equal(result.bundle.files['SOUL.md'], bundle.files['SOUL.md']);
  assert.deepEqual(result.bundle.files, { 'SOUL.md': bundle.files['SOUL.md'], 'memory/note-1.md': kept.text });
  assert.deepEqual(result.bundle.skillSnapshot.names, ['demo-skill']);
  assert.deepEqual(result.bundle.dependencies, { required: ['connector:github', 'skill:demo-skill'], inactiveAutomations: [] });
  assert.deepEqual(preview.excludedDependencies, ['tool:lookup']);
  assert.deepEqual(preview.inactiveAutomations, ['Daily', 'Issue opened']);
  assert.deepEqual(preview.memory.map(note => note.text), [kept.text]);
  assert.deepEqual(prepareOrcaPackage(installed, [kept], { memory: [], skills: [] }).preview.memory, []);
  assert.notEqual(prepareOrcaPackage(installed, [{ ...kept, text: 'Edited after preview.' }], selected).preview.versionId, preview.versionId);
  assert.throws(() => prepareOrcaPackage(installed, [{ ...kept, text: 'api_key=synthetic-value' }], selected), /contains_secret/);
  assert.throws(() => prepareOrcaPackage(installed, [omitted], selected), /invalid_memory_selection/);
  assert.throws(() => readOrcaPackage(archive, '0'.repeat(64)), /review_digest_changed/);
  const refused = fixture({ secret: 'api_key=synthetic-value' });
  await assert.rejects(loadOrcaShare(link, refused.version.archiveSha256, refused.fetcher), /contains_secret/);
});
