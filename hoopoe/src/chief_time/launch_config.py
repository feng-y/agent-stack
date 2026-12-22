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


_VALUE = {"-s": "sandbox", "--sandbox": "sandbox", "-a": "approval", "--ask-for-approval": "approval",
          "--permission-mode": "approval"}
_SWITCH = {"--dangerously-bypass-approvals-and-sandbox": ("sandbox", "approval"),
           "--approve-for-me": ("sandbox", "approval"),
           "--dangerously-skip-permissions": ("approval",)}
_CONFIG = {"sandbox_mode": "sandbox", "sandbox_permissions": "sandbox", "sandbox_workspace_write": "sandbox",
           "approval_policy": "approval"}


def _policy(argv):
    """Name the argv that overrides the workspace sandbox or approval policy, without echoing opaque values."""
    found = {}
    codex = Path(argv[0]).name == "codex"
    args = iter(argv[1:])
    for arg in args:
        flag, eq, inline = arg.partition("=")
        if flag in _SWITCH:
            found.update(dict.fromkeys(_SWITCH[flag], flag))
            continue
        # Codex -p is a config profile; Claude -p is print mode.
        profile = codex and flag in ("-p", "--profile")
        if not (flag in _VALUE or flag in ("-c", "--config", "--settings") or profile):
            continue
        value = inline if eq else next(args, "")
        if flag in _VALUE:
            found[_VALUE[flag]] = value
        elif flag == "--settings":
            found.update(sandbox="--settings", approval="--settings")
        elif profile:
            found.update(sandbox="--profile " + value, approval="--profile " + value)
        elif kind := _CONFIG.get(value.partition("=")[0].split(".")[0].strip()):
            found[kind] = value
    return found.get("sandbox"), found.get("approval")


def resolve(argv, cwd, *, source="workspace", model=None, model_source=None):
    """Return the effective argv and a safe receipt projection."""
    if not isinstance(argv, list) or not argv or any(not isinstance(value, str) or not value for value in argv):
        raise Conflict("argv must be a nonempty string array")
    if model is not None:
        if not isinstance(model, str) or not model.strip() or len(model) > 160 or any(ord(c) < 32 for c in model):
            raise Conflict("invalid model override")
        argv = _replace_model(argv, model)
    effective_model = _model(argv)
    sandbox, approval = _policy(argv)
    receipt = {
        "effective_entry_point": argv[0],
        "cwd": str(Path(cwd).expanduser().resolve()),
        "model": effective_model,
        "sandbox_provenance": "argv" if sandbox else "workspace",
        "sandbox": sandbox,
        "approval_provenance": "argv" if approval else "workspace",
        "approval": approval,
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
