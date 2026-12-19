"""Task Inbox messages and their readback from existing native Pipeline receipts."""
import re

from . import delivery, handoff
from .store import Conflict, decode

KIND = "task.feedback"
ROUTED = "SuperAgent Task Feedback"


class Forbidden(Conflict):
    pass


class Invalid(Conflict):
    pass


def owner(s):
    return (handoff.meta(s.root).get("pipeline") or {}).get("ownerTodoId")


def accept(s, todo, body, message_id, *, profile=None, action="", candidate="", evidence="", kind="note"):
    from . import group
    group.human_only(s)
    if (not re.fullmatch(r"[0-9a-f]{32}", message_id) or not body.strip() or len(body) > 16000
            or kind not in ("note", "repair") or len(evidence) > 2000 or len(action) > 200
            or (candidate and not re.fullmatch(r"[0-9a-f]{40}", candidate))
            or (kind == "repair" and not (action and candidate))):
        raise Invalid("Task Feedback requires a message ID and body; repair requires an exact action and candidate")
    ident = "task-feedback:" + message_id
    with s.tx():
        p, t = s.profile(), s.todo(todo)
        if (profile is not None and profile != p["id"]) or p["transfer_id"] or s.transferred_out(todo):
            raise Conflict("Task or Profile ownership changed")
        payload = {"messageId":message_id, "profile":p["id"], "body":body, "kind":kind,
                   "action":action, "candidate":candidate, "evidence":evidence}
        old = s.row("SELECT * FROM inbox WHERE id=?", (ident,))
        if old:
            if old["todo_id"] != todo or any(decode(old["payload"])[k] != v for k,v in payload.items()):
                raise Conflict("message ID belongs to different Task Feedback")
            return receipt(s, old)
        legacy = s.row("SELECT body FROM group_inputs WHERE id=?", (message_id,))
        if legacy:
            if kind != "note" or action or candidate or evidence or legacy["body"] != body:
                raise Conflict("message ID belongs to different content")
            # A pre-upgrade @chief request keeps its original consumer and receipt.
            event = s.row("SELECT settled,created FROM inbox WHERE id=?", ("group:"+message_id,))
            return {"messageId":message_id, "target":"Chief",
                    "state":"processed" if event and event["settled"] else "queued"}
        if s.row("SELECT 1 FROM actions WHERE id=?", (message_id,)):
            raise Conflict("message ID belongs to a Worker instruction")
        if t["status"] in ("completed","cancelled"):
            raise Conflict("Task has ended")
        if kind == "repair" and not {"launch","send","worktree"}.issubset(t["authority"]):
            raise Forbidden("Task has no Development authority")
        s._event(ident, todo, KIND, {**payload, "contract":delivery.contract(t)})
        return receipt(s, s.row("SELECT * FROM inbox WHERE id=?", (ident,)))


def route(s, profile, todo):
    """The SuperAgent timer acknowledges only after Core commits Inbox intake."""
    with s.tx():
        if s.profile()["id"] != profile or s.transferred_out(todo):
            raise Conflict("Task Feedback identity changed")
        return s.db.execute("UPDATE inbox SET settled=1,disposition=? WHERE kind=? AND todo_id=? "
                            "AND settled=0 AND json_extract(payload,'$.profile')=?",
                            (ROUTED,KIND,todo,profile)).rowcount


def pending(s, todo):
    return s.rows("SELECT * FROM inbox WHERE kind=? AND disposition=? AND todo_id=? "
                  "AND json_extract(payload,'$.profile')=? ORDER BY created,rowid",
                  (KIND,ROUTED,todo,s.profile()["id"]))


def has_repair(s,todo):
    return any(decode(row["payload"])["kind"] == "repair" for row in pending(s,todo))


def receipt(s,row):
    data = decode(row["payload"])
    message = data["messageId"]
    todo = row["todo_id"]
    result = {"messageId":message,"target":"Task","taskId":s.root.name,"todoId":todo,"profileId":data["profile"],
              "acceptedAt":row["created"],"state":"received"}
    if data["action"]:
        result["relatedAction"] = data["action"]
    if data["candidate"]:
        result["relatedCandidate"] = data["candidate"]
    if data["evidence"]:
        result["evidence"] = data["evidence"]
    if row["disposition"] == "stale":
        result["state"] = "feedback_stale"
    elif row["disposition"] == "no route":
        result["state"] = "feedback_no_route"
    elif row["disposition"] == ROUTED:
        if not s.row("SELECT 1 FROM inbox WHERE id=?", ("native-pipeline:"+todo,)):
            result["state"] = "feedback_no_route"
        else:
            result["state"] = "feedback_waiting"
    repair = s.row("SELECT id,payload FROM inbox WHERE todo_id=? AND kind='pipeline.native_repair_requested' "
                   "AND json_extract(payload,'$.feedback')=?", (todo,message))
    if repair:
        result.update(state="feedback_repair_queued", repair=repair["id"])
    dispatch = s.row("SELECT d.payload,d.id FROM inbox d, json_each(d.payload,'$.feedback') f "
                     "WHERE d.todo_id=? AND d.kind='pipeline.native_dispatch' AND f.value=?",
                     (todo,message))
    if dispatch:
        turn = dispatch["id"].removeprefix("native-pipeline-dispatch:")
        native = decode(dispatch["payload"])
        result.update(state="feedback_dispatch_pending", dispatch=turn)
        if native.get("inputReceipt"):
            result.update(state="feedback_input_received", inputReceipt=native["inputReceipt"])
    if repair:
        repair_data = decode(repair["payload"])
        active = repair_data["plan"] + "-r" + str(repair_data["round"])
        verified = s.row("SELECT kind,payload FROM inbox WHERE todo_id=? AND (id=? OR "
                         "(kind='pipeline.native_verified' AND id IN (?,?))) ORDER BY created DESC,rowid DESC LIMIT 1",
                         (todo,active+":local-review",active+":review",active+":verification"))
        if verified:
            proof = decode(verified["payload"])
            result.update(state="feedback_verified", candidate=proof["candidate"],
                          verification=proof.get("receipt") or proof["artifact"],
                          verificationStage="local-review" if verified["kind"] == "pipeline.native_local_review" else "review")
    return result


def current_candidate(s,todo):
    return s.row("SELECT json_extract(i.payload,'$.candidate') AS candidate, "
                "json_extract(i.payload,'$.turn') AS action FROM inbox i JOIN phases p ON "
                "p.todo_id=i.todo_id AND EXISTS (SELECT 1 FROM json_each(p.evidence) "
                "WHERE value=json_extract(i.payload,'$.receipt')) "
                "WHERE i.todo_id=? AND i.kind='pipeline.native_verified' AND p.ordinal=0 "
                "AND p.status='completed' ORDER BY i.created DESC,i.rowid DESC LIMIT 1", (todo,))


def timeline(s,todo,limit):
    rows = []
    for row in s.rows("SELECT * FROM inbox WHERE kind=?"+(" AND todo_id=?" if todo else "")
                      +" ORDER BY created DESC,rowid DESC LIMIT ?", (KIND,todo,limit) if todo else (KIND,limit)):
        got = receipt(s,row)
        rows.append({"id":"input:"+got["messageId"],"kind":"human_input","speaker":"Human",
                     "target":"Task","todo":row["todo_id"],"body":decode(row["payload"])["body"],"created":row["created"],
                     "state":got["state"],"feedback_receipt":got})
    return rows
