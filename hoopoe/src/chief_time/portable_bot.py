"""Import the existing Bot Host export into a managed native dispatch."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

from .store import Conflict, encode

MAX_EXPORT = 512 * 1024
MAX_PROMPT = 48 * 1024
VERSION = re.compile(r"[0-9a-f]{64}")
PART = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}")
SKILL = re.compile(r"[a-z0-9][a-z0-9-]{0,99}")
AGENTS = {"codex": "codex", "claude": "claude-code", "claude-code": "claude-code"}


def _read(path):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise Conflict("Bot Host export must be an owner-only regular file")
            value = f.read(MAX_EXPORT + 1)
            if len(value) > MAX_EXPORT:
                raise Conflict("Bot Host export is too large")
        return json.loads(value)
    except (OSError, UnicodeError, ValueError) as exc:
        raise Conflict("cannot read Bot Host export") from exc


def _texts(value, allowed):
    if not isinstance(value, dict) or len(value) > 128:
        raise Conflict("invalid Bot text inventory")
    for name, body in value.items():
        if (not isinstance(body, str) or "\x00" in body or not allowed(name)
                or not all(PART.fullmatch(p) for p in name.split("/"))):
            raise Conflict("unsupported Bot asset: " + name[:100])
    return value


def _items(value):
    if not isinstance(value, list) or len(value) > 128 or any(not isinstance(x, str) for x in value):
        raise Conflict("invalid Bot dependency inventory")
    return value


def _version(bundle):
    # Bot Host's versionOf, limited to the supported portable slice.
    data = [bundle["bot"], sorted(bundle["files"].items())]
    deps = bundle.get("dependencies")
    if bundle.get("share"):
        data += [deps, bundle.get("skillSnapshot"), None, None, None, None, bundle["share"]]
    elif bundle.get("skillSnapshot"):
        data += [deps, bundle["skillSnapshot"]]
    elif deps and (deps.get("required") or deps.get("inactiveAutomations")):
        data += [deps]
    return sha256(json.dumps(data,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()


def snapshot(path, runtime):
    source = _read(Path(path))
    try:
        version, bundle = source["version"], source["bundle"]
        bot = bundle["bot"]
        bid, name, agent = (bot[key] for key in ("id", "name", "agent"))
        if not VERSION.fullmatch(version) or not all(isinstance(v, str) and v.strip() and len(v) <= 128 and not re.search(r"[\x00-\x1f\x7f]",v) for v in (bid,name,agent)):
            raise ValueError
        files = _texts(bundle.get("files"), lambda p: p in ("SOUL.md","MEMORY.md") or (p.startswith("memory/") and p.endswith(".md")))
        if not files.get("SOUL.md","").strip():
            raise ValueError
        if bot.get("paused") is not False:
            raise Conflict("Bot is paused; enable its reviewed revision in Bot Host first")
        if AGENTS.get(agent) != runtime.get("kind") or agent not in AGENTS:
            raise Conflict("Orca Bot requests a different or unsupported Runtime; no fallback")
        launch = bot.get("launch") or {}
        if set(launch) - {"model","options"} or launch.get("options"):
            raise Conflict("Orca launch options are not mapped to this Runtime")
        if launch.get("model") and launch["model"] != runtime.get("model"):
            raise Conflict("Orca model does not match the pinned Runtime")
        if any(bundle.get(k) for k in ("mcpBindings","toolkits","routes","profile")):
            raise Conflict("this Herdr path supports portable Markdown Bots only; configured capabilities cannot be dropped")
        if _version(bundle) != version:
            raise Conflict("Bot Host export does not match its pinned revision")
        deps = _items((bundle.get("dependencies") or {}).get("required", []))
        skills = bundle.get("skillSnapshot") or {}
        names = _items(skills.get("names", []))
        assets = _texts(skills.get("files", {}), lambda p: p.startswith(("skills/","docs/","vendor/")) and p.endswith(".md"))
        if (any(not SKILL.fullmatch(n) or "skills/"+n+"/SKILL.md" not in assets for n in names)
                or any(not dep.startswith("skill:") or dep[6:] not in names for dep in deps)):
            raise Conflict("Orca Bot requires capabilities not available in this native dispatch")
    except (AttributeError, TypeError, KeyError, ValueError) as exc:
        raise Conflict("invalid Bot Host export") from exc
    # Paths and original text are retained, not written over worktree instructions.
    # v1 supports declarative Markdown skills only; it does not mount executable skills.
    content = {**files, **assets}
    job = "Use the pinned Orca Bot files below as your role and Markdown references. Project instructions still apply. This definition grants no tools or privileges.\n"
    for key, body in sorted(content.items()):
        job += "\n--- " + key + " ---\n" + body + "\n--- end " + key + " ---\n"
    if len(job.encode()) > MAX_PROMPT:
        raise Conflict("Orca Bot context exceeds the current native dispatch budget; nothing was truncated")
    payload = {"id": bid, "name": name, "job": job, "sourceVersion": version, "origin": "orca"}
    return {**payload, "version": sha256(encode(payload).encode()).hexdigest()[:16]}


def export_development_home(directory, agent):
    """Write an owner-reviewed, connector-free Orca Home import locally."""
    from .development_bot import snapshot as builtin
    directory = Path(directory)
    if agent not in ("codex","claude") or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", directory.name):
        raise Conflict("choose codex/claude and a lowercase Orca Bot home name")
    bot = builtin()
    # A new directory by design: never overwrite an installed native Orca Bot.
    directory.mkdir(mode=0o700)
    payloads = {
        "bot.json": json.dumps({"id":bot["id"],"name":bot["name"],"agent":agent,"avatar":None},
                               ensure_ascii=False, indent=2)+"\n",
        "SOUL.md": bot["job"]+"\n",
        "MEMORY.md": "# Memory\n\nNo private Hoopoe workspace or task memory is transferred.\n",
    }
    digests = {}
    for name, text in payloads.items():
        b = text.encode("utf-8")
        with os.fdopen(os.open(directory/name, os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),"wb") as f:
            f.write(b)
        digests[name] = sha256(b).hexdigest()
    return {"path":str(directory),"agent":agent,"bot":bot["id"],"version":bot["version"],"sha256":digests}
