"""Read-only local configuration hints. Only return identifiers from the gateway catalog."""
import hmac
import json
import os
from pathlib import Path
import re
import stat
import sys


def _text(path, limit=2*1024*1024):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            st = os.fstat(f.fileno())
            if st.st_uid != os.getuid() or not stat.S_ISREG(st.st_mode) or st.st_size > limit:
                return ""
            data = f.read(limit + 1)
            return data.decode() if len(data) <= limit else ""
    except (OSError, ValueError):
        return ""


def _json(path):
    try:
        data = json.loads(_text(path))
        return data if isinstance(data, dict) else {}
    except (ValueError, RecursionError):
        return {}


def _codex():
    home = Path(os.environ.get("CODEX_HOME", Path.home()/".codex"))
    text = _text(home/"config.toml")
    if sys.version_info >= (3, 11):
        import tomllib
        try:
            data = tomllib.loads(text)
        except (ValueError, RecursionError):
            return {}
    else:
        # Python 3.10 only needs literal strings in the root and model provider tables.
        data = {"model_providers": {}}
        section = data
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("["):
                table = re.fullmatch(r"\[model_providers\.([\w-]+)\]", line)
                section = data["model_providers"].setdefault(table[1], {}) if table else {}
            elif match := re.fullmatch(r"""(model|model_provider|base_url|experimental_bearer_token|env_key|wire_api)\s*=\s*(["'])([^"'\\]*)\2\s*(?:#.*)?""", line):
                section[match[1]] = match[3]
    return data


def _claude(env, selected=None):
    model = env.get("ANTHROPIC_MODEL") or selected
    aliases = {name:env.get(f"ANTHROPIC_DEFAULT_{name.upper()}_MODEL") for name in ("sonnet","opus","haiku")}
    if not model:
        targets = {m.removesuffix("[1m]") for m in aliases.values() if isinstance(m, str)}
        model = targets.pop() if len(targets) == 1 and all(aliases.values()) else None
    elif isinstance(model, str):
        model = aliases.get(model, model)
    return "anthropic", env.get("ANTHROPIC_BASE_URL"), env.get("ANTHROPIC_AUTH_TOKEN") or env.get("ANTHROPIC_API_KEY"), model


def _native(kind):
    if kind == "claude-code":
        home = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home()/".claude"))
        config = _json(home/"settings.json")
        env = config.get("env")
        return _claude({**os.environ, **(env if isinstance(env, dict) else {})}, config.get("model"))
    data = _codex()
    providers, name = data.get("model_providers"), data.get("model_provider")
    provider = providers.get(name) if isinstance(providers, dict) and isinstance(name, str) else None
    if not isinstance(provider, dict):
        return None
    key = provider.get("env_key")
    token = os.environ.get(key) if isinstance(key, str) and re.fullmatch(r"[A-Za-z_]\w*", key) else provider.get("experimental_bearer_token")
    return provider.get("wire_api", "responses"), provider.get("base_url"), token, data.get("model")


def _wrapper(path):
    # Never source a wrapper or expand its variables.
    env = {}
    for line in _text(path, 65536).splitlines():
        match = re.fullmatch(r"""(?:export )?(ANTHROPIC_(?:BASE_URL|AUTH_TOKEN|API_KEY|MODEL|DEFAULT_(?:OPUS|SONNET|HAIKU)_MODEL))=(["']?)([^\s"'$`\\;]+)\2""", line)
        if match:
            env[match[1]] = match[3]
    return _claude(env)


def _identify(settings, providers, ids, gateway):
    if not settings:
        return None
    api, url, token, model = settings
    if api not in ("anthropic", "responses", "chat") or not all(isinstance(x, str) and x for x in (url, token)):
        return None
    model = model.removesuffix("[1m]") if isinstance(model, str) else ""
    if gateway and url.rstrip("/") in (f"http://127.0.0.1:{gateway['port']}", f"http://127.0.0.1:{gateway['port']}/v1"):
        # A qualified gateway model is already explicit. Never infer a vendor from the gateway URL.
        return (model.split("/", 1)[0], ids[model]["id"]) if model in ids and "/" in model else None
    matches = set()
    for p in providers:
        if not isinstance(p, dict) or not isinstance(p.get(api), str) or p[api].rstrip("/") != url.rstrip("/"):
            continue
        keys = p.get("keys")
        candidates = [p.get("key")]
        if isinstance(keys, list):
            candidates.extend(k.get("key") for k in keys if isinstance(k, dict))
        if any(isinstance(k, str) and hmac.compare_digest(k.encode(), token.encode()) for k in candidates):
            if not isinstance(p.get("id"), str):
                return None
            matches.add(p["id"])
    if len(matches) != 1:
        return None
    provider = matches.pop()
    if not provider or "/" in provider or not any(item.startswith(provider + "/") for item in ids):
        return None
    candidate = model if model.startswith(provider + "/") else f"{provider}/{model}"
    listed = ids.get(candidate)
    return provider, listed["id"] if listed else None


def annotate(choices, records, models, gateway):
    ids = {item["id"]: item for item in models}
    if not ids:
        return
    config = Path(os.environ.get("XDG_CONFIG_HOME", Path.home()/".config"))
    providers = _json(config/"magpie/providers.json").get("providers")
    if not isinstance(providers, list):
        providers = []
    for choice in choices:
        if not choice["ready"]:
            continue
        if choice["source"] == "native":
            settings = _native(choice["kind"])
        elif choice["source"] == "custom" and choice["kind"] == "claude-code" and choice["id"] in records:
            settings = _wrapper(records[choice["id"]]["argv"][0])
        else:
            continue
        match = _identify(settings, providers, ids, gateway)
        if match:
            choice["configuredProvider"], model = match
            if model:
                choice["configuredModel"] = model
