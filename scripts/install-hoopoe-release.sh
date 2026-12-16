#!/usr/bin/env bash
# Explicit per-user install of the coordinated Hoopoe CLI + Bot profile.
set -euo pipefail
umask 077
usage() { echo "usage: $0 RELEASE_DIRECTORY NEW_PREFIX [--link-bin USER_BIN_DIR] [--home SKILL_HOME]" >&2; }
[[ $# -ge 2 ]] || { usage; exit 2; }
release="$1"
requested="$2"
shift 2
target_home=""
link_bin=""
while [[ $# -gt 0 ]]; do
  [[ $# -ge 2 && -n "$2" ]] || { usage; exit 2; }
  case "$1" in
    --home) [[ -z "$target_home" ]] || { usage; exit 2; }; target_home="$2";;
    --link-bin) [[ -z "$link_bin" ]] || { usage; exit 2; }; link_bin="$2";;
    *) usage; exit 2;;
  esac
  shift 2
done
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
python="${AGENT_RELEASE_PYTHON:-python3}"
node -e 'const [major,minor]=process.versions.node.split(".").map(Number);if(major!==22||minor<20){console.error("Node >=22.20.0 <23 is required");process.exit(1)}'
command -v npm >/dev/null
"$python" -c 'import sys, venv; assert sys.version_info >= (3, 10), "Python 3.10+ with venv is required"'
node_path="$(node -p 'process.execPath')"
wheel="$(node "$here/agent-release.mjs" hoopoe-cli-path "$release" hoopoe_legacy)"

# Resolve and validate paths before writing a prefix or touching a Skill.
checked="$("$python" - "$requested" "$target_home" "$link_bin" <<'PY'
import os
from pathlib import Path
import shutil
import sys
requested, home_arg, bin_arg = sys.argv[1:]
p = Path(requested).expanduser()
if not p.name or p.exists() or p.is_symlink():
    raise SystemExit("prefix already exists or is invalid: "+str(p))
prefix = p.parent.resolve(strict=True) / p.name
if "\n" in str(prefix) or "\r" in str(prefix) or p.name in {".", ".."}:
    raise SystemExit("invalid prefix path")
home = (Path(home_arg).expanduser() if home_arg else Path.home()).resolve(strict=True)
if not home.is_dir() or home.stat().st_uid != os.getuid():
    raise SystemExit("expected a user-owned Skill HOME directory")
target = ""
if bin_arg:
    directory = Path(bin_arg).expanduser().resolve(strict=True)
    if not directory.is_dir() or not directory.is_relative_to(home) or directory.stat().st_uid != os.getuid():
        raise SystemExit("--link-bin must be an existing user-owned directory under the Skill HOME")
    candidates = [Path(x or ".").resolve() for x in os.environ.get("PATH", "").split(os.pathsep)]
    if directory not in candidates:
        raise SystemExit("--link-bin must already be on PATH")
    target = directory / "hoopoe-cli"
    if target.exists() or target.is_symlink() or shutil.which("hoopoe-cli"):
        raise SystemExit("hoopoe-cli already exists; refusing to replace or shadow it")
for argument in (prefix, home, target):
    if "\n" in str(argument) or "\r" in str(argument):
        raise SystemExit("invalid path")
    print(argument)
PY
)"
prefix="$(printf '%s\n' "$checked" | sed -n '1p')"
target_home="$(printf '%s\n' "$checked" | sed -n '2p')"
link_target="$(printf '%s\n' "$checked" | sed -n '3p')"

# A venv embeds its absolute path, so prepare the prefix in place. It is not
# exposed on PATH until package and protocol checks and Skill installation succeed.
mkdir -m 700 -- "$prefix"
keep=false
cleanup() {
  if ! $keep; then rm -rf -- "$prefix"; fi
}
trap cleanup EXIT
"$python" -m venv "$prefix/venv"
"$prefix/venv/bin/python" -I -m pip --isolated --disable-pip-version-check install --no-index --no-deps --no-cache-dir "$wheel" >&2
npm_config_cache="$prefix/.npm-cache" bash "$here/install-agent-release-node.sh" --bot-only "$release" "$prefix/node" >&2
mkdir "$prefix/bin"
"$python" - "$prefix" "$node_path" <<'PY'
from pathlib import Path
import shlex
import sys
root = Path(sys.argv[1])
node = Path(sys.argv[2])
bin_dir = root / "bin"
bot = bin_dir / "agent-stack-bot"
hoopoe = bin_dir / "hoopoe-cli"
def command(*args):
    return shlex.join(map(str,args)) + ' "$@"\n'
bot.write_text("#!/bin/sh\nexec " + command(node, root / "node/node_modules/@feng-y/bot/dist/cli.js"))
hoopoe.write_text("#!/bin/sh\nexport HOOPOE_BOT_CLI=" + shlex.quote(str(bot)) + "\nexec " +
                 command(root / "venv/bin/python", "-I", "-m", "chief_time"))
bot.chmod(0o700)
hoopoe.chmod(0o700)
PY
cli="$prefix/bin/hoopoe-cli"
"$cli" bot doctor >"$prefix/.bot-doctor.json"
"$prefix/venv/bin/python" - "$prefix/.bot-doctor.json" <<'PY'
import json,sys
data=json.load(open(sys.argv[1]))
if not data.get("ok") or data.get("protocol") != 1:
    raise SystemExit("installed Bot CLI did not pass the Hoopoe protocol check")
PY
# Once the native installer may have written Skill files, retain the verified
# prefix on failure rather than leave any installed Skill without its component.
keep=true
"$cli" install-skill --bot --home "$target_home" >"$prefix/.bot-skill.json" || {
  printf 'Skill installation did not complete; verified prefix retained at %s\n' "$prefix" >&2
  exit 1
}
if [[ -n "$link_target" ]]; then
  "$prefix/venv/bin/python" - "$cli" "$link_target" <<'PY'
import os,sys
os.symlink(sys.argv[1],sys.argv[2])  # no overwrite, including a collision between checks
PY
fi
"$prefix/venv/bin/python" - "$prefix" "$link_target" <<'PY'
import json
from pathlib import Path
import sys
root = Path(sys.argv[1])
read = lambda path: json.loads((root / path).read_text())
release = read("node/.agent-release-bot.json")
result = {
    "ok": True, "sourceCommit": release["sourceCommit"], "prefix": str(root),
    "cli": str(root / "bin/hoopoe-cli"), "pathLink": sys.argv[2] or None,
    "skill": read(".bot-skill.json"), "runtimeLogin": "not_checked",
}
if not result["pathLink"]:
    import shlex
    result["pathHint"] = "export PATH=" + shlex.quote(str(root / "bin")) + ':"$PATH"'
(root / ".hoopoe-release.json").write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps(result))
PY
