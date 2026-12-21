"""Operator-scoped prelaunch directory trust. Not a tool or Hook approval."""
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from subprocess import TimeoutExpired

from .deployment import atomic_json
from .store import Conflict, decode

def _private_dir(path):
    info = path.stat()
    return path.resolve() == path and info.st_uid == os.getuid() and not info.st_mode & 0o077


def _read(path, limit, *, private_parent=False):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        st = os.fstat(f.fileno())
        protected = private_parent and _private_dir(Path(path).parent)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                or st.st_mode & (0o022 if protected else 0o077)):
            raise Conflict("unsafe trust configuration")
        data = f.read(limit + 1)
        if len(data) > limit:
            raise Conflict("trust configuration is too large")
    value = json.loads(data)
    if not isinstance(value, dict):
        raise Conflict("invalid trust configuration")
    return value, (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)


def _claude_config():
    # Only the native default profile is known to be shared by this Core and
    # the Herdr child. Do not guess wrapper, custom auth, or legacy profiles.
    home = Path.home()
    if (os.environ.get("CLAUDE_CONFIG_DIR") or os.environ.get("CLAUDE_CODE_CUSTOM_OAUTH_URL")
            or os.path.lexists(home / ".claude" / ".config.json")):
        return None
    return home / ".claude.json"


def _codex_config():
    # Codex keeps project trust in the selected CODEX_HOME, not Claude's config.
    return Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "config.toml"


def _write_text_private(path, text):
    path = Path(path)
    if path.parent.resolve() != path.parent or not _private_dir(path.parent):
        return "unsupported-config"
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)
    return "granted"


def _write_codex(path, cwd):
    """Trust exactly one authorized worktree in Codex's TOML project table."""
    if not path or path.parent.resolve() != path.parent or not _private_dir(path.parent):
        return "unsupported-config"
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "r", encoding="utf-8") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise Conflict("unsafe Codex trust configuration")
            text = f.read(8 * 1024 * 1024 + 1)
    except FileNotFoundError:
        return "missing-config"
    if len(text) > 8 * 1024 * 1024:
        raise Conflict("Codex trust configuration is too large")
    escaped = json.dumps(str(Path(cwd).resolve()), ensure_ascii=False)
    header = "[projects." + escaped + "]"
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip() == header), None)
    if start is None:
        suffix = "\n" if text and not text.endswith("\n") else ""
        return _write_text_private(path, text + suffix + header + "\ntrust_level = \"trusted\"\n")
    end = next((i for i in range(start + 1, len(lines))
                if lines[i].lstrip().startswith("[") and not lines[i].lstrip().startswith("[[")), len(lines))
    body = lines[start + 1:end]
    for i, line in enumerate(body):
        if re.match(r"^\s*trust_level\s*=", line):
            if re.search(r"=\s*[\"\\']trusted[\"\\']\s*$", line):
                return "already-trusted"
            body[i] = 'trust_level = "trusted"'
            lines[start + 1:end] = body
            return _write_text_private(path, "\n".join(lines) + "\n")
    lines[end:end] = ['trust_level = "trusted"']
    return _write_text_private(path, "\n".join(lines) + "\n")


def _write_claude(path, cwd):
    if not path or path.parent.resolve() != path.parent:
        return "unsupported-config"
    lock = path.with_name(path.name + ".lock")   # Claude's literal config lock
    try:
        lock.mkdir(mode=0o700)
    except FileExistsError:
        return "config-busy"                    # never break another writer's lock
    try:
        try:
            data, stamp = _read(path, 8 * 1024 * 1024, private_parent=True)
        except FileNotFoundError:
            return "missing-config"
        projects = data.setdefault("projects", {})
        if not isinstance(projects, dict):
            raise Conflict("invalid Claude projects config")
        item = projects.setdefault(cwd, {})
        if not isinstance(item, dict):
            raise Conflict("invalid Claude folder entry")
        if item.get("hasTrustDialogAccepted") is True:
            return "already-trusted"
        st = path.lstat()
        if (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size) != stamp:
            return "config-changed"
        item["hasTrustDialogAccepted"] = True
        atomic_json(path, data)
        return "granted"
    finally:
        lock.rmdir()


def _pipeline_authority(s, admitted, owned):
    """A scoped launch already approved by the owner of this Pipeline."""
    from .handoff import meta
    from .pipeline import TEMPLATES
    binding = meta(s.root).get("pipeline") or {}
    todo = admitted["todo_id"]
    if (binding.get("id") not in TEMPLATES or binding.get("ownerTodoId") != todo
            or not {"launch", "worktree"}.issubset(s.todo(todo)["authority"])):
        return False
    launch = s.row("SELECT * FROM actions WHERE id=? AND todo_id=? AND kind='launch' AND state='unknown'",
                   (admitted["id"], todo))
    created = s.row("SELECT target FROM actions WHERE id=? AND todo_id=? AND kind='worktree' AND state='confirmed'",
                    (owned["action_id"], todo))
    return bool(launch and created and decode(launch["target"]) == admitted["target"]
                and decode(launch["intent"]) == admitted["intent"]
                and (decode(created["target"]) or {}).get("path") == owned["path"])


def _pinned_wrapper_config(s, runtime, argv):
    """Resolve the one literal config declared by this registered entry; never evaluate it."""
    from .runtime_catalog import select_exact
    pinned = select_exact(s.root, runtime)
    if not argv or argv[0] != pinned["argv"][0]:
        return None
    entry = Path(argv[0]).resolve()
    with os.fdopen(os.open(entry, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            return None
        body = f.read(32769)
    if len(body) > 32768 or not body.startswith(b"#!") or b"\x00" in body:
        return None
    sightings = [line.strip() for line in body.decode().splitlines()
                 if "CLAUDE_CONFIG_DIR" in line and not line.lstrip().startswith("#")]
    if not sightings:
        # A simple, pinned wrapper may use the ordinary native HOME.
        # Do not infer a profile from a shell alias, sourced script or eval.
        lines = [line.strip() for line in body.decode().splitlines()
                 if line.strip() and not line.lstrip().startswith("#")]
        if (lines and all(re.match(r"export (?:(?:ANTHROPIC_|CLAUDE_CODE_)[A-Z0-9_]+|IS_SANDBOX)=", line)
                          and not any(x in line for x in (";", "$(", "`", "&&", "||"))
                          for line in lines[:-1])
                and not any("CLAUDE_CODE_CUSTOM_OAUTH_URL" in line for line in lines[:-1])
                and re.fullmatch(r'exec (?:/[^\s"]+/)?claude(?: +[^;|&]*)?', lines[-1])):
            return _claude_config()
        return None
    if len(sightings) != 1:
        return None
    match = re.fullmatch(r'export CLAUDE_CONFIG_DIR="(\$HOME(?:/[A-Za-z0-9_.-]+)+|/[A-Za-z0-9_./-]+)"', sightings[0])
    if not match:
        return None
    value = match[1].replace("$HOME", str(Path.home()), 1)
    directory = Path(value)
    declared_root = s.root.parent.parent / ".runtime-entries"
    if not directory.is_relative_to(declared_root) or not _private_dir(directory):
        return None
    # This adapter recognizes only a single private config file for the entry.
    paths = [p for p in (directory/".claude.json",directory/".config.json") if os.path.lexists(p)]
    return paths[0] if len(paths) == 1 else None


def prepare(s, admitted):
    """Runs on the owning Core after launch admission and before native spawn."""
    from .handoff import catalog_lock
    from .lifecycle import checkout_facts, _listed
    target, runtime = admitted["target"], admitted["intent"].get("runtime") or {}
    todo, aid, cwd = admitted["todo_id"], admitted["id"], target.get("cwd")
    if (target.get("machine") or runtime.get("kind") not in {"claude-code", "codex"}
            or runtime.get("role") != "development"):
        return None
    catalog = s.root.parent
    result = None
    inherited = False
    try:
        with catalog_lock(catalog):
            owned = s.row("SELECT * FROM worktrees WHERE todo_id=? AND path=? AND state='owned'", (todo, cwd))
            if not owned:
                return None
            inherited = _pipeline_authority(s, admitted, owned)
            if not inherited:
                return None
            path = Path(cwd)
            # No shell-supplied path, aliases, external checkouts, or shared repo root.
            facts = checkout_facts(owned["repo"], path)
            if (path.resolve() != path or path.parent != s.root / "worktrees"
                    or not facts or facts["branch"] != owned["branch"]
                    or not _listed(owned["repo"], path)):
                result = "worktree-unverified"
            # Trust must not incidentally enable checkout-defined hooks or local MCP.
            elif any(os.path.lexists(path / rel) for rel in
                     (".claude/settings.json", ".claude/settings.local.json", ".mcp.json")):
                result = "repository-settings-need-review"
            else:
                if runtime.get("kind") == "codex" and runtime.get("source") == "native":
                    result = _write_codex(_codex_config(), cwd)
                else:
                    if runtime.get("source") == "native":
                        config = _claude_config()
                    elif inherited and runtime.get("source", "custom") == "custom":
                        config = _pinned_wrapper_config(s, runtime, admitted["intent"].get("argv"))
                    else:
                        config = None
                    result = _write_claude(config, cwd)
    except (Conflict, OSError, ValueError, TimeoutExpired):
        result = "configuration-unverified"
    s.event("folder-trust:" + aid, todo, "worker.folder_trust",
            {"action": aid, "worktree": cwd, "runtime": runtime.get("ref"), "outcome": result,
             "authority": "pipeline-launch"})
    return result
