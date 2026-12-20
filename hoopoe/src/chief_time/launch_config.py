"""Resolve a native launch without changing the owner's execution policy."""
from pathlib import Path

from .store import Conflict


def _model(argv):
    for index, value in enumerate(argv):
        if value in ("--model", "-m") and index + 1 < len(argv):
            return argv[index + 1]
        if value.startswith("--model="):
            return value.split("=", 1)[1]
    return None


def _replace_model(argv, model):
    result = []
    index = 0
    while index < len(argv):
        value = argv[index]
        if value in ("--model", "-m"):
            index += 2
            continue
        if value.startswith("--model="):
            index += 1
            continue
        result.append(value)
        index += 1
    result.extend(("--model", model))
    return result


def resolve(argv, cwd, *, source="workspace", model=None, model_source=None):
    """Return the effective argv and a safe receipt projection."""
    if not isinstance(argv, list) or not argv or any(not isinstance(value, str) or not value for value in argv):
        raise Conflict("argv must be a nonempty string array")
    if model is not None:
        if not isinstance(model, str) or not model.strip() or len(model) > 160 or any(ord(c) < 32 for c in model):
            raise Conflict("invalid model override")
        argv = _replace_model(argv, model)
    effective_model = _model(argv)
    receipt = {
        "effective_entry_point": argv[0],
        "cwd": str(Path(cwd).expanduser().resolve()),
        "model": effective_model,
        "sandbox_provenance": "workspace",
        "approval_provenance": "workspace",
        "configuration_source": source,
        "overrides": {},
    }
    if model is not None:
        receipt["overrides"]["model"] = {
            "value": model,
            "source": model_source or source,
        }
    return argv, receipt


def refusal(error, receipt):
    """Keep the original refusal evidence without exposing command arguments."""
    from .bridge import HCError
    return {
        "error": str(error),
        "source": "host" if isinstance(error, HCError) else "hoopoe",
        "kind": getattr(error, "kind", None),
        "launch": receipt,
    }
