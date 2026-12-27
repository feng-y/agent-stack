"""Record native startup blockers for an already-confirmed, exact Worker launch."""
from pathlib import Path
from runpy import run_path
from uuid import uuid4

from .bridge import HCError
from .store import Conflict, decode

BLOCKERS = ("directory_trust", "hooks_review")


def classify(text):
    # A log mentioning trust is not a live decision menu. Require the
    # characteristic question *and* its decision controls in the live viewport.
    value = " ".join(text.casefold().replace("’", "'").split())
    if ("trust the contents of this directory" in value
            and ("yes, continue" in value or "yes, i trust" in value)
            and ("no," in value or "exit" in value)):
        return "directory_trust"
    if ("quick safety check" in value and "yes, i trust this folder" in value
            and "no, exit" in value):
        return "directory_trust"
    if ("folder access" in value and "trust this folder?" in value and "trust and continue" in value
            and "back to agent command center" in value):
        return "directory_trust"
    if ("hooks need review" in value and "continue without trusting" in value):
        return "hooks_review"
    return None


def observe(s, h, action, address, native_state):
    """True keeps the same launch pending. Never send input to a native modal."""
    aid, todo = action["id"], action["todo_id"]
    def prior():
        r = s.row("SELECT 1 FROM inbox WHERE id IN (?,?) AND todo_id=? LIMIT 1",
                  (*(f"native-startup:{aid}:{code}" for code in BLOCKERS), todo))
        return bool(r)
    if not hasattr(h, "screen"):
        return prior()
    try:
        snapshot = h.screen(address, lines=0)
    except HCError:
        return prior()
    reason = classify(snapshot.get("text", ""))
    if reason:
        s.event(f"native-startup:{aid}:{reason}", todo, "worker.startup_blocked",
                {"action": aid, "address": address, "worktree": action["target"]["cwd"],
                 "reason": reason, "actor": "workspace_operator"})
        return True
    # A disconnect or truncated read cannot prove a previously observed
    # modal went away. Keep the launch pending, not failed or replaced.
    return prior() and (not snapshot.get("complete") or native_state not in ("idle", "done"))


def pending(s):
    """Display the last proven modal only while its launch remains unresolved."""
    rows = s.rows("""
        SELECT i.payload, i.created, i.todo_id FROM inbox i JOIN actions a
          ON a.id=json_extract(i.payload,'$.action') AND a.todo_id=i.todo_id
        JOIN todos t ON t.id=a.todo_id
        WHERE i.kind='worker.startup_blocked' AND a.kind='launch'
          AND a.association IS NULL AND a.state='confirmed'
          AND t.status NOT IN ('completed','cancelled')
        ORDER BY i.created DESC, i.rowid DESC
    """)
    unique = {}
    for row in rows:
        data = decode(row["payload"])
        unique.setdefault(data["action"], {**data, "observedAt": row["created"], "todoId": row["todo_id"]})
    return list(unique.values())


def _checked_launch(s, todo, worker):
    row = s.row("SELECT id,intent,target FROM actions WHERE todo_id=? AND worker_id=? "
                "AND kind='launch' AND state='confirmed' AND association='bound' "
                "ORDER BY created DESC,rowid DESC LIMIT 1", (todo, worker))
    if row and decode(row["intent"]).get("worker_check"):
        return row


def check_worker(s, h):
    from . import group
    member, terminal = group.current_worker(s, h)
    todo, worker = member["todo_id"], member["member_id"]
    launch = _checked_launch(s, todo, worker)
    path = member["worktree"]
    if (not launch or not member["native_session"] or terminal.get("cwd") != path
            or decode(launch["target"])["cwd"] != path):
        raise Conflict("Worker check requires the bound development launch and worktree")
    script = Path(__file__).with_name("worker_check.py")
    if not script.exists():
        script = script.parents[3] / "superagent/environment/worker_check.py"
    if not script.is_file():
        raise Conflict("SuperAgent worker_check.py is missing from this installation")
    data = run_path(str(script))["worker_check"](Path(path))
    with s.tx():
        bound = s._current_member(member)
        if bound["native_session"] != member["native_session"] or bound["worktree"] != path:
            raise Conflict("Worker changed during the check")
        tree = s.row("SELECT branch FROM worktrees WHERE path=? AND todo_id=? AND state='owned'", (path, todo))
        ok = bool(tree and data.get("ok") is True and data.get("branch") == tree["branch"]
                  and data.get("head"))
        proof = {"launch": launch["id"], "worker": worker, "session": member["native_session"],
                 "worktree": path, "ok": ok}
        if ok:
            proof.update(head=data["head"], branch=data["branch"])
        else:
            proof["reason"] = data.get("reason") or "Worker checkout does not match owned branch"
        s._event("worker-check:" + uuid4().hex, todo, "worker.checked", proof)
    return proof


def require_check(s, todo, worker, session):
    from .lifecycle import checkout_facts
    launch = _checked_launch(s, todo, worker)
    if not launch or s.row("SELECT 1 FROM actions WHERE worker_id=? AND todo_id=? AND kind='send' "
                           "AND state='confirmed' AND created >= (SELECT created FROM actions WHERE id=?)",
                           (worker, todo, launch["id"])):
        return
    row = s.row("SELECT payload FROM inbox WHERE kind='worker.checked' AND todo_id=? "
                "AND json_extract(payload,'$.launch')=? ORDER BY rowid DESC LIMIT 1", (todo, launch["id"]))
    proof = decode(row["payload"]) if row else {}
    if (not proof.get("ok") or proof["session"] != session or proof["worker"] != worker
            or not s.row("SELECT 1 FROM workers WHERE worker_id=? AND native_session=? AND worktree=?",
                         (worker, session, proof["worktree"]))):
        raise Conflict("Worker not ready: " + proof.get("reason", "run worker-check in the bound session"))
    path = proof["worktree"]
    tree = s.row("SELECT repo,branch FROM worktrees WHERE path=? AND todo_id=? AND state='owned'", (path, todo))
    if not tree or tree["branch"] != proof["branch"] or checkout_facts(tree["repo"], path) != {
            "head": proof["head"], "branch": proof["branch"], "path": path}:
        raise Conflict("Worker checkout changed; repeat worker-check")
