#!/usr/bin/env bash
# Builds the same standalone bundle for both machines. Rook and Team Bot are independent.
set -euo pipefail
umask 077
[[ $# = 1 ]] || { echo "usage: $0 OUTPUT_DIR (Node 22/npm and Python packaging tools required)" >&2; exit 2; }
root="$(cd "$(dirname "$0")/.." && pwd -P)"
dest="$(mkdir -p "$1" && cd "$1" && pwd -P)"
python="${PYTHON:-python3}"
cd "$root"
[[ -z "$(git status --porcelain)" ]] || { echo "refusing to package an uncommitted tree" >&2; exit 1; }
node -e 'const [m,n]=process.versions.node.split(".").map(Number);if(m!==22||n<20)process.exit(1);'
commit="$(git rev-parse HEAD)"
build="$(mktemp -d /tmp/hoopoe-workbench-build-XXXXXX)"
trap 'rm -rf -- "$build"' EXIT
mkdir -p "$build/bundle/wheel" "$build/bundle/core" "$build/bundle/herdr-tools" "$build/source"
(cd hoopoe/web && npm run typecheck && npm run build)
(cd hoopoe/core && npm run build -- --outDir "$build/bundle/core/dist")
# Keep native receipt replay available even when an older system helper is installed.
(cd herdr-tools && npm run build -- --outDir "$build/bundle/herdr-tools/dist")
cp herdr-tools/package.json "$build/bundle/herdr-tools/"
host="$build/bundle/superagent-host"
component="$host/node_modules/@superagent/core"
mkdir -p "$component"
(cd superagent && npm run build -- --outDir "$component/dist")
cp superagent/package.json "$component/"
# Workflow and the Bot behind its Chat run on the same SuperAgent as the host.
(cd superagent && npm run build)
for part in workflow bot; do
  mkdir -p "$host/node_modules/@feng-y/$part"
  (cd "$part" && npm run build -- --outDir "$host/node_modules/@feng-y/$part/dist")
  cp "$part/package.json" "$host/node_modules/@feng-y/$part/"
done
cp hoopoe/superagent-host/{package.json,apps.ts,host.ts,chief.ts,chief.md,supervision.ts,receipts.ts,bridge.ts} "$host/"
# The Python follow-up loop must fail the build if the bundled SuperAgent host cannot import its actual core.
(cd "$host" && node --disable-warning=ExperimentalWarning --input-type=module -e "await import('./host.ts')")
# Install only committed sources and the just-built Web bundle. Old setuptools build/
# trees can otherwise reinsert a previous version's hashed assets into a new wheel.
git archive "$commit" hoopoe | tar -x -C "$build/source"
git show "$commit:superagent/environment/worker_check.py" > "$build/source/hoopoe/src/chief_time/worker_check.py"
cp -R hoopoe/src/chief_time/web_dist "$build/source/hoopoe/src/chief_time/"
"$python" -m pip wheel --no-index --no-build-isolation --no-deps --wheel-dir "$build/bundle/wheel" "$build/source/hoopoe"
cp hoopoe/core/package.json "$build/bundle/core/"
"$python" - "$build/bundle" "$commit" "${HOOPOE_VERSION:-}" <<'PY'
import configparser, hashlib, json, sys, zipfile
from email.parser import BytesHeaderParser
from pathlib import Path
bundle=Path(sys.argv[1]); wheel,=list((bundle/"wheel").glob("*.whl"))
with zipfile.ZipFile(wheel) as z:
    # The standalone installer needs no pip while this is a pure, dependency-free CLI.
    info, = [name[:-len("METADATA")] for name in z.namelist() if name.endswith(".dist-info/METADATA")]
    metadata = BytesHeaderParser().parsebytes(z.read(info+"METADATA"))
    entries = configparser.ConfigParser()
    entries.read_string(z.read(info+"entry_points.txt").decode())
    if (not wheel.name.endswith("-py3-none-any.whl") or "Requires-Dist" in metadata or
            dict(entries["console_scripts"]) != {"chief-time":"chief_time.cli:legacy_main","hoopoe-cli":"chief_time.cli:main"}):
        raise SystemExit("update the standalone installer for the new wheel contract")
    required={"chief_time/worker_check.py","chief_time/web_dist/index.html","chief_time/web_dist/.vite/manifest.json",
              "chief_time/core_peer.py","chief_time/pipeline.py"}
    if not required.issubset(z.namelist()):
        raise SystemExit("wheel missing Web/Pipeline/Core sources")
    entries=json.loads(z.read("chief_time/web_dist/.vite/manifest.json"))
    assets={"chief_time/web_dist/assets/"+item for item in ("hoopoe-pwa.svg","hoopoe-sw.js","hoopoe.webmanifest")}
    for entry in entries.values():
        for item in [entry["file"],*entry.get("css",[])]:
            assets.add("chief_time/web_dist/"+item)
            if "chief_time/web_dist/"+item not in z.namelist():
                raise SystemExit("missing Web build asset: "+item)
    if assets != {item for item in z.namelist() if item.startswith("chief_time/web_dist/assets/")}:
        raise SystemExit("unexpected stale Web asset")
if not (bundle/"core/dist/peer-cli.js").is_file():
    raise SystemExit("missing Core binary")
if not (bundle/"herdr-tools/dist/cli.js").is_file():
    raise SystemExit("missing native receipt helper")
files={p.relative_to(bundle).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(bundle.rglob("*")) if p.is_file()}
(bundle/"manifest.json").write_text(json.dumps({"format":3,"commit":sys.argv[2],"files":files,**({"version":sys.argv[3]} if sys.argv[3] else {})},sort_keys=True)+"\n")
PY
base="hoopoe-workbench-${commit:0:12}.tar.gz"
tar -C "$build/bundle" -czf "$dest/$base" manifest.json wheel core herdr-tools superagent-host
cp scripts/install-hoopoe-workbench.py "$dest/install-hoopoe-workbench.py"
(cd "$dest" && shasum -a 256 "$base" install-hoopoe-workbench.py > "$base.sha256")
printf 'COMMIT=%s\nRELEASE=%s\n' "$commit" "$dest/$base"
