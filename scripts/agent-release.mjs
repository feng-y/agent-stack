import { createHash } from 'node:crypto';
import { readFileSync, readdirSync, writeFileSync, realpathSync } from 'node:fs';
import { join, resolve, relative, isAbsolute, basename } from 'node:path';

const legacyRoles = ['herdr_tools', 'hoopoe_core', 'rdr', 'hoopoe_legacy'];
const coreRoles = [...legacyRoles, 'superagent_core'];
const roles = [...coreRoles, 'bot'];
const sha = path => createHash('sha256').update(readFileSync(path)).digest('hex');
function inside(root, file) {
  if (typeof file !== 'string' || isAbsolute(file) || file.split('/').some(p => p === '..' || !p)) throw new Error('invalid artifact path');
  const p = realpathSync(join(root, file)), rel = relative(root, p);
  if (!rel || rel === '..' || rel.startsWith('../') || isAbsolute(rel)) throw new Error('artifact outside bundle');
  return p;
}
function only(root, dir, match) {
  const names = readdirSync(join(root, dir)).filter(n => match.test(n));
  if (names.length !== 1) throw new Error('expected exactly one artifact in ' + dir);
  return dir + '/' + names[0];
}
function verify(root, profile = 'full') {
  const m = JSON.parse(readFileSync(join(root, 'manifest.json'), 'utf8'));
  if (![1, 2, 3].includes(m.schema) || !/^[0-9a-f]{40}$/.test(m.sourceCommit) || m.herdrProtocol !== 1) throw new Error('invalid release manifest');
  const expectedRoles = m.schema === 1 ? legacyRoles : m.schema === 2 ? coreRoles : roles;
  if (Object.keys(m.artifacts ?? {}).length !== expectedRoles.length) throw new Error('invalid artifact roles');
  if (profile !== 'full' && m.schema !== 3) throw new Error('artifact missing from this release: bot');
  const botRoles = ['superagent_core', 'bot'];
  const checkedRoles = profile === 'bot' ? botRoles : profile === 'hoopoe-cli' ? [...botRoles, 'hoopoe_legacy'] : expectedRoles;
  for (const role of checkedRoles) {
    const a = m.artifacts[role];
    if (!a || !/^[0-9a-f]{64}$/.test(a.sha256) || sha(inside(root, a.file)) !== a.sha256) throw new Error('artifact digest mismatch: ' + role);
  }
  if (profile !== 'full') return m;
  // Older bundles predate the split and have no external-source metadata.
  if (m.artifacts.rdr.source !== undefined &&
      (m.artifacts.rdr.source?.repository !== 'https://github.com/feng-y/rdr' ||
       !/^[0-9a-f]{40}$/.test(m.artifacts.rdr.source?.commit ?? '')))
    throw new Error('invalid RDR source provenance');
  const shared = JSON.parse(readFileSync(join(root, 'herdr-tools/manifest.json'), 'utf8'));
  if (shared.sourceCommit !== m.sourceCommit || shared.name !== '@feng-y/herdr-tools' ||
      basename(m.artifacts.herdr_tools.file) !== shared.file || shared.sha256 !== m.artifacts.herdr_tools.sha256)
    throw new Error('shared package provenance mismatch');
  return m;
}
const [op, directory, arg, rdrCommit] = process.argv.slice(2);
try {
  if (!directory) throw new Error('usage: agent-release.mjs write|verify|path|bot-path|hoopoe-cli-path DIRECTORY [STACK_COMMIT RDR_COMMIT|ROLE]');
  const root = realpathSync(resolve(directory));
  if (op === 'write') {
    if (!/^[0-9a-f]{40}$/.test(arg ?? '')) throw new Error('expected full Git commit');
    if (!/^[0-9a-f]{40}$/.test(rdrCommit ?? '')) throw new Error('expected full RDR Git commit');
    const artifacts = {};
    const paths = {
      herdr_tools: only(root, 'herdr-tools', /^feng-y-herdr-tools-.*\.tgz$/),
      hoopoe_core: only(root, 'hoopoe-core', /^feng-y-hoopoe-core-.*\.tgz$/),
      rdr: only(root, 'rdr', /^rdr_runtime-.*\.whl$/),
      hoopoe_legacy: only(root, 'hoopoe-legacy', /^chief_time-.*\.whl$/),
      superagent_core: only(root, 'superagent', /^superagent-core-.*\.tgz$/),
      bot: only(root, 'bot', /^feng-y-bot-.*\.tgz$/)
    };
    for (const role of roles) artifacts[role] = {file: paths[role], sha256: sha(inside(root, paths[role]))};
    artifacts.rdr.source = {repository: 'https://github.com/feng-y/rdr', commit: rdrCommit};
    const m = {schema: 3, sourceCommit: arg, herdrProtocol: 1, artifacts};
    writeFileSync(join(root, 'manifest.json'), JSON.stringify(m, null, 2) + '\n', {flag: 'wx'});
    verify(root);
    console.log(join(root, 'manifest.json'));
  } else if (op === 'verify' || op === 'path') {
    const m = verify(root);
    if (op === 'path') {
      if (!roles.includes(arg)) throw new Error('unknown artifact role');
      if (!m.artifacts[arg]) throw new Error('artifact missing from this release: ' + arg);
      console.log(inside(root, m.artifacts[arg].file));
    } else console.log(JSON.stringify(m, null, 2));
  } else if (op === 'bot-path') {
    if (arg !== 'bot' && arg !== 'superagent_core') throw new Error('unknown Bot artifact role');
    console.log(inside(root, verify(root, 'bot').artifacts[arg].file));
  } else if (op === 'hoopoe-cli-path') {
    if (arg !== 'hoopoe_legacy') throw new Error('unknown Hoopoe CLI artifact role');
    console.log(inside(root, verify(root, 'hoopoe-cli').artifacts[arg].file));
  } else throw new Error('unknown operation');
} catch (e) {
  console.error('agent release: ' + e.message);
  process.exitCode = 1;
}
