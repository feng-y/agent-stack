#!/usr/bin/env bash
# smoke-hoopoe-install.sh V1_DIR V2_DIR: install, serve, update and roll back from the published files.
# It uses a new private home and leaves it in place for inspection.
# HOOPOE_SMOKE_AUTOSTART=1 uses the real home and registers the service with this machine's own service manager; for CI only.
set -euo pipefail
v1="$(cd "$1" && pwd -P)"
v2="$(cd "$2" && pwd -P)"
if [[ -n "${HOOPOE_SMOKE_AUTOSTART:-}" ]]; then home="$HOME"; else home="$(mktemp -d "${TMPDIR:-/tmp}/hoopoe-smoke-XXXXXX")"; fi
echo "home: $home"
core="$home/.local/bin/hoopoe-core"
field() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$1/release.json" "$2"; }
hoopoe() { env -u HC_TERMINAL_ID HOME="$home" HOOPOE_RELEASE_URL="$url" "$core" "$@"; }
finish() { hoopoe disable || true; hoopoe stop || true; }
trap finish EXIT
serves() { hoopoe status --json | python3 -c 'import json,sys; s=json.load(sys.stdin); print(s["service"]["version"], s["answering"], s["service"]["manager"], s["autostart"])'; }
expect() {
  if [[ "$1" != "$2" ]]; then echo "expected: $2" >&2; echo "got:      $1" >&2; hoopoe logs >&2 || true; exit 1; fi
  echo "ok: $2"
}
# One install brings everything: the parts beside Tasks answer through the signed-in page.
parts() { python3 - "$home/.local/state/hoopoe/run/start.url" <<'PY'
import json, pathlib, sys, urllib.request
base, capability = pathlib.Path(sys.argv[1]).read_text().strip().split("/#cap=")
def call(path, body=None, cookie=""):
    request = urllib.request.Request(base + "/api/chief/v1/" + path, None if body is None else json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "Origin": base, "Cookie": cookie})
    with urllib.request.urlopen(request, timeout=40) as reply:
        return json.load(reply), (reply.headers.get("Set-Cookie") or "").split(";")[0]
cookie = call("session", {"capability": capability})[1]
print(",".join(b["id"] for b in call("apps/bots", cookie=cookie)[0] if not b.get("dormant")), len(call("apps/workflow/catalog", cookie=cookie)[0]["ops"]) > 0)
PY
}

# Which release the process behind those parts was started from.
parts_from() { ps -axww -o args= | grep -F "/$(basename "$home")/.local/share/hoopoe-workbench/" | sed -n 's#.*/releases/\([0-9a-f]*\)/superagent-host/apps\.ts.*#\1#p' | sort -u; }

url="file://$v1"
if [[ -n "${HOOPOE_SMOKE_AUTOSTART:-}" ]]; then
  if [[ "$(uname)" = Darwin ]]; then by=launchd; else by=systemd; fi
  auto=True
  env HOOPOE_RELEASE_URL="$url" sh "$v1/install.sh"
else
  by=hoopoe-core auto=False
  # A version from before `update` existed must not be a dead end.
  old="$home/.local/share/hoopoe-workbench"
  mkdir -p "$old/releases/old/bin" "$home/.local/bin"
  echo old > "$old/releases/old/release-id"
  ln -s releases/old "$old/current"
  echo "#!/bin/sh" > "$core"
  env -u HC_TERMINAL_ID HOME="$home" HOOPOE_RELEASE_URL="$url" HOOPOE_NO_SERVICE=1 sh "$v1/install.sh"
  expect "$(cat "$old/previous") $(ls "$home/.local/bin" | grep -c 'hoopoe-core.old-')" "old 1"
  # One machine, one Hoopoe: next to one that works elsewhere, nothing is installed.
  mkdir -p "$home/other/.local/bin"
  printf '#!/bin/sh\nexit 0\n' > "$home/other/.local/bin/hoopoe-core"
  chmod 700 "$home/other/.local/bin/hoopoe-core"
  if HOME="$home/other" HOOPOE_RELEASE_URL="$url" HOOPOE_NO_SERVICE=1 sh "$v1/install.sh"; then exit 1; fi
  expect "$(ls -A "$home/other/.local")" "bin"
  hoopoe start --port 18797
fi
one="$(field "$v1" version)"
two="$(field "$v2" version)"
expect "$(serves)" "$one True $by $auto"
hoopoe status
bare="$(hoopoe)"
expect "$(grep -cE '^服务 +正在运行|hoopoe-core open' <<<"$bare")" "2"
hoopoe update | grep "已经是最新"

url="file://$v2"
hoopoe update --check | grep "有新版本：$two"
if out="$(hoopoe update </dev/null 2>&1)"; then echo "updated without being told to: $out" >&2; exit 1; fi
grep "从 $one .* 更新到 $two" <<<"$out"
expect "$(serves)" "$one True $by $auto"
hoopoe update --yes
expect "$(serves)" "$two True $by $auto"
expect "$(parts)" "chief,workflow-bot True"
expect "$(parts_from)" "$(field "$v2" commit)"
hoopoe update --rollback --yes
expect "$(serves)" "$one True $by $auto"
expect "$(parts)" "chief,workflow-bot True"
expect "$(parts_from)" "$(field "$v1" commit)"

# The release is on disk, but it no longer starts: the previous one must serve again.
bin="$home/.local/share/hoopoe-workbench/releases/$(field "$v2" commit)/bin/hoopoe-core"
cp "$bin" "$bin.good"
{ echo '#!/bin/sh'; echo 'case "$1" in serve|start) echo broken; exit 1;; esac'; tail -n +2 "$bin.good"; } > "$bin"
if out="$(hoopoe update --yes 2>&1)"; then echo "a broken release was accepted: $out" >&2; exit 1; fi
echo "$out" | grep "已退回"
expect "$(serves)" "$one True $by $auto"
mv "$bin.good" "$bin"  # with the real home, the next run of this test finds the same release

hoopoe stop
expect "$(hoopoe status --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["running"])' || true)" "False"
hoopoe start --port 18797
expect "$(serves)" "$one True $by $auto"
echo "PASS"
