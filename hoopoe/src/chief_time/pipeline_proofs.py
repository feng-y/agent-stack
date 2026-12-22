"""Rook stage receipts. Artifacts alone are never transition tokens."""
import hashlib
import re
from contextlib import nullcontext

from .store import Conflict, decode, encode, now

SHA=re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
ID=re.compile(r"[A-Za-z0-9_.:/-]{1,180}\Z")
DDL="""CREATE TABLE IF NOT EXISTS pipeline_stage_receipts(
 id TEXT PRIMARY KEY, todo_id TEXT NOT NULL REFERENCES todos(id),
 goal_revision INTEGER,
 pipeline TEXT NOT NULL, stage TEXT NOT NULL, proof TEXT NOT NULL, created REAL NOT NULL
)"""


def _sha(value):
    return isinstance(value,str) and bool(SHA.fullmatch(value))


def _text_id(value):
    return isinstance(value,str) and bool(ID.fullmatch(value))


def _artifact(s,todo,version,category):
    return s.row("SELECT a.id,v.id,v.kind,v.path,v.sha256 FROM artifact_versions v "
                 "JOIN artifacts a ON a.id=v.artifact_id WHERE v.id=? AND a.todo_id=? "
                 "AND a.category=? AND v.goal_revision=? AND a.invalidated_at IS NULL AND v.invalidated_at IS NULL",
                 (version,todo,category,s.todo(todo)["goal_revision"]))


def attest(s,binding,todo,stage,attestation,*,coordinator=None):
    """Create a typed receipt from the local operator's readback or a Core-owned ledger.
    Does not deploy, merge, or mark a stage complete.
    """
    from . import delivery, pipeline
    if not binding or binding.get("id")!=pipeline.ROOK or (binding.get("ownerTodoId") and binding["ownerTodoId"]!=todo):
        raise Conflict("typed Rook receipt must belong to the Task's delivery Todo")
    if not isinstance(attestation,dict):
        raise Conflict("stage receipt must be a structured JSON object")
    with (nullcontext() if s.db.in_transaction else s.tx()):
        if coordinator is not None:
            if stage!="development":
                raise Conflict("automatic Rook receipt is limited to Development")
            pipeline.claimed_rook_wake(s,todo,*coordinator)
        t=s.todo(todo)
        goal_revision=t["goal_revision"]
        contract=delivery.contract(t)
        p=pipeline.project(s,binding)
        snapshot={**attestation,"goal_revision":goal_revision,"spec_contract":contract,"contract":contract}
        if stage=="review":
            if set(attestation)!={"review_id"} or not _text_id(attestation["review_id"]):
                raise Conflict("Review requires an existing passed review_id")
            r=s.row("SELECT * FROM delivery_reviews WHERE id=? AND todo_id=? AND state='passed'",
                    (attestation["review_id"],todo))
            if not r or r["goal_revision"]!=goal_revision or r["contract"]!=contract or not _sha(r["head_sha"]):
                raise Conflict("Review is not a passed readback for this Todo and contract")
            snapshot.update(candidate=r["head_sha"],source="core-review")
        elif stage=="merge":
            if set(attestation)!={"action_id"} or not _text_id(attestation["action_id"]):
                raise Conflict("merge requires an existing confirmed action_id")
            a=s.row("SELECT * FROM actions WHERE id=? AND todo_id=? AND kind='merge' AND state='confirmed'",
                    (attestation["action_id"],todo))
            receipt=decode(a["receipt"]) if a else {}
            intent=decode(a["intent"]) if a else {}
            if not receipt or not _sha(receipt.get("sha")) or receipt.get("sha")!=intent.get("sha") or not _sha(receipt.get("merge_commit_sha")):
                raise Conflict("merge action is not a confirmed exact-candidate forge receipt")
            rv=next((x.get("receipt") for x in p["stages"] if x["id"]=="review"),None) or {}
            if rv.get("review_id")!=intent.get("review"):
                raise Conflict("merge action was not made against the Pipeline's recorded Review")
            snapshot.update(candidate=receipt["sha"],merge_commit=receipt["merge_commit_sha"],source="core-merge")
        else:
            shapes={
                "development":({"candidate","artifact","check_id","environment","worktree"},"code","worktree"),
                "multica":({"candidate","artifact","upload_id","evaluation_id","environment"},"backtest","multica"),
                "production":({"candidate","artifact","deployment_id","merge_commit","environment","traffic"},"report","production"),
            }
            if stage not in shapes:
                raise Conflict("unknown Rook Pipeline stage")
            fields,category,environment=shapes[stage]
            if set(attestation)!=fields or attestation["environment"]!=environment or not all(_text_id(v) for v in attestation.values()):
                raise Conflict("stage requires the right environment and its exact structured readback identifiers")
            artifact = _artifact(s,todo,attestation["artifact"],category)
            if not _sha(attestation["candidate"]) or not artifact:
                raise Conflict("stage requires an exact candidate SHA and its matching versioned evidence type")
            if stage=="development":
                from .lifecycle import _read, checkout_facts
                work=s.row("SELECT * FROM worktrees WHERE path=? AND todo_id=? AND state='owned'",(attestation["worktree"],todo))
                facts=checkout_facts(work["repo"],work["path"]) if work else None
                if not facts or facts["head"]!=attestation["candidate"] or facts["branch"]!=work["branch"]:
                    raise Conflict("development proof must name the actual candidate HEAD of an owned worktree")
                if coordinator is not None:
                    from .dispatch_receipts import require_candidate
                    dispatch=require_candidate(s,todo,attestation["worktree"],attestation["candidate"])
                    if dispatch:
                        snapshot["dispatch"]=dispatch
                    from .handoff import artifacts
                    if artifact["kind"]!="file" or _read(work["path"],"status","--porcelain")!="":
                        raise Conflict("coordinator Development proof requires a clean owned worktree and a pinned local evidence file")
                    try:
                        actual = artifacts([{"path":artifact["path"]}])[0]
                    except (OSError, ValueError) as e:
                        raise Conflict("pinned Development evidence is unavailable") from e
                    if actual["sha256"]!=artifact["sha256"] or not actual["size"]:
                        raise Conflict("pinned Development evidence changed or is empty")
                snapshot["base"]=work["base"]
            if stage=="production":
                merge=next((x.get("receipt") for x in p["stages"] if x["id"]=="merge"),None) or {}
                if (attestation["traffic"]!="main" or not _sha(attestation["merge_commit"]) or
                    attestation["merge_commit"]!=merge.get("merge_commit")):
                    raise Conflict("production requires the confirmed merge commit and actual main-traffic readback")
            snapshot.update(source="coordinator-readback" if coordinator is not None else "operator-readback")
        previous=p["stages"][0].get("receipt") if p["stages"] else None
        if stage!="development" and (not previous or previous.get("candidate")!=snapshot["candidate"]):
            raise Conflict("stage readback does not match the development candidate")
        s.db.execute(DDL)
        canonical=encode(snapshot)
        ref=hashlib.sha256(encode([todo,binding["id"],stage,canonical]).encode()).hexdigest()
        s.db.execute("INSERT OR IGNORE INTO pipeline_stage_receipts(id,todo_id,goal_revision,pipeline,stage,proof,created) VALUES(?,?,?,?,?,?,?)",
                     (ref,todo,goal_revision,binding["id"],stage,canonical,now()))
    return {"ref":"receipt:"+ref,"stage":stage,"proof":snapshot}


def read(s,todo,binding,stage,refs):
    refs=[r[8:] for r in refs if isinstance(r,str) and r.startswith("receipt:")]
    if len(refs)!=1 or not s.row("SELECT 1 FROM sqlite_master WHERE name='pipeline_stage_receipts'"):
        return None
    row=s.row("SELECT proof FROM pipeline_stage_receipts WHERE id=? AND todo_id=? AND goal_revision=? AND pipeline=? AND stage=?",
              (refs[0],todo,s.todo(todo)["goal_revision"],binding["id"],stage))
    if not row:
        return None
    value=decode(row["proof"])
    if not isinstance(value,dict) or not _sha(value.get("candidate")):
        return None
    return {**value,"ref":"receipt:"+refs[0]}


def still_current(s,todo,receipt):
    from .delivery import contract
    current=s.todo(todo)
    if receipt.get("goal_revision")!=current["goal_revision"] or receipt.get("spec_contract") not in (None,contract(current)):
        return False
    if receipt.get("dispatch"):
        from .dispatch_receipts import require_candidate
        try:
            return require_candidate(s,todo,receipt["worktree"],receipt["candidate"])==receipt["dispatch"]
        except Conflict:
            return False
    return True
