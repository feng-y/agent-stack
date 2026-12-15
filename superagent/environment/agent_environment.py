#!/usr/bin/env python3
"""Explicit install and read-only doctor for native runtime environment assets."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile

VERSION = "0.1.1"
SCHEMA = 1
HERE = Path(__file__).resolve().parent
GUARD = "rm-root-guard.py"
CLI = "agent_environment.py"


def digest(body):
    return hashlib.sha256(body).hexdigest()


def read_file(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("unmanaged file: " + str(path))
    return path.read_bytes() if path.exists() else None


def object_from(body):
    data = json.loads(body) if body is not None else {}
    if not isinstance(data, dict):
        raise ValueError("expected JSON object")
    return data


def write_atomic(path, body, mode, previous):
    if read_file(path) != previous:
        raise ValueError("file changed during install: " + str(path))
    if previous == body:
        return
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        f.write(body)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.chmod(temp, mode)
        if read_file(path) != previous:
            raise ValueError("file changed during install: " + str(path))
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def json_bytes(obj):
    return (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode()


def paths(home, claude):
    return (home / ".local/share/superagent/environment",
            home / ".local/bin/superagent-environment",
            claude / "hooks" / GUARD, claude / "settings.json")


def registration(settings, guard):
    expected = "python3 -I " + shlex.quote(str(guard))
    groups = settings.get("hooks", {}).get("PreToolUse", [])
    found = []
    for group in groups:
        for hook in group.get("hooks", []):
            cmd = hook.get("command", "")
            if GUARD in cmd:
                found.append((group.get("matcher"), hook.get("type"), cmd))
    return expected, found


def doctor(claude, home):
    data, executable, guard, settings_path = paths(home, claude)
    checks = {}
    expected = digest((HERE / GUARD).read_bytes())
    try:
        manifest = object_from(read_file(data / "manifest.json"))
        assets_ok = manifest.get("component") == "superagent-environment" and manifest.get("schema") == SCHEMA and manifest.get("version") == VERSION
        for name in (GUARD, CLI):
            installed = read_file(data / name)
            source = (HERE / name).read_bytes()
            assets_ok = bool(assets_ok and installed is not None
                             and digest(installed) == digest(source)
                             and manifest.get("files", {}).get(name) == digest(installed))
        checks["component"] = {"ok": bool(assets_ok and executable.is_symlink()
                                            and executable.resolve() == (data / CLI).resolve()
                                            and os.access(executable, os.X_OK)),
                               "path": str(data)}
        body = read_file(guard)
        actual = digest(body) if body is not None else None
        checks["hook"] = {"ok": actual == expected, "expected_sha256": expected,
                          "actual_sha256": actual, "path": str(guard)}
        settings = object_from(read_file(claude / "settings.json"))
        cmd, found = registration(settings, guard)
        checks["registration"] = {
            "ok": found == [("Bash", "command", cmd)] and not settings.get("disableAllHooks"),
            "path": str(claude / "settings.json")}
    except (OSError, ValueError, TypeError, AttributeError) as e:
        checks["config"] = {"ok": False, "reason": type(e).__name__}
    return {"schema": SCHEMA, "version": VERSION, "runtime": "claude-code",
            "ok": bool(checks) and all(c["ok"] for c in checks.values()), "checks": checks}


def preflight(home, claude, adopt_sha256):
    data, executable, hook, settings_path = paths(home, claude)
    if data.is_symlink() or (data.exists() and not data.is_dir()):
        raise ValueError("unmanaged environment directory: " + str(data))
    payload = {name: (HERE / name).read_bytes() for name in (GUARD, CLI)}
    manifest_path = data / "manifest.json"
    old_manifest_body = read_file(manifest_path)
    old = object_from(old_manifest_body)
    if old and (old.get("component") != "superagent-environment" or old.get("schema") != SCHEMA):
        raise ValueError("unmanaged environment manifest")
    old_hashes = old.get("files", {})
    previous = {}
    for name, body in payload.items():
        current = read_file(data / name)
        previous[name] = current
        if current is not None and digest(current) not in (digest(body), old_hashes.get(name)):
            raise ValueError("local/foreign environment asset: " + name)
    if executable.is_symlink():
        if executable.resolve() != (data / CLI).resolve():
            raise ValueError("foreign executable: " + str(executable))
    elif executable.exists():
        raise ValueError("foreign executable: " + str(executable))

    hook_before = read_file(hook)
    old_hash = digest(hook_before) if hook_before is not None else None
    if hook_before is not None and old_hash not in (digest(payload[GUARD]), old_hashes.get(GUARD)):
        if not adopt_sha256 or adopt_sha256 != old_hash:
            raise ValueError("unmanaged native hook; explicit --adopt-sha256 required after review")
    settings_before = read_file(settings_path)
    settings = object_from(settings_before)
    command, existing = registration(settings, hook)
    if settings.get("disableAllHooks"):
        raise ValueError("native hooks disabled by existing policy; not changing it")
    if existing and existing != [("Bash", "command", command)]:
        raise ValueError("conflicting native hook registration; not replacing it")
    if not existing:
        settings.setdefault("hooks", {}).setdefault("PreToolUse", []).append(
            {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]})

    writes = []
    adopted = old_hash if hook_before is not None and hook_before != payload[GUARD] else None
    if adopted:
        backup = data / "backups" / (old_hash + ".py")
        current = read_file(backup)
        if current is not None and current != hook_before:
            raise ValueError("backup digest collision")
        writes.append((backup, hook_before, 0o600, current))
    writes += [(data / name, body, 0o755 if name == CLI else 0o644, previous[name]) for name, body in payload.items()]
    writes.append((hook, payload[GUARD], 0o644, hook_before))
    if not existing:
        writes.append((settings_path, json_bytes(settings), 0o600, settings_before))
    manifest = {"component": "superagent-environment", "schema": SCHEMA, "version": VERSION,
                "files": {name: digest(body) for name, body in payload.items()}}
    return writes, executable, data, (manifest_path, json_bytes(manifest), 0o600, old_manifest_body), adopted


class Refused(ValueError):
    pass


def install(home, claude, adopt_sha256=None):
    try:
        writes, executable, data, manifest, adopted = preflight(home, claude, adopt_sha256)
    except (OSError, ValueError, TypeError, AttributeError) as e:
        raise Refused(str(e) if type(e) is ValueError else type(e).__name__) from e
    for write in writes:
        write_atomic(*write)
    executable.parent.mkdir(parents=True, exist_ok=True)
    if not executable.is_symlink():
        executable.symlink_to(data / CLI)
    write_atomic(*manifest)
    result = doctor(claude, home)
    result["executable"] = str(executable)
    result["adopted_sha256"] = adopted
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    for name in ("install", "doctor"):
        sub = subs.add_parser(name)
        sub.add_argument("--runtime", default="claude-code", choices=["claude-code"])
        sub.add_argument("--home", type=Path)
        sub.add_argument("--claude-dir", type=Path)
        if name == "install":
            sub.add_argument("--adopt-sha256")
    args = parser.parse_args()
    home = (args.home or Path.home()).expanduser().resolve()
    config = args.claude_dir
    if config is None:
        config = Path(os.environ.get("CLAUDE_CONFIG_DIR", str(home / ".claude"))) if args.home is None else home / ".claude"
    config = config.expanduser().resolve()
    try:
        result = doctor(config, home) if args.command == "doctor" else install(home, config, args.adopt_sha256)
    except (OSError, ValueError, TypeError, AttributeError) as e:
        # Installer errors contain only local paths / owned rule diagnostics.
        # Do not emit the contents of unrelated native runtime configuration.
        result = {"schema": SCHEMA, "runtime": "claude-code", "version": VERSION,
                  "ok": False, "reason": str(e) if isinstance(e, ValueError) else type(e).__name__}
        if isinstance(e, Refused):
            result["refused"] = "preflight"
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

