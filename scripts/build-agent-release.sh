#!/usr/bin/env bash
# Assemble the coordinated release from committed Agent Stack source and a pinned RDR commit.
# This builds artifacts only: no production install, service restart or deployment.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
commit="$(git -C "$root" rev-parse HEAD)"
[[ $# -eq 1 ]] || { echo "usage: $0 OUTPUT_DIRECTORY (must not exist)" >&2; exit 2; }
out="$1"
mkdir -p "$(dirname "$out")"
out="$(cd "$(dirname "$out")" && pwd)/$(basename "$out")"
[[ ! -e "$out" && ! -L "$out" ]] || { echo "output already exists: $out" >&2; exit 1; }
work="$(mktemp -d "$(dirname "$out")/.agent-release.XXXXXX")"
trap 'rm -rf "$work"' EXIT
src="$work/source"
bundle="$work/bundle"
mkdir -p "$src" "$bundle"/{herdr-tools,hoopoe-core,rdr,hoopoe-legacy,superagent,bot}

# Archive only committed files so an unrelated worktree edit cannot enter a release.
git -C "$root" archive "$commit" bot herdr-tools hoopoe scripts superagent ui workflow | tar -xf - -C "$src"
python="${AGENT_RELEASE_PYTHON:-python3}"

echo "== RDR wheel from the pinned standalone repository =="
rdr_commit="$(cat "$src/scripts/rdr-source.lock")"
[[ "$rdr_commit" =~ ^[0-9a-f]{40}$ ]] || { echo "invalid RDR commit in rdr-source.lock" >&2; exit 1; }
git init --quiet "$work/rdr-fetch"
git -C "$work/rdr-fetch" fetch --quiet --no-tags --depth=1 https://github.com/feng-y/rdr.git "$rdr_commit"
[[ "$(git -C "$work/rdr-fetch" rev-parse FETCH_HEAD)" == "$rdr_commit" ]] || { echo "RDR source commit mismatch" >&2; exit 1; }
mkdir "$src/rdr"
git -C "$work/rdr-fetch" archive "$rdr_commit" | tar -xf - -C "$src/rdr"
"$python" -m pip wheel --no-deps --wheel-dir "$bundle/rdr" "$src/rdr"

echo "== shared Herdr Tools (one build) =="
HERDR_TOOLS_SOURCE_COMMIT="$commit" bash "$src/herdr-tools/build-release.sh" "$bundle/herdr-tools"
shared="$(node --input-type=module - "$bundle/herdr-tools" <<'NODE'
import {readFileSync} from 'node:fs';
import {join,basename} from 'node:path';
import {createHash} from 'node:crypto';
const dir = process.argv[2], m = JSON.parse(readFileSync(join(dir, 'manifest.json'),'utf8'));
if (basename(m.file) !== m.file || m.name !== '@feng-y/herdr-tools') throw new Error('unexpected shared package');
const file = join(dir,m.file);
if (createHash('sha256').update(readFileSync(file)).digest('hex') !== m.sha256) throw new Error('shared package digest mismatch');
console.log(file);
NODE
)"
echo "== Hoopoe TS Core: consume the exact tarball =="
(
  cd "$src/hoopoe/core"
  npm install --no-save --package-lock=false --ignore-scripts --no-audit --no-fund "$shared"
  npm test
  npm pack --ignore-scripts --pack-destination "$bundle/hoopoe-core"
)


echo "== SuperAgent core: private tarball and installed public contract =="
(
  cd "$src/superagent"
  npm ci --no-audit --no-fund
  npm run check
  npm run build
  npm pack --ignore-scripts --pack-destination "$bundle/superagent"
  wheels=("$bundle/superagent"/superagent-core-*.tgz)
  [[ ${#wheels[@]} -eq 1 && -f "${wheels[0]}" ]]
  npm run package:check -- "${wheels[0]}"
)

echo "== Bot: pin the same SuperAgent Core tarball =="
bash "$src/scripts/pack-agent-release-bot.sh" "$src" "$bundle/bot" "$work/bot-pkg"

echo "== current Hoopoe Web/legacy host wheel (transition only) =="
npm --prefix "$src/workflow" ci --no-audit --no-fund
npm --prefix "$src/hoopoe/web" ci --no-audit --no-fund
npm --prefix "$src/hoopoe/web" run typecheck
npm --prefix "$src/hoopoe/web" test
npm --prefix "$src/hoopoe/web" run build
"$python" -m pip wheel --no-deps --wheel-dir "$bundle/hoopoe-legacy" "$src/hoopoe"

# Test the actual installed packages together; never rebuild Herdr Tools.
node "$src/scripts/agent-release.mjs" write "$bundle" "$commit" "$rdr_commit"
mkdir "$bundle/install"
cp "$src/scripts/"{install-hoopoe-release.sh,install-agent-release-node.sh,agent-release.mjs,agent-release-bot-install.mjs} "$bundle/install/"
bash "$src/scripts/smoke-install-hoopoe-release.sh" "$bundle" "$work/hoopoe-setup"
bash "$src/scripts/install-agent-release-node.sh" "$bundle" "$work/node-check"
"$work/node-check/node_modules/.bin/herdr-tools" --help
(
  cd "$work/node-check"
  node --input-type=module -e "import { HerdrClient, PROTOCOL } from '@feng-y/herdr-tools'; import { HoopoeHerdr } from '@feng-y/hoopoe-core'; const r=await new HoopoeHerdr().handle({method:'GET',url:new URL('http://localhost/api/chief/v1/herdr/agents'),authenticated:false}); if(PROTOCOL!==1 || typeof new HerdrClient().inspect!=='function' || r.status!==401) process.exit(1)"
)
# Install only Bot and Core in an independent prefix and exercise the installed CLI.
bot_assets="$work/bot-assets"
mkdir -p "$bot_assets"/{bot,superagent}
cp "$bundle/manifest.json" "$bot_assets/"
cp "$(node "$src/scripts/agent-release.mjs" bot-path "$bundle" bot)" "$bot_assets/bot/"
cp "$(node "$src/scripts/agent-release.mjs" bot-path "$bundle" superagent_core)" "$bot_assets/superagent/"
bash "$src/scripts/install-agent-release-node.sh" --bot-only "$bot_assets" "$work/bot check"
bash "$src/scripts/smoke-agent-release-bot.sh" "$work/bot check" "$work/bot-smoke"
# The offline installed Core contains the pinned Web Push transport.
"$work/node-check/node_modules/.bin/hoopoe-push" status "$work/push-state" </dev/null >"$work/push-status.json"
node -e 'const s=require(process.argv[1]); if(!s.ok||!s.result.enabled||!s.result.publicKey)process.exit(1)' "$work/push-status.json"
node "$src/scripts/agent-release-node.mjs" status "$work/node-check" >/dev/null
# Verify scoped removal on this temporary install only; leave unrelated content alone.
printf '%s\n' keep > "$work/node-check/unrelated.txt"
node "$src/scripts/agent-release-node.mjs" remove "$work/node-check"
test -f "$work/node-check/unrelated.txt"
test ! -e "$work/node-check/node_modules/@feng-y/herdr-tools"
test ! -e "$work/node-check/node_modules/@feng-y/hoopoe-core"
"$python" - "$bundle" <<'PY'
import json, pathlib, sys, zipfile
root=pathlib.Path(sys.argv[1])
m=json.loads((root/"manifest.json").read_text())
for role, required in {
    "rdr": ["rdr/mcp_tools.py", "rdr/server.py"],
    "hoopoe_legacy": ["chief_time/web_api.py", "chief_time/web_dist/index.html", "chief_time/web_dist/assets/hoopoe.webmanifest", "chief_time/web_dist/assets/hoopoe-pwa.svg", "chief_time/web_dist/assets/hoopoe-sw.js"],
}.items():
    with zipfile.ZipFile(root/m["artifacts"][role]["file"]) as z:
        missing=set(required)-set(z.namelist())
        if missing:
            raise SystemExit(f"{role} wheel missing {sorted(missing)}")
print("wheel contents verified")
PY

# Verify the actual RDR entry points in a clean environment, not the checkout.
"$python" -m venv "$work/rdr-check"
rdr_wheel="$(node "$src/scripts/agent-release.mjs" path "$bundle" rdr)"
"$work/rdr-check/bin/python" -m pip --disable-pip-version-check install --no-index --no-deps "$rdr_wheel"
"$work/rdr-check/bin/rdr" account pair --help >/dev/null
"$work/rdr-check/bin/rdr-server" --help >/dev/null
hoopoe_wheel="$(node "$src/scripts/agent-release.mjs" path "$bundle" hoopoe_legacy)"
PYTHON="$python" bash "$src/scripts/smoke-hoopoe-cli.sh" "$hoopoe_wheel" "$work/bot check" "$work/hoopoe-cli-smoke"
node "$src/scripts/agent-release.mjs" verify "$bundle" >/dev/null
# Do not replace an existing release.
[[ ! -e "$out" && ! -L "$out" ]] || { echo "output appeared during build: $out" >&2; exit 1; }
mv "$bundle" "$out"
printf 'release: %s\nsource: %s\n' "$out/manifest.json" "$commit"
