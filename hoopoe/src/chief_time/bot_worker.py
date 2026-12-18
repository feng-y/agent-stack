"""A Bot-backed Worker: one Todo attempt runs through the shared Bot Runtime in a worktree Hoopoe created.

The actions ledger owns the dispatch receipt (kind 'launch', association 'bot:<work>').
BotHost and SuperAgent own the run, Wait, native session and recovery. By default the dispatching
process hosts the Bot drain; an hc terminal can host the very same drain command instead.
"""
import json
import os
from pathlib import Path
import subprocess
import uuid

from .bot_cli import bot_executable
from .bridge import action_key
from .store import Conflict, decode, encode, now
from . import lifecycle, native_reader

RUNTIMES = ("claude", "codex")
ASKS = ("AskUserQuestion", "request_user_input")
# Profile-level model per Runtime, used only when the Bot's own launch does not name one for that Runtime.
DEFAULTS = "bot-models.json"


class BotFailed(Exception):
    pass


def call(state, *args):
    executable = bot_executable()
    if not executable:
        raise Conflict("bot_component_not_installed: install agent-stack-bot or set HOOPOE_BOT_CLI")
    p = subprocess.run([executable, str(state), *args], capture_output=True, text=True)
    if p.returncode:
        raise BotFailed((p.stderr.strip() or "bot command failed")[-500:])
    return json.loads(p.stdout)


def default_model(s, runtime):
    path = Path(s.root) / DEFAULTS
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text()).get(runtime)
    except (OSError, ValueError, AttributeError) as e:
        raise Conflict("unreadable " + DEFAULTS + "; it maps a Runtime to a model name") from e
    if value is not None and (not isinstance(value, str) or not value.strip()):
        raise Conflict(DEFAULTS + " maps a Runtime to a model name")
    return value


def brief(t, worktree):
    return "\n".join([
        "Hoopoe Todo " + t["id"] + ": " + t["goal"],
        "Acceptance: " + t["acceptance"],
        "Work only in the Git worktree " + worktree + ". When the acceptance holds, commit the change there "
        "as one candidate commit and report its SHA and the test output. Do not push.",
    ])


def bot_rows(s, todo=None, worker=None):
    sql = "SELECT * FROM actions WHERE kind='launch' AND association LIKE 'bot:%'"
    args = []
    if todo:
        sql += " AND todo_id=?"; args.append(todo)
    if worker:
        sql += " AND association=?"; args.append("bot:" + worker)
    return s.rows(sql + " ORDER BY created,id", tuple(args))


def dispatch(s, state, todo_id, bot_id, worktree, hc=None, labels=()):
    """Explicit user dispatch of a Todo to a Bot. Same Bot version, model and worktree is one attempt.

    The Runtime is the Bot's own; switching it is `bot set`, which makes a new Bot version and so a new attempt."""
    t = s.todo(todo_id)
    path = os.path.realpath(worktree)
    w = s.row("SELECT * FROM worktrees WHERE path=?", (path,))
    if not w or w["state"] != "owned" or w["todo_id"] != todo_id:
        raise Conflict("a Bot Worker runs only in a worktree Hoopoe created for this Todo (worktree-create)")
    try:
        installed = call(state, "export", bot_id)
    except BotFailed as e:
        raise Conflict("Bot " + bot_id + " unavailable: " + str(e)) from e
    spec = installed["bundle"]["bot"]
    runtime = spec["agent"]
    if runtime not in RUNTIMES:
        raise Conflict("a Bot Worker runs on " + " or ".join(RUNTIMES) + "; switch it with `bot set BOT --agent`")
    model = None if (spec.get("launch") or {}).get("model") else default_model(s, runtime)
    target = {"worktree": path, "runtime": runtime, "model": model}
    intent = {"bot": bot_id, "version": installed["version"]}
    key = action_key(todo_id, 0, "launch", target, intent)
    work, event = "hoopoe-" + key, "todo:" + key
    previous = s.row("SELECT state FROM actions WHERE id=?", (key,))
    if previous and previous["state"] in ("confirmed", "unknown"):
        return {"duplicate": True, **status(s, state, worker=work)[0]}
    # A changed Bot version (Runtime, model, effort), Workspace model or worktree is a new attempt with its own native session.
    attempt = len([r for r in bot_rows(s, todo_id) if r["id"] != key]) + 1
    lifecycle._admit(s, key, todo_id, target, {**intent, "attempt": attempt}, "explicit local user dispatch", None, None, None,
                     kind="launch", association="bot:" + work)
    args = ["send", bot_id, work, event, brief(t, path), "--cwd", path] + (["--model", model] if model else [])
    try:
        accepted = call(state, *args)
    except BotFailed as e:
        # BotHost admits an event atomically and idempotently, so its own record settles the receipt.
        settle(s, state, key, bot_id, work, event, str(e))
        raise Conflict("dispatch " + key + " not accepted: " + str(e)) from e
    receipt = {"work": work, "events": [event], "accepted": accepted}
    if not hc:
        s.action_result(key, "confirmed", receipt)
        drain(state, bot_id, work)
        return status(s, state, worker=work)[0]
    # Confirmed before hc is asked, so a failed launch leaves an accepted event, never an unknown dispatch.
    s.action_result(key, "confirmed", {**receipt, "host": {"kind": "hc", "address": None, "labels": list(labels)}})
    host = launch(state, todo_id, key, path, bot_id, work, hc, labels)
    with s.tx():
        s.db.execute("UPDATE actions SET receipt=? WHERE id=?", (encode({**receipt, "host": host}), key))
    return status(s, state, worker=work)[0]


def drain(state, bot_id, work):
    try:
        call(state, "drain", bot_id, work)
    except BotFailed:
        pass  # The turn's outcome is read from BotHost status; a failed drain is not a lost dispatch.


def launch(state, todo_id, key, path, bot_id, work, hc, labels):
    """hc only hosts the same Bot drain; BotHost leases keep two hosts from running one turn."""
    extra = ["--keep"] + [x for label in labels for x in ("--label", label)]
    r = hc.launch(todo_id, key, path, [bot_executable(), str(state), "drain", bot_id, work], extra=extra)
    return {"kind": "hc", "address": r.get("address"), "labels": list(labels)}


def settle(s, state, key, bot_id, work, event, error):
    try:
        found = call(state, "status", bot_id, work, event).get("event")
    except BotFailed:
        found = None
    s.action_result(key, "confirmed" if found else "absent",
                    {"work": work, "events": [event], **({} if found else {"error": error})})


def status(s, state, todo=None, worker=None, session=None):
    result = []
    for a in bot_rows(s, todo, worker):
        target, intent, receipt = decode(a["target"]), decode(a["intent"]), decode(a["receipt"]) or {}
        work = a["association"][len("bot:"):]
        event = (receipt.get("events") or ["todo:" + a["id"]])[-1]
        try:
            b = call(state, "status", intent["bot"], work, event)
        except BotFailed as e:
            b = {"error": str(e)}
        if a["state"] == "unknown" and b.get("event"):
            s.action_result(a["id"], "confirmed", {"work": work, "events": [event], "recovered": "Bot event exists"})
        thread = b.get("thread")
        if thread and thread != a["native_session"]:
            with s.tx():
                s.db.execute("UPDATE actions SET native_session=? WHERE id=?", (thread, a["id"]))
        if session and thread != session:
            continue
        updated = (b.get("event") or {}).get("updatedAt")
        seen = scene(s, a["id"], target["runtime"], thread) if thread else {"gap": "no native session yet"}
        pending = [{"wait": w["id"], "question": w["question"]} for w in b.get("waits", []) if w["state"] == "open"]
        pending += [{"ask": tool, "call": call_id, "source": "native record"} for call_id, tool in (seen.get("open") or {}).items() if tool in ASKS]
        if b.get("blocked"):
            pending.append({"blocked": b["blocked"], "next": "dispatch-resume " + work})
        result.append({
            "todo": a["todo_id"], "action": a["id"], "dispatch": s.row("SELECT state FROM actions WHERE id=?", (a["id"],))["state"],
            "attempt": intent["attempt"], "worker": work, "event": event, "bot": intent["bot"], "botVersion": intent["version"],
            "runtime": target["runtime"], "model": b.get("model", target["model"]), "effort": b.get("effort"),
            "worktree": target["worktree"], "host": receipt.get("host", {"kind": "dispatcher"}),
            "nativeSession": thread, "run": (b.get("event") or {}).get("state"),
            "lastActivity": max(a["updated"], updated / 1000 if updated else 0, seen.get("lastActivity") or 0), "pending": pending,
            "scene": {k: seen.get(k) for k in ("source", "model", "effort", "step", "lastActivity", "gap")},
            "reply": (b.get("reply") or {}).get("text"), "head": git(target["worktree"], "rev-parse", "HEAD"),
            "changes": git(target["worktree"], "status", "--porcelain"), **({"error": b["error"]} if "error" in b else {}),
        })
    return result


def scene(s, action_id, runtime, thread):
    """The native session's own record, read by a durable cursor. Unknown stays None; a lost source is a gap."""
    receipt = decode(s.row("SELECT receipt FROM actions WHERE id=?", (action_id,))["receipt"]) or {}
    seen = receipt.get("scene") if (receipt.get("scene") or {}).get("session") == thread else {"session": thread, "open": {}}
    page = native_reader.read_exact(runtime, thread, seen.get("cursor"), seen.get("inode"), parse=native_reader.scene_record)
    if page is None:
        return {**seen, "gap": "native session record not found"}
    if (page["gap"] or {}).get("reason") == "source_replaced_or_truncated":
        return {**seen, "gap": "native session record replaced or truncated at byte " + str(seen.get("cursor"))}
    for r in page["records"]:
        seen["lastActivity"] = max(seen.get("lastActivity") or 0, r["created"])
        seen.update({k: r[k] for k in ("model", "effort") if k in r})
        for call_id, tool in r.get("calls", []):
            seen["open"][call_id] = tool
            seen["step"] = {"tool": tool, "call": call_id, "state": "running"}
        for call_id in r.get("results", []):
            seen["open"].pop(call_id, None)
            if (seen.get("step") or {}).get("call") == call_id:
                seen["step"]["state"] = "returned"
    seen.update(source=page["path"], inode=page["inode"], cursor=page["cursor"],
                gap=page["gap"] and page["gap"]["reason"] + " at byte " + str(page["gap"]["offset"]))
    with s.tx():
        receipt = decode(s.row("SELECT receipt FROM actions WHERE id=?", (action_id,))["receipt"]) or {}
        s.db.execute("UPDATE actions SET receipt=? WHERE id=?", (encode({**receipt, "scene": seen}), action_id))
    return seen


def resume(s, state, worker, message, hc=None):
    """Explicit recovery: close the unknown native turn and continue the same native session."""
    rows = bot_rows(s, worker=worker)
    if not rows or rows[0]["state"] != "confirmed":
        raise Conflict("no confirmed Bot Worker dispatch " + worker)
    a = rows[0]
    bot_id = decode(a["intent"])["bot"]
    t = s.todo(a["todo_id"])
    if t["status"] in lifecycle.TERMINAL:
        raise Conflict("Todo has ended")
    host = (decode(a["receipt"]) or {}).get("host") or {"kind": "dispatcher"}
    if host["kind"] == "hc" and not hc:
        raise Conflict("this Worker is hosted in hc; run dispatch-resume where hc is available")
    # BotHost accepts a resume only while the native outcome is unknown, so a repeat cannot send twice.
    event = "resume:" + uuid.uuid4().hex
    text = message or "Continue the Todo from where the interrupted turn stopped. Check the worktree state first."
    try:
        call(state, "resume", bot_id, worker, event, text)
    except BotFailed as e:
        raise Conflict("resume not accepted: " + str(e)) from e
    with s.tx():
        receipt = decode(s.row("SELECT receipt FROM actions WHERE id=?", (a["id"],))["receipt"])
        receipt["events"] = receipt.get("events", []) + [event]
        s.db.execute("UPDATE actions SET receipt=?,updated=? WHERE id=?", (encode(receipt), now(), a["id"]))
    if host["kind"] == "hc":
        launch(state, a["todo_id"], a["id"] + ":" + event, decode(a["target"])["worktree"], bot_id, worker, hc, host["labels"])
    else:
        drain(state, bot_id, worker)
    return status(s, state, worker=worker)[0]


def git(cwd, *args):
    p = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True)
    return p.stdout.strip() if p.returncode == 0 else None
