import { readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { basename, join } from 'node:path';

const [bundle, dir] = process.argv.slice(2);
const prefix = realpathSync(dir);
const { sourceCommit, artifacts } = JSON.parse(readFileSync(join(bundle, 'manifest.json'), 'utf8'));
const specs = {
  bot: { name: '@feng-y/bot', packed: 'feng-y-bot-' },
  superagent_core: { name: '@superagent/core', packed: 'superagent-core-' },
};
const packages = {};
for (const [role, { name, packed }] of Object.entries(specs)) {
  const path = join(prefix, 'node_modules', name);
  if (realpathSync(path) !== path) throw new Error('installed package not in prefix: ' + role);
  const metadata = JSON.parse(readFileSync(join(path, 'package.json'), 'utf8'));
  if (metadata.name !== name || basename(artifacts[role].file) !== packed + metadata.version + '.tgz')
    throw new Error('installed package differs: ' + role);
  packages[role] = metadata;
}
if (packages.bot.dependencies?.['@superagent/core'] !== packages.superagent_core.version)
  throw new Error('installed Core does not match Bot pin');
const cli = join(prefix, 'node_modules/.bin/agent-stack-bot');
if (realpathSync(cli) !== join(prefix, 'node_modules/@feng-y/bot/dist/cli.js'))
  throw new Error('installed command points outside the Bot package');
writeFileSync(join(prefix, '.agent-release-bot.json'), JSON.stringify({
  schema: 1, sourceCommit,
  bot: { version: packages.bot.version, sha256: artifacts.bot.sha256 },
  superagent: { version: packages.superagent_core.version, sha256: artifacts.superagent_core.sha256 },
}, null, 2) + '\n', { flag: 'wx', mode: 0o600 });
