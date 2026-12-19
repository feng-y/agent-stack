"""A managed launch, its exact input and its report are distinct durable facts."""
import re

from .store import Conflict, decode, encode, now

VERSION = 1
_SHA = re.compile(r"[a-f0-9]{40}(?:[a-f0-9]{24})?\Z")


def launch_for_input(s, member, action):
    if (not action or action["todo_id"] != member["todo_id"] or
            action["worker_id"] != member["member_id"] or
            action["state"] not in ("unknown", "confirmed")):
        return None
    launch = s.row("""
        SELECT * FROM actions WHERE todo_id=? AND worker_id=? AND kind='launch'
        AND state='confirmed' AND association='bound'
        AND json_extract(intent,'$.recover_worker') IS NULL ORDER BY created DESC,rowid DESC LIMIT 1
    """, (member["todo_id"], member["member_id"]))
    if not launch or decode(launch["intent"]).get("dispatch_receipts") != VERSION:
        return None
    if action["created"] < launch["created"]:
        return None
    return launch


def input_receipt(s, member, action_id, session, method):
    """Called within the Store transaction, only after native correlation/member checks."""
    action = s.row("SELECT * FROM actions WHERE id=? AND kind='send'", (action_id,))
    launch = launch_for_input(s, member, action)
    if not launch:
        return None
    if (decode(action["target"]) != member["binding"] and
            not (session and action["native_session"] == session)):
        return None
    proof = {"dispatch": launch["id"], "action": action_id, "worker": member["member_id"],
             "session": session, "address": member["address"], "method": method}
    event = "dispatch-input:" + launch["id"] + ":" + action_id
    s._event(event, member["todo_id"], "worker.input_received", proof)
    if action["state"] == "unknown":
        s.db.execute("UPDATE actions SET state='confirmed',receipt=?,updated=? WHERE id=? AND state='unknown'",
                     (encode({"native_input": proof, "transport_uncertain": True}), now(), action_id))
    return proof


def report_receipt(s, member, action_id, candidate, message_id):
    if not candidate or not _SHA.fullmatch(candidate):
        raise Conflict("a completion report must name the full tested candidate SHA")
    proof = input_receipt(s, member, action_id, member.get("native_session"), "worker_ack")
    if not proof:
        raise Conflict("completion must reply to this managed Dispatch's instruction")
    dispatch = proof["dispatch"]
    ident = "dispatch-report:" + dispatch
    data = {**proof, "candidate": candidate, "message": message_id}
    existing = s.row("SELECT payload FROM inbox WHERE id=?", (ident,))
    if existing:
        old = decode(existing["payload"])
        if (old["candidate"], old["message"]) != (candidate, message_id):
            raise Conflict("this Dispatch already reported a candidate; use a new attempt for changed work")
    s._event(ident, member["todo_id"], "worker.candidate_reported", data)


def project(s, todo):
    if not todo:
        return []
    rows = s.rows("""
        SELECT a.id,a.state,a.association,a.target,a.receipt,a.worker_id,w.address,w.observed
        FROM actions a LEFT JOIN workers w ON a.worker_id=w.worker_id
        WHERE a.todo_id=? AND a.kind='launch' AND json_extract(a.intent,'$.dispatch_receipts')=1
        ORDER BY a.created DESC,a.rowid DESC
    """, (todo,))
    views = []
    for row in rows:
        launch = row["id"]
        state = row["state"]
        if state == "unknown":
            state = "start_unconfirmed"
        elif state == "confirmed":
            state = "awaiting_binding" if row["association"] is None else row["association"]
        inp = s.row("SELECT payload FROM inbox WHERE todo_id=? AND kind='worker.input_received' "
                    "AND json_extract(payload,'$.dispatch')=? ORDER BY created,id LIMIT 1", (todo, launch))
        report = s.row("SELECT payload FROM inbox WHERE id=? AND todo_id=?", ("dispatch-report:" + launch, todo))
        evidence = decode(inp["payload"]) if inp else None
        done = decode(report["payload"]) if report else None
        observed = decode(row["observed"]) if row["observed"] else {}
        if state == "bound":
            state = ("candidate_reported" if done else "ended_without_report" if observed.get("status")=="finished"
                     else "input_received" if evidence else "awaiting_input")
        views.append({"id": launch, "state": state, "workerId": row["worker_id"],
                      "address": (evidence or {}).get("address") or row["address"] or (decode(row["receipt"]) or {}).get("address"),
                      "worktree": decode(row["target"]).get("cwd"), "nativeStatus": observed.get("status"),
                      "input": evidence, "report": done})
    return views


def development_observation(s, todo):
    """Observe the current managed HC development input; not a stage verdict."""
    if not todo or s.transferred_out(todo):
        return None
    launch = s.row("""
        SELECT a.id,a.created,a.state,a.association,w.worker_id,w.native_session,
               w.binding,json_extract(a.intent,'$.runtime.kind') AS runtime
          FROM actions a LEFT JOIN workers w ON w.todo_id=a.todo_id AND w.worker_id=a.worker_id
         WHERE a.todo_id=? AND a.kind='launch'
           AND json_extract(a.intent,'$.dispatch_receipts')=1
           AND COALESCE(json_extract(a.intent,'$.runtime.role'),'development')='development'
         ORDER BY a.created DESC,a.rowid DESC LIMIT 1
    """,(todo,))
    if not launch or launch["state"]!="confirmed" or launch["association"]!="bound" or not launch["worker_id"]:
        return None
    route = s.row("SELECT route_state FROM workers WHERE todo_id=? AND worker_id=?", (todo,launch["worker_id"]))
    if not route or route["route_state"]!="bound":
        return None
    # Retain a stable launch identity while fencing old inputs on the same Worker.
    send=s.row("""
        SELECT id,state,updated,target,native_session FROM actions
         WHERE todo_id=? AND worker_id=? AND kind='send' AND created>=?
           AND state IN ('prepared','unknown','confirmed')
         ORDER BY created DESC,rowid DESC LIMIT 1
    """,(todo,launch["worker_id"],launch["created"]))
    if not send or send["state"]=="prepared":
        return None
    session=launch["native_session"]
    if decode(send["target"])!=decode(launch["binding"]) and not (session and session==send["native_session"]):
        return None
    proof=s.row("SELECT payload,created FROM inbox WHERE id=? AND todo_id=? AND kind='worker.input_received'",
                ("dispatch-input:"+launch["id"]+":"+send["id"],todo))
    state,when=("unconfirmed" if send["state"]=="unknown" else "dispatched"),send["updated"]
    if proof:
        data=decode(proof["payload"])
        expected={"dispatch":launch["id"],"action":send["id"],"worker":launch["worker_id"]}
        if all(data.get(k)==v for k,v in expected.items()) and (not session or data.get("session")==session):
            state,when="received",proof["created"]
            report=s.row("SELECT payload,created FROM inbox WHERE id=? AND todo_id=? AND kind='worker.candidate_reported'",
                         ("dispatch-report:"+launch["id"],todo))
            if report and all(decode(report["payload"]).get(k)==v for k,v in expected.items()):
                state,when="candidate_reported",report["created"]
    return {"source":"hc","stage":"development","runtime":launch["runtime"] or decode(launch["binding"])["app"],
            "state":state,"updatedAt":when,"dispatch":send["id"]}


def require_candidate(s, todo, path, candidate):
    last = next((v for v in project(s, todo) if v["worktree"] == path), None)
    if last and ((last["report"] or {}).get("candidate") != candidate or not last["input"]):
        raise Conflict("managed development requires exact input and a candidate report from the current Dispatch")
    return last["id"] if last else None
