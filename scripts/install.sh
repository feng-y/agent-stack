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
  "$1" -I -c 'import ensurepip, subprocess, sys, tempfile, venv
sys.version_info >= (3, 10) or sys.exit(1)
with tempfile.TemporaryDirectory() as d:
    venv.EnvBuilder().create(d)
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

node=""
for n in node /opt/homebrew/opt/node@22/bin/node /usr/local/opt/node@22/bin/node "$HOME"/.nvm/versions/node/v22.*/bin/node; do
  if command -v "$n" >/dev/null 2>&1 && "$n" -e 'const [a,b]=process.versions.node.split(".").map(Number);process.exit(a===22&&b>=20?0:1)' >/dev/null 2>&1; then
    node="$(command -v "$n")"; break
  fi
done
[ -n "$node" ] || fail "需要 Node 22（22.20 以上）。macOS：brew install node@22"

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
if [ -e "$root/current" ] && [ "$(cat "$root/current/release-id" 2>/dev/null)" != "$commit" ]; then
  fail "这台机器上已有 Hoopoe，没有切换版本。升级请用：hoopoe-core update"
fi
"$python" -I "$work/install-hoopoe-workbench.py" --home "$root" activate "$commit" >/dev/null
mkdir -p "$bin"
for c in hoopoe-core hoopoe-cli; do
  if [ -e "$bin/$c" ] || [ -L "$bin/$c" ]; then
    [ "$(readlink "$bin/$c" 2>/dev/null)" = "$root/current/bin/$c" ] || { echo "$bin/$c 已存在，没有改动" >&2; continue; }
  fi
  ln -sfn "$root/current/bin/$c" "$bin/$c"
done
core="$root/current/bin/hoopoe-core"
if [ -z "${HOOPOE_NO_SERVICE:-}" ]; then "$core" enable || "$core" start; fi
echo "已安装 Hoopoe $version"
case ":$PATH:" in *":$bin:"*) echo "打开网页：hoopoe-core open";; *) echo "打开网页：$bin/hoopoe-core open"; echo "把 $bin 加进 PATH 后可以直接用 hoopoe-core";; esac
