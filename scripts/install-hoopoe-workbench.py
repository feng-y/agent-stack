#!/usr/bin/env python3
"""Install a checked Hoopoe bundle and atomically select a known local version."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

COMMIT = re.compile(r"[0-9a-f]{40}")
VERSION = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.]+)?")
DIGEST = re.compile(r"[0-9a-f]{64}")
MAX = 80 * 1024 * 1024


def sha(path):
    with path.open("rb") as stream:
        h = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1 << 18), b""):
            h.update(chunk)
        return h.hexdigest()


def unpack(archive, temp):
    files = set()
    total = 0
    with tarfile.open(archive, "r:gz") as reader:
        for m in reader:
            p = PurePosixPath(m.name)
            if m.isdir():
                continue  # files create their directories; archive never controls filesystem modes
            if not m.isfile() or p.is_absolute() or not p.parts or any(t in ("..", ".") for t in p.parts):
                raise ValueError("unsafe member in release")
            key = p.as_posix()
            total += m.size
            if key in files or total > MAX:
                raise ValueError("duplicate or oversized release")
            if key != "manifest.json" and p.parts[0] not in ("wheel", "core", "herdr-tools", "superagent-host"):
                raise ValueError("unexpected release member")
            files.add(key)
            dst = temp / key
            dst.parent.mkdir(parents=True, exist_ok=True)
            with dst.open("xb") as out, reader.extractfile(m) as inp:
                shutil.copyfileobj(inp, out)
    manifest = json.loads((temp/"manifest.json").read_text())
    fmt = manifest.get("format")
    if fmt not in (1, 2, 3) or not COMMIT.fullmatch(manifest.get("commit","")):
        raise ValueError("unrecognized release manifest")
    helper = {f for f in files if f.startswith("herdr-tools/")}
    if (fmt == 1 and helper) or (fmt >= 2 and "herdr-tools/dist/cli.js" not in helper):
        raise ValueError("release requires the matching native receipt helper inventory")
    host = {f for f in files if f.startswith("superagent-host/")}
    required = {"host.ts","chief.ts","chief.md","supervision.ts","bridge.ts","package.json",
                "node_modules/@superagent/core/package.json","node_modules/@superagent/core/dist/index.js"}
    if (fmt < 3 and host) or (fmt == 3 and not {"superagent-host/"+f for f in required} <= host):
        raise ValueError("release requires the matching SuperAgent host inventory")
    expected = manifest["files"]
    if not isinstance(expected,dict) or set(expected) != files - {"manifest.json"}:
        raise ValueError("release file inventory mismatch")
    for file, digest in expected.items():
        if not isinstance(digest,str) or sha(temp/file) != digest:
            raise ValueError("release file checksum mismatch")
    version = manifest.get("version")
    if version is not None and not (isinstance(version, str) and VERSION.fullmatch(version)):
        raise ValueError("unrecognized release version")
    return manifest["commit"], version


def stable_node(node):
    """Homebrew deletes the versioned directory on upgrade; its opt link follows the upgrade."""
    parts = node.parts
    if "Cellar" in parts and len(parts) > parts.index("Cellar") + 2:
        i = parts.index("Cellar")
        linked = Path(*parts[:i], "opt", parts[i + 1], *parts[i + 3:])
        if linked.exists() and linked.resolve() == node:
            return linked
    return node


def activate(home, commit):
    if not COMMIT.fullmatch(commit):
        raise ValueError("activate requires a full installed commit")
    dest = home/"releases"/commit
    if dest.is_symlink() or not dest.is_dir() or (dest/"release-id").read_text().strip() != commit:
        raise ValueError("not an installed release")
    if not all((dest/"bin"/x).is_file() for x in ("hoopoe-core","hoopoe-cli")):
        raise ValueError("installation incomplete")
    active=home/"current"
    if active.exists() and not active.is_symlink():
        raise ValueError("current is not a managed symlink")
    with tempfile.TemporaryDirectory(prefix=".switch-", dir=home) as d:
        pending=Path(d)/"current"
        pending.symlink_to(Path("releases")/commit,target_is_directory=True)
        os.replace(pending,active)
    return active


def install_python(dest, wheel):
    """Hoopoe ships one dependency-free pure Python wheel, already verified by unpack."""
    # Python 3.10 can report a copied venv executable as its own _base_executable.
    base = Path(sys.executable)
    if sys.prefix != sys.base_prefix:
        base = Path(sys.base_prefix)/"bin"/f"python{sys.version_info.major}.{sys.version_info.minor}"
    subprocess.run([base, "-I", "-m", "venv", "--without-pip", "--symlinks", dest/"venv"], check=True)
    py = dest/"venv/bin/python"
    if py.resolve(strict=True).is_relative_to(dest.parent.resolve()):
        raise ValueError("Python must be independent of Hoopoe releases")
    site = Path(subprocess.check_output([py, "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
                                        text=True).strip())
    if not site.resolve().is_relative_to((dest/"venv").resolve()):
        raise ValueError("unexpected Python installation path")
    with zipfile.ZipFile(wheel) as reader:
        if not wheel.name.endswith("-py3-none-any.whl") or sum(m.file_size for m in reader.infolist()) > MAX:
            raise ValueError("unsupported Hoopoe wheel")
        for m in reader.infolist():
            p = PurePosixPath(m.filename)
            if not p.parts or ".." in p.parts or not (p.parts[0] == "chief_time" or
                    re.fullmatch(r"chief_time-[\w.]+\.dist-info", p.parts[0])):
                raise ValueError("unexpected wheel member")
            if m.is_dir():
                continue
            target = site / p
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as out, reader.open(m) as src:
                shutil.copyfileobj(src, out)
            if (m.external_attr >> 16) & 0o111:
                target.chmod(0o700)
    for name, entry in (("hoopoe-cli", "main"), ("chief-time", "legacy_main")):
        script = py.parent / name
        command = f"from chief_time.cli import {entry}; raise SystemExit({entry}())"
        script.write_text("#!/bin/sh\nexec " + shlex.join([str(py), "-I", "-c", command]) + ' "$@"\n')
        script.chmod(0o700)
    return py


def check_helper(helper):
    capabilities=json.loads(subprocess.check_output([helper,"version"],text=True))
    if capabilities.get("ok") is not True or "interaction-receipt" not in capabilities.get("result", {}).get("commands", []):
        raise ValueError("packaged helper does not support native receipt readback")


def install(home, archive, digest, node):
    if not DIGEST.fullmatch(digest) or sha(archive) != digest:
        raise ValueError("archive checksum mismatch")
    node=stable_node(Path(shutil.which(node) or node).expanduser().resolve(strict=True))
    version=subprocess.check_output([node,"--version"],text=True).strip().removeprefix("v").split(".")
    major,minor=int(version[0]),int(version[1])
    if not (major==22 and minor>=18 or major>=24):
        raise ValueError("Node 22.18 or later 22.x, or 24 and later, required")
    releases=home/"releases"
    releases.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".verify-",dir=home) as d:
        prepared=Path(d)
        commit,version_name=unpack(archive,prepared)
        dest=releases/commit
        dest.mkdir(mode=0o700)  # never replace a running installation
        try:
            wheel, = (prepared/"wheel").glob("*.whl")
            py = install_python(dest, wheel)
            (prepared/"core").rename(dest/"core")
            bin_dir=dest/"bin";bin_dir.mkdir()
            cli,core=bin_dir/"hoopoe-cli",bin_dir/"hoopoe-core"
            version = 'if [ "$#" -eq 1 ] && [ "$1" = --version ]; then printf "%s\\n" ' + shlex.quote(commit) + '; exit 0; fi\n'
            native = ""
            def ours(key, path):
                # A person's own value stays. One that another release of this installation left, as an update does, must not.
                return ('case "${'+key+':-}" in ""|'+shlex.quote(str(releases))+'/*) export '+key+'='+shlex.quote(str(path))+';; esac\n')
            if (prepared/"herdr-tools").exists():
                (prepared/"herdr-tools").rename(dest/"herdr-tools")
                helper=bin_dir/"hoopoe-herdr-tools"
                helper.write_text("#!/bin/sh\nexec "+shlex.join([str(node),str(dest/"herdr-tools/dist/cli.js")])+' "$@"\n')
                helper.chmod(0o700)
                native=ours("CHIEF_HERDR_TOOLS",helper)
            if (prepared/"superagent-host").exists():
                host = dest/"superagent-host"
                (prepared/"superagent-host").rename(host)
                for key, path in (("CHIEF_SUPERAGENT_FOLLOWUP",host/"supervision.ts"),
                                  ("CHIEF_SUPERAGENT_HOST",host/"host.ts"),("CHIEF_SUPERAGENT_NODE",node)):
                    native += ours(key,path)
                program = host/"node_modules/@feng-y/bot/dist/cli.js"
                if program.is_file():
                    bot = bin_dir/"agent-stack-bot"
                    bot.write_text("#!/bin/sh\nexec "+shlex.join([str(node),"--disable-warning=ExperimentalWarning",str(program)])+' "$@"\n')
                    bot.chmod(0o700)
                    for key, path in (("HOOPOE_APPS_HOST",host/"apps.ts"),("HOOPOE_BOT_CLI",bot)):
                        native += ours(key,path)
            cli.write_text("#!/bin/sh\n" + version + native + "exec "+shlex.join([str(py),"-I","-m","chief_time"])+' "$@"\n')
            core.write_text("#!/bin/sh\n" + version + "export HOOPOE_LOCAL_CLI="+shlex.quote(str(cli))+"\n"
                            'if [ "${1:-}" = peer ]; then export HOOPOE_CORE_HELPER=' + shlex.quote(str(core)) + '; fi\n'
                            'if [ "${1:-}" = serve ]; then shift; export HOOPOE_CORE_HELPER=' + shlex.quote(str(core)) +
                            '; exec "$HOOPOE_LOCAL_CLI" serve "$@"; fi\n'
                            'if [ "$#" -eq 0 ]; then "$0" status || true; echo; fi\n'
                            'case "${1:-}" in status|start|stop|restart|enable|disable|logs|discover|update) export HOOPOE_CORE_HELPER=' + shlex.quote(str(core)) +
                            '; exec "$HOOPOE_LOCAL_CLI" service "$@";; esac\n'
                            'if [ "${1:-}" = open ]; then shift; exec "$HOOPOE_LOCAL_CLI" open-web "$@"; fi\nexec ' +
                            shlex.join([str(node), str(dest/"core/dist/peer-cli.js")])+' "$@"\n')
            for p in (cli,core):
                p.chmod(0o700)
            # Publish release-id only after all independent probes have finished successfully.
            with ThreadPoolExecutor(max_workers=6) as pool:
                checks = []
                if (bin_dir/"hoopoe-herdr-tools").is_file():
                    checks.append(pool.submit(check_helper, bin_dir/"hoopoe-herdr-tools"))
                if (dest/"superagent-host").is_dir():
                    checks.append(pool.submit(subprocess.run, [node,str(host/"supervision.ts")],input="[]",text=True,check=True))
                if (bin_dir/"agent-stack-bot").is_file():
                    checks.append(pool.submit(subprocess.run, [bin_dir/"agent-stack-bot",prepared/"bot-state","doctor"],check=True,stdout=subprocess.DEVNULL))
                checks.append(pool.submit(subprocess.run, [cli,"--help"],check=True,stdout=subprocess.DEVNULL))
                checks.append(pool.submit(subprocess.run, [core,"list"],check=True,stdout=subprocess.DEVNULL,
                                          env={**os.environ,"HOOPOE_PEERS":str(prepared/"empty-peers.json")}))
                checks.append(pool.submit(subprocess.run, [py,"-I","-c","from chief_time.web_api import DIST; assert (DIST/'index.html').is_file()"],check=True))
                for check in checks:
                    check.result()
            if version_name:
                (dest/"release-version").write_text(version_name+"\n")
            (dest/"release-id").write_text(commit+"\n")
        except BaseException:
            shutil.rmtree(dest)
            raise
    return dest,commit


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--home",type=Path,default=Path.home()/".local/share/hoopoe-workbench")
    sub=p.add_subparsers(dest="command",required=True)
    i=sub.add_parser("install");i.add_argument("archive",type=Path);i.add_argument("--sha256",required=True);i.add_argument("--node",default="node")
    a=sub.add_parser("activate");a.add_argument("commit")
    b=p.parse_args()
    os.umask(0o077)
    home=b.home.expanduser().resolve()
    home.mkdir(mode=0o700,parents=True,exist_ok=True)
    if b.command=="install":
        dest,commit=install(home,b.archive,b.sha256,b.node)
        print(json.dumps({"commit":commit,"prefix":str(dest),"activated":False}))
    else:
        current=activate(home,b.commit)
        print(json.dumps({"commit":b.commit,"current":str(current)}))

if __name__=="__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(str(exc),file=sys.stderr)
        sys.exit(1)
