"""What this Core's own machine already has, so settings offer it instead of asking for paths and ports. Read-only."""
import json
import os
from pathlib import Path
import re
import tempfile

from .channels import default_worktree_root, list_channels
from .development_bot import MAX_TEXT_BYTES, TOO_LONG
from .execution_choices import gateway, magpie_models
from .store import Conflict

PROJECTS = 40
NOTES = 2 * 1024 * 1024  # of all found Bots; a reply between machines holds 4 MB


def _recorded_directories():
    """Directories the user already opened in Claude Code or Codex. No disk scan."""
    try:
        projects = json.loads((Path.home() / ".claude.json").read_text()).get("projects")
        yield from projects if isinstance(projects, dict) else ()
    except (OSError, ValueError, AttributeError):
        pass
    codex = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
    try:
        # Python 3.10 has no tomllib; only the table names are needed.
        yield from re.findall(r'^\[projects\."([^"\\\n]+)"\]', (codex / "config.toml").read_text(), re.M)
    except (OSError, ValueError):
        pass


def _checkout(path):
    """The main checkout holding this directory. Linked worktrees have a .git file and are not projects."""
    for folder in (path, *path.parents):
        if (folder / ".git").exists():
            return folder if (folder / ".git").is_dir() else None
    return None


def _touched(repo):
    times = [0]
    for name in ("HEAD", "index", "logs/HEAD"):
        try:
            times.append((repo / ".git" / name).stat().st_mtime)
        except OSError:
            pass
    return max(times)


def projects(catalog):
    linked = list_channels(catalog)
    temporary = Path(tempfile.gettempdir()).resolve()
    repos = {}
    for value in _recorded_directories():
        try:
            path = Path(value).resolve()
            repo = _checkout(path) if Path(value).is_absolute() and path.is_dir() else None
            # Temporary clones and tool caches such as ~/.codex/… are not projects.
            if repo and not repo.is_relative_to(temporary) and not any(p.startswith(".") for p in repo.parts):
                repos[repo] = _touched(repo)
        except OSError:
            continue
    names = {c["name"] for c in linked}
    rows = []
    for repo in sorted(repos, key=repos.get, reverse=True):
        if any(c["repo"] == str(repo) for c in linked):
            continue
        name = next((n for n in map(_slug, (repo.name, repo.parent.name + "-" + repo.name)) if n and n not in names), None)
        if not name:
            continue
        names.add(name)
        rows.append({"name": name, "repo": str(repo), "worktreeRoot": str(default_worktree_root(catalog, name))})
        if len(rows) == PROJECTS:
            break
    return rows


def _slug(value):
    return re.sub(r"[^a-z0-9_-]+", "-", value.lower()).strip("-_")[:40]


def magpie(catalog):
    """An unconfigured gateway on Magpie's default port, verified by its own greeting."""
    if gateway(catalog):
        return None
    try:
        return {"port": 3425, "modelCount": len(magpie_models({"port": 3425, "keyFile": None}))}
    except Conflict:
        return None


def _text(path):
    """(text, problem): a file that is there but cannot be used is named, never left out in silence."""
    try:
        if path.is_symlink() or not path.is_file():
            return "", ""
        if path.stat().st_size > MAX_TEXT_BYTES:
            return "", path.name + "：" + TOO_LONG
        return path.read_text(encoding="utf-8").strip(), ""
    except (OSError, UnicodeError):
        return "", path.name + " 读不了"


def _notes(folder):
    try:
        return sorted(p for p in (folder / "memory").iterdir() if p.suffix == ".md" and not p.name.startswith("."))
    except OSError:
        return []


def bots():
    """Orca keeps each Bot in ~/.orca/bots/<folder>: its role in SOUL.md, its notes in MEMORY.md and memory/<topic>.md."""
    try:
        folders = sorted(p for p in (Path.home() / ".orca/bots").iterdir() if p.is_dir())[:32]
    except OSError:
        return []
    rows, left = [], NOTES
    for f in folders:
        (soul, a), (memory, b) = _text(f / "SOUL.md"), _text(f / "MEMORY.md")
        notes, problems = {}, [a, b]
        for path in _notes(f):
            text, why = _text(path)
            left -= len(text.encode())
            if left < 0:
                problems.append("memory 里的文件太多，没有全部读进来")
                break
            problems.append(why and "memory/" + why)
            if text:
                notes["memory/" + path.name] = text
        rows.append({"name": f.name, "soul": soul, "memory": memory, "notes": notes, "problem": "；".join(filter(None, problems))})
    return [row for row in rows if row["soul"] or row["memory"] or row["problem"]]


def discover(catalog):
    return {"projects": projects(catalog), "magpie": magpie(catalog), "bots": bots()}
