"""Local admission for a direct hc launch using the default Codex Profile."""
import hashlib
import json
import os
from pathlib import Path
import plistlib
import select
import socket
import stat
import subprocess
import sys
import time

from . import core_peer, lifecycle, runtime_catalog
from .deployment import atomic_json
from .folder_trust import _read
from .handoff import catalog_lock
from .store import Conflict

MAX_RESPONSE = 4 * 1024 * 1024


def directory(path):
    info = path.stat()
    if (path.resolve() != path or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid() or info.st_mode & 0o022):
        raise Conflict("use a canonical owner-controlled directory")
    return [info.st_dev, info.st_ino]


def host_identity():
    if sys.platform == "darwin":
        probe = subprocess.run(["/usr/sbin/ioreg", "-a", "-rd1", "-c", "IOPlatformExpertDevice"],
                               capture_output=True, timeout=3)
        items = plistlib.loads(probe.stdout) if probe.returncode == 0 else []
        identity = items[0].get("IOPlatformUUID") if items else None
    else:
        identity = Path("/etc/machine-id").read_text().strip()
    if not identity:
        raise Conflict("local host identity is unavailable")
    return hashlib.sha256(identity.encode()).hexdigest()


def checkout_scope(checkout):
    if any(name in os.environ for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR")):
        return "checkout_unverified", {}
    if lifecycle._read(checkout, "rev-parse", "--show-toplevel") != str(checkout):
        return "checkout_unverified", {}
    gitdir = checkout / ".git"
    common = lifecycle._common(checkout)
    if not common:
        return "checkout_unverified", {}
    if common != str(gitdir):
        return "git_scope_expanded", {"gitCommonDir": common}
    return None, {"checkoutIdentity": directory(checkout), "gitIdentity": directory(gitdir)}


def read_runtime(exe, cwd, home, env):
    """Ask the local App Server for config and Hooks without starting a thread."""
    with subprocess.Popen([exe, "app-server", "--listen", "stdio://"], cwd=cwd, env=env,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as server:
        try:
            deadline = time.monotonic() + 8
            pending = b""
            received = 0

            def request(message):
                nonlocal pending, received
                server.stdin.write(json.dumps(message).encode() + b"\n")
                server.stdin.flush()
                if "id" not in message:
                    return None
                while time.monotonic() < deadline:
                    line, sep, rest = pending.partition(b"\n")
                    if sep:
                        pending = rest
                        reply = json.loads(line)
                        if reply.get("id") == message["id"]:
                            return reply.get("result")
                        continue
                    if not select.select([server.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
                        break
                    chunk = os.read(server.stdout.fileno(), 65536)
                    received += len(chunk)
                    if not chunk or received > MAX_RESPONSE:
                        break
                    pending += chunk
                return None

            init = request({"id": 1, "method": "initialize", "params": {
                "clientInfo": {"name": "hoopoe_codex_admission", "version": "1"},
                "capabilities": {"experimentalApi": True}}})
            if not init or init.get("codexHome") != str(home):
                return None, None
            request({"method": "initialized"})
            config = request({"id": 2, "method": "config/read",
                              "params": {"cwd": str(cwd), "includeLayers": False}})
            hooks = request({"id": 3, "method": "hooks/list", "params": {"cwds": [str(cwd)]}})
            return config, hooks
        finally:
            if server.poll() is None:
                server.kill()


def runtime_state(exe, checkout, home, env):
    try:
        observed, hooks = read_runtime(exe, checkout, home, env)
        if (not observed or observed["config"].get("project_root_markers") != [".git"]
                or observed["config"].get("profile")):
            return "runtime_scope_unverified", "unverified", "unchecked"
        config = observed["config"]
        if (config.get("projects") or {}).get(str(checkout), {}).get("trust_level") != "trusted":
            return "directory_trust_required", "confirmation_required", "unchecked"
        origin = observed["origins"][f"projects.{checkout}.trust_level"]["name"]
        config_file = home / "config.toml"
        info = config_file.lstat()
        if (origin != {"type": "user", "file": str(config_file), "profile": None}
                or not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022):
            return "runtime_scope_unverified", "unverified", "unchecked"
        if hooks and len(hooks["data"]) == 1:
            row = hooks["data"][0]
            if row["cwd"] == str(checkout) and not row["errors"] and not row["warnings"]:
                states = {hook["trustStatus"] for hook in row["hooks"] if hook["enabled"]}
                if states & {"untrusted", "modified"}:
                    return "hooks_review_required", "trusted", "review_required"
                if states <= {"trusted", "managed"}:
                    return "ready", "trusted", "native_trust_verified" if states else "none"
    except (AttributeError, KeyError, OSError, ValueError, TypeError):
        return "runtime_scope_unverified", "unverified", "unchecked"
    return "hooks_unverified", "trusted", "unverified"


def command(catalog, op, checkout, ref):
    if op in ("approve", "revoke") and os.environ.get("HC_TERMINAL_ID"):
        raise Conflict("manage Codex launch approval from a local operator shell outside hc")
    catalog = catalog.resolve()
    if not checkout.is_absolute() or checkout != checkout.resolve():
        raise Conflict("use the canonical absolute checkout path")
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    scope = {"workspace": str(catalog), "checkout": str(checkout), "host": socket.gethostname(),
             "runtime": ref, "profile": str(home)}
    result = {**scope, "directoryTrust": "unchecked", "hooks": "unchecked", "commandApproval": "native"}
    key = hashlib.sha256(json.dumps([str(checkout), ref, str(home)]).encode()).hexdigest()
    path = catalog / ".codex-admissions.json"

    def approvals():
        try:
            return _read(path, MAX_RESPONSE)[0]
        except FileNotFoundError:
            return {}

    workspace_id = directory(catalog)
    if op == "revoke":
        with catalog_lock(catalog):
            records = approvals()
            if records.pop(key, None) is not None:
                atomic_json(path, records)
        return {**result, "state": "revoked"}, None

    core_id = core_peer.identity(catalog)
    runtime = runtime_catalog._load(catalog / runtime_catalog.CATALOG_FILE).get(ref)
    # shortcut: App Server cannot read a named Profile, allow it once the Runtime exposes that scope.
    if (not runtime or runtime["machine"] != core_id or runtime["kind"] != "codex"
            or runtime.get("source") not in (None, "custom", "native")
            or runtime["argv"][1:] != ["--no-daemon"]
            or runtime_catalog.public(runtime)["entryStatus"] != "entry-verified"):
        return {**result, "state": "runtime_unsupported"}, None
    exe = str(Path(runtime["argv"][0]).resolve())
    with open(exe, "rb") as binary:
        if binary.read(2) == b"#!":
            return {**result, "state": "runtime_unsupported"}, None
    state, facts = checkout_scope(checkout)
    if state:
        return {**result, **facts, "state": state}, None
    if home.is_relative_to(checkout) or catalog.is_relative_to(checkout):
        return {**result, "state": "runtime_scope_unverified"}, None
    profile_id = directory(home)
    approval = {**scope, **facts, "core": core_id, "hostIdentity": host_identity(), "workspaceIdentity": workspace_id,
                "profileIdentity": profile_id, "executable": exe, "runtimeStamp": runtime["stamp"]}
    if op == "approve":
        with catalog_lock(catalog):
            records = approvals()
            records[key] = approval
            atomic_json(path, records)
        return {**result, "state": "approved"}, None

    recorded = approvals().get(key)
    if recorded != approval:
        return {**result, "state": "approval_changed" if recorded else "approval_required"}, None
    if op == "launch" and Path.cwd() != checkout:
        return {**result, "state": "checkout_mismatch"}, None
    env = {**os.environ, "CODEX_HOME": str(home)}
    state, trust, hooks = runtime_state(exe, checkout, home, env)
    result.update(state=state, directoryTrust=trust, hooks=hooks)
    if op == "launch" and state in ("ready", "hooks_review_required"):
        if (approvals().get(key) != approval or checkout_scope(checkout) != (None, facts)
                or directory(catalog) != workspace_id or core_peer.identity(catalog) != core_id
                or directory(home) != profile_id or runtime_catalog._stamp(exe) != runtime["stamp"]):
            return {**result, "state": "approval_changed"}, None
        return result, ([exe, "--no-daemon"], env)
    return result, None
