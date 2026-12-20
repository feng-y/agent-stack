"""Versioned development role definitions, independent of Runtime and authority."""
from hashlib import sha256

from .store import Conflict, encode
from .workspace_templates import Catalogue

FILE = ".workspace-bots.json"


def valid(definition):
    from .development_bot import _valid_text
    return (isinstance(definition, dict) and set(definition) == {"name", "job"}
            and isinstance(definition["name"], str) and definition["name"] == definition["name"].strip()
            and 0 < len(definition["name"]) <= 100 and definition["name"].isprintable()
            and _valid_text(definition["job"]) and bool(definition["job"].strip())
            and all(c.isprintable() or c in "\r\n\t" for c in definition["job"]))


_CATALOGUE = Catalogue(FILE, "workspace-bot", valid)
rows, get, update = _CATALOGUE.rows, _CATALOGUE.get, _CATALOGUE.update


def choices(catalog):
    return [{"id": item["id"], "name": item["name"]} for item in _CATALOGUE.choices(catalog)]


def matches(ident):
    return isinstance(ident, str) and _CATALOGUE.match.fullmatch(ident) is not None


def pin(catalog, ident):
    definition = get(catalog, ident)
    if definition is None:
        raise Conflict("select a published development Bot")
    plan = {**definition, "origin": "workspace", "sourceVersion": definition["id"]}
    return {**plan, "version": sha256(encode(plan).encode()).hexdigest()[:16]}
