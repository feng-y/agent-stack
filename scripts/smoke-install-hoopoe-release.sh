#!/usr/bin/env bash
# Exercise the same install command and PATH lookup a new user gets.
set -euo pipefail
[[ $# -eq 2 ]] || { echo "usage: $0 VERIFIED_RELEASE NEW_WORK_DIRECTORY" >&2; exit 2; }
release="$1"
work="$2"
mkdir "$work"
home="$work/empty-home"
mkdir -p "$home/user bin"
export HOME="$home"
export PATH="$home/user bin:$PATH"
export XDG_STATE_HOME="$work/state"
unset CLAUDE_CONFIG_DIR HOOPOE_BOT_CLI BASH_ENV
# Exactly the portable runtime slice, not all other coordinated artifacts.
slim="$work/slim"
mkdir "$slim"
cp "$release/manifest.json" "$slim/"
cp -R "$release/"{install,hoopoe-legacy,bot,superagent} "$slim/"
setup="$slim/install/install-hoopoe-release.sh"
prefix="$work/Hoopoe 1"
bash "$setup" "$slim" "$prefix" --link-bin "$home/user bin" >"$work/setup.json"
test "$(command -v hoopoe-cli)" = "$home/user bin/hoopoe-cli"
hoopoe-cli bot doctor >"$work/doctor.json"
hoopoe-cli bot guide >"$work/guide.json"
test ! -e "$work/state"
python3 - "$work" "$prefix" "$home" <<'PY'
import json,sys
from pathlib import Path
root, prefix, home = map(Path, sys.argv[1:])
read = lambda filename: json.loads((root / filename).read_text())
s, d, g = read("setup.json"), read("doctor.json"), read("guide.json")
assert s["ok"] and s["runtimeLogin"] == "not_checked" and d["ok"] and d["protocol"] == g["protocol"]
assert s["pathLink"] and Path(s["pathLink"]).resolve() == (prefix / "bin/hoopoe-cli").resolve()
assert not s["skill"]["activated"] and (home/".agents/skills/hoopoe-bot/SKILL.md").is_file()
assert (home/".claude/skills/hoopoe-bot/SKILL.md").is_file()
assert not (home/".bashrc").exists() and not (home/".zshrc").exists()
PY
if bash "$setup" "$slim" "$work/Shall not exist" --link-bin "$home/user bin" >"$work/collision.log" 2>&1; then
  echo "installer unexpectedly replaced existing launcher" >&2; exit 1
fi
grep -q 'refusing to replace or shadow' "$work/collision.log"
test ! -e "$work/Shall not exist"
wheel="$(node "$slim/install/agent-release.mjs" hoopoe-cli-path "$slim" hoopoe_legacy)"
printf 'tampered\n' >>"$wheel"
if bash "$setup" "$slim" "$work/Tampered" >"$work/tamper.log" 2>&1; then
  echo "installer accepted modified wheel" >&2; exit 1
fi
grep -q 'artifact digest mismatch: hoopoe_legacy' "$work/tamper.log"
test ! -e "$work/Tampered"
echo 'Hoopoe one-command setup: offline install, two native Skills, PATH, collision and digest checks passed'
