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
    repair = decode(action["intent"]).get("repair_of")
    if repair:
        bound = s.row("SELECT native_session,worktree FROM workers WHERE todo_id=? AND worker_id=? "
                      "AND route_state='bound'", (member["todo_id"], member["member_id"]))
        if (not session or action["native_session"] != session or member.get("native_session") != session
                or not bound or bound["native_session"] != session
                or bound["worktree"] != decode(launch["target"]).get("cwd")):
            return None
    dispatch = action["id"] if repair else launch["id"]
    proof = {"dispatch": dispatch, "action": action_id, "worker": member["member_id"],
             "session": session, "address": member["address"], "method": method}
    event = "dispatch-input:" + dispatch + ":" + action_id
    s._event(event, member["todo_id"], "worker.input_received", proof)
    if action["state"] == "unknown":
        s.db.execute("UPDATE actions SET state='confirmed',receipt=?,updated=? WHERE id=? AND state='unknown'",
                     (encode({"native_input": proof, "transport_uncertain": True}), now(), action_id))
    return proof


def report_receipt(s, member, action_id, candidate, message_id):
    if not candidate or not _SHA.fullmatch(candidate):
        raise Conflict("a completion report must name the full tested candidate SHA")
    action = s.row("SELECT * FROM actions WHERE id=? AND kind='send'", (action_id,))
    repair = decode(action["intent"]).get("repair_of") if action else None
    if repair:
        if action["state"] != "confirmed":
            raise Conflict("repair input is unconfirmed; verify the exact instruction before reporting")
        prior = s.row("SELECT payload FROM inbox WHERE id=? AND todo_id=?",
                      ("dispatch-report:" + repair, member["todo_id"]))
        if not prior or decode(prior["payload"])["candidate"] == candidate:
            raise Conflict("repair completion must name a new candidate, not the predecessor candidate")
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


def review_message(batch):
    if (not isinstance(batch, dict) or set(batch) != {"sha", "comments"}
            or not isinstance(batch["sha"], str) or not _SHA.fullmatch(batch["sha"])
            or not isinstance(batch["comments"], list) or not batch["comments"]
            or len(encode(batch).encode()) > 16000):
        raise Conflict("review requires one full SHA and a nonempty list of comments (16 KB maximum)")
    for item in batch["comments"]:
        if (not isinstance(item, dict) or set(item) != {"path", "line", "body"}
                or type(item["line"]) is not int or item["line"] < 1
                or not all(isinstance(item[k], str) and item[k].strip() and "\x00" not in item[k]
                           for k in ("path", "body"))
                or any(part in ("", ".", "..") for part in item["path"].split("/"))):
            raise Conflict("each review comment requires a relative path, positive line and body")
    return "Review feedback for one commit. Address together and report a new tested commit.\n" + encode(batch)


def guard_repair(s, todo, worker, predecessor, *, ignore=None, review=None):
    """Admit one explicit same-Worker revision of the current reported attempt."""
    current = next((v for v in project(s, todo) if v["id"] != ignore), None)
    # A failed or cancelled send disappears from project and may reuse its ID.
    # An unresolved or successful send is not a second authorization.
    owner = s.row("SELECT worktree,native_session FROM workers WHERE todo_id=? AND worker_id=? "
                  "AND route_state='bound'", (todo, worker))
    if (not predecessor or not current or current["id"] != predecessor or not current["input"]
            or not current["report"] or current["workerId"] != worker or not owner
            or current["worktree"] != owner["worktree"] or not owner["native_session"]
            or (current["input"].get("session") and current["input"]["session"] != owner["native_session"])):
        raise Conflict("repair must name the current reported Dispatch on this Worker and worktree")
    launch = s.row("SELECT intent FROM actions WHERE todo_id=? AND worker_id=? "
                   "AND kind='launch' AND state='confirmed' AND association='bound' "
                   "AND json_extract(intent,'$.dispatch_receipts')=1 "
                   "ORDER BY created DESC,rowid DESC LIMIT 1", (todo, worker))
    if not launch or (decode(launch["intent"]).get("runtime") or {}).get("role", "development") != "development":
        raise Conflict("repair requires the managed development Worker")
    if review is not None:
        from .lifecycle import checkout_facts
        review_message(review)
        tree = s.row("SELECT repo,branch FROM worktrees WHERE path=? AND todo_id=? AND state='owned'",
                     (current["worktree"], todo))
        facts = tree and checkout_facts(tree["repo"], current["worktree"])
        if (not facts or facts["branch"] != tree["branch"] or facts["head"] != review["sha"]
                or current["report"]["candidate"] != review["sha"]):
            raise Conflict("review must match the reported candidate and owned worktree HEAD")
    from .handoff import meta
    from . import pipeline
    spec = meta(s.root).get("pipeline")
    if spec and spec.get("id") == pipeline.ROOK and spec.get("ownerTodoId") == todo:
        if not s.row("SELECT 1 FROM worktrees WHERE path=? AND todo_id=? AND state='owned'",
                     (current["worktree"], todo)):
            raise Conflict("repair requires the Todo's owned worktree")
        if pipeline.project(s, spec)["stages"][0]["status"] != "active":
            raise Conflict("reopen Development before dispatching a repair")


def project(s, todo):
    if not todo:
        return []
    current_goal_revision = s.todo(todo)["work_revision"]
    rows = s.rows("""
        SELECT a.id,a.state,a.association,a.target,a.receipt,a.worker_id,w.address,w.observed,
               a.created,a.rowid AS ordering
        FROM actions a LEFT JOIN workers w ON a.worker_id=w.worker_id
        WHERE a.todo_id=? AND (a.goal_revision IS NULL OR a.goal_revision=?) AND a.kind='launch' AND json_extract(a.intent,'$.dispatch_receipts')=1
        ORDER BY a.created DESC,a.rowid DESC
    """, (todo,current_goal_revision))
    repairs = s.rows("""
        SELECT a.id,a.state,a.target,a.worker_id,w.address,w.observed,
               a.created,a.rowid AS ordering,json_extract(a.intent,'$.repair_of') AS predecessor
        FROM actions a LEFT JOIN workers w ON a.worker_id=w.worker_id
        WHERE a.todo_id=? AND (a.goal_revision IS NULL OR a.goal_revision=?) AND a.kind='send' AND json_extract(a.intent,'$.repair_of') IS NOT NULL
          AND a.state IN ('prepared','unknown','confirmed')
    """, (todo,current_goal_revision))
    views = {}
    for row in sorted(rows + repairs, key=lambda r: (r["created"], r["ordering"])):
        dispatch = row["id"]
        prior = views.get(row.get("predecessor"))
        if row.get("predecessor") and not prior:
            continue  # an unprojectable predecessor must never create a new attempt
        state = row["state"]
        if state == "prepared" and prior:
            state = "input_prepared"
        elif state == "unknown":
            state = "input_unconfirmed" if prior else "start_unconfirmed"
        elif state == "confirmed":
            state = "bound" if prior else (row["association"] or "awaiting_binding")
        inp = s.row("SELECT payload FROM inbox WHERE todo_id=? AND kind='worker.input_received' "
                    "AND json_extract(payload,'$.dispatch')=? ORDER BY created,id LIMIT 1", (todo, dispatch))
        report = s.row("SELECT payload FROM inbox WHERE id=? AND todo_id=?", ("dispatch-report:" + dispatch, todo))
        evidence = decode(inp["payload"]) if inp else None
        done = decode(report["payload"]) if report else None
        observed = decode(row["observed"]) if row["observed"] else {}
        if state == "bound":
            state = ("candidate_reported" if done else "ended_without_report" if observed.get("status")=="finished"
                     else "input_received" if evidence else "awaiting_input")
        view = {"id": dispatch, "state": state, "workerId": row["worker_id"],
                "address": (evidence or {}).get("address") or row["address"] or (decode(row.get("receipt")) or {}).get("address"),
                "worktree": prior["worktree"] if prior else decode(row["target"]).get("cwd"),
                "nativeStatus": observed.get("status"), "input": evidence, "report": done}
        if prior:
            view["retryOf"] = prior["id"]
        views[dispatch] = view
    return list(reversed(views.values()))


def development_observation(s, todo, *, ignore=None):
    """Observe the current managed HC development input; not a stage verdict."""
    if not todo or not s.row("SELECT 1 FROM todos WHERE id=?",(todo,)) or s.transferred_out(todo):
        return None
    launch = s.row("""
        SELECT a.id,a.created,a.state,a.association,w.worker_id,w.native_session,
               w.binding
          FROM actions a LEFT JOIN workers w ON w.todo_id=a.todo_id AND w.worker_id=a.worker_id
         WHERE a.todo_id=? AND (a.goal_revision IS NULL OR a.goal_revision=?) AND a.kind='launch'
           AND json_extract(a.intent,'$.dispatch_receipts')=1
           AND COALESCE(json_extract(a.intent,'$.runtime.role'),'development')='development'
         ORDER BY a.created DESC,a.rowid DESC LIMIT 1
    """,(todo,s.todo(todo)["work_revision"]))
    if not launch or launch["state"]!="confirmed" or launch["association"]!="bound" or not launch["worker_id"]:
        return None
    route = s.row("SELECT route_state FROM workers WHERE todo_id=? AND worker_id=?", (todo,launch["worker_id"]))
    if not route or route["route_state"]!="bound":
        return None
    # Once an explicit repair exists, routine notes cannot replace its UI proof.
    # For original launches, retain legacy observation of their latest input.
    send=s.row("""
        SELECT id,state,updated,target,native_session,intent FROM actions
         WHERE todo_id=? AND worker_id=? AND kind='send' AND created>=?
           AND state IN ('prepared','unknown','confirmed') AND json_extract(intent,'$.ciFeedback') IS NULL AND id IS NOT ?
         ORDER BY (json_extract(intent,'$.repair_of') IS NOT NULL) DESC,created DESC,rowid DESC LIMIT 1
    """,(todo,launch["worker_id"],launch["created"],ignore))
    if not send or send["state"]=="prepared":
        return None
    session=launch["native_session"]
    if decode(send["target"])!=decode(launch["binding"]) and not (session and session==send["native_session"]):
        return None
    attempt=send["id"] if decode(send["intent"]).get("repair_of") else launch["id"]
    proof=s.row("SELECT payload,created FROM inbox WHERE id=? AND todo_id=? AND kind='worker.input_received'",
                ("dispatch-input:"+attempt+":"+send["id"],todo))
    state,when=("unconfirmed" if send["state"]=="unknown" else "dispatched"),send["updated"]
    if proof:
        data=decode(proof["payload"])
        expected={"dispatch":attempt,"action":send["id"],"worker":launch["worker_id"]}
        if all(data.get(k)==v for k,v in expected.items()) and (not session or data.get("session")==session):
            state,when="received",proof["created"]
            report=s.row("SELECT payload,created FROM inbox WHERE id=? AND todo_id=? AND kind='worker.candidate_reported'",
                         ("dispatch-report:"+attempt,todo))
            if report and all(decode(report["payload"]).get(k)==v for k,v in expected.items()):
                state,when="candidate_reported",report["created"]
    return {"source":"hc","stage":"development","runtime":decode(launch["binding"]).get("app") or "unknown",
            "state":state,"updatedAt":when,"dispatch":send["id"]}


def require_candidate(s, todo, path, candidate):
    last = next((v for v in project(s, todo) if v["worktree"] == path), None)
    if last and ((last["report"] or {}).get("candidate") != candidate or not last["input"]):
        raise Conflict("managed development requires exact input and a candidate report from the current Dispatch")
    return last["id"] if last else None


class CiReadbackPending(Conflict):
    """The original candidate is still current, but the forge has not confirmed its checks."""


def ci_feedback(s, todo, *, queued=None, ignore=None):
    """Pin the current CI readback to the reported input, never a replacement route."""
    from . import pipeline_observed
    from .store import route_epoch
    facts = pipeline_observed.current(s, todo)
    ci, merge = facts.get("ci", {}), facts.get("merge", {})
    confirmed = ci.get("confirmed") and merge.get("confirmed")
    if merge.get("status") != "opened" or (confirmed and ci.get("status") != "blocked"):
        return None
    if not confirmed and not queued:
        return None
    t = s.todo(todo)
    if not s.ready(t) or "send" not in t["authority"]:
        return None
    dispatch = next((d for d in project(s, todo) if d["id"] != ignore), None)
    if not dispatch or dispatch["state"] != "candidate_reported" or not dispatch["worktree"]:
        return None
    report = dispatch["report"]
    if report["candidate"] != merge["candidate"] or report["worker"] != dispatch["workerId"]:
        return None
    observed = development_observation(s, todo, ignore=ignore)
    if not observed or observed["state"] != "candidate_reported" or observed["dispatch"] != report["action"]:
        return None
    owner = s.row("""
        SELECT w.binding,w.worktree,w.native_session,a.target FROM workers w JOIN actions a
          ON a.worker_id=w.worker_id AND a.todo_id=w.todo_id
         WHERE w.todo_id=? AND w.worker_id=? AND w.route_state='bound' AND a.id=?
    """, (todo, report["worker"], report["action"]))
    if (not owner or owner["worktree"] != dispatch["worktree"] or not owner["native_session"]
            or owner["native_session"] != report["session"] or decode(owner["binding"]) != decode(owner["target"])):
        return None
    pin = {"todo": todo, "goalRevision": t["work_revision"], "candidate": merge["candidate"],
           "dispatch": dispatch["id"], "worktree": dispatch["worktree"], "workerId": report["worker"],
           "address": report["address"], "routeEpoch": route_epoch(decode(owner["binding"])),
           "pipeline": merge["pipeline"], "base": merge["base"]}
    if not confirmed:
        if all(queued.get(key) == value for key, value in pin.items()):
            raise CiReadbackPending("CI readback is unconfirmed")
        return None
    if queued is None and _can_repair_ci(s, t):
        try:
            guard_repair(s, todo, report["worker"], dispatch["id"])
        except Conflict:
            pin["canRepair"] = False
        else:
            pin["canRepair"] = True
    return {**pin, "checks": ci["checks"]}


def _can_repair_ci(s, t):
    from .native_pipeline import DEVELOPMENT
    return DEVELOPMENT.issubset(t["authority"]) and not s.row(
        "SELECT 1 FROM inbox WHERE id=?", ("native-pipeline:"+t["id"],))


def guard_ci_feedback(s, todo, worker, expected, *, repair_of=None, prepared_action_id=None):
    current = ci_feedback(s, todo, queued=expected, ignore=prepared_action_id)
    if not current or worker != current["workerId"] or not expected.get("checks"):
        raise Conflict("CI feedback no longer matches the reported candidate and Worker")
    # Only the checks named in the message are pinned. Other jobs may finish while the Worker is busy.
    current["checks"] = {name: current["checks"].get(name) for name in expected["checks"]}
    if current != expected:
        raise Conflict("CI feedback no longer matches the reported candidate and Worker")
    if repair_of is not None and (not _can_repair_ci(s, s.todo(todo)) or repair_of != current["dispatch"]
                                  or not any(job and job["status"] == "failed" for job in current["checks"].values())):
        raise Conflict("CI repair requires Development authority and a failed job on the original Dispatch")
