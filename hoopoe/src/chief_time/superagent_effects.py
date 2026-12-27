"""Read-only view of the Effects SuperAgent committed (superagent/README.md, "Committed reads")."""
from contextlib import closing
import json
import sqlite3
from urllib.parse import quote


def _records(s, where, args=(), *, document_scope="superagent-effect"):
    path = s.root/"superagent"/"superagent.db"
    if not path.is_file():
        return []
    with closing(sqlite3.connect("file:"+quote(str(path))+"?mode=ro", uri=True)) as db:
        # The Core is still creating the file: nothing is committed yet.
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'superagent_document_v1'").fetchone():
            return []
        rows = db.execute("SELECT content FROM superagent_document_v1 "
                          "WHERE document_scope = ? AND owner_id = ? AND " + where, (document_scope, s.profile()["id"], *args)).fetchall()
    return [json.loads(content) for content, in rows]


def feedback_event(s, todo, event_id):
    scope = "json_extract(content,'$.scope.module')='hoopoe' AND json_extract(content,'$.scope.workRef')=?"
    events = _records(s, scope + " AND json_extract(content,'$.eventId')=?", (todo, event_id),
                      document_scope="superagent-event")
    if not events:
        return None
    event = events[0]
    run_id = (event.get("ack") or {}).get("runId")
    if event["state"] == "done" and run_id:
        runs = _records(s, scope + " AND json_extract(content,'$.runId')=? "
                        "AND json_extract(content,'$.state')='completed'", (todo, run_id),
                        document_scope="superagent-run")
        if runs:
            event["summary"] = runs[0].get("outcome")
    return event


def dispatches(s, todo):
    """The `hoopoe.dispatch` records of this Profile's Todo; SuperAgent is their only writer."""
    return [r for r in _records(s, "json_extract(content,'$.kind')='hoopoe.dispatch'")
            if (r["scope"]["module"], r["scope"].get("workRef")) == ("hoopoe-followup", todo)]


def unsettled(s):
    """Todos with a dispatch or merge request of the Chief that has no outcome yet. Ended or paused, they still need it settled."""
    return {r["scope"].get("workRef") for r in _records(
        s, "json_extract(content,'$.kind') IN ('hoopoe.dispatch','hoopoe.open_mr')"
           " AND json_extract(content,'$.state') IN ('pending','claimed','unknown') AND json_extract(content,'$.scope.module')='hoopoe'")}


def queued_sends(s):
    """Share one lazy read per response. An absent attempt can still have a pending Effect."""
    pending = None

    def queued(a):
        nonlocal pending
        if a["kind"] == "send" and a["state"] == "prepared" and a["sender"] == "human":
            return True
        if a["kind"] != "send" or a["state"] not in ("absent", "cancelled"):
            return False
        if pending is None:
            from .superagent_bridge import action_id
            pending = {(r["scope"].get("workRef"), action_id(r["operationId"]))
                       for r in _records(s, "json_extract(content,'$.kind')='hoopoe.send'")
                       if r["scope"]["module"] == "hoopoe" and r["state"] == "pending"}
        return (a["todo_id"], a["id"]) in pending

    return queued
