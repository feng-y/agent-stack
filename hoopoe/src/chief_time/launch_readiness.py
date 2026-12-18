"""Record native startup blockers for an already-confirmed, exact Worker launch."""
from .bridge import HCError
from .store import decode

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
