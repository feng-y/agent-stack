#!/usr/bin/env python3
"""Private Hoopoe handoff snapshots; stdlib only, independent of Agent runtime."""
import argparse
import datetime as dt
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import sqlite3
import subprocess
import sys
import tarfile
import tempfile

TZ = dt.timezone(dt.timedelta(hours=8))
ARCHIVE = "hoopoe-handoff.tar.gz"
CHECKSUM = "SHA256SUMS"
DAY_DIR = re.compile(r"(\d{4}-\d{2}-\d{2})(?:-[a-f0-9]{7,40})?")
LIMIT = 32 * 1024 * 1024
EXPANDED_LIMIT = 64 * 1024 * 1024
FILES = {
    "skills/chief-time/docs/learning-context.md": "sources/learning-context.md",
    "herdr-tools/README.md": "sources/herdr-tools-README.md",
    "herdr-tools/validation/flockbook-parity.md": "sources/herdr-flockbook-parity.md",
}
MODELS = ("ChiefPermission", "ChiefPolicy", "ChiefEnvironment", "ChiefArtifact", "ChiefRecovery")


def today():
    return dt.datetime.now(TZ).date()


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def private_root(path):
    p = Path(path).expanduser().absolute()
    p.mkdir(mode=0o700, parents=True, exist_ok=True)
    if p.resolve() != p or not p.is_dir() or p.stat().st_uid != os.getuid() or p.stat().st_mode & 0o077:
        raise ValueError("backup root must be an owned, private, canonical directory")
    return p


def atomic_file(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".write-", delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def safe_name(name):
    p = PurePosixPath(name)
    return bool(name and not p.is_absolute() and ".." not in p.parts
                and str(p) == name and name != ".")


def verify(data, day=None, digest=None):
    if len(data) > LIMIT or (digest is not None and sha(data) != digest):
        raise ValueError("archive length or checksum mismatch")
    result = {}
    total = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        for member in t:
            total += member.size
            if (len(result) >= 500 or total > EXPANDED_LIMIT or not member.isfile()
                    or not safe_name(member.name) or member.name in result):
                raise ValueError("unsafe or oversized archive member")
            result[member.name] = t.extractfile(member).read()
    manifest = json.loads(result["manifest.json"])
    if day is not None and manifest.get("day") != day:
        raise ValueError("snapshot day mismatch")
    expected = manifest["files"]
    if set(expected) != set(result) - {"manifest.json"}:
        raise ValueError("manifest member mismatch")
    for name, meta in expected.items():
        if len(result[name]) != meta["bytes"] or sha(result[name]) != meta["sha256"]:
            raise ValueError("manifest checksum mismatch: " + name)
    return result


def pack(files, day, extra):
    if "manifest.json" in files or any(not safe_name(n) for n in files):
        raise ValueError("invalid snapshot member name")
    manifest = dict(extra, schema=1, day=day, files={
        n: {"bytes": len(b), "sha256": sha(b)} for n, b in sorted(files.items())
    })
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as t:
        for name, body in sorted(dict(files, **{"manifest.json": json_bytes(manifest)}).items()):
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(body), 0o600
            t.addfile(info, io.BytesIO(body))
    data = output.getvalue()
    verify(data, day)
    return data


def load_dir(p, day=None):
    if p.is_symlink() or not p.is_dir() or p.stat().st_mode & 0o077:
        raise ValueError("not a private snapshot directory")
    if {x.name for x in p.iterdir()} != {ARCHIVE, CHECKSUM}:
        raise ValueError("unexpected snapshot directory contents")
    for name in (ARCHIVE, CHECKSUM):
        f = p / name
        if f.is_symlink() or not f.is_file() or f.stat().st_mode & 0o077:
            raise ValueError("not a private regular snapshot file")
    check = (p / CHECKSUM).read_text()
    match = re.fullmatch(r"([a-f0-9]{64})  " + re.escape(ARCHIVE) + r"\n", check)
    if not match or (p / ARCHIVE).stat().st_size > LIMIT:
        raise ValueError("invalid checksum file or oversized archive")
    data = (p / ARCHIVE).read_bytes()
    verify(data, day, match[1])
    return data


def publish(root, day, data, digest=None):
    if dt.date.fromisoformat(day).isoformat() != day:
        raise ValueError("invalid snapshot day")
    verify(data, day, digest)
    dest = root / day
    if dest.exists() or dest.is_symlink():
        existing = load_dir(dest, day)
        if sha(existing) != sha(data):
            raise ValueError("different snapshot already exists for " + day)
        return dest
    with tempfile.TemporaryDirectory(dir=root, prefix=".stage-") as staging:
        stage = Path(staging) / day
        stage.mkdir(mode=0o700)
        atomic_file(stage / ARCHIVE, data)
        atomic_file(stage / CHECKSUM, (sha(data) + "  " + ARCHIVE + "\n").encode())
        load_dir(stage, day)
        os.rename(stage, dest)
    return dest


def prune(root, current):
    cutoff = current - dt.timedelta(days=6)
    removed, skipped = [], []
    for p in sorted(root.iterdir()):
        match = DAY_DIR.fullmatch(p.name)
        if not match:
            continue
        try:
            date = dt.date.fromisoformat(match[1])
        except ValueError:
            continue
        if date >= cutoff:
            continue
        try:
            # Legacy handoff directories use date-commit; daily ones pin day.
            load_dir(p, None if p.name != match[1] else match[1])
            for name in (ARCHIVE, CHECKSUM):
                (p / name).unlink()
            p.rmdir()
            removed.append(p.name)
        except (OSError, ValueError, KeyError, tarfile.TarError) as e:
            skipped.append({"name": p.name, "reason": type(e).__name__})
    return {"removed": removed, "skipped": skipped}


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], timeout=30,
                                   stderr=subprocess.DEVNULL)


def snapshot(cfg, day):
    profile = Path(cfg["profile"])
    db = profile / "chief.db"
    if not db.is_file():
        raise ValueError("configured Profile database missing")
    with sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=10) as c:
        c.row_factory = sqlite3.Row
        c.execute("BEGIN")
        notes = [dict(x) for x in c.execute(
            "SELECT id,kind,scope,body,source,updated,active FROM memory "
            "WHERE active=1 ORDER BY kind,id")]
        todos = [dict(x) for x in c.execute(
            "SELECT id,goal,acceptance,priority,status,revision,next_action,"
            "project,spec_ref,updated FROM todos ORDER BY id")]
    repo = Path(cfg["repo"])
    main = git(repo, "rev-parse", "refs/remotes/origin/main").decode().strip()
    ref = cfg["integration_ref"]
    try:
        head = git(repo, "rev-parse", "--verify", ref).decode().strip()
    except subprocess.CalledProcessError:
        ref, head = "refs/remotes/origin/main", main
    dirty = None
    integration = Path(cfg["integration"])
    if integration.is_dir():
        try:
            if git(integration, "rev-parse", "HEAD").decode().strip() == head:
                dirty = bool(git(integration, "status", "--porcelain"))
        except (subprocess.SubprocessError, OSError):
            pass
    stamp = dt.datetime.now(dt.timezone.utc).isoformat()
    missing_sources = []
    files = {
        "README.md": (
            "# Private Hoopoe backup\n\n"
            "The handoff baseline is historical. Check repository-snapshot.json, "
            "tasks/todos.json and committed source documents for current state. "
            "Memory is guidance, not an executable grant. Restore only into a "
            "new review directory. No complete DB, credentials, raw conversation "
            "or uncommitted source are included.\n").encode(),
        "IMPLEMENTATION-HANDOFF.md": Path(cfg["handoff"]).read_bytes(),
        "memory/notes.json": json_bytes({"schema": 1, "profile": profile.name,
            "authority": "none", "exported_at": stamp, "notes": notes}),
        "tasks/todos.json": json_bytes({"schema": 1, "profile": profile.name,
            "authority": "none", "exported_at": stamp, "todos": todos}),
    }
    refs = {}
    for path, dest in FILES.items():
        files[dest] = git(repo, "show", main + ":" + path)
        refs[dest] = {"commit": main, "path": path}
    path = "skills/chief-time/docs/superagent-management-integration.md"
    dest = "sources/superagent-management-integration.md"
    try:
        files[dest] = git(repo, "show", head + ":" + path)
        refs[dest] = {"commit": head, "path": path}
    except subprocess.CalledProcessError:
        missing_sources.append(path)
    for path in git(repo, "ls-tree", "-r", "--name-only", head,
                    "evals/chief-time/model").decode().splitlines():
        name = Path(path).name
        if name.startswith(MODELS) and Path(name).suffix in (".cfg", ".tla"):
            dest = "sources/formal/" + name
            files[dest] = git(repo, "show", head + ":" + path)
            refs[dest] = {"commit": head, "path": path}
    files["sources/source-refs.json"] = json_bytes(refs)
    files["repository-snapshot.json"] = json_bytes({"schema": 1, "main": main,
        "integration_head": head, "integration_ref": ref,
        "working_tree_dirty": dirty, "uncommitted_code_included": False,
        "exported_at": stamp, "main_ref": "locally observed origin/main",
        "missing_optional_sources": missing_sources})
    return pack(files, day, {"created_at": stamp, "main": main,
        "integration_head": head, "private": True, "memory_records": len(notes),
        "todo_records": len(todos)})


def send(target, day, data):
    remote = shlex.join(["/usr/bin/python3", target["receiver"], "receive",
                        "--root", target["root"], "--day", day, "--sha", sha(data)])
    p = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                        "-o", "ConnectTimeout=8", "-o", "ServerAliveInterval=15",
                        "-o", "ServerAliveCountMax=2", target["ssh"], remote],
                       input=data, capture_output=True, timeout=120)
    if p.returncode != 0:
        raise RuntimeError("ssh exit " + str(p.returncode) + ": " +
                           p.stderr.decode(errors="replace").strip()[-300:])
    result = json.loads(p.stdout)
    if result.get("sha256") != sha(data) or result.get("day") != day or result.get("status") != "PASS":
        raise ValueError("remote receipt mismatch")
    return result


def read_status(root):
    p = root / "status.json"
    return json.loads(p.read_text()) if p.exists() else {}


def run(cfg, scheduled):
    now = dt.datetime.now(TZ)
    root = private_root(cfg["root"])
    if scheduled and now.hour < 3:
        return 0
    day = now.date().isoformat()
    with (root / ".backup.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        old = read_status(root)
        status = {"day": day, "updated_at": now.isoformat(), "targets": {}}
        try:
            dest = root / day
            data = load_dir(dest, day) if dest.exists() else snapshot(cfg, day)
            publish(root, day, data)
            status["local"] = {"status": "PASS", "sha256": sha(data), "bytes": len(data)}
        except Exception as e:
            status["local"] = {"status": "FAIL", "error": str(e)[:500]}
            atomic_file(root / "status.json", json_bytes(status))
            print(json.dumps(status, ensure_ascii=False))
            return 1
        for name, target in cfg["targets"].items():
            previous = old.get("targets", {}).get(name, {})
            if old.get("day") == day and previous.get("status") == "PASS" and previous.get("sha256") == sha(data):
                status["targets"][name] = previous
                continue
            try:
                status["targets"][name] = send(target, day, data)
            except Exception as e:
                status["targets"][name] = {"status": "FAIL", "error": str(e)[:500],
                    "last_success": (previous.get("day") if previous.get("status") == "PASS"
                                     else previous.get("last_success"))}
        good = sum(x["status"] == "PASS" for x in status["targets"].values())
        if good:
            status["retention"] = prune(root, now.date())
        status["status"] = "PASS" if good == len(cfg["targets"]) and good else "DEGRADED"
        atomic_file(root / "status.json", json_bytes(status))
        print(json.dumps(status, ensure_ascii=False))
        return 0 if status["status"] == "PASS" else 1


def receive(args):
    root = private_root(args.root)
    day = dt.date.fromisoformat(args.day)
    if day.isoformat() != args.day or day != today():
        raise ValueError("receiver accepts only today's snapshot (UTC+8)")
    if not re.fullmatch(r"[a-f0-9]{64}", args.sha):
        raise ValueError("invalid SHA-256")
    data = sys.stdin.buffer.read(LIMIT + 1)
    with (root / ".backup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        publish(root, args.day, data, args.sha)
        result = {"status": "PASS", "day": args.day, "sha256": sha(data),
                  "bytes": len(data), "retention": prune(root, day)}
        atomic_file(root / "status.json", json_bytes(result))
    print(json.dumps(result))


def restore(archive, output):
    archive = Path(archive)
    if not archive.is_file() or archive.stat().st_size > LIMIT:
        raise ValueError("archive missing or too large")
    files = verify(archive.read_bytes())
    output = Path(output).absolute()
    if output.exists() or output.is_symlink():
        raise ValueError("restore destination already exists")
    parent = output.parent
    if parent.resolve() != parent or not parent.is_dir():
        raise ValueError("restore parent must be canonical and exist")
    with tempfile.TemporaryDirectory(dir=parent, prefix=".restore-") as tmp:
        stage = Path(tmp) / "review"
        stage.mkdir(mode=0o700)
        for name, body in files.items():
            p = stage / name
            p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            atomic_file(p, body)
        os.rename(stage, output)
    print(json.dumps({"status": "PASS", "files": len(files), "review_dir": str(output)}))


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run")
    r.add_argument("--config", required=True)
    r.add_argument("--scheduled", action="store_true")
    s = sub.add_parser("status")
    s.add_argument("--root", required=True)
    a = sub.add_parser("receive")
    a.add_argument("--root", required=True)
    a.add_argument("--day", required=True)
    a.add_argument("--sha", required=True)
    v = sub.add_parser("restore")
    v.add_argument("archive")
    v.add_argument("--output", required=True)
    args = p.parse_args()
    try:
        if args.command == "run":
            return run(json.loads(Path(args.config).read_text()), args.scheduled)
        if args.command == "receive":
            receive(args)
        elif args.command == "status":
            print(json.dumps(read_status(private_root(args.root)), ensure_ascii=False, indent=2))
        else:
            restore(args.archive, args.output)
        return 0
    except Exception as e:
        print(type(e).__name__ + ": " + str(e)[:500], file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
