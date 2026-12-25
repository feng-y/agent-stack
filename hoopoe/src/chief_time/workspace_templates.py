"""Private catalogue shared by Workspace asset families with immutable revisions."""
import json
from pathlib import Path
import re

from .store import Conflict

SLUG = r"[a-z][a-z0-9-]{0,31}"
MAX_CATALOGUE_BYTES = 32 * 1024 * 1024  # every version stays, so this has to hold many of the longest ones


def _read(catalog, file, valid):
    try:
        with (Path(catalog) / file).open("rb") as source:
            raw = json.loads(source.read(3 * MAX_CATALOGUE_BYTES + 1))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise Conflict("Workspace template catalogue unreadable") from exc
    if not isinstance(raw, dict) or len(json.dumps(raw).encode()) > MAX_CATALOGUE_BYTES:
        raise Conflict("Workspace template catalogue invalid")
    for slug, row in raw.items():
        if (re.fullmatch(SLUG, slug) is None or not isinstance(row, dict)
                or set(row) != {"revision", "draft", "versions"}
                or type(row["revision"]) is not int or row["revision"] < 1
                or (row["draft"] is not None and not valid(row["draft"]))
                or not isinstance(row["versions"], list)
                or any(not isinstance(v, dict) or set(v) != {"retired", "definition"}
                       or type(v["retired"]) is not bool or not valid(v["definition"]) for v in row["versions"])):
            raise Conflict("Workspace template catalogue invalid")
    return raw


def _ident(prefix, slug, ordinal):
    return f"{prefix}-{slug}@{ordinal}"


def _entry(prefix, slug, row):
    return {"slug": slug, "revision": row["revision"], "draft": row["draft"],
            "versions": [{"id": _ident(prefix, slug, i), "state": "retired" if v["retired"] else "published",
                          **v["definition"]} for i, v in enumerate(row["versions"], 1)]}


class Catalogue:
    def __init__(self, file, prefix, validate):
        self.file, self.prefix, self.valid = file, prefix, validate
        self.match = re.compile(re.escape(prefix) + r"-(" + SLUG + r")@([1-9][0-9]{0,8})")

    def rows(self, catalog):
        return [_entry(self.prefix, slug, row)
                for slug, row in sorted(_read(catalog, self.file, self.valid).items())]

    def choices(self, catalog):
        return [{k: v[k] for k in v if k != "state"} for row in self.rows(catalog)
                for v in row["versions"] if v["state"] == "published"]

    def get(self, catalog, ident):
        match = self.match.fullmatch(ident) if isinstance(ident, str) else None
        if match is None:
            return None
        slug, ordinal = match[1], int(match[2])
        row = _read(catalog, self.file, self.valid).get(slug)
        if row and ordinal <= len(row["versions"]):
            version = row["versions"][ordinal - 1]
            if not version["retired"]:
                return {"id": ident, **version["definition"]}
        return None

    def update(self, catalog, body, *, before_retire=None):
        from .deployment import atomic_json
        from .handoff import catalog_lock

        if not isinstance(body, dict):
            raise ValueError("invalid template request")
        base = {"action", "slug", "expect"}
        action, slug, expected = (body.get(k) for k in ("action", "slug", "expect"))
        extra = {"draft": {"definition"}, "publish": set(), "discard": set(), "retire": {"version"}}
        if (not isinstance(action, str) or action not in extra or set(body) != base | extra[action]
                or not isinstance(slug, str) or re.fullmatch(SLUG, slug) is None
                or type(expected) is not int or expected < 0):
            raise ValueError("invalid template request")
        if action == "draft" and not self.valid(body["definition"]):
            raise ValueError("invalid template definition")
        if action == "retire" and (type(body["version"]) is not int or body["version"] < 1):
            raise ValueError("invalid template version")
        with catalog_lock(catalog):
            data = _read(catalog, self.file, self.valid)
            if slug not in data and action != "draft":
                raise Conflict("Workspace template not found")
            row = data.setdefault(slug, {"revision": 0, "draft": None, "versions": []})
            if row["revision"] != expected:
                raise Conflict("Workspace template changed; reload before retrying")
            if action == "draft":
                row["draft"] = body["definition"]
            elif action == "publish":
                if row["draft"] is None:
                    raise Conflict("no template draft")
                row["versions"].append({"definition": row["draft"], "retired": False})
                row["draft"] = None
            elif action == "discard":
                if row["draft"] is None:
                    raise Conflict("no template draft")
                row["draft"] = None
                if not row["versions"]:
                    del data[slug]
            else:
                number = body["version"]
                if number > len(row["versions"]) or row["versions"][number - 1]["retired"]:
                    raise Conflict("template version is not published")
                if before_retire:
                    before_retire(_ident(self.prefix, slug, number))
                row["versions"][number - 1]["retired"] = True
            row["revision"] += 1
            if len(json.dumps(data).encode()) > MAX_CATALOGUE_BYTES:
                raise Conflict("Workspace template catalogue size limit reached")
            atomic_json(Path(catalog) / self.file, data)
            return _entry(self.prefix, slug, row)
