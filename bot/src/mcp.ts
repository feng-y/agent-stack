import { constants } from 'node:fs';
import { access, open } from 'node:fs/promises';
import { isAbsolute } from 'node:path';
import { createHash } from 'node:crypto';

export type McpBinding = { alias: string; tools: string[]; configDigest: string };
type StdioServer = { command: string; args: string[] };
const aliasPattern = /^[a-z][a-z0-9_]{0,39}$/;
const toolPattern = /^[A-Za-z0-9_-]{1,128}$/;
const validString = (v: unknown, limit: number): v is string =>
  typeof v === 'string' && v.length <= limit && !/[\x00-\x1f\x7f\ud800-\udfff]/u.test(v);
const digest = (server: StdioServer) => createHash('sha256').update(JSON.stringify(server)).digest('hex');

async function serverFromCatalog(file: string | undefined, alias: string): Promise<StdioServer> {
  if (!file || !isAbsolute(file)) throw new Error('bot_mcp_catalog_required');
  if (!aliasPattern.test(alias)) throw new Error('invalid_bot_mcp_alias');
  const fh = await open(file, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  let value: unknown;
  try {
    if (!(await fh.stat()).isFile()) throw new Error('invalid_bot_mcp_catalog');
    const buf = Buffer.alloc(65_537);
    let n = 0;
    while (n < buf.length) {
      const more = await fh.read(buf, n, buf.length - n, n);
      if (!more.bytesRead) break;
      n += more.bytesRead;
    }
    if (n === buf.length) throw new Error('invalid_bot_mcp_catalog');
    try { value = JSON.parse(buf.subarray(0,n).toString('utf8')); }
    catch { throw new Error('invalid_bot_mcp_catalog'); }
  } finally { await fh.close(); }
  if (!value || typeof value !== 'object' || Array.isArray(value) || !Object.hasOwn(value, alias)) {
    throw new Error('bot_mcp_server_not_in_catalog:' + alias);
  }
  const row = (value as Record<string, Partial<StdioServer> | undefined>)[alias];
  if (!row || typeof row !== 'object' || Array.isArray(row) ||
      Object.keys(row).some(k => k !== 'command' && k !== 'args') ||
      !validString(row.command, 2048) || !isAbsolute(row.command) || !Array.isArray(row.args) ||
      row.args.length > 32 || !row.args.every(arg => validString(arg, 2048))) {
    throw new Error('invalid_bot_mcp_server:' + alias);
  }
  await access(row.command, constants.X_OK).catch(() => { throw new Error('bot_mcp_command_unavailable:' + alias); });
  return { command: row.command, args: row.args };
}

export async function makeMcpBinding(catalog: string | undefined, alias: string, tools: string[]): Promise<McpBinding> {
  if (!aliasPattern.test(alias) || !tools.length || tools.length > 32 ||
      tools.some(t => !toolPattern.test(t)) || new Set(tools).size !== tools.length) {
    throw new Error('invalid_bot_mcp_binding');
  }
  return { alias, tools: [...tools].sort(), configDigest: digest(await serverFromCatalog(catalog, alias)) };
}

export async function resolveMcpBindings(catalog: string | undefined, bindings: McpBinding[]) {
  return await Promise.all(bindings.map(async binding => {
    if (!aliasPattern.test(binding.alias) || !binding.tools.length || binding.tools.length > 32 ||
        binding.tools.some(t => !toolPattern.test(t)) || new Set(binding.tools).size !== binding.tools.length) {
      throw new Error('invalid_bot_mcp_binding');
    }
    const server = await serverFromCatalog(catalog, binding.alias);
    if (digest(server) !== binding.configDigest) throw new Error('bot_mcp_binding_changed:' + binding.alias);
    return { binding, server };
  }));
}

export function codexMcpConfig(servers: Awaited<ReturnType<typeof resolveMcpBindings>>,
    ambient: Array<{ name: string; transport: { type: string } }>) {
  // -c mcp_servers={} merges configuration layers; explicitly mask inherited
  // servers in this process. Leave policies, login and other config untouched.
  const disabled = ambient.map(row => {
    if (typeof row?.name !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(row.name)) {
      throw new Error('native_mcp_unavailable:ambient_server_name');
    }
    if (servers.some(s => s.binding.alias === row.name)) {
      throw new Error('native_mcp_unavailable:alias_collides_with_host_config:' + row.name);
    }
    const transport = row.transport?.type;
    const inert = transport === 'stdio' ? 'command="/bin/false"' :
      transport === 'streamable_http' ? 'url="http://127.0.0.1:1"' : undefined;
    if (!inert) throw new Error('native_mcp_unavailable:ambient_server_transport');
    return row.name + '={' + inert + ',enabled=false,required=false}';
  });
  return 'mcp_servers={' + [...disabled, ...servers.map(({ binding, server }) =>
    binding.alias + '={command=' + JSON.stringify(server.command) + ',args=' + JSON.stringify(server.args) +
    ',enabled_tools=' + JSON.stringify(binding.tools) + ',required=true,startup_timeout_sec=8,tool_timeout_sec=30}'
  )].join(',') + '}';
}
