#!/usr/bin/env bash
# Assemble the Bot tarball from committed source after SuperAgent has built.
set -euo pipefail
[[ $# -eq 3 ]] || { echo "usage: $0 SOURCE_ROOT PACKAGE_DEST NEW_STAGE" >&2; exit 2; }
src="$1"
dest="$2"
stage="$3"

npm --prefix "$src/bot" ci --no-audit --no-fund
npm --prefix "$src/bot" run build
mkdir "$stage"
cp -R "$src/bot/dist" "$stage/dist"
cp "$src/bot/README.md" "$stage/README.md"
chmod u+x "$stage/dist/cli.js"
node --input-type=module - "$src" "$stage" <<'NODE'
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
const [src, stage] = process.argv.slice(2);
const core = JSON.parse(readFileSync(join(src, 'superagent/package.json'), 'utf8'));
const bot = JSON.parse(readFileSync(join(src, 'bot/package.json'), 'utf8'));
if (core.name !== '@superagent/core' || bot.name !== '@feng-y/bot' ||
    Object.keys(bot.dependencies ?? {}).length !== 1 || bot.dependencies[core.name] !== 'file:../superagent' ||
    Object.keys(core.dependencies ?? {}).length !== 0) throw Error('update offline release dependency set first');
bot.dependencies = { [core.name]: core.version };
bot.files = ['dist', 'README.md'];
delete bot.devDependencies;
delete bot.scripts;
writeFileSync(join(stage, 'package.json'), JSON.stringify(bot, null, 2) + '\n', { flag: 'wx' });
NODE
(cd "$stage" && npm pack --ignore-scripts --pack-destination "$dest")
