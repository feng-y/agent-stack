#!/usr/bin/env bash
# Install the verified shared tarball and the TS Core slice into a new Node prefix.
# No compilation, remote fetching, global install, service restart or old install replacement.
set -euo pipefail
bot_only=false
if [[ "${1:-}" == --bot-only ]]; then bot_only=true; shift; fi
[[ $# -eq 2 ]] || { echo "usage: $0 [--bot-only] RELEASE_DIRECTORY NEW_NODE_PREFIX" >&2; exit 2; }
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
bundle="$1"
prefix="$2"
[[ ! -e "$prefix" && ! -L "$prefix" ]] || { echo "Node prefix already exists: $prefix" >&2; exit 1; }
if $bot_only; then
  node -e 'const [m,n]=process.versions.node.split(".").map(Number); if(m!==22 || n<20){ console.error("Node >=22.20.0 <23 is required"); process.exit(1) }'
  core="$(node "$here/agent-release.mjs" bot-path "$bundle" superagent_core)"
  bot="$(node "$here/agent-release.mjs" bot-path "$bundle" bot)"
  mkdir -m 700 -- "$prefix"
  npm install --prefix "$prefix" --offline --ignore-scripts --package-lock=false --no-audit --no-fund "$core" "$bot"
  node "$here/agent-release-bot-install.mjs" "$bundle" "$prefix"
  printf 'CLI: %s/node_modules/.bin/agent-stack-bot\n' "$(cd "$prefix" && pwd -P)"
  exit 0
fi
shared="$(node "$here/agent-release.mjs" path "$bundle" herdr_tools)"
hoopoe="$(node "$here/agent-release.mjs" path "$bundle" hoopoe_core)"
mkdir -p "$prefix"
npm install --prefix "$prefix" --offline --ignore-scripts --no-audit --no-fund "$shared" "$hoopoe"
node --input-type=module - "$bundle" "$prefix" <<'NODE'
import {readFileSync,writeFileSync} from 'node:fs';
import {join} from 'node:path';
const [bundle,prefix]=process.argv.slice(2);
const m=JSON.parse(readFileSync(join(bundle,'manifest.json'),'utf8'));
const shared=JSON.parse(readFileSync(join(bundle,'herdr-tools/manifest.json'),'utf8'));
writeFileSync(join(prefix,'.agent-release-node.json'),JSON.stringify({schema:1,sourceCommit:m.sourceCommit,
  herdrProtocol:m.herdrProtocol,herdrVersion:shared.version,herdrSha256:m.artifacts.herdr_tools.sha256,
  hoopoeSha256:m.artifacts.hoopoe_core.sha256},null,2)+'\n',{flag:'wx',mode:0o600});
NODE
printf 'CLI: %s/node_modules/.bin/herdr-tools\n' "$(cd "$prefix" && pwd)"
