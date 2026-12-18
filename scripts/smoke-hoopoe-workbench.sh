#!/usr/bin/env bash
# Test the installed entry points and embedded Web assets without touching an active setup.
set -euo pipefail
umask 077
[[ $# = 2 && "$2" =~ ^[0-9a-f]{40}$ ]] || { echo "usage: $0 BUNDLE_DIR EXPECTED_COMMIT" >&2; exit 2; }
bundle="$(cd "$1" && pwd -P)"
commit="$2"
name="hoopoe-workbench-${commit:0:12}.tar.gz"
python="${PYTHON:-python3}"
home="$(mktemp -d)"
trap 'rm -rf -- "$home"' EXIT
(cd "$bundle" && shasum -a 256 -c "$name.sha256")
digest="$(shasum -a 256 "$bundle/$name" | cut -d ' ' -f 1)"
"$python" "$bundle/install-hoopoe-workbench.py" --home "$home" install "$bundle/$name" --sha256 "$digest"
[[ ! -e "$home/current" && ! -L "$home/current" ]]
"$python" "$bundle/install-hoopoe-workbench.py" --home "$home" activate "$commit"
current="$home/current"
[[ "$("$current/bin/hoopoe-core" --version)" == "$commit" ]]
[[ "$("$current/bin/hoopoe-cli" --version)" == "$commit" ]]
HOOPOE_PEERS="$home/empty-peers.json" "$current/bin/hoopoe-core" list
"$current/bin/hoopoe-cli" --help >/dev/null
"$current/venv/bin/python" -I - <<'PY'
import json
from chief_time.web_api import DIST

index = (DIST / "index.html").read_text()
assert "Hoopoe" in index, "unexpected Web entry point"
entries = json.loads((DIST / ".vite/manifest.json").read_text())
assert any(e.get("isEntry") and e.get("file", "").endswith(".js") for e in entries.values())
for entry in entries.values():
    for asset in [entry["file"], *entry.get("css", ())]:
        assert (DIST / asset).stat().st_size > 0, f"missing or empty Web asset: {asset}"
PY
printf 'Workbench install verified: %s on %s\n' "$commit" "$(uname -s)"
