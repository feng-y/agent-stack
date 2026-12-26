"""Task/Pipeline readback owned by Core and scheduled by SuperAgent."""
from contextlib import closing
from hashlib import sha256
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import signal
import subprocess
import sys

from . import caster_observed, check_jobs, delivery, dispatch_receipts, handoff, native_execution, native_pipeline, pipeline, pipeline_observed, task_feedback
from .resources import skill_path
from .store import Conflict, decode, encode, now

KIND = "pipeline.followup_checked"
# Checkpoint states that end only with a native turn receipt; its reader, not a timer, triggers the check.
NATIVE_WAIT = ("dispatched", "running", "waiting_native_receipt")
# The task name of a wait for a running check rather than a native turn.
CHECK = "check:"


def target(s, todo):
    p, t = s.profile(), s.todo(todo)
    if (p["transfer_id"] or p["mode"] == "manual" or t["mode"] != "auto"
            or t["status"] in ("completed", "cancelled") or s.transferred_out(todo)):
        return None
    row = s.row("SELECT payload FROM inbox WHERE id=?",("native-pipeline:"+todo,))
    plan = decode(row["payload"]) if row else None
    # A direct Pipeline is explicitly started by the operator and has no terminal Chief.
    if p["mode"] != "auto" and (not plan or not native_pipeline.auto_profile(p)):
        return None
    bound = handoff.meta(s.root).get("pipeline") or {}
    mr = bool(s.row("SELECT 1 FROM delivery_targets WHERE todo_id=?",(todo,)))
    if not plan and not mr and bound.get("ownerTodoId") != todo:
        return None
    checkpoint = plan.get("checkpoint",{}) if plan else {}
    # A changed Goal gets one check at once. If it cannot start yet, receipts and the fallback check follow as usual.
    changed = plan and plan.get("goal_revision") != t["work_revision"] and not s.row(
        "SELECT 1 FROM inbox i JOIN goal_revisions g ON g.todo_id=i.todo_id AND g.revision=? "
        "WHERE i.todo_id=? AND i.kind=? AND i.created>=g.confirmed_at",(t["work_revision"],todo,KIND))
    # Nothing of a plan that Rook holds can advance, a queued repair included. A recorded dispatch it holds has a reason.
    held = checkpoint.get("state") == "waiting_rook" or checkpoint.get("state") == "dispatched" and checkpoint.get("reason")
    fast = plan and (changed or not held and (task_feedback.has_repair(s,todo) or
        checkpoint.get("state") not in ("verified","blocked","checking",*NATIVE_WAIT)
        and (checkpoint.get("state") != "awaiting_forge_review" or mr or plan["config"].get("open_mr"))))
    return {"todo":todo,"intervalMs":3000 if fast else 60000,"plan":plan,"mr":mr}


def targets(s):
    p = s.profile()
    if p["transfer_id"]:
        return []
    pending = {r["todo_id"] for r in s.rows(
        "SELECT DISTINCT todo_id FROM inbox WHERE kind=? AND settled=0 AND json_extract(payload,'$.profile')=?",
        (task_feedback.KIND,p["id"]))}
    result = []
    for row in s.rows("SELECT id FROM todos WHERE status NOT IN ('completed','cancelled')"):
        todo = row["id"]
        work = target(s,todo)
        feedback = todo in pending and not s.transferred_out(todo)
        if work or feedback:
            result.append({"todo":todo,"intervalMs":3000 if feedback else work["intervalMs"]})
    return result


def waits(s):
    """The native task each followed plan on this Workspace's socket is waiting on."""
    configured = native_execution.configured_socket()
    path = str(Path(configured).expanduser().absolute()) if configured else None
    result = []
    for item in targets(s):
        work = target(s,item["todo"])
        plan = (work or {}).get("plan") or {}
        checkpoint = plan.get("checkpoint") or {}
        if path and plan.get("socket") == path and checkpoint.get("state") in NATIVE_WAIT and checkpoint.get("nativeTask"):
            result.append({"todo":item["todo"],"task":checkpoint["nativeTask"],"socket":path})
        elif path and plan.get("socket") == path and checkpoint.get("state") == "checking" and checkpoint.get("job"):
            result.append({"todo":item["todo"],"task":CHECK+checkpoint["job"],"socket":path})
    return result


def projection(s,todo):
    row = s.row("SELECT payload FROM inbox WHERE todo_id=? AND kind=? ORDER BY created DESC,rowid DESC LIMIT 1",(todo,KIND))
    work = target(s,todo)
    if not row and not work:
        return None
    data = decode(row["payload"]) if row else {}
    result = {k:data[k] for k in ("state","lastCheckedAt") if k in data}
    if not work:
        result["state"] = "paused" if s.todo(todo)["status"] not in ("completed","cancelled") else "ended"
        return result
    timer = read_timer(s,todo)
    if timer and timer["paused"]:
        result["state"] = "paused"
    elif timer:
        result.setdefault("state","watching")
        result["nextCheckAt"] = timer["dueAt"]/1000
        result["nextCheckDue"] = result["nextCheckAt"] <= now()
    else:
        result.setdefault("state","unregistered")
    return result


def supervisor_entry():
    return Path(os.environ.get("CHIEF_SUPERAGENT_FOLLOWUP") or skill_path()/"superagent-host"/"supervision.ts")


def read_timer(s,todo):
    entry = supervisor_entry()
    if not entry.is_file() or not (s.root/"superagent/superagent.db").is_file():
        return None
    try:
        result = subprocess.run(
            [os.environ.get("CHIEF_SUPERAGENT_NODE","node"),"--disable-warning=ExperimentalWarning",str(entry),
             "--read-timer",str(s.root),s.profile()["id"],todo],
            capture_output=True,text=True,timeout=2,check=True)
        timer = json.loads(result.stdout)
        if (isinstance(timer,dict) and type(timer.get("paused")) is bool
                and type(timer.get("dueAt")) is int and 0 < timer["dueAt"] < 253402300799000):
            return timer
    except (OSError,subprocess.SubprocessError,ValueError):
        return None
    return None


def _plan_decides(s, todo, plan):
    """While a native plan still has a stage of its own to run, it knows itself which one needs an open MR.

    It waits for an unresolved merge or push: until that is settled, nobody knows where the Goal starts."""
    if not plan or s.row("SELECT 1 FROM actions WHERE todo_id=? AND kind IN ('merge','push') AND state IN ('prepared','unknown')",(todo,)):
        return False
    projected = pipeline.project(s, handoff.meta(s.root).get("pipeline"))
    return bool(projected) and any(stage["status"] != "completed" for stage in projected["stages"][:pipeline.NATIVE_STAGES])


def reconcile(s, profile, todo, event, next_due, effects=None):
    """Read Core evidence and SuperAgent's dispatch Effects, and commit before control ack.

    The reply may carry the `intent` of the next dispatch; SuperAgent records and sends it."""
    with (s.root/"pipeline-followup.lock").open("a") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Conflict("another follow-up is checking this Profile") from exc
        return _reconcile(s,profile,todo,event,next_due,effects)


def _reconcile(s, profile, todo, event, next_due, effects):
    if s.profile()["id"] != profile:
        raise Conflict("follow-up Profile identity changed")
    ident = "pipeline-followup:"+sha256(encode([profile,todo,event]).encode()).hexdigest()
    recorded = s.row("SELECT payload FROM inbox WHERE id=? AND todo_id=?",(ident,todo))
    # A replay means SuperAgent did not commit this event, so a proposed dispatch may be lost: propose it again.
    if recorded and "proposed" not in decode(recorded["payload"]):
        return decode(recorded["payload"])
    routed = task_feedback.route(s,profile,todo)
    work = target(s,todo)
    if not work:
        return {"state":"inbox_only","routed":routed}
    reason, advanced, step, intent = None, [], None, None
    readbacks = {}
    attempt = next(iter(dispatch_receipts.project(s,todo)),None)
    report = (attempt or {}).get("report") or {}
    candidate = report.get("candidate")
    transport = delivery.Transport()
    repairing = work["plan"] and task_feedback.has_repair(s,todo)
    if work["mr"]:
        try:
            if s.profile()["mode"] == "auto" and not repairing:
                observed = delivery.reconcile(s,transport,todo)
                advanced = observed.get("advanced",[])
            else:
                delivery.refresh(s,transport,todo)
            facts = pipeline_observed.current(s,todo)
            forge = facts.get("merge",{})
            candidate = forge.get("candidate") or candidate
            if not s.row("SELECT 1 FROM delivery_targets WHERE todo_id=?",(todo,)):
                candidate = report.get("candidate")  # the MR was spent on an earlier Goal
            elif not forge.get("confirmed"):
                reason = forge.get("reason") or "MR readback is unconfirmed"
            elif forge["status"] != "opened" and not _plan_decides(s,todo,work["plan"]):
                reason = "bound MR is " + forge["status"]
            if forge.get("confirmed") and not repairing and target(s,todo) and s.profile()["mode"] == "auto":
                action = s.row("SELECT id FROM actions WHERE todo_id=? AND kind='merge' AND state='unknown'",(todo,))
                if action:
                    merge = delivery.reconcile_merge(s,transport,action["id"])
                    readbacks["merge"] = {"action":action["id"],"state":merge["state"]}
                observed_release = _read_release(s,todo,facts,transport)
                if observed_release:
                    readbacks["release"] = observed_release
        except Conflict as exc:
            reason = str(exc)
    plan = work["plan"]
    if not target(s,todo):
        raise Conflict("follow-up paused during readback")
    if repairing:
        native_pipeline.settle_repairs(s,todo)
    current = s.todo(todo)
    if current["decision"] or current["unmet_dependencies"]:
        reason = reason or "waiting for the existing decision or dependency"
    elif plan and not reason:
        checkpoint = plan.get("checkpoint", {})
        expected_task = checkpoint.get("nativeTask")
        if not expected_task and effects:
            effect = next((e for e in effects if e.get("input", {}).get("turn") == checkpoint.get("turn")), None)
            expected_task = effect and effect.get("input", {}).get("task")
        proposed = decode(recorded["payload"]).get("proposed") if recorded else None
        proposal_missing = proposed and not any(e.get("operationId") == proposed for e in (effects or ()))
        if (event.startswith("native-turn:") and event != receipt_id(expected_task, checkpoint.get("turn"))
                and not proposal_missing):
            reason = "receipt belongs to an earlier native turn"
            step = {"turn": checkpoint.get("turn")}
        else:
            configured = native_execution.configured_socket()
            path = str(Path(configured).expanduser().absolute()) if configured else None
            if not path or path != plan.get("socket"):
                reason = "the original Workspace Runtime socket is unavailable"
            else:
                try:
                    step = native_pipeline.resume_plan(s,todo,plan,path,lambda req:native_execution.local_request(path,req),
                                                       transport=transport if work["mr"] else None,effects=effects)
                except Conflict as exc:
                    reason = str(exc)
                else:
                    if step:
                        if step["state"] == "stage_completed":
                            advanced.append(step["stage"])
                        candidate = step.get("candidate") or candidate
                        # The receipt that settles a turn also proposes the next dispatch; no timer is needed.
                        due = step.get("next") or step
                        reason, intent = due.get("reason"), due.get("intent")
                    else:
                        reason = plan.get("checkpoint",{}).get("reason")
    elif not work["mr"]:
        reason = ("awaiting verification of the reported candidate" if report
                  else "awaiting durable evidence for the current Pipeline stage")
    result = {"state":"waiting" if reason else "watching","lastCheckedAt":now(),"nextCheckAt":next_due,
              "event":event,"candidate":candidate,"advanced":advanced,"reason":reason,
              **({"feedbackRouted":routed} if routed else {}),
              **({"readbacks":readbacks} if readbacks else {}),
              **({"dispatch":attempt["id"]} if attempt else {}),
              **({"proposed":intent["operationId"]} if intent else {}),
              **({k:step[k] for k in ("stage","turn","receipt") if k in step} if step else {})}
    with s.tx():
        s._event(ident,todo,KIND,result)
        s.db.execute("UPDATE inbox SET settled=1,disposition='SuperAgent follow-up' WHERE id=?",(ident,))
        if (handoff.meta(s.root).get("pipeline") or {}).get("ownerTodoId") == todo:
            s.db.execute("UPDATE timers SET cancelled=1 WHERE todo_id=? AND id LIKE 'watch:%' "
                         "AND fired=0 AND cancelled=0",(todo,))
    return {**result,"intent":intent} if intent else result


def _read_release(s,todo,facts,transport):
    bound = handoff.meta(s.root).get("pipeline") or {}
    if bound.get("id") != pipeline.ROOK or bound.get("ownerTodoId") != todo:
        return None
    stage = pipeline.project(s,bound)["currentId"]
    fact = facts.get(stage,{})
    if (stage not in caster_observed.APPS or fact.get("source") != "caster-readback"
            or fact.get("status") not in ("created","evaluating","deploying","blocked")):
        return None
    run = fact["run"].removeprefix("caster:")
    if not run.isdecimal():
        return None
    read = caster_observed.observe(s,todo,stage,int(run),transport)
    return {"stage":stage,"run":read["run"],"revision":read["revision"],"status":read["status"]}


def check_receipt(root,task):
    """One per run of the job, for one that died is run again under its name."""
    job = Path(root)/"checks"/task.removeprefix(CHECK)
    spec = check_jobs._json(job/check_jobs.SPEC) or {}
    return "check-job:%s:%s:ended" % (job.name,spec.get("tries",0))


def receipt_id(task,turn):
    return "native-turn:%s:%s:settled" % (task,turn)


def tick(catalog,stop,receipts=(),catch_up=None):
    """Run due follow-up timers and hand over settled receipts; return the native turns to read next.

    With `catch_up`, read each waited turn's newest receipt without holding a long-poll. After a restart
    that puts a turn that settled while Core was down in the same batch as any overdue timer, ahead of it."""
    from .views import goal_roots
    from .web_api import ApiError, open_store
    entry = supervisor_entry()
    if not entry.is_file():
        # Compatibility for a standalone Python install without the Workbench bundle.
        path = native_execution.configured_socket()
        if path:
            path = str(Path(path).expanduser().absolute())
            native_pipeline.resume_workspace(catalog,path,lambda req:native_execution.local_request(path,req),stop)
        return []
    batch, watched = [], []
    for root in goal_roots(catalog):
        if stop.is_set():
            return watched
        if root.is_symlink() or (root/"chief.db").is_symlink():
            continue
        try:
            with closing(open_store(root)) as s:
                due = targets(s)
                if due:
                    pending = waits(s)
                    found = [{"todo":r["todo"],"eventId":r["eventId"]} for r in receipts if r["root"]==str(root)]
                    for w in pending if catch_up else ():
                        if w["task"].startswith(CHECK):
                            if check_jobs.ended(root,w["task"].removeprefix(CHECK)):
                                found.append({"todo":w["todo"],"eventId":check_receipt(root,w["task"])})
                            continue
                        try:settled = (catch_up(w["socket"],{"op":"wait","task":w["task"],"after":0,"timeoutMs":0}) or {}).get("settled")
                        except Conflict:settled = None
                        if settled:found.append({"todo":w["todo"],"eventId":receipt_id(w["task"],settled["turn"])})
                    batch.append({"root":str(root),"profile":s.profile()["id"],"tasks":due,"receipts":found})
                    watched += [{"root":str(root),**w} for w in pending]
        except (OSError,sqlite3.Error,Conflict,ValueError,TypeError,KeyError,ApiError):
            continue
    if not batch:
        return watched
    try:
        with subprocess.Popen([os.environ.get("CHIEF_SUPERAGENT_NODE","node"),"--disable-warning=ExperimentalWarning",str(entry)],
                              stdin=subprocess.PIPE,text=True,stdout=subprocess.DEVNULL,start_new_session=True,
                              env={**os.environ,"CHIEF_PYTHON":sys.executable}) as child:
            data = json.dumps(batch)
            while True:
                try:
                    child.communicate(data,timeout=1)
                    break
                except subprocess.TimeoutExpired:
                    data = None
                    if stop.is_set():
                        os.killpg(child.pid,signal.SIGKILL)
                        return watched
            if child.returncode:
                raise subprocess.CalledProcessError(child.returncode,child.args)
    except (OSError,subprocess.CalledProcessError) as exc:
        print("Hoopoe SuperAgent follow-up unavailable: "+str(exc),file=sys.stderr)
    return watched
