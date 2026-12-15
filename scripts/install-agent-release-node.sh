#!/usr/bin/env bash
# Install the verified shared tarball and the TS Core slice into a new Node prefix.
# No compilation, remote fetching, global install, service restart or old install replacement.
set -euo pipefail
[[ $# -eq 2 ]] || { echo "usage: $0 RELEASE_DIRECTORY NEW_NODE_PREFIX" >&2; exit 2; }
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
bundle="$1"
prefix="$2"
[[ ! -e "$prefix" && ! -L "$prefix" ]] || { echo "Node prefix already exists: $prefix" >&2; exit 1; }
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
