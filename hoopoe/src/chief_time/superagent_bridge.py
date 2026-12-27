"""SuperAgent host bridge: one JSON request on stdin, one JSON reply on stdout.

Exit 0 answers the request, 2 rejects it, 3 means the external outcome is unknown.
"""
import fcntl
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path

from .bridge import HC, HCError
from .store import Conflict, Store, decode, engine, environment_evidence_matches, native_prompt, route_epoch

from .acceptance import TEST_COMMANDS

CHECKS = (("git", "diff"), ("git", "log"), ("git", "status"), ("git", "show")) + TEST_COMMANDS
TAIL = 6000
ENVIRONMENT_CLI, ENVIRONMENT_GUARD = "agent_environment.py", "rm-root-guard.py"
# Each Pipeline operation and the Todo authorities that admit it.
PIPELINE_AUTHORITY = {"merge": {"merge"}, "review": {"merge", "accept"}, "phase": {"merge", "accept"},
                      "reconcile": {"merge", "accept"}, "spec": {"launch", "send", "rook"}}


class Rejected(Exception):
    pass


def managed_store(root):
    if not root or not os.path.isabs(root):
        raise Rejected("an absolute Profile root is required")
    if engine(root) != "superagent":
        raise Rejected("this Profile is not on the SuperAgent engine")
    return Store(Path(root).resolve())


# The Effect goes back to pending without spending its attempt; nothing was called.
DEFERRED = {"status": "deferred"}


def paused(store):
    """A person paused this Profile; an exported Profile is fenced instead."""
    p = store.profile()
    return p["mode"] != "auto" and not p["transfer_id"]


def poll(req):
    """One fact pass of the native driver without its wake and send steps."""
    from . import check_jobs, chief_dispatch, cli, dispatch_receipts, followup, identity, retirement, superagent_effects, worker_inbox
    from . import group as group_chat
    store = managed_store(req["root"])
    before = store.profile()
    if before["mode"] != "stopped":
        hc = HC()
        identity.reconcile(store, hc)
        group_chat.sync(store, hc)
        cli.observe_workers(store, hc)
        worker_inbox.collect_waits(store, hc)
        if before["mode"] == "auto":
            retirement.advance(store, hc)
    p = store.profile()
    active = p["mode"] == "auto"
    controls = ("effect.resolve", "native.decision")
    chief_dispatch.acknowledge_lanes(store)
    check_jobs.reconcile(store)
    events = [e for e in store.pending_events(controls) if active or e["kind"] in controls]
    todos = []
    if active:
        todos = store.rows("SELECT id FROM todos WHERE status NOT IN ('completed','cancelled') ORDER BY id")
    elif p["mode"] == "manual":
        # A Worker reply can confirm an unknown send; its Effect still needs this scope to settle by status.
        # shortcut: such a Todo stays listed while live after its Effect settles; prune if manual polls grow slow.
        todos = store.rows("SELECT DISTINCT a.todo_id AS id FROM actions a JOIN todos t ON t.id=a.todo_id"
                           " WHERE a.sender='human' AND a.kind='send' AND (a.state='unknown' OR (a.state='confirmed'"
                           " AND json_extract(a.receipt,'$.transport_uncertain') AND t.status NOT IN ('completed','cancelled')))"
                           " ORDER BY id")
    # shortcut: every ended Todo that ever got a person's native decision stays listed; prune if this list grows large.
    # An ended Todo with an unknown person send is listed until its send settles.
    settling = store.rows("SELECT DISTINCT i.todo_id AS id FROM inbox i JOIN todos t ON t.id=i.todo_id"
                          " WHERE i.kind='native.decision' AND t.status IN ('completed','cancelled')"
                          " UNION SELECT a.todo_id FROM actions a JOIN todos t ON t.id=a.todo_id WHERE a.sender='human'"
                          " AND a.kind='send' AND a.state='unknown' AND t.status IN ('completed','cancelled') ORDER BY id")
    delivery_todos = []
    if active and not p["transfer_id"]:
        delivery_todos = [r["id"] for r in store.rows(
            "SELECT DISTINCT d.todo_id AS id FROM delivery_targets d JOIN todos t ON t.id=d.todo_id"
            " WHERE t.status NOT IN ('completed','cancelled') ORDER BY d.todo_id")]
    return {"profile": p["id"], "mode": p["mode"], "todos": [r["id"] for r in todos],
            "ciFeedback": [fact for todo in delivery_todos if (fact := dispatch_receipts.ci_feedback(store, todo))],
            "deliveryTodos": delivery_todos, "followupTasks": followup.targets(store),
            "settling": sorted({r["id"] for r in settling} | superagent_effects.unsettled(store)),
            "lanes": chief_dispatch.lanes(store),
            "human": human_sends(store) if p["mode"] != "stopped" else [],
            "receiptChecks": worker_inbox.pending_receipts(store),
            "events": [{"id": e["id"], "todo": e["todo_id"], "topic": e["topic_id"], "kind": e["kind"],
                        "payload": decode(e["payload"]), "created": e["created"]} for e in events]}


def human_sends(store):
    """The first queued person message per Todo; later ones wait in FIFO order."""
    out, seen = [], set()
    for a in store.queued_human():
        todo = a["todo_id"]
        if todo in seen:
            continue
        t = store.todo(todo)
        if t["status"] in ("completed", "cancelled"):
            continue
        if store.row("SELECT id FROM actions WHERE todo_id=? AND state='unknown' LIMIT 1", (todo,)):
            continue
        seen.add(todo)
        out.append({"id": a["id"], "todo": todo, "address": a["target"]["address"],
                    "message": a["intent"]["message"], "revision": a["revision"]})
    return out


def ack(req):
    managed_store(req["root"]).hand_to_superagent(list(req["ids"]))
    return {"acked": len(req["ids"])}


def worker_inbox_reconcile(req):
    from .worker_inbox import reconcile
    from contextlib import closing
    with closing(managed_store(req["root"])) as store:
        return reconcile(store,req["receipts"])


def workflow_goal_check(req, *, receipt=None):
    """Pin a confirmed criterion and record source facts in the same inbox as other Goal events."""
    from . import goal, web_api
    root, binding = Path(req["root"]), req["goal"]
    if (not root.is_absolute() or root.name != binding["profile"] or root.is_symlink()
            or (root / "chief.db").is_symlink() or not (root / "chief.db").is_file()
            or engine(root) != "superagent"):
        raise Rejected("找不到本机的 SuperAgent Goal Profile")
    with closing(web_api.open_store(root, write=receipt is not None)) as store:
        check = goal.workflow_check(req.get("workflow"), req.get("bundleDigest"), req.get("inputs", {}))
        def match():
            profile = store.profile()
            todo = store.row("SELECT status,reopened FROM todos WHERE id=?", (binding["todo"],))
            live = goal.current(store, binding["todo"]) if todo else None
            if (profile["transfer_id"] or not live or todo["status"] in ("completed", "cancelled")
                    or store.transferred_out(binding["todo"]) or goal.work_revision(store, live) != binding["workRevision"]
                    or not any(c["id"] == binding["criterion"] and c.get("workflow") == check for c in live["criteria"])):
                return None
            return {k: binding[k] for k in ("profile", "todo", "workRevision", "criterion")} | {
                "profileId": profile["id"], "reopened": todo["reopened"], "bundleDigest": check["bundleDigest"]}
        if receipt is None:
            if selected := match():
                return selected
            raise Rejected("Goal 或检查点已变更，请重新读取")
        with store.tx(allow_frozen=True):
            if match() != binding:
                return {"status": "stale"}
            prefix = "workflow:" + receipt["runId"] + ":"
            last = store.row("SELECT max(json_extract(payload,'$.sequence')) AS seq FROM inbox"
                             " WHERE todo_id=? AND kind='workflow.receipt' AND id>=? AND id<?",
                             (binding["todo"], prefix, prefix[:-1] + ";"))
            if (last["seq"] or 0) < receipt["sequence"]:
                store._event("workflow:" + receipt["id"], binding["todo"], "workflow.receipt", {
                    **receipt, **binding, "workflow": req["workflow"]})
    return {"status": "sent"}


def workflow_receipt(req):
    return workflow_goal_check(req, receipt=req["receipt"])


def delivery_reconcile(req):
    """Read back forge, CI and Review facts without a Chief turn."""
    from contextlib import closing
    from . import delivery, handoff, native_pipeline, pipeline, web_api
    with closing(managed_store(req["root"])) as store:
        todo = req["todo"]
        p = store.profile()
        if p["transfer_id"] or p["mode"] != "auto" or store.transferred_out(todo):
            return DEFERRED
        if store.todo(todo)["status"] in ("completed", "cancelled"):
            return DEFERRED
        transport = delivery.Transport()
        result = delivery.reconcile(store, transport, todo)
        resumed = native_pipeline.resume_review(store,todo,result,transport)
        if resumed and resumed.get("state") == "stage_completed":
            result["advanced"].append(resumed["stage"])
        if result.get("pipeline"):
            with closing(web_api.open_store(store.root)) as reader:
                reader.db.execute("BEGIN")
                result["pipeline"] = pipeline.project(reader,handoff.meta(store.root).get("pipeline"))
                current = reader.todo(todo)
                result["latestReview"] = web_api.review_dto(reader,current,web_api.latest_review(reader,current))
        return result


def pipeline_followup(req):
    from contextlib import closing
    from . import followup, web_api
    event, next_due = req["event"], req["nextDue"]
    if (not isinstance(event,str) or not event.startswith(("timer:hoopoe.followup:","native-turn:","check-job:","effect:"))
            or type(next_due) is not int or not 0 < next_due < 253402300799000):
        raise Rejected("invalid SuperAgent follow-up occurrence")
    with closing(web_api.open_store(Path(req["root"]),write=True)) as store:
        return followup.reconcile(store,req["profile"],req["todo"],event,next_due/1000,req.get("effects"))


def _plan_host(req):
    """Requests to the native host this Todo's plan is pinned to."""
    from . import native_execution, web_api
    with closing(web_api.open_store(Path(req["root"]))) as store:
        row = store.row("SELECT json_extract(payload,'$.socket') AS socket FROM inbox WHERE id=?",
                        ("native-pipeline:"+req["todo"],))
    if not row or not row["socket"]:
        raise Rejected("native Pipeline plan has no Workspace socket")
    return lambda body: native_execution.local_request(row["socket"],body)


def dispatch_basis(req):
    from . import chief_dispatch
    with closing(managed_store(req["root"])) as store:
        return chief_dispatch.basis(store, req["todo"], req["operationId"], req["goal_revision"], review=req.get("review") is True)


def dispatch(req):
    """Execute one `hoopoe.dispatch` Effect. Exit 2 proves nothing was sent; exit 3 leaves it unknown."""
    from . import chief_dispatch, native_pipeline
    try:
        if "plan" not in req["authorization"]:
            with closing(managed_store(req["root"])) as store:
                return chief_dispatch.dispatch(store, req)
        return {"status": "confirmed", "receipt": native_pipeline.dispatch(req, _plan_host(req))}
    except native_pipeline.Unconfirmed as e:
        raise HCError(str(e), "dispatch_unconfirmed") from e


def dispatch_status(req):
    from . import chief_dispatch, native_pipeline, web_api
    if "plan" not in req["authorization"]:
        return chief_dispatch.status(req)
    with closing(web_api.open_store(Path(req["root"]))) as store:
        ruled_out = bool(store.row("SELECT 1 FROM inbox WHERE todo_id=? AND kind='dispatch.resolve' AND json_extract(payload,'$.operationId')=?",
                                   (req["todo"], req.get("operationId"))))
    return native_pipeline.dispatch_status(req, _plan_host(req), ruled_out)


def open_mr_basis(req):
    from . import chief_mr
    with closing(managed_store(req["root"])) as store:
        return chief_mr.basis(store, req["todo"], req["operationId"], req["goal_revision"])


def open_mr(req):
    from . import chief_mr
    with closing(managed_store(req["root"])) as store:
        return chief_mr.open_mr(store, req)


def open_mr_status(req):
    from . import chief_mr
    with closing(managed_store(req["root"])) as store:
        return chief_mr.status(store, req)


def bound(store, todo_id, address):
    for w in store.workers():
        if w["todo_id"] == todo_id and w["address"] == address:
            return w
    raise Rejected("worker is not bound to this Todo")


def worker_binding(req):
    store = managed_store(req["root"])
    row = store.row("SELECT * FROM workers WHERE todo_id=? AND address=? AND route_state='bound'",
                    (req["todo"], req["target"]))
    if not row:
        raise Rejected("worker is not bound to this Todo")
    return {"workerId": row["worker_id"], "routeEpoch": route_epoch(decode(row["binding"])), "address": row["address"]}


def bound_exact(store, todo_id, address, worker_id, epoch):
    """A send pinned when the Chief decided must still reach that Worker route."""
    if not worker_id:
        # The current binding may be a later process; the Chief decides an unpinned send again.
        raise Rejected("send has no Worker route pin")
    row = store.row("SELECT * FROM workers WHERE todo_id=? AND worker_id=? AND route_state='bound'",
                    (todo_id, worker_id))
    if not row or row["address"] != address:
        raise Rejected("Worker binding no longer matches this Todo")
    binding = decode(row["binding"])
    if not epoch or route_epoch(binding) != epoch:
        raise Rejected("Worker route_epoch changed; reconcile before retry")
    return {**row, "binding": binding}


def cwd_of(address):
    t = HC().read(address)
    return (t.get("foreground") or {}).get("cwd") or t.get("cwd")


def run(argv, cwd, timeout=2 * 3600):
    try:
        p = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, errors="replace", timeout=timeout)
        return {"exit": p.returncode, "tail": (p.stdout + p.stderr)[-TAIL:]}
    except subprocess.TimeoutExpired:
        return {"exit": None, "tail": "timed out after {}s".format(timeout)}
    except OSError as e:
        return {"exit": None, "tail": "could not run: " + str(e)}


def environment_executable():
    exe = os.environ.get("CHIEF_SUPERAGENT_ENVIRONMENT") or shutil.which("superagent-environment")
    if not exe:
        raise Rejected("superagent-environment is not installed")
    return exe


@contextmanager
def environment_snapshot():
    cli = Path(os.path.realpath(environment_executable()))
    try:
        bodies = {ENVIRONMENT_CLI: cli.read_bytes(), ENVIRONMENT_GUARD: cli.with_name(ENVIRONMENT_GUARD).read_bytes()}
    except OSError as e:
        raise Rejected("superagent-environment is incomplete: " + type(e).__name__)
    with tempfile.TemporaryDirectory(prefix="hoopoe-environment-") as d:
        for name, body in bodies.items():
            (Path(d) / name).write_bytes(body)
        yield (Path(d) / ENVIRONMENT_CLI,
               hashlib.sha256(bodies[ENVIRONMENT_CLI] + b"\0" + bodies[ENVIRONMENT_GUARD]).hexdigest())


def environment(script, *args, lock=()):
    try:
        p = subprocess.run([sys.executable, "-I", str(script), *args], capture_output=True, text=True, timeout=120, pass_fds=lock)
    except subprocess.TimeoutExpired:
        return None, {"ok": False, "reason": "superagent-environment timed out"}
    try:
        return p.returncode, json.loads(p.stdout)
    except ValueError:
        return p.returncode, {"ok": False, "reason": "superagent-environment returned no JSON", "tail": (p.stdout + p.stderr)[-TAIL:]}


def target_of(g):
    return ["--home", g["home"], "--claude-dir", g["claude_dir"]]


def evidence(g, doctor, fingerprint, operation=None):
    return {"host": platform.node(), "home": os.path.realpath(g["home"]), "claude_dir": os.path.realpath(g["claude_dir"]),
            "version": doctor.get("version"), "fingerprint": fingerprint, "operation": operation}


def grants(store, todo):
    rows = store.rows("SELECT * FROM environment_grants WHERE todo_id=? ORDER BY created", (todo,))
    if not rows:
        return []
    with environment_snapshot() as (script, _):
        return [{**g, "doctor": environment(script, "doctor", *target_of(g))[1] if not g["revoked"] else None} for g in rows]


def git_evidence(cwd, base):
    return {name: run(argv, cwd, 30) for name, argv in (
        ("status", ["git", "status", "--short"]), ("log", ["git", "log", "--oneline", "-5"]),
        ("diffstat", ["git", "diff", "--stat", base]), ("diff", ["git", "diff", base]))}


def brief(req):
    from . import chief_dispatch
    from .views import inspect_todo
    store = managed_store(req["root"])
    replies = store.rows("SELECT id,kind,body,address,created FROM group_native WHERE todo_id=? ORDER BY created DESC,id DESC LIMIT 6",
                         (req["todo"],))
    workspaces = []
    for w in store.workers():
        if w["todo_id"] != req["todo"]:
            continue
        try:
            cwd = cwd_of(w["address"])
        except (HCError, Conflict) as e:
            workspaces.append({"address": w["address"], "error": str(e)})
            continue
        workspaces.append({"address": w["address"], "cwd": cwd, **git_evidence(cwd, "HEAD")})
    # A native Worker commits, so its worktree is compared with where it started.
    workspaces += [{"path": w["path"], "base": w["base"], **git_evidence(w["path"], w["base"])}
                   for w in store.rows("SELECT path,base FROM worktrees WHERE todo_id=? AND state='owned'", (req["todo"],))]
    from . import chief_review
    try:
        review = chief_review.collect(store, req["todo"])
    except (Conflict, OSError, subprocess.TimeoutExpired) as exc:
        review = {"error": str(exc)}
    authority = store.todo(req["todo"])["authority"]
    environment_facts = grants(store, req["todo"]) if "environment" in authority else []
    from . import rook
    spec = rook.show(store, req["todo"]) if rook.link(store, req["todo"]) else None
    return {**({"rook": {k: spec[k] for k in ("task", "status", "spec_version", "spec_confirmed", "error", "spec")}} if spec else {}),
            "generation": store.profile()["generation"], "inspect": inspect_todo(store, req["todo"], include_learning=True), "environment": environment_facts,
            "replies": [{**r, "body": r["body"][-4000:]} for r in replies], "workspaces": workspaces,
            **({"localReview": review} if review else {}),
            "native": chief_dispatch.native(store, req["todo"])}


def authorize(req):
    if req["kind"] == "hoopoe.dispatch":
        from . import chief_dispatch, native_pipeline, web_api
        if "plan" not in req["authorization"]:
            with closing(managed_store(req["root"])) as store:
                return {"decision": chief_dispatch.authorize(store, req)}
        # A direct Pipeline has no terminal Chief, so its Profile need not be on the SuperAgent engine.
        with closing(web_api.open_store(Path(req["root"]))) as store:
            return {"decision": native_pipeline.authorize_dispatch(store, req)}
    if req["kind"] == "hoopoe.open_mr":
        from . import chief_mr
        with closing(managed_store(req["root"])) as store:
            return {"decision": chief_mr.authorize(store, req)}
    store = managed_store(req["root"])
    p = store.profile()
    if p["transfer_id"]:
        raise HCError("Profile is exported; no effect executes", "profile_transferred")
    if p["mode"] != "auto":
        return {"decision": "defer", "reason": "Profile is " + p["mode"]}
    t = store.todo(req["todo"])
    # The user's change of the Rook Spec changes the Goal, whatever question about the old one is open.
    asked = (t["decision"] and t["mode"] == "auto" and t["status"] == "blocked" and not t["unmet_dependencies"]
             and not store.transferred_out(t["id"]))
    spec = req["kind"] == "hoopoe.pipeline" and (req.get("input") or {}).get("operation") == "spec"
    if not store.ready(t) and not (spec and asked):
        # A person's native decision waits for its live Todo to be ready, as before control intake.
        if req["kind"] == "hoopoe.native" and t["status"] not in ("completed", "cancelled") and not store.transferred_out(t["id"]):
            try:
                stale = native_request(req) != req["request"]
            except HCError:
                stale = False
            if stale:
                return {"decision": "deny", "reason": "the pending native request is not the one the person decided"}
            return {"decision": "defer", "reason": "Todo is not ready; the person's decision waits"}
        return {"decision": "deny", "reason": "Todo is not automatically managed or awaits a decision"}
    effect = req.get("input") or {}
    if req["kind"] == "hoopoe.send":
        if "send" not in t["authority"]:
            return {"decision": "deny", "reason": "Todo does not grant automatic send"}
        bound_exact(store, t["id"], req["target"], effect.get("worker_id"), effect.get("route_epoch"))
    if req["kind"] == "hoopoe.environment":
        if "environment" not in t["authority"]:
            return {"decision": "deny", "reason": "Todo does not grant environment repair"}
        if not store.row("SELECT id FROM environment_grants WHERE id=? AND todo_id=? AND revoked IS NULL", (req["target"], t["id"])):
            return {"decision": "deny", "reason": "no active user grant " + req["target"]}
    if req["kind"] == "hoopoe.pipeline":
        operation = effect.get("operation")
        if operation not in PIPELINE_AUTHORITY:
            return {"decision": "deny", "reason": "unsupported Pipeline operation"}
        if not PIPELINE_AUTHORITY[operation] & set(t["authority"]):
            return {"decision": "deny", "reason": "Todo does not grant Pipeline " + operation}
    if req["kind"] == "hoopoe.native":
        if store.row("SELECT 1 FROM inbox WHERE todo_id=? AND kind='native.decision' AND settled=0 LIMIT 1", (t["id"],)):
            return {"decision": "defer", "reason": "native decision awaits host intake"}
        if native_request(req) != req["request"]:
            return {"decision": "deny", "reason": "the pending native request is not the one the person decided"}
    return {"decision": "allow", "revision": t["revision"]}


def native_request(req):
    store = managed_store(req["root"])
    if "permission" not in store.todo(req["todo"])["authority"]:
        raise Rejected("Todo does not grant native permission decisions")
    store.bound_worker(req["todo"], req["target"])
    return {"worker": req["target"], **native_prompt(HC().herdr_read("card", req["target"]))}


def native_decide(req):
    store = managed_store(req["root"])
    answers = req.get("answers")
    herdr_answers = None if answers is None else json.dumps(
        [{"question_id": a["questionId"], "picks": a["picks"], **({"other": a["other"]} if "other" in a else {})} for a in answers])
    hc = HC()
    if paused(store):
        return {"state": "deferred"}
    receipt, refused = hc.herdr_respond(req["worker"], req["binding"], req["request"], req.get("decision"), herdr_answers)
    if refused:
        return {"state": "refused", "reason": refused}
    returned = receipt.get("submission") == "hc_returned"
    approval = returned and receipt.get("action") == "approval"
    question = returned and receipt.get("action") == "question"
    return {"state": "returned", "request": receipt.get("request_id"), "outcome": receipt.get("native_outcome") if approval else None,
            "answerMatch": receipt.get("native_answer_match") is True if question else None, "detail": receipt}


def native_receipt(req):
    """Read the exact already-bound interaction. No approval or answer is sent."""
    store = managed_store(req["root"])
    store.bound_worker(req["todo"], req["worker"])
    data = HC().herdr_read("interaction-receipt", req["worker"],
                           "--binding=" + req["binding"], "--request=" + req["request"]).get("receipt")
    expected = "question" if req["tool"] == "question" else "approval"
    if (not isinstance(data, dict) or data.get("binding") != req["binding"]
            or data.get("request_id") != req["request"] or data.get("action") != expected):
        return {"receipt": None}
    trusted = data.get("native_result") in ("confirmed", "declined")
    return {"receipt": {"request": req["request"], "outcome": data.get("native_outcome") if trusted else None,
                        "answerMatch": trusted and data.get("native_answer_match") is True if expected == "question" else None}}



def fence(before, after):
    """Proof that this call's own write moved the Todo revision; the decision's next effect expects `to`."""
    return {"fence": {"from": before, "to": after}} if type(before) is int and after == before + 1 else {}


def own_fence(store, req):
    """The fence of the revision this effect's keyed write produced, also when the write is replayed."""
    t = store.todo(req["todo"])
    return fence(req.get("revision"), t["revision"]) if store.wrote(req["todo"], req.get("operationId")) else {}


def action_id(operation_id):
    return hashlib.sha256(operation_id.encode()).hexdigest()[:40]


def send(req):
    from .dispatch_receipts import CiReadbackPending
    from .group import marked
    store = managed_store(req["root"])
    if paused(store):
        return DEFERRED
    w = bound_exact(store, req["todo"], req["target"], req.get("worker_id"), req.get("route_epoch"))
    aid, generation = action_id(req["operationId"]), store.profile()["generation"]
    try:
        from .development_bot import instruction
        if "ciFeedback" in req:
            # CI observations advance the Todo revision. begin_action checks the original Goal and exact failed jobs.
            revision = store.todo(req["todo"])["revision"]
            if "repair_of" in req:
                intent = {"message": instruction(store, req["todo"], w["worker_id"], req["text"]),
                          "repair_of": req["repair_of"], "ciRepair": req["ciFeedback"]}
            else:
                intent = {"message": req["text"], "ciFeedback": req["ciFeedback"]}
        else:
            revision = req["revision"]
            intent = {"message": instruction(store, req["todo"], w["worker_id"], req["text"])}
        store.prepare_action(generation, req["todo"], revision, aid, "send", w["binding"], intent)
        admitted = store.begin_action(aid, generation)
        target = admitted["target"]
    except Conflict as e:
        store.cancel_action(aid, str(e))
        if isinstance(e, CiReadbackPending) or paused(store):
            return DEFERRED
        return {"status": "failed", "retryable": False, "error": str(e), "action": aid}
    try:
        r = HC().send(target, marked(admitted["intent"]["message"], "chief-msg", aid), ready_only=True)
    except Conflict as e:
        store.action_result(aid, "absent", {"error": str(e)})
        return {"status": "failed", "retryable": False, "error": str(e), "action": aid}
    except HCError as e:
        if e.kind == "not_ready_before_call":
            store.action_result(aid, "absent", {"error": str(e)})
            return DEFERRED
        store.action_result(aid, "unknown", {"error": str(e)})
        raise HCError("action " + aid + ": " + str(e), e.kind)
    if not (isinstance(r, dict) and r.get("started") is True):
        store.action_result(aid, "unknown", r or {"reason": "empty receipt"})
        raise HCError("action " + aid + ": hc did not report a started turn", "unconfirmed")
    store.action_result(aid, "confirmed", r)
    return {"status": "confirmed", "receipt": {"action": aid, "turn": r.get("turn"), "address": req["target"]}}


def status(req):
    store = managed_store(req["root"])
    aid = action_id(req["operationId"])
    store.cancel_action(aid, "SuperAgent status found no call in flight")
    a = store.row("SELECT state,receipt FROM actions WHERE id=? AND kind='send'", (aid,))
    if not a or a["state"] in ("cancelled", "absent"):
        return {"status": "absent"}
    if a["state"] == "confirmed":
        return {"status": "confirmed", "receipt": {"action": aid, **(decode(a["receipt"]) or {})}}
    return {"status": "unknown", "action": aid}


def human_send(req):
    """Deliver one queued person message through its action row, never a second dispatcher."""
    from .group import marked
    store = managed_store(req["root"])
    aid = req.get("actionId")
    if not isinstance(aid, str) or not aid:
        raise Rejected("human send action is required")
    a = store.row("SELECT * FROM actions WHERE id=? AND sender='human' AND kind='send'", (aid,))
    if not a:
        return {"status": "failed", "retryable": False, "error": "unknown human send action", "action": aid}
    if a["state"] == "confirmed":
        return {"status": "confirmed", "receipt": {"action": aid, **(decode(a["receipt"]) or {})}}
    if a["state"] == "unknown":
        raise HCError("action " + aid + ": outcome is still unknown", "human_send_unknown")
    if a["state"] != "prepared":
        return {"status": "failed", "retryable": False, "error": "human send action is " + a["state"], "action": aid}
    attempt, limit = req.get("attempts"), req.get("maxAttempts")
    last_attempt = isinstance(attempt, int) and isinstance(limit, int) and attempt >= limit
    admitted = store.admit_human_send(aid)
    if not admitted:
        p = store.profile()
        if p["mode"] == "stopped" and not p["transfer_id"]:
            return DEFERRED
        if last_attempt:
            store.cancel_human_send(aid, "human send was not admitted before its retry limit")
        a = store.row("SELECT state,receipt FROM actions WHERE id=?", (aid,))
        if not a:
            return {"status": "failed", "retryable": False, "error": "human send action disappeared", "action": aid}
        if a["state"] == "confirmed":
            return {"status": "confirmed", "receipt": {"action": aid, **(decode(a["receipt"]) or {})}}
        if a["state"] == "unknown":
            raise HCError("action " + aid + ": outcome is still unknown", "human_send_unknown")
        if a["state"] == "prepared":
            return {"status": "failed", "retryable": True, "error": "human send is waiting for its turn", "action": aid}
        return {"status": "failed", "retryable": False, "error": "human send action is " + a["state"], "action": aid}
    target = admitted["target"]
    try:
        r = HC().send(target, marked(admitted["intent"]["message"], "chief-msg", aid), ready_only=True)
    except Conflict as e:
        store.action_result(aid, "absent", {"error": str(e)})
        return {"status": "failed", "retryable": False, "error": str(e), "action": aid}
    except HCError as e:
        if e.kind == "not_ready_before_call":
            store.defer_human_send(aid, str(e))
            return DEFERRED
        store.action_result(aid, "unknown", {"error": str(e)})
        raise HCError("action " + aid + ": " + str(e), e.kind)
    if not (isinstance(r, dict) and r.get("started") is True):
        store.action_result(aid, "unknown", r or {"reason": "empty receipt"})
        raise HCError("action " + aid + ": hc did not report a started turn", "unconfirmed")
    store.action_result(aid, "confirmed", r)
    return {"status": "confirmed", "receipt": {"action": aid, "turn": r.get("turn"), "address": target["address"]}}


def human_status(req):
    store = managed_store(req["root"])
    a = store.row("SELECT state,receipt FROM actions WHERE id=? AND sender='human' AND kind='send'", (req.get("actionId"),))
    if not a or a["state"] in ("prepared", "cancelled", "absent"):
        return {"status": "absent"}
    if a["state"] == "confirmed":
        return {"status": "confirmed", "receipt": {"action": req["actionId"], **(decode(a["receipt"]) or {})}}
    return {"status": "unknown", "action": req["actionId"]}


def human_settle(req):
    """A person's effect resolution also closes the action row that keeps the Todo blocked: their own send, or the Chief's push."""
    from . import delivery
    store = managed_store(req["root"])
    outcome, evidence, aid = req.get("outcome"), req.get("evidence"), req.get("actionId")
    if outcome not in ("confirmed", "absent") or not isinstance(evidence, str) or not evidence.strip():
        raise Rejected("a human action settlement needs confirmed or absent and concrete evidence")
    if req.get("turn"):
        if req["input"].get("refused"):
            return {"action": None, "state": "missing"}
        return delivery.settle_chief_push(store, req["todo"], req["input"], outcome, evidence.strip())
    a = store.row("SELECT state FROM actions WHERE id=? AND sender='human' AND kind='send'", (aid,))
    if not a:
        return {"action": aid, "state": "missing"}
    if a["state"] == "unknown":
        store.action_result(aid, outcome, {"evidence": evidence.strip()})
        return {"action": aid, "state": outcome}
    return {"action": aid, "state": a["state"]}


@contextmanager
def target_lock(g):
    held = []
    try:
        for d in sorted({os.path.realpath(g["home"]), os.path.realpath(g["claude_dir"])}):
            held.append(os.open(d, os.O_RDONLY | os.O_DIRECTORY))
            try:
                fcntl.flock(held[-1], fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                break
        else:
            yield tuple(held)
            return
        yield None
    finally:
        for fd in held:
            os.close(fd)


def repair(req):
    store = managed_store(req["root"])
    if paused(store):
        return DEFERRED
    g = store.row("SELECT * FROM environment_grants WHERE id=?", (req["target"],))
    if not g:
        return {"status": "failed", "retryable": False, "error": "unknown environment grant"}
    with target_lock(g) as lock:
        if not lock:
            return {"status": "failed", "retryable": True, "error": "another repair of this target is in flight"}
        aid, generation, op = action_id(req["operationId"]), store.profile()["generation"], req["operationId"]
        a = store.row("SELECT state,receipt FROM actions WHERE id=?", (aid,))
        if a and a["state"] == "confirmed":
            return {"status": "confirmed", "receipt": decode(a["receipt"])}
        with environment_snapshot() as (script, fingerprint):
            before = environment(script, "doctor", *target_of(g), lock=lock)[1]
            retry = bool(a and a["state"] == "unknown")
            try:
                if retry:
                    store.recheck_environment(aid, generation, evidence(g, before, fingerprint, op))
                else:
                    store.prepare_action(generation, req["todo"], req["revision"], aid, "environment",
                                         {"grant": g["id"], **{k: g[k] for k in ("host", "runtime", "home", "claude_dir", "operation")}},
                                         {"operation": op})
                    store.begin_action(aid, generation, evidence(g, before, fingerprint, op))
            except Conflict as e:
                store.cancel_action(aid, str(e))
                if paused(store):
                    return DEFERRED
                return {"status": "failed", "retryable": False, "error": str(e), "action": aid}
            code, installed = environment(script, "install", *target_of(g), lock=lock)
            after = environment(script, "doctor", *target_of(g), lock=lock)[1]
            receipt = {"action": aid, "fingerprint": fingerprint, "before": before, "install": installed, "after": after}
            if code == 0 and after.get("ok") and environment_evidence_matches(g, evidence(g, after, fingerprint)):
                store.action_result(aid, "confirmed", receipt)
                return {"status": "confirmed", "receipt": receipt}
            if not retry and code == 1 and installed.get("refused") == "preflight":
                store.action_result(aid, "absent", receipt)
                return {"status": "failed", "retryable": False, "error": installed["reason"], "action": aid}
            store.action_result(aid, "unknown", receipt)
            raise HCError("action " + aid + ": the repair outcome is not proven", "environment_unproven")


def repair_status(req):
    store = managed_store(req["root"])
    aid = action_id(req["operationId"])
    a = store.row("SELECT target FROM actions WHERE id=? AND kind='environment'", (aid,))
    if not a:
        return {"status": "absent"}
    g = store.row("SELECT * FROM environment_grants WHERE id=?", (decode(a["target"])["grant"],))
    with target_lock(g) as lock:
        if not lock:
            return {"status": "unknown", "action": aid, "reason": "a writer of this target is still alive"}
        store.cancel_action(aid, "SuperAgent status found no repair in flight")
        a = store.row("SELECT state,receipt FROM actions WHERE id=?", (aid,))
        if a["state"] in ("cancelled", "absent"):
            return {"status": "absent"}
        if a["state"] == "confirmed":
            return {"status": "confirmed", "receipt": decode(a["receipt"])}
        with environment_snapshot() as (script, fingerprint):
            after = environment(script, "doctor", *target_of(g), lock=lock)[1]
        if after.get("ok") and environment_evidence_matches(g, evidence(g, after, fingerprint)):
            store.action_result(aid, "confirmed", {"action": aid, "after": after, "settled": "doctor"})
            return {"status": "confirmed", "receipt": {"action": aid, "after": after}}
        return {"status": "unknown", "action": aid}


def update(req):
    store = managed_store(req["root"])
    wanted = {k: req[k] for k in ("status", "next_action", "evidence", "delivery") if req.get(k) is not None}
    try:
        t = store.change_todo(req["todo"], req["revision"], generation=store.profile()["generation"],
                              write_key=req.get("operationId"), **wanted)
    except Conflict as e:
        t = store.todo(req["todo"])
        if store.row("SELECT 1 FROM decisions WHERE todo_id=? AND ask_key=? AND kind='accept'", (t["id"], req.get("operationId"))):
            return {"status": "confirmed", "receipt": {"revision": t["revision"], "applied": "earlier", "acceptance": "asked", **own_fence(store, req)}}
        if all(t[k] == v for k, v in wanted.items() if k != "delivery"):
            return {"status": "confirmed", "receipt": {"revision": t["revision"], "applied": "earlier", **own_fence(store, req)}}
        if paused(store):
            return DEFERRED
        return {"status": "failed", "retryable": False, "error": str(e)}
    return {"status": "confirmed", "receipt": {"revision": t["revision"], "status": t["status"],
                                               **({"acceptance": "asked"} if t["decision_kind"] == "accept" else {}), **own_fence(store, req)}}


def ask(req):
    from . import chief_dispatch
    store = managed_store(req["root"])
    key = chief_dispatch.ask_key(req["about"], req["operationId"]) if req.get("about") else req["operationId"]
    try:
        t = store.ask(req["todo"], req["revision"], store.profile()["generation"], req["question"], req["basis"],
                      req.get("options") or (), "repair" if req.get("operation") == "repair" else None, ask_key=key)
    except Conflict as e:
        if paused(store):
            return DEFERRED
        return {"status": "failed", "retryable": False, "error": str(e)}
    return {"status": "confirmed", "receipt": {"revision": t["revision"], "decision": t["decision"], **fence(req["revision"], t["revision"])}}


def withdraw_question(req):
    from . import chief_dispatch
    with closing(managed_store(req["root"])) as store:
        chief_dispatch.withdraw_question(store, req["todo"], req["decision"])
    return {"withdrawn": req["decision"]}


def record_stage(store, req):
    """The Chief names a bound stage by its `phaseKey`; the Pipeline definition owns title, order and acceptance."""
    from . import handoff, pipeline
    if type(req.get("revision")) is not int:
        raise Rejected("a stage write requires the decided Todo revision")
    with handoff.catalog_lock(store.root.parent):
        binding = handoff.meta(store.root).get("pipeline")
        stage = next((d["id"] for d in (binding or {}).get("stages", ()) if pipeline.key(binding, d["id"]) == req.get("phaseKey")), None)
        return pipeline.record(store, binding, req["todo"], stage, req.get("status") or "pending", req.get("evidence") or [],
                               store.profile()["generation"], req["revision"], req.get("operationId"))


def phase_row(store, todo, req):
    """The stored stage this request names, or None when it differs from what the request writes."""
    row = store.row("SELECT * FROM phases WHERE todo_id=? AND goal_revision=? AND phase_key=?",
                    (todo, store.todo(todo)["work_revision"], req.get("phaseKey")))
    if not row or (row["status"], decode(row["evidence"])) != (req.get("status") or "pending", req.get("evidence") or []):
        return None
    return {**row, "evidence": decode(row["evidence"])}


def todo_merge(store, todo):
    """This Todo's merge action to read back: the unknown one if any, else the latest."""
    return store.row("SELECT id FROM actions WHERE todo_id=? AND kind='merge'"
                     " ORDER BY state='unknown' DESC,created DESC,rowid DESC LIMIT 1", (todo,))


def merge_outcome(store, transport, todo, revision):
    """The Core merge action at this effect's Todo revision; an unknown one is read back from the remote MR."""
    from . import delivery
    a = store.row("SELECT id,state,receipt FROM actions WHERE todo_id=? AND kind='merge' AND revision=?"
                  " ORDER BY created DESC,rowid DESC LIMIT 1", (todo, revision))
    if not a:
        return None
    if a["state"] == "prepared":
        store.cancel_action(a["id"], "SuperAgent found no merge call in flight")
        return None
    if a["state"] == "unknown":
        return delivery.reconcile_merge(store, transport, a["id"])
    return {"action": a["id"], "state": a["state"], "receipt": decode(a["receipt"])}


def merge_result(operation, result):
    if result["state"] == "confirmed":
        return {"status": "confirmed", "receipt": {"operation": operation, "result": result}}
    if result["state"] == "unknown":
        raise HCError("merge action " + result["action"] + ": remote outcome is unknown", "merge_unknown")
    return {"status": "failed", "retryable": False, "error": "merge " + result["state"], "action": result["action"]}


def pipeline(req):
    """Execute one existing Pipeline operation through the Core ledger.

    SuperAgent owns the effect/retry envelope; Core owns review, merge and
    phase semantics. No second Pipeline state machine is introduced here.
    """
    from . import delivery
    op = req.get("operation")
    if op not in PIPELINE_AUTHORITY:
        return {"status": "failed", "retryable": False, "error": "unsupported Pipeline operation"}
    with closing(managed_store(req["root"])) as store:
        if paused(store):
            return DEFERRED
        todo = req["todo"]
        generation = store.profile()["generation"]
        if op == "phase":
            row = record_stage(store, req)
            return {"status": "confirmed", "receipt": {"operation": "phase", "phase": row, **own_fence(store, req)}}
        if op == "spec":
            from . import rook
            rook.confirm_spec(store, generation, todo, req.get("target"))
            return {"status": "confirmed", "receipt": {"operation": "spec", "version": req["target"],
                                                       **fence(req["revision"], store.todo(todo)["revision"])}}
        transport = delivery.Transport()
        if op == "review":
            reviewer = req.get("target") or req.get("reviewer")
            if not reviewer:
                return {"status": "failed", "retryable": False, "error": "reviewer is required"}
            review = delivery.open_review(store, transport, todo, reviewer)
            return {"status": "confirmed", "receipt": {"operation": "review", "review": review}}
        if op == "merge":
            revision = req.get("revision")
            if type(revision) is not int:
                return {"status": "failed", "retryable": False, "error": "merge requires the decided Todo revision"}
            result = merge_outcome(store, transport, todo, revision)
            if not result or result["state"] not in ("confirmed", "unknown"):
                result = delivery.merge(store, transport, generation, todo, wake_id=req.get("wake_id"), expected=revision)
            return merge_result("merge", result)
        a = todo_merge(store, todo)
        if not a:
            return {"status": "failed", "retryable": False, "error": "this Todo has no merge action to reconcile"}
        result = delivery.reconcile_merge(store, transport, a["id"])
        if result["state"] == "unknown":
            raise HCError("merge action " + a["id"] + ": remote outcome is still unknown", "merge_unknown")
        return {"status": "confirmed", "receipt": {"operation": "reconcile", "result": result}}


def pipeline_status(req):
    """Settle one unknown Pipeline effect from the Core row its operation writes."""
    from . import delivery
    op, todo = req.get("operation"), req["todo"]
    with closing(managed_store(req["root"])) as store:
        if op == "phase":
            row = phase_row(store, todo, req)
            return {"status": "confirmed", "receipt": {"operation": "phase", "phase": row, **own_fence(store, req)}} if row else {"status": "unknown"}
        if op == "spec":
            link = store.todo(todo)["rook"] or {}
            done = link.get("spec_confirmed") and link["spec_version"] == req.get("target")
            return {"status": "confirmed", "receipt": {"operation": "spec", "version": req["target"]}} if done else {"status": "absent"}
        if op == "review":
            # A live review may bind an older candidate; open_review is idempotent and rechecks it on requeue.
            return {"status": "unknown"}
        if op == "merge":
            result = merge_outcome(store, delivery.Transport(), todo, req.get("revision"))
            if not result or result["state"] == "unknown":
                return {"status": "unknown"}
            return {"status": "confirmed", "receipt": {"operation": op, "result": result}} if result["state"] == "confirmed" else {"status": "absent"}
        if op == "reconcile":
            a = todo_merge(store, todo)
            if not a:
                return {"status": "absent"}
            result = delivery.reconcile_merge(store, delivery.Transport(), a["id"])
            return {"status": "unknown"} if result["state"] == "unknown" else {"status": "confirmed", "receipt": {"operation": op, "result": result}}
        return {"status": "absent"}


def check(req):
    store = managed_store(req["root"])
    if paused(store):
        return DEFERRED
    argv = [str(a) for a in req["argv"]]
    t = store.todo(req["todo"])
    confirmed = [c.get("check") for c in t["criteria"]] if t["goal_revision"] is not None else []
    if argv not in confirmed and not any(tuple(argv[:len(prefix)]) == prefix for prefix in CHECKS):
        return {"status": "failed", "retryable": False, "error": "check command is not on the allowlist"}
    # A Pipeline that Core runs binds no Worker; its owned worktree is named instead.
    owned = store.row("SELECT path FROM worktrees WHERE todo_id=? AND path=? AND state='owned'", (t["id"], req["target"]))
    cwd = owned["path"] if owned else cwd_of(bound(store, req["todo"], req["target"])["address"])
    if paused(store):
        return DEFERRED
    from . import check_jobs
    return {"status": "confirmed", "receipt": {"argv": argv, **check_jobs.criterion(store, req["todo"], argv, cwd, source=req.get("operationId"))}}


OPS = {"poll": poll, "ack": ack, "brief": brief, "authorize": authorize, "send": send, "status": status,
       "human_send": human_send, "human_status": human_status, "human_settle": human_settle,
       "repair": repair, "repair_status": repair_status,
       "worker_binding": worker_binding,
       "native_request": native_request, "native_decide": native_decide,
       "native_receipt": native_receipt, "worker_inbox_reconcile": worker_inbox_reconcile,
       "delivery_reconcile": delivery_reconcile, "pipeline_followup": pipeline_followup,
       "workflow_goal_check": workflow_goal_check, "workflow_receipt": workflow_receipt,
       "dispatch_basis": dispatch_basis, "dispatch": dispatch, "dispatch_status": dispatch_status,
       "open_mr_basis": open_mr_basis, "open_mr": open_mr, "open_mr_status": open_mr_status,
       "update": update, "ask": ask, "withdraw_question": withdraw_question, "pipeline": pipeline, "pipeline_status": pipeline_status, "check": check}


def main():
    try:
        req = json.load(sys.stdin)
        op = OPS.get(req.get("op"))
        if not op:
            raise Rejected("unknown op")
        reply, code = op(req), 0
    except (Rejected, Conflict, KeyError, ValueError) as e:
        reply, code = {"error": type(e).__name__, "message": str(e)}, 2
    except HCError as e:
        reply, code = {"error": "unknown", "kind": e.kind, "message": str(e)}, 3
    json.dump(reply, sys.stdout, default=str)
    sys.stdout.write("\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
