#!/bin/sh
# Install Hoopoe on macOS or Linux:
#   curl -fsSL https://github.com/feng-y/agent-stack/releases/latest/download/install.sh | sh
# HOOPOE_NO_SERVICE=1 installs without starting it at login.
set -eu
umask 077
base="${HOOPOE_RELEASE_URL:-https://github.com/feng-y/agent-stack/releases/latest/download}"
root="$HOME/.local/share/hoopoe-workbench"
bin="$HOME/.local/bin"
fail() { printf '%s\n' "$*" >&2; exit 1; }

# Try what the installer will do. Some builds only work under their real path, others only under the stable link to it.
works() {
  "$1" -I -c 'import subprocess, sys, tempfile, venv
sys.version_info >= (3, 10) or sys.exit(1)
with tempfile.TemporaryDirectory() as d:
    venv.EnvBuilder(symlinks=True).create(d)
    sys.exit(subprocess.call([d + "/bin/python", "-I", "-c", "import json"]))' >/dev/null 2>&1
}
python=""
for p in python3.14 python3.13 python3.12 python3.11 python3.10 python3 /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3; do
  found="$(command -v "$p")" || continue
  if works "$found"; then python="$found"; break; fi
  real="$("$found" -I -c 'import os, sys; print(os.path.realpath(sys.executable))' 2>/dev/null)" || continue
  if works "$real"; then python="$real"; break; fi
done
[ -n "$python" ] || fail "需要 Python 3.10 以上（含 venv）。macOS：brew install python@3.12；Ubuntu：apt install python3-venv"

# 22.18 is the first that runs TypeScript files as they are; node:sqlite came earlier. 23 is no longer maintained.
node=""
for n in node /opt/homebrew/bin/node /usr/local/bin/node /opt/homebrew/opt/node@2[24]/bin/node /usr/local/opt/node@2[24]/bin/node "$HOME"/.nvm/versions/node/v2[2-9].*/bin/node; do
  if command -v "$n" >/dev/null 2>&1 && "$n" -e 'const [a,b]=process.versions.node.split(".").map(Number);process.exit(a===22&&b>=18||a>=24?0:1)' >/dev/null 2>&1; then
    node="$(command -v "$n")"; break
  fi
done
[ -n "$node" ] || fail "需要 Node 22.18 以上的 22 版，或者 24 以上$(command -v node >/dev/null 2>&1 && echo "；现在是 $(node -v)")。macOS：brew install node；用 nvm 的话：nvm install 22"

# One machine, one Hoopoe. One that can update itself is not replaced or doubled; an older one gives way below.
other="$bin/hoopoe-core"
if [ -x "$other" ] && [ "$(readlink "$other" 2>/dev/null)" != "$root/current/bin/hoopoe-core" ] && "$other" status --json >/dev/null 2>&1; then
  fail "这台机器上已有 Hoopoe（$other），没有再装一个。升级请用：hoopoe-core update"
fi

work="$(mktemp -d "${TMPDIR:-/tmp}/hoopoe-install-XXXXXX")"
trap 'for f in release.json hoopoe-workbench.tar.gz install-hoopoe-workbench.py log; do rm -f "$work/$f"; done; rmdir "$work"' EXIT
for f in release.json hoopoe-workbench.tar.gz install-hoopoe-workbench.py; do
  curl -fsSL --retry 3 -o "$work/$f" "$base/$f" || fail "下载失败：$base/$f"
done
set -- $("$python" -I - "$work" <<'PY'
import hashlib, json, pathlib, sys
folder = pathlib.Path(sys.argv[1])
release = json.loads((folder / "release.json").read_text())
for name in ("hoopoe-workbench.tar.gz", "install-hoopoe-workbench.py"):
    if hashlib.sha256((folder / name).read_bytes()).hexdigest() != release["files"][name]:
        sys.exit("校验值不符：" + name)
print(release["version"], release["commit"], release["files"]["hoopoe-workbench.tar.gz"])
PY
)
[ $# = 3 ] || fail "安装包没有通过校验，没有安装"
version="$1" commit="$2" digest="$3"
echo "正在安装 Hoopoe ${version}…"
if [ ! -f "$root/releases/$commit/release-id" ]; then
  "$python" -I "$work/install-hoopoe-workbench.py" --home "$root" install "$work/hoopoe-workbench.tar.gz" --sha256 "$digest" --node "$node" >/dev/null 2>"$work/log" \
    || { cat "$work/log" >&2; fail "安装失败"; }
fi
active="$(cat "$root/current/release-id" 2>/dev/null || true)"
if [ -e "$root/current" ] && [ "$active" != "$commit" ]; then
  for f in "$root"/current/venv/lib/python*/site-packages/chief_time/release_update.py; do
    [ ! -f "$f" ] || fail "这台机器上已有 Hoopoe，没有切换版本。升级请用：hoopoe-core update"
  done
  # A version from before `update` existed. Switch only when the new one can read its tasks.
  unread="$("$root/releases/$commit/bin/hoopoe-core" status --json 2>/dev/null | "$python" -I -c 'import json,sys; print(json.load(sys.stdin)["tasks"]["unreadable"])' 2>/dev/null)" || true
  [ "$unread" = 0 ] || fail "新版已装好，但它读不了旧版的 ${unread:-一些} 个任务，所以没有切换，旧版照常可用"
fi
"$python" -I "$work/install-hoopoe-workbench.py" --home "$root" activate "$commit" >/dev/null
if [ -n "$active" ] && [ "$active" != "$commit" ]; then printf '%s\n' "$active" > "$root/previous"; fi
mkdir -p "$bin"
for c in hoopoe-core hoopoe-cli; do
  if [ -e "$bin/$c" ] || [ -L "$bin/$c" ]; then
    [ "$(readlink "$bin/$c" 2>/dev/null)" != "$root/current/bin/$c" ] || continue
    kept="$bin/$c.old-$(date +%Y%m%d%H%M%S)"
    mv "$bin/$c" "$kept"
    echo "原来的 $c 已改名为 $kept"
  fi
  ln -s "$root/current/bin/$c" "$bin/$c"
done
core="$root/current/bin/hoopoe-core"
unset HOOPOE_RELEASE_URL  # the service would look for its next versions there
if [ -z "${HOOPOE_NO_SERVICE:-}" ]; then "$core" enable || "$core" start; fi
echo "已安装 Hoopoe $version"
found="$(command -v hoopoe-core || true)"
if [ "$found" = "$bin/hoopoe-core" ]; then echo "打开网页：hoopoe-core open"
else
  echo "打开网页：$bin/hoopoe-core open"
  if [ -n "$found" ]; then echo "注意：直接输入 hoopoe-core 用的是另一个旧的：$found。把 $bin 放到 PATH 最前面就会用新的"
  else echo "把 $bin 加进 PATH 后可以直接用 hoopoe-core"; fi
fi
