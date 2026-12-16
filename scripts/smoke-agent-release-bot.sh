#!/usr/bin/env bash
set -euo pipefail
[[ $# -eq 2 ]] || { echo "usage: $0 INSTALLED_BOT_PREFIX NEW_SMOKE_DIRECTORY" >&2; exit 2; }
prefix="$1"
work="$2"
mkdir "$work"
cli="$prefix/node_modules/.bin/agent-stack-bot"
mkdir "$work/bot-home"
printf '%s\n' '{"id":"install-smoke","name":"Install Smoke","folder":"install-smoke","agent":"codex","avatar":null,"paused":true}' > "$work/bot-home/bot.json"
printf '%s\n' 'You are an offline packaging fixture.' > "$work/bot-home/SOUL.md"
"$cli" "$work/state" install "$work/bot-home/bot.json" "$work/bot-home" > "$work/installed.json"
"$cli" "$work/state" export install-smoke > "$work/export.json"
node --input-type=module - "$work" "$prefix" <<'NODE'
import { existsSync, readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import assert from 'node:assert/strict';
const [root, prefix] = process.argv.slice(2);
const read = rel => JSON.parse(readFileSync(join(root, rel), 'utf8'));
const installed = read('installed.json'), exported = read('export.json');
assert.equal(installed.botId, 'install-smoke');
assert.equal(installed.version, exported.version);
assert.equal(exported.bundle.bot.paused, true);
assert.equal(exported.bundle.files['SOUL.md'], 'You are an offline packaging fixture.\n');
const marker = JSON.parse(readFileSync(join(prefix, '.agent-release-bot.json'), 'utf8'));
assert.match(marker.sourceCommit, /^[0-9a-f]{40}$/);
const modules = join(prefix, 'node_modules');
assert.deepEqual(readdirSync(join(modules, '@feng-y')), ['bot']);
assert.deepEqual(readdirSync(join(modules, '@superagent')), ['core']);
assert.equal(existsSync(join(modules, '.bin/herdr-tools')), false);
NODE
echo 'Installed Bot CLI smoke passed'
