"""Workflow Chat: one Bot turn per message, through the installed Bot component.

The Bot proposes a definition and the browser shows it; nothing here publishes or runs one. Each message is its own
Bot work, so a turn with an unknown outcome never blocks the Chat. What lasts across Chats is the Bot's memory.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading

from .bot_cli import executable as bot_executable

BOT = "workflow-bot"
AGENTS = {"native:claude-code": "claude", "native:codex": "codex"}
ID = re.compile(r"[a-z0-9][a-z0-9-]{7,63}")
MAX_INPUT = 32000  # the Bot takes 32 KiB of text
TURN = 200  # the Runtime gives up well before this
_install = threading.Lock()  # a definition and the work pinned to it are written together


class Unavailable(Exception):
    """Nothing was changed. The message is for the person."""


def _run(catalog, *args, text=None, timeout=30, env=None):
    program = bot_executable()
    if not program:
        raise Unavailable("这台 Core 没有安装 Bot 组件（agent-stack-bot），Workflow Chat 暂不可用。")
    try:
        done = subprocess.run([program, str(Path(catalog) / ".workflow-bot"), *args], input=text, capture_output=True, text=True,
                              timeout=timeout, env={**os.environ, **(env or {})})
        return (json.loads(done.stdout), "") if done.returncode == 0 else (None, (done.stderr.strip().splitlines() or ["unknown"])[-1])
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        raise Unavailable("Bot 没有返回结果，草稿没有变。可以重新发送。") from e


def _need(result):
    value, error = result
    if value is None:
        raise Unavailable("Bot 暂不可用（%s），草稿没有变。" % error)
    return value


def _choose(catalog, choice, model):
    """The Runtime of this turn. No choice means the first one installed; a choice that is gone is never replaced."""
    from . import execution_choices as ec
    inventory = ec._host_inventory()
    for ident, agent in AGENTS.items():
        kind = ident.split(":", 1)[1]
        program = ec.executable(kind, inventory=inventory) if choice in ("", ident) else None
        if program:
            if model and model not in {m["id"] for m in ec.native_models(kind)}:
                raise Unavailable("所选模型已不可用，请重新选择。")
            return agent, program
    raise Unavailable("所选的执行入口已不可用，请重新选择。" if choice else "这台 Core 没有可用的 Claude Code 或 Codex。")


def _submit(catalog, agent, model, work, text, env):
    with tempfile.TemporaryDirectory(prefix="workflow-bot-") as d, _install:
        home, record = Path(d) / "home", Path(d) / "record.json"
        home.mkdir()
        (home / "SOUL.md").write_text(Path(__file__).with_name("workflow-bot.md").read_text())
        record.write_text(json.dumps({"id": BOT, "name": "Workflow Bot", "folder": BOT, "agent": agent, "avatar": None, "paused": False,
                                      **({"launch": {"model": model}} if model else {})}))
        value, error = _run(catalog, "install", str(record), str(home))
        if value is None and error == "bot_version_conflict":
            _need(_run(catalog, "install", str(record), str(home), _need(_run(catalog, "export", BOT))["version"]))
        elif value is None:
            _need((value, error))
        _need(_run(catalog, "send", BOT, work, "message", "-", text=text, env=env))


def _answer(text):
    """The Bot's JSON. Anything else is only words: it changes and remembers nothing."""
    body = re.sub(r"\A\s*```(?:json)?\s*|\s*```\s*\Z", "", text)
    try:
        value = json.loads(body)
    except ValueError:
        value = None
    if not (isinstance(value, dict) and isinstance(value.get("message"), str) and value["message"].strip()):
        return {"message": text, "workflow": None, "remember": []}
    keep = value.get("remember")
    return {"message": value["message"], "workflow": value["workflow"] if isinstance(value.get("workflow"), dict) else None,
            "remember": [t for t in keep if isinstance(t, str) and t.strip()][:3] if isinstance(keep, list) else []}


def _ops(service):
    """What a node may call now: every op, and of each published workflow its default version."""
    (status, catalog), (known, saved) = service.call("GET", "catalog"), service.call("GET", "definitions")
    if status != 200 or known != 200:
        raise Unavailable("Workflow 组件暂不可用，草稿没有变。")
    older = {"%s@v%d" % (d["id"], v["n"]) for d in saved for v in d["versions"] if v["n"] != d["default"]}
    return {key: contract for key, contract in catalog["ops"].items() if key not in older}


def chat(catalog, service, request, text, draft, history, choice, model):
    """Repeating a request id returns the same answer and remembers nothing twice."""
    if not ID.fullmatch(request) or not text.strip():
        raise ValueError("invalid Workflow Chat request")
    draft, history = json.loads(draft), json.loads(history)
    if not (draft is None or isinstance(draft, dict)) or not isinstance(history, list):
        raise ValueError("invalid Workflow Chat context")
    ops = _ops(service)
    while True:
        body = json.dumps({"request": text, "draft": draft, "catalog": ops, "history": history}, ensure_ascii=False, separators=(",", ":"))
        if len(body.encode()) <= MAX_INPUT:
            break
        if not history:
            raise ValueError("this workflow is too large for one Chat message")
        history = history[1:]
    work = "chat-" + request
    status, _ = _run(catalog, "status", BOT, work, "message")
    if not status:
        agent, program = _choose(catalog, choice, model)
        env = {"BOT_CLAUDE_BIN" if agent == "claude" else "BOT_CODEX_BIN": program}
        _submit(catalog, agent, model, work, body, env)
        _need(_run(catalog, "drain", BOT, work, timeout=TURN, env=env))
        status = _need(_run(catalog, "status", BOT, work, "message"))
    if status.get("blocked"):
        raise Unavailable("执行入口还没有登录，请在这台机器上登录后重试。" if "auth_unavailable" in status["blocked"]
                          else "Bot 没有给出可用的结果，草稿没有变。可以重新发送。")
    said = (status.get("reply") or {}).get("text") or next((w["question"] for w in status.get("waits") or []), None)
    if not said:
        raise Unavailable("Bot 还在处理这条消息，请稍后重试。")
    answer = _answer(said)
    saved = []
    for fact in answer.pop("remember"):
        value, _ = _run(catalog, "remember", BOT, work, "message", "-", text=fact)
        if value and value.get("note") and not value["duplicate"]:
            saved.append(value["note"])
    return {**answer, "remembered": saved}


def memory(catalog):
    value, error = _run(catalog, "memory", BOT)
    if value is None and error == "bot_not_installed":
        return {"notes": []}
    return _need((value, error))


def forget(catalog, note):
    return _need(_run(catalog, "forget", BOT, note))
