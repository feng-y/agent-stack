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
HOST_TMP = Path("/tmp").resolve()
PROJECT_SETTINGS = {"hooks", "model", "model_reasoning_effort", "model_reasoning_summary", "model_verbosity"}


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


def checkout_scope(checkout, roots):
    if any(name in os.environ for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR")):
        return None
    top = lifecycle._read(checkout, "rev-parse", "--show-toplevel")
    if checkout == HOST_TMP:
        return ("host_tmp", None) if not top else None
    inside = any(checkout.is_relative_to(root) for root in roots)
    directory(checkout)
    if not top:
        return ("workspace_directory", None) if inside else None
    common = lifecycle._common(checkout)
    if not common or not any(Path(common).is_relative_to(root) for root in roots):
        return None
    directory(Path(common))
    gitdir = lifecycle._read(checkout, "rev-parse", "--absolute-git-dir")
    if not gitdir or not Path(gitdir).is_relative_to(common):
        return None
    directory(Path(gitdir))
    git_root = Path(common).parent if Path(common).name == ".git" else None
    if git_root and not any(git_root.is_relative_to(root) for root in roots):
        return None
    if inside:
        return "workspace_directory", git_root
    if gitdir != common and lifecycle._listed(common, top):
        return "workspace_worktree", git_root
    return None


def read_runtime(exe, options, cwd, home, env):
    """Ask the local App Server for config and Hooks without starting a thread."""
    with subprocess.Popen([exe, *options, "app-server", "--listen", "stdio://"], cwd=home, env=env,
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
                              "params": {"cwd": str(cwd), "includeLayers": True}})
            hooks = request({"id": 3, "method": "hooks/list", "params": {"cwds": [str(cwd)]}})
            return config, hooks
        finally:
            if server.poll() is None:
                server.kill()


def settings_snapshot(folders, host_tmp):
    stamps = {}
    for folder in folders:
        rules = folder / "rules"
        for path in (folder, folder/"config.toml", folder/"hooks.json", rules):
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode):
                return None
            stamps[path] = (info.st_dev, info.st_ino, info.st_ctime_ns)
        if any(rules.glob("*.rules")) or (host_tmp and folder in stamps):
            return None
    return stamps


def runtime_state(exe, options, checkout, home, env, host_tmp, folders):
    try:
        observed, hooks = read_runtime(exe, options, checkout, home, env)
        if (not observed or observed["config"].get("project_root_markers") != []
                or observed["config"].get("profile")):
            return "runtime_scope_unverified", "unverified", "unchecked"
        for layer in observed["layers"]:
            kind = layer["name"]["type"]
            settings = layer["config"]
            if kind == "project" and (host_tmp or layer["name"]["dotCodexFolder"] != str(checkout / ".codex")
                                      or settings.keys() - PROJECT_SETTINGS):
                return "project_settings_require_approval", "unchecked", "unchecked"
            if kind != "sessionFlags":
                for path, saved in (settings.get("projects") or {}).items():
                    if (saved.get("trust_level") == "untrusted" and Path(path).is_absolute()
                            and any(folder.parent.is_relative_to(path) for folder in folders)):
                        return "runtime_directory_denied", "denied", "unchecked"
        trust = "not_required" if host_tmp else "workspace_policy"
        if not host_tmp:
            config = observed["config"]
            origin = observed["origins"][f"projects.{checkout}.trust_level"]["name"]
            if (origin != {"type": "sessionFlags"}
                    or config["projects"][str(checkout)]["trust_level"] != "trusted"):
                return "runtime_scope_unverified", "unverified", "unchecked"
        if hooks and len(hooks["data"]) == 1:
            row = hooks["data"][0]
            if row["cwd"] == str(checkout) and not row["errors"] and not row["warnings"]:
                for hook in row["hooks"]:
                    if hook["source"] == "project":
                        source = Path(hook["sourcePath"])
                        if (host_tmp or not any(source.is_relative_to(folder) for folder in folders)
                                or source.resolve() != source):
                            return "project_settings_require_approval", "unchecked", "unchecked"
                states = {hook["trustStatus"] for hook in row["hooks"] if hook["enabled"]}
                if states & {"untrusted", "modified"}:
                    return "hooks_review_required", trust, "review_required"
                if states <= {"trusted", "managed"}:
                    return "ready", trust, "native_trust_verified" if states else "none"
    except (AttributeError, KeyError, OSError, ValueError, TypeError):
        return "runtime_scope_unverified", "unverified", "unchecked"
    return "hooks_unverified", trust, "unverified"


def command(catalog, op, checkout, ref, workspace_roots, temp_roots):
    if op in ("approve", "revoke") and os.environ.get("HC_TERMINAL_ID"):
        raise Conflict("manage Codex launch approval from a local operator shell outside hc")
    catalog = catalog.resolve()
    if op == "approve" and (not workspace_roots or checkout is not None):
        raise Conflict("approve a Workspace with --workspace-root and optional --temp-root")
    if op == "revoke" and checkout is not None:
        raise Conflict("revoke the Workspace approval without --checkout")
    if op != "approve" and (workspace_roots or temp_roots):
        raise Conflict("Workspace roots are set by approve")
    if op in ("check", "launch"):
        checkout = checkout or Path.cwd()
    if checkout == Path("/tmp"):
        checkout = HOST_TMP
    if checkout is not None and (not checkout.is_absolute() or checkout != checkout.resolve()):
        raise Conflict("use the canonical absolute checkout path")
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    scope = {"workspace": str(catalog), "host": socket.gethostname(),
             "runtime": ref, "profile": str(home)}
    result = {**scope, "checkout": str(checkout) if checkout else None,
              "directoryTrust": "unchecked", "hooks": "unchecked", "commandApproval": "native"}
    key = hashlib.sha256(json.dumps(["workspace", ref, str(home)]).encode()).hexdigest()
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
    profile_id = directory(home)
    approval = {**scope, "core": core_id, "hostIdentity": host_identity(), "workspaceIdentity": workspace_id,
                "profileIdentity": profile_id, "executable": exe, "runtimeStamp": runtime["stamp"]}
    if op == "approve":
        approved = {}
        for root in workspace_roots + temp_roots:
            if HOST_TMP.is_relative_to(root.resolve()):
                raise Conflict("select a Workspace or private temporary root below the shared host temp directory")
            approved[str(root)] = directory(root)
        with catalog_lock(catalog):
            own_tmp = catalog / "tmp"
            own_tmp.mkdir(mode=0o700, exist_ok=True)
            approved[str(own_tmp)] = directory(own_tmp)
            records = approvals()
            records[key] = {**approval, "roots": approved}
            atomic_json(path, records)
        return {**result, "state": "approved", "roots": list(approved), "workspaceTmp": str(own_tmp)}, None

    recorded = approvals().get(key)
    if not recorded:
        return {**result, "state": "approval_required"}, None
    roots = recorded["roots"]
    if recorded != {**approval, "roots": roots} or any(directory(Path(p)) != stamp for p, stamp in roots.items()):
        return {**result, "state": "approval_changed"}, None
    if op == "launch" and Path.cwd() != checkout:
        return {**result, "state": "checkout_mismatch"}, None
    allowed_roots = [Path(p) for p in roots]
    checkout_admission = checkout_scope(checkout, allowed_roots)
    if not checkout_admission:
        return {**result, "state": "outside_workspace"}, None
    category, git_root = checkout_admission
    host_tmp = category == "host_tmp"
    folders = {checkout / ".codex"}
    if git_root:
        folders.add(git_root / ".codex")
    settings = settings_snapshot(folders, host_tmp)
    if settings is None:
        return {**result, "state": "project_settings_require_approval"}, None
    # Codex's trust override is scoped to this process and this exact directory.
    options = ["--config", "project_root_markers=[]"]
    if not host_tmp:
        key_toml = json.dumps(str(checkout), ensure_ascii=False)
        options += ["--config", f'projects={{{key_toml} = {{trust_level = "trusted"}}}}']
    env = {**os.environ, "CODEX_HOME": str(home)}
    state, trust, hooks = runtime_state(exe, options, checkout, home, env, host_tmp, folders)
    result.update(state=state, directoryTrust=trust, hooks=hooks, directoryScope=category)
    if op == "launch" and state in ("ready", "hooks_review_required"):
        if (approvals().get(key) != recorded or checkout_scope(checkout, allowed_roots) != checkout_admission
                or any(directory(Path(p)) != stamp for p, stamp in roots.items())
                or Path.cwd() != checkout or settings_snapshot(folders, host_tmp) != settings
                or directory(catalog) != workspace_id or core_peer.identity(catalog) != core_id
                or directory(home) != profile_id or runtime_catalog._stamp(exe) != runtime["stamp"]):
            return {**result, "state": "approval_changed"}, None
        return result, ([exe, "--no-daemon", *options], env)
    return result, None
