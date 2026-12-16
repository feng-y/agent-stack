import assert from 'node:assert/strict';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { makeMcpBinding, resolveMcpBindings, codexMcpConfig } from '../dist/mcp.js';

test('MCP binding pins explicit catalog entry and allowlist, never persists launch arguments', async () => {
  const root = await mkdtemp(join(tmpdir(), 'bot-mcp-unit-'));
  const file = join(root, 'mcp.json');
  const catalog = { fixture: {command: process.execPath, args: ['fake-private-argument']} };
  try {
    await writeFile(file, JSON.stringify(catalog));
    await assert.rejects(makeMcpBinding(file, 'unknown', ['read']), /not_in_catalog/);
    await assert.rejects(makeMcpBinding(file, 'fixture', ['read', 'read']), /invalid_bot_mcp_binding/);
    const binding = await makeMcpBinding(file, 'fixture', ['read']);
    assert.deepEqual(Object.keys(binding).sort(), ['alias', 'configDigest', 'tools']);
    assert.ok(!JSON.stringify(binding).includes('fake-private-argument'));
    const resolved = await resolveMcpBindings(file, [binding]);
    const ambient = [{name:'host-stdio',transport:{type:'stdio'}}, {name:'host-http',transport:{type:'streamable_http'}}];
    const config = codexMcpConfig(resolved, ambient);
    assert.match(config, /enabled_tools=\["read"\]/);
    assert.equal((config.match(/enabled=false/g) || []).length, 2);
    assert.throws(() => codexMcpConfig(resolved, [{name:'fixture',transport:{type:'stdio'}}]), /alias_collides/);
    catalog.fixture.args.push('changed');
    await writeFile(file, JSON.stringify(catalog));
    await assert.rejects(resolveMcpBindings(file,[binding]), /bot_mcp_binding_changed/);
    delete catalog.fixture;
    await writeFile(file, JSON.stringify(catalog));
    await assert.rejects(resolveMcpBindings(file,[binding]), /not_in_catalog/);
  } finally { await rm(root, { recursive:true, force:true }); }
});
