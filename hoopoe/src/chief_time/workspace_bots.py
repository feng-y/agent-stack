"""Versioned development role definitions, independent of Runtime and authority.

A Bot is the files Orca keeps for one: `job` is its SOUL.md, and `files` may add MEMORY.md and memory/<topic>.md."""
from hashlib import sha256

from .store import Conflict, encode
from .workspace_templates import Catalogue

FILE = ".workspace-bots.json"


def _text_problem(name, text):
    from .development_bot import TOO_LONG, too_long
    if not isinstance(text, str) or not text.strip():
        return name + " 不能为空"
    if too_long(text):
        return TOO_LONG + "：" + name
    for number, line in enumerate(text.split("\n"), 1):
        if not all(c.isprintable() or c in "\r\t" for c in line):
            return f"{name} 第 {number} 行有看不见的字符"
    return None


def _is_file(name):
    if name == "MEMORY.md":
        return True
    folder, _, note = name.partition("/") if isinstance(name, str) else ("", "", "")
    return (folder == "memory" and note.endswith(".md") and note.isprintable() and note == note.strip()
            and note[0] != "." and not set(note) & set('/\\:') and len(note.encode()) <= 200)


def problem(definition):
    """What keeps this from being a Bot, for the person who wrote it; None when nothing does."""
    if not isinstance(definition, dict) or set(definition) - {"files"} != {"name", "job"}:
        return "Bot 由名称、SOUL.md 和可选的记忆文件组成"
    name, files = definition["name"], definition.get("files", {})
    if not isinstance(name, str) or name != name.strip() or not 0 < len(name) <= 100 or not name.isprintable():
        return "Bot 名称需要 1 到 100 个字"
    if not isinstance(files, dict) or ("files" in definition and not files):
        return "记忆文件无效"
    bad = next((f for f in files if not _is_file(f)), None)
    if bad is not None:
        return f"记忆文件只能是 MEMORY.md 或 memory/<主题>.md：{bad[:80]!r}"
    if len({f.casefold() for f in files}) != len(files):  # one file on a Mac
        return "两个记忆文件只有大小写不同"
    return next(filter(None, (_text_problem(f, text) for f, text in {"SOUL.md": definition["job"], **files}.items())), None)


def valid(definition):
    return problem(definition) is None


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
