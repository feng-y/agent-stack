#!/usr/bin/env bash
# publish-hoopoe-files.sh VERSION OUTPUT_DIR: build the files one GitHub Release offers, from the current commit.
set -euo pipefail
[[ $# = 2 && "$1" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.]+)?$ ]] || { echo "usage: $0 v0.2.0 OUTPUT_DIR (must not exist)" >&2; exit 2; }
root="$(cd "$(dirname "$0")/.." && pwd -P)"
mkdir "$2"
dest="$(cd "$2" && pwd -P)"
HOOPOE_VERSION="$1" bash "$root/scripts/build-hoopoe-workbench.sh" "$dest"
commit="$(git -C "$root" rev-parse HEAD)"
built="hoopoe-workbench-${commit:0:12}.tar.gz"
# A fixed name lets releases/latest/download/ always point at the newest one; release.json carries the digests.
mv "$dest/$built" "$dest/hoopoe-workbench.tar.gz"
rm "$dest/$built.sha256"
cp "$root/scripts/install.sh" "$dest/"
"${PYTHON:-python3}" - "$dest" "$1" "$commit" <<'PY'
import hashlib, json, pathlib, sys
dest = pathlib.Path(sys.argv[1])
names = ("hoopoe-workbench.tar.gz", "install-hoopoe-workbench.py", "install.sh")
(dest / "release.json").write_text(json.dumps({"version": sys.argv[2], "commit": sys.argv[3],
    "files": {n: hashlib.sha256((dest / n).read_bytes()).hexdigest() for n in names}}, indent=1) + "\n")
PY
