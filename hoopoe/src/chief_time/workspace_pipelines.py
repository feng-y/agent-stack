"""Core-owned, immutable published revisions for artifact-backed delivery."""
import json
from pathlib import Path
import re

from .store import Conflict

FILE = ".workspace-pipelines.json"
SLUG = r"[a-z][a-z0-9-]{0,31}"
IDENT = re.compile(r"workspace-(" + SLUG + r")@([1-9][0-9]{0,2})")
MAX_TEMPLATES = 12
MAX_VERSIONS = 12


def _is_text(value, limit):
    return (isinstance(value, str) and value == value.strip()
            and 0 < len(value) <= limit and all(c.isprintable() for c in value))


def valid(definition):
    """No executable expressions, commands, authority, or credentials fields."""
    if (not isinstance(definition, dict) or set(definition) != {"name", "stages"}
            or not _is_text(definition["name"], 100)):
        return False
    stages = definition["stages"]
    if not isinstance(stages, list) or not 1 <= len(stages) <= 8:
        return False
    keys = set()
    for stage in stages:
        if (not isinstance(stage, dict) or set(stage) != {"id", "title", "acceptance"}
                or not isinstance(stage["id"], str) or not re.fullmatch(SLUG, stage["id"])
                or stage["id"] in keys or not _is_text(stage["title"], 100)
                or not _is_text(stage["acceptance"], 320)):
            return False
        keys.add(stage["id"])
    return True


def valid_binding(binding):
    return (isinstance(binding, dict) and set(binding) == {"id", "ownerTodoId", "name", "stages"}
            and isinstance(binding["id"], str) and IDENT.fullmatch(binding["id"]) is not None
            and valid({k: binding[k] for k in ("name", "stages")}))


def _read(catalog):
    try:
        raw = json.loads((Path(catalog) / FILE).read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise Conflict("Workspace Pipeline catalogue unreadable") from exc
    if not isinstance(raw, dict) or len(raw) > MAX_TEMPLATES:
        raise Conflict("Workspace Pipeline catalogue invalid")
    for slug, row in raw.items():
        if (re.fullmatch(SLUG, slug) is None or not isinstance(row, dict)
                or set(row) != {"revision", "draft", "versions"}
                or type(row["revision"]) is not int or row["revision"] < 1
                or (row["draft"] is not None and not valid(row["draft"]))
                or not isinstance(row["versions"], list) or len(row["versions"]) > MAX_VERSIONS
                or any(not isinstance(v, dict) or set(v) != {"retired", "definition"}
                       or type(v["retired"]) is not bool or not valid(v["definition"]) for v in row["versions"])):
            raise Conflict("Workspace Pipeline catalogue invalid")
    return raw


def _ident(slug, ordinal):
    return f"workspace-{slug}@{ordinal}"


def _entry(slug, row):
    return {"slug": slug, "revision": row["revision"], "draft": row["draft"],
            "versions": [{"id": _ident(slug, i), "state": "retired" if v["retired"] else "published",
                          **v["definition"]} for i, v in enumerate(row["versions"], 1)]}


def rows(catalog):
    return [_entry(slug, row) for slug, row in sorted(_read(catalog).items())]


def choices(catalog):
    return [{k: v[k] for k in ("id", "name", "stages")} for row in rows(catalog)
            for v in row["versions"] if v["state"] == "published"]


def get(catalog, ident):
    match = IDENT.fullmatch(ident) if isinstance(ident, str) else None
    if match is None:
        return None
    slug, ordinal = match[1], int(match[2])
    row = _read(catalog).get(slug)
    if row and ordinal <= len(row["versions"]):
        version = row["versions"][ordinal - 1]
        if not version["retired"]:
            return {"id": ident, **version["definition"]}
    return None


def update(catalog, body):
    from . import pipeline
    from .deployment import atomic_json
    from .handoff import catalog_lock

    if not isinstance(body, dict):
        raise ValueError("invalid Pipeline template request")
    base = {"action", "slug", "expect"}
    action, slug, expected = (body.get(k) for k in ("action", "slug", "expect"))
    extra = {"draft": {"definition"}, "publish": set(), "retire": {"version"}}
    if (not isinstance(action, str) or action not in extra or set(body) != base | extra[action]
            or not isinstance(slug, str) or re.fullmatch(SLUG, slug) is None
            or type(expected) is not int or expected < 0):
        raise ValueError("invalid Pipeline template request")
    if action == "draft" and not valid(body["definition"]):
        raise ValueError("use 1–8 unique artifact-backed stages with title and acceptance criteria")
    if action == "retire" and (type(body["version"]) is not int or body["version"] < 1):
        raise ValueError("invalid Pipeline version")
    with catalog_lock(catalog):
        data = _read(catalog)
        if slug not in data and (action != "draft" or len(data) >= MAX_TEMPLATES):
            raise Conflict("Workspace Pipeline unavailable or catalogue full")
        row = data.setdefault(slug, {"revision": 0, "draft": None, "versions": []})
        if row["revision"] != expected:
            raise Conflict("Workspace Pipeline changed; reload before retrying")
        if action == "draft":
            row["draft"] = body["definition"]
        elif action == "publish":
            if row["draft"] is None or len(row["versions"]) >= MAX_VERSIONS:
                raise Conflict("no Pipeline draft or version history full")
            row["versions"].append({"definition": row["draft"], "retired": False})
            row["draft"] = None
        else:
            number = body["version"]
            if number > len(row["versions"]) or row["versions"][number - 1]["retired"]:
                raise Conflict("Pipeline version is not published")
            if pipeline.default_for(catalog) == _ident(slug, number):
                raise Conflict("change the Workspace default Pipeline before retiring it")
            row["versions"][number - 1]["retired"] = True
        row["revision"] += 1
        atomic_json(Path(catalog) / FILE, data)
        return _entry(slug, row)
