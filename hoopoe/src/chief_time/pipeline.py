"""Versioned task bindings; legacy checklists are not delivery receipts."""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
from .store import Conflict, decode, encode
from . import pipeline_proofs, workspace_pipelines

DEFAULT = "standard-delivery@1"
ROOK = "rook-delivery@1"

def template(ident, name, stages):
    return {"id": ident, "name": name, "stages": [
        {"id": key, "title": label, "acceptance": gate}
        for key, label, gate in stages
    ]}

TEMPLATES = {
    DEFAULT: template(DEFAULT, "通用交付", [
        ("implementation", "实施", "有明确交付候选或结果"),
        ("verification", "验收", "核对通过并保存证据"),
        ("delivery", "交付", "交付结果已确认"),
    ]),
    ROOK: template(ROOK, "Rook 研发交付", [
        ("development", "开发", "最新 main 的独立 worktree，最多 2 个开发 Agent，保留候选与测试"),
        ("review", "Review", "独立审核同一候选，结论和缺口可查询"),
        ("multica", "Multica 上传评估", "上传同一候选，完成 Multica 评估并保存记录"),
        ("merge", "合入", "有实际合入回执，不能用批准代替"),
        ("production", "主流量上线", "有明确授权和主流量上线回执，不能用合入或 Multica 代替"),
    ]),
}

DEFAULT_FILE = ".pipeline-default.json"


def default_for(catalog):
    try:
        value = json.loads((Path(catalog) / DEFAULT_FILE).read_text())
    except FileNotFoundError:
        value = os.environ.get("HOOPOE_DEFAULT_PIPELINE") or DEFAULT
    except (OSError, ValueError) as exc:
        raise Conflict("Pipeline default unreadable") from exc
    if not isinstance(value, str) or (value not in TEMPLATES and not workspace_pipelines.get(catalog,value)):
        raise Conflict("unknown Workspace default Pipeline")
    return value


def set_default(catalog, template_id, expected):
    from .deployment import atomic_json
    from .handoff import catalog_lock
    with catalog_lock(catalog):
        if template_id is None:
            raise Conflict("select a published Pipeline template")
        bind(template_id, catalog=catalog)
        current = default_for(catalog)
        if current == template_id:
            return current
        if current != expected:
            raise Conflict("Workspace default Pipeline changed; read it again")
        atomic_json(Path(catalog) / DEFAULT_FILE, template_id)
        return template_id


def bind(ident=None, todo_id=None, default=None, *, catalog=None):
    ident = ident if ident is not None else (default or DEFAULT)
    found = TEMPLATES.get(ident) if isinstance(ident, str) else None
    if found is None and catalog is not None:
        found = workspace_pipelines.get(catalog, ident)
    if found is None:
        raise Conflict("select a published Pipeline template")
    return {**deepcopy(found), "ownerTodoId": todo_id}


def valid_binding(binding):
    if not isinstance(binding, dict):
        return False
    ident = binding.get("id")
    if isinstance(ident, str) and ident in TEMPLATES:
        return bind(ident, binding.get("ownerTodoId")) == binding
    return workspace_pipelines.valid_binding(binding)


def key(binding, stage_id):
    return "delivery/" + binding["id"] + "/" + stage_id


def _artifact(s, todo, ref):
    if not isinstance(ref, str) or not ref.startswith("artifact:"):
        return False
    return bool(s.row("SELECT 1 FROM artifact_versions v JOIN artifacts a ON a.id=v.artifact_id "
                      "WHERE v.id=? AND a.todo_id=? AND v.goal_revision=?", (ref[9:], todo, s.todo(todo)["work_revision"])))


def _development_dispatched(s, owner):
    # Older tasks did not write the first Pipeline stage when they dispatched.
    # Only a confirmed, associated launch on the Task's owned worktree proves
    # it began. This can never stand in for the typed development receipt.
    return bool(owner and s.row("""
        SELECT 1 FROM actions a
        JOIN todos t ON t.id=a.todo_id
        JOIN workers w ON w.worker_id=a.worker_id AND w.todo_id=a.todo_id
        JOIN worktrees wt ON wt.todo_id=a.todo_id AND wt.path=w.worktree AND wt.state='owned'
        WHERE a.todo_id=? AND a.goal_revision=? AND a.kind='launch' AND a.state='confirmed' AND a.association='bound'
          AND w.route_state='bound' AND t.status IN ('active','reviewing','blocked') AND t.mode<>'paused'
    """, (owner, s.todo(owner)["work_revision"])))


def _forge_receipts(s,todo,facts):
    from . import delivery
    forge, ci = facts.get("merge",{}), facts.get("ci",{})
    if not forge.get("confirmed") or forge["status"] not in ("opened","merged"):
        return {}
    from .pipeline_observed import earlier_goal
    if earlier_goal(s,todo,forge["candidate"],forge.get("committed")):
        return {}
    candidate = [delivery.target(s,todo),delivery.contract(s.todo(todo)),forge["candidate"],forge["base"],forge["branch"]]
    refs = {"implementation":"forge:" + sha256(encode(candidate).encode()).hexdigest()}
    if ci.get("status")=="passed" and ci.get("confirmed"):
        refs["verification"] = "ci:" + sha256(encode([candidate,ci["pipeline"],ci["checks"]]).encode()).hexdigest()
    return refs


def project(s, binding):
    if not isinstance(binding, dict):
        return None
    ident = binding.get("id")
    # Preserve projection of older built-in snapshots; exact built-in validation
    # still applies on transfer and recording. A custom ID needs a valid schema.
    if not (isinstance(ident, str) and ident in TEMPLATES) and not workspace_pipelines.valid_binding(binding):
        return None
    # Pinned contract is authoritative; never classify a task by project name.
    owner = binding.get("ownerTodoId")
    current_goal_revision = s.todo(owner)["work_revision"] if owner else None
    typed=binding["id"]==ROOK
    from . import pipeline_observed
    observed_facts = {} if workspace_pipelines.valid_binding(binding) else pipeline_observed.current(s,owner)
    forge, ci = observed_facts.get("merge",{}), observed_facts.get("ci",{})
    forge_refs = {} if typed or workspace_pipelines.valid_binding(binding) else _forge_receipts(s,owner,observed_facts)
    from . import launch_readiness
    startup = next((v for v in launch_readiness.pending(s)
                    if v["todoId"] == owner), None) if owner else None
    from . import dispatch_receipts
    attempts = dispatch_receipts.project(s, owner) if typed else []
    direct = s.rows("SELECT payload FROM inbox WHERE todo_id=? AND kind='worker.direct_runtime_observation' "
                    "ORDER BY json_extract(payload,'$.sequence') DESC LIMIT 50",(owner,)) if typed and owner else []
    direct = [decode(r["payload"]) for r in direct]
    epoch=max((r["epoch"] for r in direct),default=None)
    direct_input=any(r["epoch"]==epoch and r["event"].get("kind")=="input" for r in direct)
    stages, prev_done, current = [], True, None
    for index, d in enumerate(binding["stages"]):
        if owner:
            records = s.rows("SELECT todo_id,status,evidence,created,updated FROM phases WHERE phase_key=? "
                             "AND goal_revision=? AND todo_id=?",
                             (key(binding, d["id"]), current_goal_revision, owner))
        else:
            records = s.rows("SELECT todo_id,status,evidence,created,updated FROM phases WHERE phase_key=?",
                             (key(binding, d["id"]),))
        records = [r for r in records if not s.transferred_out(r["todo_id"])]
        row = records[0] if len(records) == 1 else None
        evidence = decode(row["evidence"]) if row else []
        exact = [e for e in evidence if row and (_artifact(s,row["todo_id"],e)
                                                or (owner==row["todo_id"] and e==forge_refs.get(d["id"])))]
        proof=pipeline_proofs.read(s,row["todo_id"],binding,d["id"],evidence) if row and typed else None
        if proof and proof.get("artifact"):
            exact=["artifact:"+proof["artifact"]]
        elif proof and proof.get("source") == "core-review":
            # Native Review stores the pinned proof address as the exact review
            # record's message identity. Human Review stores a message ID instead.
            review = s.row("SELECT message_id FROM delivery_reviews WHERE id=? AND todo_id=?",
                           (proof["review_id"], row["todo_id"]))
            ref = (review or {}).get("message_id") or ""
            if ref.startswith("artifact:") and _artifact(s,row["todo_id"],ref):
                exact=[ref]
        observed = row["status"] if row else "pending"
        # An admitted repair keeps already-open Development active while its
        # exact input remains unconfirmed; the Worker observation stays separate.
        if not row and typed and index == 0 and (direct_input or (
                any(a.get("retryOf") or a["state"] in ("input_received","candidate_reported")
                    for a in attempts[:1]) if attempts else _development_dispatched(s, owner))):
            observed = "active"
        startup_blocker = startup if index == 0 and observed in ("pending", "active", "blocked") else None
        if startup_blocker:
            observed = "blocked"

        conflict = len(records) > 1 or (row and (not prev_done and observed != "pending" or observed == "completed" and not (proof if typed else exact)))
        status = "unverified" if conflict else observed
        if typed and status=="completed" and stages:
            head=stages[0].get("receipt") or {}
            if head.get("candidate")!=proof.get("candidate"):
                status="unverified"
        if typed and d["id"]=="review" and status=="completed" and forge.get("status")=="opened":
            current_review = s.row("SELECT * FROM delivery_reviews WHERE id=? AND todo_id=? "
                                   "AND (state='passed' OR reason='profile transfer')", (proof["review_id"],owner))
            if (not forge.get("confirmed") or not current_review or
                    (current_review["head_sha"],current_review["base_sha"],current_review["target_branch"])
                    != (forge.get("candidate"),forge.get("base"),forge.get("branch"))):
                status = "unverified"
        if typed and d["id"]=="production" and status=="completed":
            merge=next((p.get("receipt") for p in stages if p["id"]=="merge"),None) or {}
            if proof.get("merge_commit")!=merge.get("merge_commit") or proof.get("traffic")!="main":
                status="unverified"
        if current is None and status in ("active", "reviewing", "blocked", "unverified"):
            current = d["id"]
        stages.append({**d, "ordinal": index, "status": status, "evidence": exact,
                       "todoId": row["todo_id"] if row else owner, "created": row["created"] if row else None, "updated": row["updated"] if row else None,
                       **({"startupBlocker": startup_blocker} if startup_blocker else {}),
                       **({"receipt":proof} if proof else {}),
                       **({"observed":observed_facts[d["id"]]} if d["id"] in observed_facts else {})})
        prev_done = prev_done and status == "completed"
    result = {"id": binding["id"], "name": binding["name"], "stages": stages, "currentId": current}
    if typed and owner and stages[0]["status"] == "completed":
        from . import delivery
        development = stages[0]["receipt"]
        row = s.row("SELECT payload FROM inbox WHERE todo_id=? AND kind='pipeline.native_local_review' "
                    "AND json_extract(payload,'$.candidate')=? AND json_extract(payload,'$.base')=? "
                    "AND json_extract(payload,'$.contract')=? ORDER BY created DESC LIMIT 1",
                    (owner, development["candidate"], development["base"], delivery.contract(s.todo(owner))))
        if row:
            local = decode(row["payload"])
            result["localReview"] = {k:local[k] for k in ("candidate","base","artifact","turn")}
            if not forge and stages[1]["status"] == "pending":
                plan = s.row("SELECT json_extract(payload,'$.checkpoint.reason') AS reason FROM inbox WHERE id=?",
                             ("native-pipeline:"+owner,))
                result["currentId"] = "review"
                result["observed"] = {"blockedReason": (plan or {}).get("reason") or
                                      "local Review passed; awaiting the exact MR for formal Review"}
    if forge:
        blocker = forge.get("reason")
        if (not blocker and owner and not typed and not forge_refs and forge.get("confirmed")
                and forge["status"] in ("opened","merged")):
            blocker = "the MR head belongs to an earlier Goal; awaiting a new commit"
        if typed and current is None:
            current = next((stage["id"] for stage in stages if stage["status"]=="pending"),None)
            result["currentId"] = current
        if not blocker and typed and current == "review" and forge["status"] == "merged":
            blocker = "remote MR is merged; independent Review has no opened candidate"
        if not blocker and typed and current in ("development","review"):
            development = stages[0].get("receipt") or {}
            if (development.get("candidate"),development.get("base")) != (forge.get("candidate"),forge.get("base")):
                blocker = "awaiting typed Development receipt for the current MR head and base"
        if not blocker and typed and current=="review":
            plan = s.row("SELECT json_extract(payload,'$.checkpoint.reason') AS reason FROM inbox WHERE id=?",
                         ("native-pipeline:"+owner,))
            blocker = ((plan or {}).get("reason") or "awaiting independent Review of the sealed candidate")
            if not plan:
                existing = s.row("SELECT 1 FROM delivery_reviews WHERE todo_id=? AND state='open' AND head_sha=?",
                                 (owner,forge.get("candidate")))
                if not existing:
                    blocker = "awaiting authorized independent Review of the sealed candidate"
        result["observed"] = {"candidate":forge.get("candidate"),"base":forge.get("base"),
                              "confirmed":forge.get("confirmed",True),"blockedReason":blocker or ci.get("reason"),
                              "ci":ci or None}
    if owner and result["currentId"]:
        plan=s.row("SELECT json_extract(payload,'$.checkpoint') AS checkpoint FROM inbox WHERE id=?",
                   ("native-pipeline:"+owner,))
        checkpoint=decode(plan["checkpoint"]) if plan and plan["checkpoint"] else {}
        observation=checkpoint.get("observation") or {}
        from . import check_jobs
        checking=next((c for c in check_jobs.running(s.root) if c["todo"]==owner),None)
        if checking:
            result["checking"]={k:checking[k] for k in ("command","index","total","since")}
        if checkpoint.get("reason") and not (result.get("observed") or {}).get("blockedReason"):
            result["observed"]={**(result.get("observed") or {}),"blockedReason":checkpoint["reason"]}
        # An earlier stage or transferred Profile must not light up this stage's Worker.
        if (observation.get("stage")==result["currentId"] and
                str(checkpoint.get("nativeTask","")).startswith(s.profile()["id"]+":"+owner+":")):
            result["workerObservation"]={**{k:observation[k] for k in ("stage","runtime","state","updatedAt")},
                                         "dispatch":checkpoint["turn"]}
    # Use the same stage-bound slot for receipts from either runtime path.
    # Only the HC development launch has a typed role and input receipt here;
    # do not infer Review from an attached Reviewer or a Tool's online status.
    if (typed and owner and result["currentId"]=="development" and "workerObservation" not in result and
            not direct and not s.row("SELECT 1 FROM inbox WHERE id IN (?,?)",
                                     ("direct-runtime:"+owner,"native-pipeline:"+owner))):
        hc_observation=dispatch_receipts.development_observation(s,owner)
        if hc_observation:
            result["workerObservation"]=hc_observation
    # Read-only identity used by evidence consumers. Do not derive it from
    # Worker activity or the first proof in the timeline.
    if typed and owner:
        latest = attempts[0] if attempts else None
        development = stages[0].get("receipt") if stages[0]["status"] == "completed" else None
        observed_candidate = forge.get("candidate") if forge.get("confirmed") else None
        sealed = bool(development and pipeline_proofs.still_current(s,owner,development)
                      and (not latest or development.get("dispatch") == latest["id"])
                      and (not forge or (forge.get("confirmed") and
                           (development.get("candidate"),development.get("base")) ==
                           (forge.get("candidate"),forge.get("base")))))
        result["candidateIdentity"] = {
            "todoId": owner, "attemptId": latest["id"] if latest else (development or {}).get("dispatch"),
            "sealed": sealed,
            "candidate": development["candidate"] if sealed else
                         ((latest.get("report") or {}).get("candidate") if latest else observed_candidate),
        }
    if attempts:
        result["dispatches"] = attempts
    if direct:
        result["directRuntime"] = direct[0]
    elif owner and s.row("SELECT 1 FROM inbox WHERE id IN (?,?)",("direct-runtime:"+owner,"native-pipeline:"+owner)):
        result["directRuntime"]={"epoch":0,"event":{"kind":"configured"}}
    # The verified external rollout and the native gate ledger serve different purposes.
    live = observed_facts.get("production")
    if live and live["status"] == "live":
        result["delivery"] = {"status": "live", "version": live["mergeCommit"], "run": live["run"],
                              "verifiedAt": live["updated"],
                              "unrecordedGates": [p["id"] for p in stages if p["status"] != "completed"]}
    return result


def advance_readback(s,binding,todo,forge,ci):
    from . import delivery
    if (not valid_binding(binding) or workspace_pipelines.valid_binding(binding) or binding.get("ownerTodoId")!=todo or not forge.get("confirmed")
            or forge["status"] not in ("opened","merged") or s.profile()["mode"]!="auto" or not s.ready(s.todo(todo))):
        return []
    if s.row("SELECT 1 FROM inbox WHERE id=?",("native-pipeline:"+todo,)):
        return []
    stages = project(s,binding)["stages"]
    advanced = []

    def write(stage,status,evidence=()):
        revision = s.todo(todo)["revision"]
        s._upsert_phase_row(todo,key(binding,stage["id"]),stage["title"],stage["ordinal"],
                            status,stage["acceptance"],evidence,revision)
        if s.todo(todo)["revision"] != revision:
            advanced.append(stage["id"])

    if binding["id"]==ROOK:
        dev, review, *later = stages
        proof = dev.get("receipt") or {}
        if (forge["status"]!="opened" or dev["status"]!="completed" or not pipeline_proofs.still_current(s,todo,proof)
                or (proof.get("candidate"),proof.get("base"))!=(forge["candidate"],forge["base"]) or forge["branch"]!="main"
                or any(stage["status"]!="pending" for stage in later)):
            return advanced
        if review["status"] not in ("pending","active","reviewing"):
            return advanced
        review_row = s.row("SELECT * FROM delivery_reviews WHERE todo_id=? AND state='passed'", (todo,))
        binding_now = {"goal_revision":s.todo(todo)["work_revision"],"target":encode(delivery.target(s,todo)),"contract":delivery.contract(s.todo(todo)),
                       "head_sha":forge["candidate"],"base_sha":forge["base"],"target_branch":forge["branch"]}
        if review_row and delivery._same(review_row,binding_now):
            receipt = pipeline_proofs.attest(s,binding,todo,"review",{"review_id":review_row["id"]})
            write(review,"completed",[receipt["ref"]])
        elif review["status"]=="pending":
            write(review,"active")
        return advanced

    implementation, verification, delivery_stage = stages
    refs = _forge_receipts(s,todo,{"merge":forge,"ci":ci or {}})
    if not refs:
        return advanced
    for stage,prefix in ((implementation,"forge:"),(verification,"ci:")):
        row = s.row("SELECT status,evidence FROM phases WHERE todo_id=? AND goal_revision=? AND phase_key=?",
                    (todo,s.todo(todo)["work_revision"],key(binding,stage["id"])))
        evidence = decode(row["evidence"]) if row else []
        managed = not row or row["status"]=="pending" or (len(evidence)==1 and evidence[0].startswith((prefix,"forge:")))
        if not managed:
            if stage["status"]!="completed":
                return advanced
        elif stage["id"] in refs:
            write(stage,"completed",[refs[stage["id"]]])
        else:
            if not ci or not ci.get("confirmed"):
                if not row or row["status"]=="pending":
                    write(stage,"blocked",[refs["implementation"]])
                return advanced
            pending = any(check["status"] in ("created","pending","running","waiting_for_resource")
                          for check in ci["checks"].values())
            write(stage,"active" if pending else "blocked",[refs["implementation"]])
            return advanced
    if delivery_stage["status"]=="pending":
        write(delivery_stage,"active")
    return advanced


# A native plan runs the first two stages of its Pipeline: Development and its independent Review.
NATIVE_STAGES = 2


def record(s, binding, todo, stage_id, status, evidence, generation, revision, write_key=None):
    """A Chief's stage write, whichever engine carries it."""
    from . import delivery
    with s.tx():
        s.check_generation(generation)
        plan = s.row("SELECT json_extract(payload,'$.goal_revision') AS goal_revision, "
                     "json_extract(payload,'$.contract') AS contract FROM inbox WHERE id=?",("native-pipeline:"+todo,))
        # A plan pinned to an earlier Goal or Rook Spec never runs again, so it no longer owns its stages.
        if (plan and (plan["goal_revision"],plan["contract"]) == (s.todo(todo)["work_revision"],delivery.contract(s.todo(todo))) and binding
                and any(d["id"] == stage_id for d in binding["stages"][:NATIVE_STAGES])):
            raise Conflict("Core records this stage from its native receipt")
        return write_stage(s,binding,todo,stage_id,status,evidence,revision,write_key)


def write_stage(s, binding, todo, stage_id, status, evidence=(), revision=None, write_key=None):
    """The gated write of one bound stage, in the caller's transaction."""
    from .schema11 import PHASE_STATUS
    if status not in PHASE_STATUS:
        raise Conflict("unknown phase status")
    if not valid_binding(binding):
        raise Conflict("this task has no valid bound Pipeline")
    definition = next(((i,d) for i,d in enumerate(binding["stages"]) if d["id"] == stage_id),None)
    if not definition:
        raise Conflict("stage not in bound Pipeline")
    owner = binding.get("ownerTodoId")
    if owner and owner != todo:
        raise Conflict("only the bound delivery Todo may record this Pipeline")
    i, d = definition
    current_goal_revision = s.todo(todo)["work_revision"]
    if any(s.row("SELECT 1 FROM phases p, json_each(p.evidence) e "
            "WHERE p.todo_id=? AND p.goal_revision<>? AND e.value=?",
            (todo, current_goal_revision, ref)) for ref in evidence):
        raise Conflict("stage evidence belongs to an earlier Goal revision")
    p = project(s,binding)
    typed=binding["id"]==ROOK
    proof=pipeline_proofs.read(s,todo,binding,stage_id,evidence) if typed else None
    if status=="completed" and typed:
        if not proof or not pipeline_proofs.still_current(s,todo,proof):
            raise Conflict("Rook stage completion requires a typed receipt for this stage, Todo and current contract")
        if i and (p["stages"][0].get("receipt") or {}).get("candidate")!=proof.get("candidate"):
            raise Conflict("stage receipt does not match the development candidate")
        if stage_id=="production" and (p["stages"][i-1].get("receipt") or {}).get("merge_commit")!=proof.get("merge_commit"):
            raise Conflict("production readback does not match the confirmed merge commit")
    elif status=="completed" and not evidence:
        raise Conflict("completion requires at least one pinned artifact version")
    if any(not (_artifact(s,todo,ref) or (proof and ref==proof["ref"])) for ref in evidence):
        raise Conflict("unowned artifact or receipt is not evidence for this stage")
    if any(stage["status"] != "completed" for stage in p["stages"][:i]):
        raise Conflict("earlier Pipeline stage not completed")
    if typed and any(stage["status"]!="pending" for stage in p["stages"][i+1:]) and proof and (p["stages"][i].get("receipt") or {}).get("ref")!=proof["ref"]:
        raise Conflict("a downstream stage already relies on the sealed receipt")
    if any(stage["todoId"] not in (None,todo) for stage in p["stages"]):
        raise Conflict("Pipeline already recorded by a different Todo")
    if any(stage["status"] != "pending" for stage in p["stages"][i+1:]) and status != "completed":
        raise Conflict("cannot reopen an earlier stage while later stages are recorded")
    return s._upsert_phase_row(todo,key(binding,stage_id),d["title"],i,status,d["acceptance"],evidence,revision,write_key)


def claimed_rook_wake(s,todo,generation,wake):
    """Deny stale or unrelated coordinator turns; caller checks native identity."""
    if generation is None or not wake:
        raise Conflict("provide both the coordinator generation and claimed wake")
    s.check_generation(generation)
    w = s.open_wake()
    if (not w or w["state"] != "running" or w["id"] != wake or w["generation"] != generation
            or not s.row("SELECT 1 FROM inbox WHERE todo_id=? AND wake_id=? AND settled=0", (todo,wake))
            or not s.ready(s.todo(todo))):
        raise Conflict("current claimed wake must cover this active Rook Todo")


def enter_rook_review(s,binding,todo,ref,revision,transport,*,coordinator=None):
    """Apply existing evidence atomically; never approve or skip Review."""
    from . import delivery, lifecycle, handoff
    if not binding or binding.get("id")!=ROOK or binding.get("ownerTodoId")!=todo:
        raise Conflict("Review entry requires the Todo's bound Rook Pipeline")
    target=delivery.target(s,todo)
    mr=delivery.refresh(s,transport,todo,tgt=target)
    with handoff.catalog_lock(s.root.parent), s.tx():
        t=s.todo(todo)
        if coordinator is not None:
            claimed_rook_wake(s,todo,*coordinator)
        expected_mode = "auto" if coordinator is not None else "manual"
        if t["mode"]!=expected_mode or t["status"] not in ("active","reviewing") or t["decision"] or t["unmet_dependencies"] or s.transferred_out(todo):
            raise Conflict("Review entry requires an active Todo in " + expected_mode + " mode with no open decision or dependency")
        if handoff.meta(s.root).get("pipeline")!=binding or delivery.target(s,todo)!=target:
            raise Conflict("Pipeline or MR target changed during readback")
        proof=pipeline_proofs.read(s,todo,binding,"development",[ref])
        if not proof or not pipeline_proofs.still_current(s,todo,proof):
            raise Conflict("a matching development receipt for the current Todo contract is required")
        if mr.get("state")!="opened" or mr["target_branch"]!="main" or (mr["sha"],mr["diff_refs"]["base_sha"])!=(proof["candidate"],proof["base"]):
            raise Conflict("current open MR head and base do not match development proof")
        tree=s.row("SELECT * FROM worktrees WHERE path=? AND todo_id=? AND state='owned'",(proof["worktree"],todo))
        facts=lifecycle.checkout_facts(tree["repo"],tree["path"]) if tree else None
        if not facts or (facts["head"],facts["branch"])!=(proof["candidate"],tree["branch"]) or lifecycle._read(tree["path"],"status","--porcelain")!="":
            raise Conflict("owned worktree no longer matches development proof")
        if not _artifact(s,todo,"artifact:"+proof["artifact"]):
            raise Conflict("development evidence no longer belongs to this Todo")
        entry="operator-review-entry:"+sha256(encode([ref,target]).encode()).hexdigest()
        p=project(s,binding)
        dev,review,*later=p["stages"]
        if (dev.get("receipt") or {}).get("ref")==ref and dev["status"]=="completed" and review["status"] in ("active","reviewing") and s.row("SELECT 1 FROM inbox WHERE id=? AND todo_id=?",(entry,todo)):
            return {"pipeline":p,"mr":target["mr"],"candidate":proof["candidate"],"alreadyApplied":True}
        if t["revision"]!=revision:
            raise Conflict("Todo revision changed")
        if dev["status"] not in ("pending","active","reviewing","completed") or (dev["status"]=="completed" and (dev.get("receipt") or {}).get("ref")!=ref) or review["status"]!="pending" or any(x["status"]!="pending" for x in later):
            raise Conflict("cannot replace a sealed candidate or move a later stage")
        for phase,evidence,status in ((dev,[ref],"completed"),(review,[],"active")):
            s._upsert_phase_row(todo,key(binding,phase["id"]),phase["title"],phase["ordinal"],status,
                                phase["acceptance"],evidence,s.todo(todo)["revision"])
        s._event(entry,todo,
                 "pipeline.review_started",{"actor":"chief" if coordinator else "operator","candidate":proof["candidate"],"mr":target["mr"],"receipt":ref,
                                             **({"wake":coordinator[1]} if coordinator else {})})
        return {"pipeline":project(s,binding),"mr":target["mr"],"candidate":proof["candidate"],"alreadyApplied":False}


def return_rook_development(s,binding,todo,candidate,artifact,revision):
    """Record a Review rejection without deleting the previous candidate or receipts."""
    from . import handoff, delivery
    if not binding or binding.get("id")!=ROOK or binding.get("ownerTodoId")!=todo:
        raise Conflict("operator Review return requires the Todo's bound Rook Pipeline")
    with handoff.catalog_lock(s.root.parent), s.tx():
        t=s.todo(todo)
        if t["mode"]!="manual" or t["status"] not in ("active","reviewing") or t["decision"] or t["unmet_dependencies"]:
            raise Conflict("operator Review return requires an active manual Todo with no open decision or dependency")
        if handoff.meta(s.root).get("pipeline")!=binding:
            raise Conflict("Pipeline binding changed")
        target=delivery.target(s,todo)
        if not pipeline_proofs._artifact(s,todo,artifact,"review"):
            raise Conflict("a versioned Review artifact belonging to this Todo is required")
        p=project(s,binding)
        dev,review,*later=p["stages"]
        entry="operator-review-return:"+sha256(encode([target,candidate,artifact]).encode()).hexdigest()
        if dev["status"]=="active" and review["status"]=="pending" and s.row("SELECT 1 FROM inbox WHERE id=? AND todo_id=?",(entry,todo)):
            return {"pipeline":p,"candidate":candidate,"alreadyApplied":True}
        if t["revision"]!=revision:
            raise Conflict("Todo revision changed")
        proof=dev.get("receipt") or {}
        if dev["status"]!="completed" or proof.get("candidate")!=candidate or review["status"] not in ("active","reviewing","blocked") or any(x["status"]!="pending" for x in later):
            raise Conflict("only the current reviewed candidate can return before later stages start")
        for phase,status in ((review,"pending"),(dev,"active")):
            s._upsert_phase_row(todo,key(binding,phase["id"]),phase["title"],phase["ordinal"],status,
                                phase["acceptance"],[],s.todo(todo)["revision"])
        s._event(entry,todo,"pipeline.review_returned",{"actor":"operator","candidate":candidate,
                 "mr":target["mr"],"developmentReceipt":proof["ref"],"reviewArtifact":artifact})
        return {"pipeline":project(s,binding),"candidate":candidate,"alreadyApplied":False}


def guard_development_launch(s,todo,target,intent,action_id):
    """Bound Rook development slots. Run within the Store admission transaction."""
    from .handoff import meta
    b=meta(s.root).get("pipeline")
    if not b or b.get("id")!=ROOK:
        return
    t=s.todo(todo)
    if b.get("ownerTodoId") and b["ownerTodoId"]!=t["id"]:
        return
    runtime=intent.get("runtime") or {}
    current=project(s,b)["stages"][0]["status"]
    if current=="completed" and intent.get("dispatch_receipts")==1:
        raise Conflict("sealed Development must be reopened before dispatching another development Worker")
    if current=="completed" and runtime.get("role")!="development":
        return
    if target.get("machine"):
        raise Conflict("Rook development requires an owned local Task worktree on the executing Core")
    w=s.row("SELECT * FROM worktrees WHERE path=? AND todo_id=? AND state='owned'",(target.get("cwd"),todo))
    if not w:
        raise Conflict("Rook development requires an owned Task worktree")
    if intent.get("recover_worker"):
        return  # same logical slot; separate exact-session recovery guard
    live=0
    workers=s.rows("SELECT observed FROM workers WHERE todo_id=?",(todo,))
    for worker in workers:
        if (decode(worker["observed"]) or {}).get("status")!="finished":
            live+=1  # missing/unreachable/detached are not enough to give the slot away
    pending=s.row("SELECT COUNT(*) n FROM actions WHERE todo_id=? AND kind='launch' AND id<>? "
                  "AND (state IN ('prepared','unknown') OR (state='confirmed' AND association IS NULL))",
                  (todo,action_id))["n"]
    if live+pending>=2:
        raise Conflict("Rook development allows at most two running or unresolved Agent launches")


def guard_merge(s,todo,intent):
    """A passed review alone cannot merge a bound Rook task before Multica."""
    from .handoff import meta
    b=meta(s.root).get("pipeline")
    if not b or b.get("id")!=ROOK:
        return
    if b.get("ownerTodoId") and b["ownerTodoId"]!=todo:
        raise Conflict("merge must be issued by the Pipeline's delivery Todo")
    stages=project(s,b)["stages"][:3]
    if len(stages)!=3:
        raise Conflict("missing Rook merge prerequisites")
    for stage in stages:
        proof=stage.get("receipt")
        if (stage.get("todoId")!=todo or stage.get("status")!="completed" or not proof or
            not pipeline_proofs.still_current(s,todo,proof) or proof["candidate"]!=intent.get("sha")):
            raise Conflict("merge blocked: same-candidate "+stage["title"]+" receipt is missing or stale")
    if stages[1]["receipt"]["review_id"]!=intent.get("review"):
        raise Conflict("merge requires the exact Review recorded in the Pipeline")


def guard_completion(s, current, proposed, *, awaiting_user=False):
    from . import delivery, handoff
    binding = handoff.meta(s.root).get("pipeline")
    if not binding or binding.get("ownerTodoId") != current["id"]:
        return
    if delivery.contract(proposed) != delivery.contract(current):
        raise Conflict("record acceptance of the changed contract before completing the Pipeline Todo")
    projected = project(s, binding)
    if projected is None:
        raise Conflict("Todo completion requires a valid pinned Pipeline")
    for stage in projected["stages"]:
        if awaiting_user and binding["id"] == DEFAULT and stage["id"] == "delivery" and stage["status"] == "active":
            continue
        proof = stage.get("receipt")
        if stage["status"] != "completed" or (proof and not pipeline_proofs.still_current(s, current["id"], proof)):
            raise Conflict("Todo completion requires formal Pipeline acceptance: " + stage["id"])
    # Candidate sealing is a proof policy of the Pipelines whose projection exposes a candidate, not of every Pipeline.
    identity = projected.get("candidateIdentity")
    if identity is not None and not (identity["sealed"] and identity["candidate"]):
        raise Conflict("Todo completion requires every Pipeline stage sealed against the current candidate")
