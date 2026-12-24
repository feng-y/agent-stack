"""Channels: repo directories an operator linked on this Core. A Task records its Channel at admission."""
import json
from pathlib import Path
import re

from .store import Conflict

FILE = ".channels.json"
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}\Z")
LIMIT = 64


def list_channels(catalog):
    try:
        value = json.loads((Path(catalog) / FILE).read_text())
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise Conflict("Channel registry unreadable") from exc
    if not isinstance(value, list):
        raise Conflict("Channel registry unreadable")
    return value


def find(catalog, name):
    return next((c for c in list_channels(catalog) if c["name"] == name), None)


def _directory(value, field):
    if not isinstance(value, str) or not value or not Path(value).is_absolute():
        raise ValueError(field + " must be an absolute path")
    path = Path(value)
    if not path.is_dir():
        raise ValueError(field + " must be an existing directory on this Core")
    return str(path.resolve())


def default_worktree_root(catalog, name):
    return Path(catalog).resolve().parent / "worktrees" / name


def link(catalog, name, repo, worktree_root, expected=None):
    """Record an existing Git top level. The only directory it creates is Hoopoe's own default worktree root."""
    from .deployment import atomic_json
    from .handoff import catalog_lock
    from .lifecycle import _read
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError("Channel name must use lowercase letters, digits, - or _")
    repo = _directory(repo, "repo")
    if _read(repo, "rev-parse", "--show-toplevel") != repo:
        raise ValueError("repo must be the top level of a Git checkout")
    if worktree_root == str(default_worktree_root(catalog, name)):
        Path(worktree_root).mkdir(mode=0o700, parents=True, exist_ok=True)
    worktree_root = _directory(worktree_root, "worktreeRoot")
    if worktree_root == repo:
        raise ValueError("worktreeRoot must differ from the source repo")
    entry = {"name": name, "repo": repo, "worktreeRoot": worktree_root}
    with catalog_lock(Path(catalog)):
        current = list_channels(catalog)
        if entry in current:
            return entry
        existing = next((c for c in current if c["name"] == name), None)
        if expected is not None and existing != expected:
            raise Conflict("Channel binding changed; read it again")
        if expected is None and existing:
            raise Conflict("Channel " + name + " already links another directory")
        if any(c["repo"] == repo and c["name"] != name for c in current):
            raise Conflict("this repo is already linked as another Channel")
        if existing is None and len(current) >= LIMIT:
            raise Conflict("Channel registry is full")
        atomic_json(Path(catalog) / FILE, [entry if c["name"] == name else c for c in current]
                    if existing else [*current, entry])
    return entry


def unlink(catalog, name, repo):
    """Forget the link. The directories stay, and so do the Tasks: each keeps the Channel it was created with."""
    from .deployment import atomic_json
    from .handoff import catalog_lock
    with catalog_lock(Path(catalog)):
        current = list_channels(catalog)
        found = next((c for c in current if c["name"] == name), None)
        if not found or found["repo"] != repo:
            raise Conflict("这个项目已经改过或移除，请刷新")
        atomic_json(Path(catalog) / FILE, [c for c in current if c is not found])
    return {"removed": name}
