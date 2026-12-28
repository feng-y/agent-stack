"""Task Inbox messages and their readback from existing native Pipeline receipts."""
import re

from . import bound_chief, delivery, handoff, runtime_catalog, superagent_effects
from .store import Conflict, decode, now

KIND = "task.feedback"
ROUTED = "SuperAgent Task Feedback"
HC_ROUTED = "HC Chief Task Feedback"
CHIEF_ROUTED = "Chief Task Feedback"
CHIEF_WAITING = "Task Feedback waiting for Chief"
HC_PREFIX = "task-feedback-chief:"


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
        if kind == "repair" and not s.row("SELECT 1 FROM inbox WHERE id=?", ("native-pipeline:"+todo,)):
            raise Conflict("Core runs no Pipeline for this Task that could repair it")
        s._event(ident, todo, KIND, {**payload, "goal_revision":t["work_revision"],
                                     "contract":delivery.contract(t)})
        # The canonical note and its Chief event commit together.
        route = _chief_route(s)
        if kind == "note" and not _execution_lane(s,todo):
            if route == "native" and p["binding"]:
                _deliver_to_chief(s,todo,ident,payload,HC_ROUTED)
            elif route == "superagent" and _owns_superagent_feedback(s,todo):
                _deliver_to_chief(s,todo,ident,payload,CHIEF_ROUTED)
            elif not p["binding"] and "launch" in t["authority"] and _workbench_owner(s) == todo:
                s.db.execute("UPDATE inbox SET disposition=? WHERE id=?", (CHIEF_WAITING,ident))
        return receipt(s, s.row("SELECT * FROM inbox WHERE id=?", (ident,)))


def _deliver_to_chief(s,todo,ident,payload,disposition):
    message = payload["messageId"]
    s._event(HC_PREFIX+message, todo, "human.message",
             {"message_id":message, "body":payload["body"], "source":"Task feedback note; existing authority only",
              "feedbackAction":payload["action"], "feedbackCandidate":payload["candidate"],
              "feedbackEvidence":payload["evidence"]})
    s.db.execute("UPDATE inbox SET settled=1,disposition=? WHERE id=?", (disposition,ident))


def _workbench_owner(s):
    metadata = handoff.meta(s.root)
    if metadata.get("creationFingerprint"):
        return (metadata.get("pipeline") or {}).get("ownerTodoId")
    return None


def _execution_lane(s,todo):
    return s.row("SELECT 1 FROM inbox WHERE id IN (?,?)", ("direct-runtime:"+todo,"native-pipeline:"+todo))


def _owns_superagent_feedback(s,todo):
    if _workbench_owner(s) != todo:
        return False
    try:
        return bound_chief.supported(runtime_catalog.bindings(s.root).get("chief",{}))
    except Conflict:
        return False


def resume_chief_feedback(s):
    # Commit the same carrier as intake before the bridge hands it to SuperAgent.
    with s.tx(allow_frozen=True):
        p = s.profile()
        if p["mode"] != "auto" or p["transfer_id"]:
            return
        rows = s.rows("SELECT id,todo_id,payload FROM inbox WHERE kind=? AND disposition=? AND settled=0 "
                      "AND json_extract(payload,'$.profile')=? ORDER BY created,rowid", (KIND,CHIEF_WAITING,p["id"]))
        if not rows:
            return
        todo = _workbench_owner(s)
        if not todo or _execution_lane(s,todo):
            return
        t = s.todo(todo)
        if not s.ready(t) or "launch" not in t["authority"]:
            return
        route = _chief_route(s)
        if route == "superagent" and p["health"] == "superagent" and not p["binding"] and _owns_superagent_feedback(s,todo):
            disposition = CHIEF_ROUTED
        elif route == "native" and p["binding"]:
            disposition = HC_ROUTED
        else:
            return
        for row in rows:
            if row["todo_id"] == todo:
                _deliver_to_chief(s,todo,row["id"],decode(row["payload"]),disposition)


def _chief_route(s):
    from .store import engine
    try:
        return engine(s.root)
    except Conflict:
        # Broken runtime metadata is not a reason to lose an operator note.
        # Keep it durable and do not guess a recipient.
        return None


def repair_requested(s, todo):
    """The user said what to change on the current Goal and no repair took it up yet."""
    revision = s.todo(todo)["work_revision"]
    return any((payload := decode(r["payload"]))["kind"] == "repair" and payload.get("goal_revision") == revision
               for r in s.rows("SELECT payload FROM inbox WHERE kind=? AND todo_id=? AND (settled=0 OR disposition=?)", (KIND, todo, ROUTED)))


def route(s, profile, todo):
    """The SuperAgent timer acknowledges only after Core commits Inbox intake."""
    with s.tx():
        if s.profile()["id"] != profile or s.transferred_out(todo):
            raise Conflict("Task Feedback identity changed")
        return s.db.execute("UPDATE inbox SET settled=1,disposition=? WHERE kind=? AND todo_id=? "
                            "AND settled=0 AND json_extract(payload,'$.profile')=? "
                            "AND (disposition IS NOT ? OR ?)",
                            (ROUTED,KIND,todo,profile,CHIEF_WAITING,bool(_execution_lane(s,todo)))).rowcount


def pending(s, todo):
    return s.rows("SELECT * FROM inbox WHERE kind=? AND disposition=? AND todo_id=? "
                  "AND json_extract(payload,'$.profile')=? ORDER BY created,rowid",
                  (KIND,ROUTED,todo,s.profile()["id"]))


def has_repair(s,todo):
    revision=s.todo(todo)["work_revision"]
    return any((payload := decode(row["payload"]))["kind"] == "repair" and
               payload.get("goal_revision") == revision for row in pending(s,todo))


def _superagent_receipt(s, result, todo, event_id):
    event = superagent_effects.feedback_event(s, todo, "hoopoe:inbox:"+event_id)
    result["state"] = "feedback_chief_queued"
    if not event:
        return
    state = event["state"]
    ack = event.get("ack") or {}
    if ack.get("runId"):
        result["supervisionRun"] = ack["runId"]
    if state == "done" and ack.get("outcome") == "done":
        result["state"] = "feedback_chief_settled"
        if event.get("summary"):
            result["supervisionReply"] = event["summary"]
            result["supervisionSettledAt"] = ack["at"]/1000
    elif state == "claimed" and (event.get("claim") or {}).get("until",0) > now()*1000:
        result["state"] = "feedback_chief_claimed"
    elif state == "deferred":
        result["state"] = "feedback_chief_deferred"
    elif state in ("retry","failed"):
        result["state"] = "feedback_chief_retry" if state == "retry" else "feedback_chief_blocked"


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
    if row["disposition"] in (HC_ROUTED,CHIEF_ROUTED):
        carrier = s.row("SELECT i.settled,i.disposition,i.wake_id,w.state,w.claimed FROM inbox i "
                        "LEFT JOIN wakes w ON i.wake_id=w.id WHERE i.id=? AND i.todo_id=?",
                        (HC_PREFIX+message,todo))
        if not carrier:
            result["state"] = "feedback_no_route"
        elif carrier["settled"] and carrier["state"] == "settled" and carrier["claimed"]:
            result.update(state="feedback_chief_settled", supervisionWake=carrier["wake_id"])
        elif carrier["disposition"] == "superagent" or (not carrier["settled"] and _chief_route(s) == "superagent"):
            _superagent_receipt(s,result,todo,HC_PREFIX+message)
        elif carrier["settled"]:
            result["state"] = "feedback_no_route"
        elif carrier["state"] == "running" and carrier["claimed"]:
            result.update(state="feedback_chief_claimed", supervisionWake=carrier["wake_id"])
        elif carrier["state"] == "uncertain" and not carrier["claimed"]:
            wake = s.row("SELECT * FROM wakes WHERE id=?", (carrier["wake_id"],))
            result["state"] = "feedback_chief_blocked" if s.unclaimed_wake_exhausted(wake) else "feedback_chief_queued"
        else:
            result["state"] = "feedback_chief_queued"
        return result
    if row["disposition"] == CHIEF_WAITING:
        result["state"] = "feedback_chief_waiting"
    elif row["disposition"] == "stale":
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
    dispatch = next((e for e in superagent_effects.dispatches(s,todo) if message in e["input"]["feedback"]
                     and (e["state"],e.get("settledBy")) != ("failed","status")), None)  # not one the host withdrew
    if dispatch:
        turn = dispatch["input"]["turn"]
        result.update(state="feedback_dispatch_pending", dispatch=turn)
        received = s.row("SELECT payload FROM inbox WHERE id=? AND todo_id=?", ("native-input:"+turn,todo))
        if received:
            result.update(state="feedback_input_received", inputReceipt=decode(received["payload"]))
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
                "p.todo_id=i.todo_id AND p.goal_revision=? AND EXISTS (SELECT 1 FROM json_each(p.evidence) "
                "WHERE value=json_extract(i.payload,'$.receipt')) "
                "WHERE i.todo_id=? AND i.kind='pipeline.native_verified' AND p.ordinal=0 "
                "AND p.status='completed' ORDER BY i.created DESC,i.rowid DESC LIMIT 1",
                (s.todo(todo)["work_revision"], todo))


def timeline(s,todo,limit):
    rows = []
    replies = set()
    for row in s.rows("SELECT * FROM inbox WHERE kind=?"+(" AND todo_id=?" if todo else "")
                      +" ORDER BY created DESC,rowid DESC LIMIT ?", (KIND,todo,limit) if todo else (KIND,limit)):
        got = receipt(s,row)
        run = got.get("supervisionRun")
        relation = "chief-run:"+run if run else None
        rows.append({"id":"input:"+got["messageId"],"kind":"human_input","speaker":"Human",
                     "target":"Task","todo":row["todo_id"],"body":decode(row["payload"])["body"],"created":row["created"],
                     "state":got["state"],"feedback_receipt":got,"relation":relation})
        if run and run not in replies and got.get("supervisionReply"):
            replies.add(run)
            rows.append({"id":relation,"kind":"native_reply","speaker":"Chief","target":"Task",
                         "todo":row["todo_id"],"body":got["supervisionReply"],"created":got["supervisionSettledAt"],
                         "state":got["state"],"relation":relation})
    return rows
