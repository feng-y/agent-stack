import { roleToolkitReferences } from './toolkit.js';
import { createHash } from 'node:crypto';
import { gunzipSync, gzipSync } from 'node:zlib';
import { containsMemorySecret } from '@superagent/core';
import { parseOrcaRecord, type BotBundle } from './orca.js';
import { selectBoundSkills, type SkillSnapshot } from './skills.js';

export { containsMemorySecret } from '@superagent/core';

const api = 'https://share.onorca.dev';
const manifestPath = 'dev.orca.bot-sharing/manifest.json';
const metadataPath = 'dev.orca.bot-sharing/bot.json';
const maxCompressed = 8 * 1024 * 1024;
const maxExpanded = 34 * 1024 * 1024;
const id = /^[A-Za-z0-9_-]{1,128}$/;
const hex = /^[0-9a-f]{64}$/;
const slug = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
const textDecoder = new TextDecoder('utf-8', { fatal: true });
const sha256 = (bytes: Uint8Array | string) => createHash('sha256').update(bytes).digest('hex');
const invalid = (reason: string): never => { throw new Error('orca_share_' + reason); };
const obj = (v: unknown): Record<string, unknown> => {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return invalid('invalid_object');
  return v as Record<string, unknown>;
};
function matches(v: unknown, pattern: RegExp): string {
  if (typeof v !== 'string' || /[\x00-\x1f\x7f]/u.test(v) || !pattern.test(v)) return invalid('invalid_field');
  return v;
}
function count(v: unknown, max: number): number {
  if (typeof v !== 'number' || !Number.isSafeInteger(v) || v < 0 || v > max) return invalid('size_limit');
  return v;
}
function list(v: unknown, max: number): unknown[] {
  if (!Array.isArray(v) || v.length > max) return invalid('invalid_inventory');
  return v;
}
function json(bytes: Uint8Array) {
  try { return obj(JSON.parse(textDecoder.decode(bytes)) as unknown); }
  catch { return invalid('invalid_json'); }
}
function linkId(link: string) {
  // The pasted URL is never dereferenced; only its validated ID enters the fixed Orca API path.
  if (link !== link.trim()) return invalid('invalid_link');
  const match = /^(?:https:\/\/share\.(?:orca|onorca)\.dev\/bots\/share\/|orca:\/\/bots\/share\/)([A-Za-z0-9_-]{1,128})$/.exec(link);
  return match?.[1] ?? invalid('invalid_link');
}
function version(v: unknown) {
  const o = obj(v);
  return { packageId: matches(o.packageId, id), versionId: matches(o.versionId, id),
    archiveSha256: matches(o.archiveSha256, hex), packageDigest: matches(o.packageDigest, hex),
    compressedBytes: count(o.compressedBytes, maxCompressed), displayName: matches(obj(o.manifest).displayName, /^[^\x00-\x1f\x7f]{1,80}$/u) };
}
async function bytes(fetcher: typeof fetch, url: string, limit: number, body?: object) {
  const response = await fetcher(url, {
    redirect: 'error', credentials: 'omit', signal: AbortSignal.timeout(15_000),
    ...(body ? { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) } : {})
  }).catch(() => invalid('network_error'));
  if (!response.ok || !response.body) {
    await response.body?.cancel().catch(() => {});
    return invalid(response.status === 404 ? 'not_found' : response.status === 409 ? 'moved' : 'http_' + response.status);
  }
  const chunks: Uint8Array[] = [];
  const reader = response.body.getReader();
  let length = 0;
  try {
    while (true) {
      const part = await reader.read().catch(() => invalid('network_error'));
      if (part.done) break;
      length += part.value.length;
      if (length > limit) return invalid('size_limit');
      chunks.push(part.value);
    }
  } finally { await reader.cancel().catch(() => {}); }
  return Buffer.concat(chunks, length);
}
function grantUrl(g: unknown) {
  const o = obj(g);
  if (typeof o.url !== 'string' || o.url.length > 4096 || typeof o.expiresAt !== 'string' ||
      !(Date.parse(o.expiresAt) > Date.now())) return invalid('invalid_grant');
  let url: URL;
  try { url = new URL(o.url); } catch { return invalid('invalid_grant'); }
  if (url.origin !== 'https://storage.googleapis.com' || url.username || url.password || url.hash ||
      !url.pathname.startsWith('/onorca-cloud-skill-packages/packages/')) return invalid('grant_origin_rejected');
  return url.href;
}
const tarString = (b: Buffer) => textDecoder.decode(b.subarray(0, b.indexOf(0) < 0 ? b.length : b.indexOf(0)));
function octal(b: Buffer) {
  const value = tarString(b).trim();
  if (!/^[0-7]+$/.test(value)) return invalid('tar_number');
  return parseInt(value, 8);
}
const pathOK = (path: string) => path.length <= 240 && !/[\x00-\x20\x7f]/u.test(path) && path.split('/').every(
  s => /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(s) && !s.endsWith('.') &&
    !/^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(s));
function untar(archive: Buffer) {
  let expanded: Buffer;
  try { expanded = gunzipSync(archive, { maxOutputLength: maxExpanded }); }
  catch { return invalid('archive_expand_failed'); }
  if (expanded.length % 512) return invalid('archive_end');
  const files = new Map<string, { payload: Buffer; executable: boolean }>();
  let off = 0;
  while (off + 512 <= expanded.length) {
    const header = expanded.subarray(off, off + 512);
    if (header.every(val => val === 0)) {
      if (expanded.length - off < 1024 || !expanded.subarray(off).every(val => val === 0)) return invalid('archive_end');
      return files;
    }
    if (files.size > 512 || header[156] !== 48 || tarString(header.subarray(257, 263)) !== 'ustar') return invalid('archive_entry');
    let checksum = 0;
    header.forEach((val, i) => { checksum += i >= 148 && i < 156 ? 32 : val; });
    if (octal(header.subarray(148, 156)) !== checksum) return invalid('archive_checksum');
    const prefix = tarString(header.subarray(345, 500));
    const path = (prefix ? prefix + '/' : '') + tarString(header.subarray(0, 100));
    if (!pathOK(path) || files.has(path) || (!files.size && path !== manifestPath)) return invalid('archive_path');
    const size = count(octal(header.subarray(124, 136)), maxExpanded);
    const start = off + 512;
    off = start + Math.ceil(size / 512) * 512;
    if (off > expanded.length || !expanded.subarray(start + size, off).every(val => val === 0)) return invalid('archive_size');
    const mode = octal(header.subarray(100, 108));
    if (mode > 0o777) return invalid('archive_mode');
    files.set(path, { payload: expanded.subarray(start, start + size), executable: Boolean(mode & 0o111) });
  }
  return invalid('archive_end');
}
function part(path: string) {
  if (path === metadataPath) return 'manifest';
  if (path === 'SOUL.md') return 'soul';
  if (path === 'avatar.png') return 'avatar';
  if (/^memory\/[a-z0-9]+(?:-[a-z0-9]+)*\.md$/.test(path)) return 'memory';
  const skill = /^skills\/([a-z0-9]+(?:-[a-z0-9]+)*)\/.+$/.exec(path);
  return skill ? 'skill:' + skill[1] : invalid('file_role');
}
function display(v: unknown) { return matches(v, /^[^\x00-\x1f\x7f]{1,128}$/u); }
function decoded(bytes: Buffer): string | undefined {
  if (bytes.includes(0)) return undefined;
  try { return textDecoder.decode(bytes); } catch { return undefined; }
}
function keyNames(input: unknown, max: number, key: string, parse: (v: unknown) => string) {
  const names = list(input, max).map(entry => parse(obj(entry)[key]));
  if (new Set(names).size !== names.length) return invalid('duplicate_part');
  return names;
}
function readShare(tar: ReturnType<typeof untar>, upstream: ReturnType<typeof version>) {
  const first = tar.get(manifestPath);
  if (!first || first.executable || first.payload.length > 512 * 1024) return invalid('invalid_manifest');
  tar.delete(manifestPath);
  const manifest = json(first.payload);
  if (manifest.schemaVersion !== 1 || manifest.kind !== 'bot' || manifest.packageId !== upstream.packageId ||
      manifest.versionId !== upstream.versionId || manifest.botDigest !== upstream.packageDigest ||
      manifest.displayName !== upstream.displayName) return invalid('manifest_identity_mismatch');
  const inventory = list(manifest.files, 512);
  if (inventory.length !== tar.size) return invalid('inventory_mismatch');
  const identities = [];
  const paths = new Set<string>();
  const contents = new Map<string, string>();
  let previous = '';
  let total = 0;
  for (const row of inventory) {
    const { path, role, executable, classification, identitySha256, sha256: expected, size } = obj(row);
    if (typeof path !== 'string' || path <= previous || paths.has(path.toLowerCase()) || part(path) !== role) return invalid('inventory_path');
    previous = path;
    paths.add(path.toLowerCase());
    const file = tar.get(path);
    if (!file || file.payload.length !== size || file.executable !== executable ||
        sha256(file.payload) !== expected) return invalid('file_digest_mismatch');
    total += file.payload.length;
    if (total > 32 * 1024 * 1024) return invalid('size_limit');
    const body = decoded(file.payload);
    const binary = body === undefined;
    if (classification !== (binary ? 'binary' : 'text') ||
        ((!String(role).startsWith('skill:')) && (executable || binary !== (role === 'avatar'))) ||
        (binary || executable ? expected : sha256(body.replace(/\r\n?/g, '\n'))) !== identitySha256)
      return invalid('file_identity_mismatch');
    if (body !== undefined) {
      if (containsMemorySecret(body)) return invalid('contains_secret');
      if (!executable) contents.set(path, body);
    }
    identities.push({ path, role, executable, classification, identitySha256 });
  }
  for (const path of paths) {
    const parts = path.split('/');
    for (let len = 1; len < parts.length; len++) {
      if (paths.has(parts.slice(0, len).join('/'))) return invalid('inventory_path_collision');
    }
  }
  if (sha256(JSON.stringify(identities)) !== upstream.packageDigest) return invalid('package_digest_mismatch');
  const meta = tar.get(metadataPath);
  const soul = contents.get('SOUL.md');
  if (!soul?.trim() || !meta || meta.payload.length > 256 * 1024) return invalid('missing_required_part');
  const m = json(meta.payload);
  if (m.schemaVersion !== 1 || m.name !== upstream.displayName) return invalid('metadata_identity_mismatch');
  return { m, soul, contents, paths: [...tar.keys()] };
}

/** Retrieve the same public version that was inspected; imported definitions never start automatically. */
export async function loadOrcaShare(link: string, expectedSha256?: string, fetcher: typeof fetch = fetch) {
  const shareId = linkId(link);
  if (expectedSha256 !== undefined) matches(expectedSha256, hex);
  const endpoint = api + '/v1/bot-shares/' + shareId;
  const details = obj(json(await bytes(fetcher, endpoint, 512 * 1024)).share);
  if (details.id !== shareId) return invalid('share_identity_mismatch');
  const resolved = version(details.version);
  if (expectedSha256 && expectedSha256 !== resolved.archiveSha256) return invalid('review_digest_changed');
  const grant = json(await bytes(fetcher, endpoint + '/download-grants', 512 * 1024, { versionId: resolved.versionId }));
  if (JSON.stringify(version(grant.version)) !== JSON.stringify(resolved)) return invalid('grant_version_mismatch');
  const archive = await bytes(fetcher, grantUrl(grant.grant), resolved.compressedBytes);
  if (archive.length !== resolved.compressedBytes || sha256(archive) !== resolved.archiveSha256)
    return invalid('archive_digest_mismatch');
  return unpackBot(untar(archive), resolved, shareId);
}

function unpackBot(tar: ReturnType<typeof untar>, resolved: ReturnType<typeof version>, shareId?: string) {
  const { m, soul, contents, paths } = readShare(tar, resolved);
  const names = keyNames(m.skills, 64, 'name', v => matches(v, slug));
  const topics = keyNames(m.memory, 64, 'topic', v => matches(v, slug));
  const avatar = m.avatar === undefined ? undefined : obj(m.avatar);
  const declared = new Set([metadataPath, 'SOUL.md', ...topics.map(t => 'memory/' + t + '.md'),
    ...(avatar?.image === 'avatar.png' ? ['avatar.png'] : [])]);
  if (paths.some(path => !declared.has(path) && !names.some(n => path.startsWith('skills/' + n + '/'))) ||
      [...declared].some(path => !paths.includes(path)) ||
      names.some(name => !paths.includes('skills/' + name + '/SKILL.md'))) return invalid('undeclared_part');
  const tools = keyNames(m.tools, 32, 'name', display);
  const connectors = keyNames(m.connectors, 8, 'kind', display);
  const routines = [...list(m.schedules, 32), ...list(m.eventSuggestions, 32)].map(value => display(obj(value).name));
  const purpose = m.purpose === undefined ? '' : matches(m.purpose, /^[^\p{Cc}\p{Cf}]{0,200}$/u).trim();
  if ([purpose, m.name, m.agentHint, ...tools, ...connectors, ...routines].some(value =>
      typeof value === 'string' && containsMemorySecret(value))) return invalid('contains_secret');
  const botId = (shareId ? 'orca-share-' : 'orca-package-') + sha256(shareId ?? resolved.packageId).slice(0, 32);
  const { bot } = parseOrcaRecord({ id: botId, name: m.name,
    folder: botId, agent: display(m.agentHint),
    avatar: null, paused: true });
  const files: Record<string, string> = { 'SOUL.md': soul };
  const review = shareId ? ['orca-share:' + shareId, 'orca-share-version:' + resolved.versionId,
    'orca-share-digest:' + resolved.archiveSha256] : [];
  if (m.setupNote !== undefined) review.push('setup_note:not_imported');
  if (avatar) review.push('avatar:not_imported');
  for (const topic of topics) files['memory/' + topic + '.md'] = contents.get('memory/' + topic + '.md')!;
  if (Object.values(files).reduce((sum, str) => sum + Buffer.byteLength(str), 0) > 96 * 1024)
    return invalid('bot_home_size_limit');
  const skillFiles: Record<string, string> = {};
  let skillBytes = 0;
  for (const path of paths.filter(path => path.startsWith('skills/'))) {
    const body = contents.get(path);
    if (body !== undefined && /\.md$/i.test(path)) {
      skillBytes += Buffer.byteLength(body);
      if (skillBytes > 256 * 1024) return invalid('skill_snapshot_size_limit');
      skillFiles[path] = body;
    } else review.push('skill_asset:not_imported:' + path);
  }
  const snapshot = { revision: resolved.archiveSha256, names: [...names].sort(), files: skillFiles };
  const bound: SkillSnapshot = { revision: snapshot.revision, names: [], files: {} };
  for (const name of snapshot.names) {
    const prefix = 'skills/' + name + '/';
    const frontmatter = /^---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|$)/.exec(skillFiles[prefix + 'SKILL.md'] ?? '')?.[1];
    const fields = frontmatter?.split(/\r?\n/).map(line => /^name\s*:\s*(.*?)\s*$/.exec(line)?.[1]).filter(Boolean);
    if (paths.some(path => path.startsWith(prefix) && !Object.hasOwn(skillFiles, path)) || fields?.length !== 1 ||
        fields[0]?.replace(/^(['"])(.*)\1$/, '$2') !== name) {
      review.push('skill:not_bound:' + name);
      continue;
    }
    try {
      const selected = selectBoundSkills(snapshot, [name]);
      bound.names.push(name);
      Object.assign(bound.files, selected.files);
    } catch { review.push('skill:references_not_bound:' + name); }
  }
  const { packageId, versionId, archiveSha256 } = resolved;
  const bundle: BotBundle = { bot, files, review, format: shareId ? 'orca-share' : 'orca-package', ...(purpose ? { purpose } : {}),
    ...(shareId ? { share: { shareId, versionId, archiveSha256 } } : { orcaPackage: { packageId, versionId, archiveSha256 } }),
    dependencies: { required: [...names.map(name => 'skill:' + name), ...tools.map(name => 'tool:' + name),
      ...connectors.map(name => 'connector:' + name),
      ...new Set(roleToolkitReferences(soul).map(ref => 'toolkit:' + ref.name))].sort(), inactiveAutomations: routines },
    ...(bound.names.length ? { skillSnapshot: bound } : {}) };
  return { bundle, shareId, ...resolved };
}

/** Read an Orca archive locally with the same checks as an Orca share download. */
export function readOrcaPackage(archive: Buffer, expectedSha256?: string) {
  if (archive.length > maxCompressed) return invalid('size_limit');
  const archiveSha256 = sha256(archive);
  if (expectedSha256 !== undefined && matches(expectedSha256, hex) !== archiveSha256) return invalid('review_digest_changed');
  const tar = untar(archive), entry = tar.get(manifestPath);
  if (!entry) return invalid('invalid_manifest');
  const manifest = json(entry.payload);
  return unpackBot(tar, version({ ...manifest, packageDigest: manifest.botDigest, archiveSha256,
    compressedBytes: archive.length, manifest }));
}

function tarEntry(path: string, payload: Buffer): Buffer {
  const slash = path.length <= 100 ? -1 : path.lastIndexOf('/');
  const name = path.slice(slash + 1), prefix = slash < 0 ? '' : path.slice(0, slash);
  if (!pathOK(path) || name.length > 100 || prefix.length > 155) return invalid('archive_path');
  const header = Buffer.alloc(512);
  header.write(name, 0, 100);
  header.write('0000644\0' + '0000000\0'.repeat(2), 100);
  header.write(payload.length.toString(8).padStart(11, '0') + '\0' + '00000000000\0', 124);
  header.fill(32, 148, 156);
  header.write('0', 156);
  header.write('ustar\0' + '00', 257);
  header.write(prefix, 345, 155);
  header.write(header.reduce((sum, byte) => sum + byte, 0).toString(8).padStart(6, '0') + '\0 ', 148);
  return Buffer.concat([header, payload, Buffer.alloc((512 - payload.length % 512) % 512)]);
}

export function orcaFileMemory(bundle: BotBundle) {
  return Object.entries(bundle.files).filter(([path]) => path === 'MEMORY.md' || path.startsWith('memory/'))
    .map(([path, text]) => ({ id: 'file-' + sha256(path), path, text }));
}

/** Only the selected notes and Skills cross the archive boundary. The digest binds the reviewed content and Bot version. */
export function prepareOrcaPackage({ bundle, version: sourceVersion }: { bundle: BotBundle; version: string },
  notes: readonly { id: string; text: string }[], selection: { memory: string[]; skills: string[] }) {
  const { bot } = bundle, soul = bundle.files['SOUL.md'];
  const displayName = matches(bot.name, /^[^\p{Cc}\p{Cf}]{1,64}$/u);
  if (displayName.trim() !== displayName || !soul?.trim()) return invalid('missing_required_part');
  const skills = selection.skills.length && bundle.skillSnapshot ? selectBoundSkills(bundle.skillSnapshot, selection.skills) : undefined;
  if (selection.skills.length > 64 || selection.skills.some(name => name.length > 64) || (selection.skills.length && !skills))
    return invalid('invalid_skill_selection');
  if (selection.memory.length > 64 || new Set(selection.memory).size !== selection.memory.length) return invalid('invalid_memory_selection');
  const availableMemory = [...notes, ...orcaFileMemory(bundle)];
  const memory = selection.memory.map((id, index) => {
    const note = availableMemory.find(item => item.id === id);
    if (!note) return invalid('invalid_memory_selection');
    return { ...note, topic: 'note-' + (index + 1) };
  });
  const connectors = [...new Set(bundle.dependencies?.required ?? [])].sort().flatMap(dependency => {
    const match = /^connector:(github|slack|linear|google|composio)$/.exec(dependency);
    return match ? [{ kind: match[1] }] : [];
  });
  const metadata = { schemaVersion: 1, name: displayName, purpose: bundle.purpose ?? '', agentHint: bot.agent,
    skills: (skills?.names ?? []).map(name => ({ name })), tools: [], connectors, schedules: [], eventSuggestions: [],
    memory: memory.map(({ topic }) => ({ topic })) };
  const parts: Record<string, string> = { 'SOUL.md': soul, [metadataPath]: JSON.stringify(metadata) };
  for (const { topic, text } of memory) parts[`memory/${topic}.md`] = text;
  for (const [path, text] of Object.entries(skills?.files ?? {})) {
    if (path.startsWith('skills/')) parts[path] = text;
  }
  if (Object.values(parts).some(containsMemorySecret)) return invalid('contains_secret');
  if (Object.values(parts).some(text => text.includes('\0'))) return invalid('invalid_text');
  const paths = Object.keys(parts).sort();
  if (paths.length > 512 || Object.values(parts).reduce((size, text) => size + Buffer.byteLength(text), 0) > 32 * 1024 * 1024)
    return invalid('size_limit');
  const identities = paths.map(path => ({ path, role: part(path), executable: false, classification: 'text',
    identitySha256: sha256(parts[path]!.replace(/\r\n?/g, '\n')) }));
  const packageDigest = sha256(JSON.stringify(identities));
  const packageId = 'bot-' + sha256(bot.id).slice(0, 32);
  const files = identities.map(file => ({ ...file, size: Buffer.byteLength(parts[file.path]!), sha256: sha256(parts[file.path]!) }));
  const versionId = sha256(JSON.stringify([sourceVersion, packageId, files]));
  const transport = { schemaVersion: 1, kind: 'bot', packageId, versionId, name: packageId, displayName,
    description: metadata.purpose, createdAt: new Date().toISOString(), files, botDigest: packageDigest };
  const archive = gzipSync(Buffer.concat([tarEntry(manifestPath, Buffer.from(JSON.stringify(transport))),
    ...paths.map(path => tarEntry(path, Buffer.from(parts[path]!))), Buffer.alloc(1024)]));
  const roundTrip = readOrcaPackage(archive);
  if (skills && skills.names.some(name => !roundTrip.bundle.skillSnapshot?.names.includes(name)))
    return invalid('skill_not_portable');
  return { archive, archiveSha256: roundTrip.archiveSha256, preview: { sourceVersion, versionId, packageId, packageDigest, metadata, files: paths,
    soul, memory, excludedDependencies: (bundle.dependencies?.required ?? []).filter(dep =>
      !connectors.some(({ kind }) => dep === 'connector:' + kind) && !skills?.names.some(name => dep === 'skill:' + name)),
    inactiveAutomations: bundle.dependencies?.inactiveAutomations ?? [] } };
}
