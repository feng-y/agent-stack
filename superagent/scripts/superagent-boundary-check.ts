import { readdir, readFile } from 'node:fs/promises';
import { join, relative } from 'node:path';

const root = new URL('..', import.meta.url).pathname;
const core = root;
const errors: string[] = [];

async function files(directory: string): Promise<string[]> {
  const found: string[] = [];
  for (const entry of await readdir(directory, { withFileTypes: true })) {
    if (entry.name === 'dist' || entry.name === 'node_modules') continue;
    const path = join(directory, entry.name);
    if (entry.isDirectory()) found.push(...await files(path));
    else if (entry.name.endsWith('.ts')) found.push(path);
  }
  return found;
}

const imports = (text: string) => [...text.matchAll(/(?:from\s+|import\s*\(\s*)['"]([^'"]+)['"]/g)].map(match => match[1]!);

for (const file of await files(join(core, 'src'))) {
  for (const specifier of imports(await readFile(file, 'utf8'))) {
    const allowed = specifier.startsWith('.') || specifier.startsWith('node:');
    if (!allowed) errors.push(`${relative(root, file)} imports ${specifier}; the component may only import its own modules and Node builtins`);
  }
}

const metadata = JSON.parse(await readFile(join(root, 'package.json'), 'utf8')) as { exports?: Record<string, unknown> };
const exported = Object.keys(metadata.exports ?? {}).sort();
if (JSON.stringify(exported) !== JSON.stringify(['.', './adapters/mysql', './adapters/native-interaction', './adapters/sqlite', './testing'])) {
  errors.push('package.json must export ".", "./adapters/mysql", "./adapters/native-interaction", "./adapters/sqlite" and "./testing"');
}

if (errors.length) {
  for (const error of errors) console.error('superagent-boundary: ' + error);
  process.exitCode = 1;
} else {
  console.log('superagent-boundary: ok');
}
