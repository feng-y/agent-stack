"""Core-owned, immutable published revisions for artifact-backed delivery."""
import re

from .store import Conflict
from .workspace_templates import Catalogue, SLUG

FILE = ".workspace-pipelines.json"



def _is_text(value, limit):
    return (isinstance(value, str) and value == value.strip()
            and 0 < len(value) <= limit and all(c.isprintable() for c in value))


def valid(definition):
    """No executable expressions, commands or credentials. `chiefAccepts` is the one authority the user can write here."""
    if (not isinstance(definition, dict) or set(definition) - {"chiefAccepts"} != {"name", "stages"}
            or type(definition.get("chiefAccepts", False)) is not bool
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
    return (isinstance(binding, dict) and set(binding) - {"chiefAccepts"} == {"id", "ownerTodoId", "name", "stages"}
            and isinstance(binding["id"], str) and _CATALOGUE.match.fullmatch(binding["id"]) is not None
            and valid({k: binding[k] for k in binding if k not in ("id", "ownerTodoId")}))


_CATALOGUE = Catalogue(FILE, "workspace", valid)
rows, choices, get = _CATALOGUE.rows, _CATALOGUE.choices, _CATALOGUE.get


def update(catalog, body):
    from . import pipeline

    def before_retire(ident):
        if pipeline.default_for(catalog) == ident:
            raise Conflict("change the Workspace default Pipeline before retiring it")

    return _CATALOGUE.update(catalog, body, before_retire=before_retire)
