import { constants } from 'node:fs';
import { lstat, open, readdir } from 'node:fs/promises';
import { basename, join, resolve } from 'node:path';
import { createHash } from 'node:crypto';
import type { SkillSnapshot } from './skills.js';
import type { McpBinding } from './mcp.js';
import type { ToolkitBinding } from './toolkit.js';
import type { BotRoute } from './source-event.js';

export type OrcaBot = {
  id: string; name: string; folder: string; agent: string; avatar: string | null; paused: boolean;
  launch?: { model?: string; options?: Record<string, string> };
};
export type BotImportFormat = 'record' | 'orca-home' | 'pstack-template' | 'orca-share' | 'orca-package';
export type BotDependencies = { required: string[]; inactiveAutomations: string[] };
export type BotBundle = { bot: OrcaBot; files: Record<string, string>; review: string[];
  format?: BotImportFormat; share?: { shareId: string; versionId: string; archiveSha256: string }; dependencies?: BotDependencies; skillSnapshot?: SkillSnapshot; mcpBindings?: McpBinding[];
  purpose?: string;
  orcaPackage?: { packageId: string; versionId: string; archiveSha256: string };
  toolkits?: ToolkitBinding[]; routes?: BotRoute[]; profile?: { kind: 'read-only'; sourceBotId: string; sourceVersion: string } };
export const digest = (value: unknown) => createHash('sha256').update(JSON.stringify(value)).digest('hex');
export function versionOf(bundle: BotBundle) {
  const data: unknown[] = [bundle.bot, Object.entries(bundle.files).sort()];
  const deps = bundle.dependencies;
  if (bundle.orcaPackage) data.push([bundle.orcaPackage.packageId, bundle.orcaPackage.versionId]);
  if (bundle.share || bundle.toolkits?.length) return digest([...data, deps, bundle.skillSnapshot, bundle.mcpBindings, bundle.profile, bundle.routes, bundle.toolkits, bundle.share]);
  // Keep prior revision IDs when there is no execution-affecting dependency change.
  if (bundle.routes?.length) return digest([...data, deps, bundle.skillSnapshot, bundle.mcpBindings, bundle.profile, bundle.routes]);
  if (bundle.profile) return digest([...data, deps, bundle.skillSnapshot, bundle.mcpBindings, bundle.profile]);
  if (bundle.mcpBindings?.length) return digest([...data, deps, bundle.skillSnapshot, bundle.mcpBindings]);
  if (bundle.skillSnapshot) return digest([...data, deps, bundle.skillSnapshot]);
  return digest(deps?.required.length || deps?.inactiveAutomations.length ? [...data, deps] : data);
}
const keys = ['id', 'name', 'folder', 'agent', 'avatar', 'paused', 'launch'];
const object = (v: unknown): v is Record<string, unknown> =>
  !!v && typeof v === 'object' && !Array.isArray(v);
const small = (v: unknown, max: number): v is string =>
  typeof v === 'string' && v.trim().length > 0 && v.length <= max && !/[\x00-\x1f\x7f]/u.test(v);
export const validId = (id: unknown): id is string => small(id, 128);
const bytesLimit = 96 * 1024;

export function parseOrcaRecord(value: unknown): { bot: OrcaBot; review: string[] } {
  if (!object(value)) throw new Error('invalid_orca_record');
  const { id, name, folder, agent, avatar, paused, launch } = value;
  if (!validId(id) || !small(name, 128) || !small(folder, 128) || !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(folder) ||
      !small(agent, 128) || !(avatar === null || typeof avatar === 'string') || typeof paused !== 'boolean') {
    throw new Error('invalid_orca_record');
  }
  const bot: OrcaBot = { id, name, folder, agent, avatar, paused };
  if (launch !== undefined) {
    if (!object(launch) || Object.keys(launch).some(k => k !== 'model' && k !== 'options') ||
        (launch.model !== undefined && !small(launch.model, 512))) throw new Error('invalid_orca_launch');
    bot.launch = {};
    if (launch.model !== undefined) bot.launch.model = launch.model;
    if (launch.options !== undefined) {
      if (!object(launch.options) || Object.keys(launch.options).length > 32 ||
          Object.entries(launch.options).some(([key, v]) => !small(key, 128) || !small(v, 512))) {
        throw new Error('invalid_orca_launch_options');
      }
      bot.launch.options = Object.fromEntries(Object.entries(launch.options as Record<string, string>).sort());
    }
  }
  return { bot, review: Object.keys(value).filter(k => !keys.includes(k)).sort() };
}

function names(value: unknown, field: string): string[] {
  if (value === undefined) return [];
  if (!Array.isArray(value) || value.length > 128 || value.some(item => !small(item, 128))) {
    throw new Error('invalid_bot_dependency:' + field);
  }
  return value as string[];
}

function dependencies(source: Record<string, unknown>): BotDependencies {
  const required = [
    ...names(source.skills, 'skills').map(skill => 'skill:' + skill),
    ...names(source.toolRequirements, 'toolRequirements').map(tool => 'tool:' + tool),
    ...(source.includePstack === true ? ['toolkit:pstack'] : [])
  ];
  const routines = source.automations;
  if (routines !== undefined && (!Array.isArray(routines) || routines.length > 128)) {
    throw new Error('invalid_bot_dependency:automations');
  }
  const inactiveAutomations = (Array.isArray(routines) ? routines : []).map((value, index) => {
    if (object(value) && small(value.name, 128)) return value.name;
    if (small(value, 128)) return value;
    return 'automation-' + (index + 1);
  });
  return { required, inactiveAutomations };
}

function parseCommunityTemplate(source: Record<string, unknown>, folder: string) {
  if (!small(source.name, 128) || !small(source.purpose, 8192) || !object(source.source) ||
      !small(source.source.url, 2048) || !/^https:\/\//.test(source.source.url) ||
      !Array.isArray(source.skills) || !Array.isArray(source.automations) || typeof source.includePstack !== 'boolean') {
    throw new Error('invalid_orca_community_template');
  }
  // A template is not an installed Bot. Its publication source and slug give
  // repeated imports a stable ID without borrowing an ID from an Orca account.
  const { bot } = parseOrcaRecord({
    id: 'orca-template-' + digest([source.source.url, folder]).slice(0, 32),
    name: source.name, folder, agent: source.agent ?? 'codex', avatar: source.avatar ?? null,
    launch: source.launch, paused: true
  });
  const handled = ['name', 'purpose', 'skills', 'automations', 'includePstack', 'agent', 'avatar', 'launch'];
  const review = Object.keys(source).filter(k => !handled.includes(k)).sort();
  return { bot, review };
}

async function readText(path: string, max: number) {
  const fh = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  try {
    const stat = await fh.stat();
    if (!stat.isFile() || stat.size > max) throw new Error('invalid_or_oversize_bot_file');
    const buf = Buffer.alloc(max + 1);
    let read = 0;
    while (read <= max) {
      const n = (await fh.read(buf, read, buf.length - read)).bytesRead;
      if (!n) break;
      read += n;
    }
    if (read > max) throw new Error('oversize_bot_file');
    return new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(buf.subarray(0, read));
  } finally { await fh.close(); }
}

export async function loadOrcaBundle(record: string, directory: string): Promise<BotBundle> {
  const source: unknown = JSON.parse(await readText(record, 256 * 1024));
  // Orca writes a smaller bot.json into its Home. Missing pause state is unknown;
  // install it paused so activation is explicit. Never infer these fields for other records.
  const homeRecord = resolve(record) === resolve(directory, 'bot.json') && object(source) &&
    !Object.hasOwn(source, 'folder') && !Object.hasOwn(source, 'paused');
  const community = resolve(record) === resolve(directory, 'template.json') && object(source) && !Object.hasOwn(source, 'id');
  const folder = basename(resolve(directory));
  const { bot, review } = community ? parseCommunityTemplate(source, folder) :
    parseOrcaRecord(homeRecord ? { ...source, folder, paused: true } : source);
  const dependencyPlan = dependencies(object(source) ? source : {});
  if (object(source) && source.hostMcpServers === true) dependencyPlan.required.push('mcp:host');
  if (homeRecord) review.push('paused:absent_in_home_record_imported_paused');
  const files: Record<string, string> = {};
  let total = 0;
  async function collect(dir: string, prefix = '', depth = 0) {
    if (depth > 4 || !(await lstat(dir)).isDirectory()) throw new Error('unsupported_bot_home_directory');
    for (const entry of (await readdir(dir, { withFileTypes: true })).sort((a, b) => a.name.localeCompare(b.name))) {
      const path = join(dir, entry.name);
      const relative = prefix + entry.name;
      const allowed = prefix ? /^[a-zA-Z0-9][a-zA-Z0-9._-]*\.md$/.test(entry.name)
        : relative === 'SOUL.md' || relative === 'MEMORY.md';
      if ((!prefix && entry.name === 'memory') || (prefix && entry.isDirectory() && /^[a-zA-Z0-9][a-zA-Z0-9_-]*$/.test(entry.name))) {
        await collect(path, relative + '/', depth + 1);
      } else if (allowed) {
        if (Object.keys(files).length >= 64) throw new Error('too_many_bot_files');
        const body = await readText(path, bytesLimit - total);
        total += Buffer.byteLength(body);
        files[relative] = body;
      } else if (!(homeRecord && relative === 'bot.json') && !(community && relative === 'template.json')) {
        review.push('home:' + relative);
        // Never open or import these files. Advertised capabilities are unavailable in v1.
        if (relative === '.mcp.json') dependencyPlan.required.push('mcp:config');
        if (relative === 'skills' && !dependencyPlan.required.some(item => item.startsWith('skill:'))) {
          dependencyPlan.required.push('skill:bundled');
        }
      }
    }
  }
  await collect(directory);
  if (community && !files['SOUL.md']?.trim()) throw new Error('orca_template_soul_missing');
  const format = community ? 'pstack-template' : homeRecord ? 'orca-home' : 'record';
  return { bot, files, review, format, dependencies: {
    required: [...new Set(dependencyPlan.required)].sort(),
    inactiveAutomations: [...new Set(dependencyPlan.inactiveAutomations)].sort()
  } };
}
