"""Operator-scoped prelaunch directory trust. Not a tool or Hook approval."""
import json
import os
from pathlib import Path
import re
import stat
from subprocess import TimeoutExpired

from .deployment import atomic_json
from .store import Conflict

POLICY = "folder-trust-policy.json"
REF = re.compile(r"[a-z][a-z0-9_-]{0,39}@[0-9a-f]{16}\Z")


def _read(path, limit):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise Conflict("unsafe trust configuration")
        data = f.read(limit + 1)
        if len(data) > limit:
            raise Conflict("trust configuration is too large")
    value = json.loads(data)
    if not isinstance(value, dict):
        raise Conflict("invalid trust configuration")
    return value, (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)


def _policy(catalog):
    from .core_peer import identity
    owner = identity(catalog)
    try:
        result, _ = _read(catalog / POLICY, 65536)
    except FileNotFoundError:
        return {"machine": owner, "rules": []}
    rules = result.get("rules")
    if result.get("machine") != owner or not isinstance(rules, list) or len(rules) > 128:
        raise Conflict("invalid folder trust policy for this Core")
    for rule in rules:
        if (not isinstance(rule, dict) or not {"repo", "runtime", "git"}.issubset(rule) or set(rule) - {"repo", "runtime", "git", "config"}
                or any(not isinstance(v, str) for v in rule.values())
                or not Path(rule["repo"]).is_absolute() or not REF.fullmatch(rule["runtime"])
                or not Path(rule["git"]).is_absolute()
                or ("config" in rule and not Path(rule["config"]).is_absolute())):
            raise Conflict("invalid folder trust rule")
    return result


def policy(catalog, mode, repo=None, runtime=None, config=None):
    from .handoff import catalog_lock
    from .lifecycle import _common, _read as git_read
    from .runtime_catalog import list_runtimes
    catalog = Path(catalog)
    with catalog_lock(catalog):
        current = _policy(catalog)
        if mode == "show":
            return current
        if mode not in ("allow", "revoke") or not repo or not Path(repo).is_absolute() or not REF.fullmatch(runtime or ""):
            raise Conflict("specify an absolute repository and an exact Runtime ref")
        canonical = str(Path(repo).resolve())
        rules = [x for x in current["rules"] if (x["repo"], x["runtime"]) != (canonical, runtime)]
        if mode == "allow":
            agent = next((r for r in list_runtimes(catalog) if r["ref"] == runtime), {})
            if (agent.get("kind"), agent.get("entryStatus")) != ("claude-code", "entry-verified"):
                raise Conflict("prelaunch trust requires an exact verified Claude Code Runtime")
            if not config and agent.get("source") != "native":
                raise Conflict("a Claude Code wrapper needs its explicitly selected native config file")
            if config:
                path = Path(config)
                if (not path.is_absolute() or path.name not in (".claude.json", ".config.json")
                        or path.resolve() != path or path.is_relative_to(canonical)
                        or path.is_relative_to(catalog.resolve())):
                    raise Conflict("select the wrapper's private Claude config outside the workspace and checkout")
                _read(path, 8 * 1024 * 1024)
                config = str(path)
            common = _common(canonical)
            if not common or git_read(canonical, "rev-parse", "--show-toplevel") != canonical:
                raise Conflict("folder trust requires the repository root")
            if len(rules) >= 128:
                raise Conflict("folder trust rule limit reached")
            rules.append({"repo": canonical, "runtime": runtime, "git": common,
                          **({"config": config} if config else {})})
        current["rules"] = rules
        atomic_json(catalog / POLICY, current)
        return current


def _claude_config():
    # Only the native default profile is known to be shared by this Core and
    # the Herdr child. Do not guess wrapper, custom auth, or legacy profiles.
    home = Path.home()
    if (os.environ.get("CLAUDE_CONFIG_DIR") or os.environ.get("CLAUDE_CODE_CUSTOM_OAUTH_URL")
            or os.path.lexists(home / ".claude" / ".config.json")):
        return None
    return home / ".claude.json"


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
            data, stamp = _read(path, 8 * 1024 * 1024)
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


def prepare(s, admitted):
    """Runs on the owning Core after launch admission and before native spawn."""
    from .handoff import catalog_lock
    from .lifecycle import checkout_facts, _common, _listed
    target, runtime = admitted["target"], admitted["intent"].get("runtime") or {}
    todo, aid, cwd = admitted["todo_id"], admitted["id"], target.get("cwd")
    if (target.get("machine") or runtime.get("kind") != "claude-code"
            or runtime.get("role") != "development"):
        return None
    catalog = s.root.parent
    result = None
    try:
        with catalog_lock(catalog):
            owned = s.row("SELECT * FROM worktrees WHERE todo_id=? AND path=? AND state='owned'", (todo, cwd))
            if not owned:
                return None
            rule = next((r for r in _policy(catalog)["rules"]
                         if (r["repo"], r["runtime"]) == (owned["repo"], runtime.get("ref"))), None)
            if rule is None:
                return None
            path = Path(cwd)
            # No shell-supplied path, aliases, external checkouts, or shared repo root.
            facts = checkout_facts(owned["repo"], path)
            if (path.resolve() != path or path.parent != s.root / "worktrees"
                    or not facts or facts["branch"] != owned["branch"]
                    or not _listed(owned["repo"], path) or _common(path) != rule["git"]):
                result = "worktree-unverified"
            # Trust must not incidentally enable checkout-defined hooks or local MCP.
            elif any(os.path.lexists(path / rel) for rel in
                     (".claude/settings.json", ".claude/settings.local.json", ".mcp.json")):
                result = "repository-settings-need-review"
            else:
                config = Path(rule["config"]) if rule.get("config") else (
                    _claude_config() if runtime.get("source") == "native" else None)
                result = _write_claude(config, cwd)
    except (Conflict, OSError, ValueError, TimeoutExpired):
        result = "configuration-unverified"
    s.event("folder-trust:" + aid, todo, "worker.folder_trust",
            {"action": aid, "worktree": cwd, "runtime": runtime.get("ref"), "outcome": result})
    return result
