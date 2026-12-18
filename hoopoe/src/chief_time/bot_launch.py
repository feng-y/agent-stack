"""Load an installed Bot into the native Worker that Hoopoe's existing launch starts in hc.

Precedence: the person-configured launch profile decides the Runtime, command, model and effort; the Bot's own
Runtime, model and effort are recorded as its preference and never added to the command.
The launch intent pins the Bot version and the digest of the loaded instructions, never their text.
"""
import json
import subprocess

from .bot_cli import bot_executable
from .store import Conflict, decode


def load(state, bot_id, runtime, instructions_dir):
    executable = bot_executable()
    if not executable:
        raise Conflict("bot_component_not_installed: install agent-stack-bot or set HOOPOE_BOT_CLI")
    p = subprocess.run([executable, str(state), "launch", bot_id, runtime, str(instructions_dir)], capture_output=True, text=True)
    if p.returncode:
        raise Conflict("Bot " + bot_id + " cannot be loaded: " + (p.stderr.strip() or "bot command failed")[-300:])
    return json.loads(p.stdout)


def pin(spec, profile):
    i = spec["instructions"]
    return {"id": spec["botId"], "version": spec["version"], "preference": spec["preference"],
            "effective": {"runtime": spec["runtime"], "profile": profile},
            "instructions": {"sha256": i["sha256"], "bytes": i["bytes"], "argv": i["argv"], "omitted": i["omitted"]}}


def workers(s, todo=None, worker=None, session=None):
    """Bot launches with the Worker they bound; select by Todo, Worker address or native session."""
    rows = []
    for a in s.rows("SELECT * FROM actions WHERE kind='launch' AND json_extract(intent,'$.bot') IS NOT NULL ORDER BY created,id"):
        receipt = decode(a["receipt"]) or {}
        address = receipt.get("address") if isinstance(receipt, dict) else None
        machine = decode(a["target"]).get("machine")
        if address and machine and "/" not in address:
            address = machine + "/" + address
        w = s.row("SELECT worker_id,native_session,worktree FROM workers WHERE todo_id=? AND address=?", (a["todo_id"], address)) if address else None
        row = {"action": a["id"], "todo": a["todo_id"], "state": a["state"], "sender": a["sender"], "association": a["association"],
               "bot": decode(a["intent"])["bot"], "address": address, "worker": w["worker_id"] if w else None,
               "session": w["native_session"] if w else None, "worktree": w["worktree"] if w else decode(a["target"])["cwd"]}
        if (todo and row["todo"] != todo) or (worker and worker not in (row["address"], row["worker"])) or (session and session not in (row["session"], (row["session"] or "").rsplit(":", 1)[-1])):
            continue
        rows.append(row)
    return rows
