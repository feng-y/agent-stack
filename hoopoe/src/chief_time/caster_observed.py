"""Owner-local release callback. Read authoritative facts, never mutate the forge or Caster."""
import json
import subprocess
from hashlib import sha256

from .store import Conflict, encode
from .deployment import atomic_json
from . import delivery, handoff, pipeline, pipeline_observed

APPS = {"multica":44960,"production":45104}


def read_connector(name, operation, params):
    try:
        raw = subprocess.run(
            ["claw-sec","connector","call",name,operation,"--alias",name+"-default","--params","-"],
            input=json.dumps(params), text=True, capture_output=True, check=True, timeout=15)
        envelope = json.loads(raw.stdout)
        if envelope.get("status") != "ok":
            raise ValueError("unavailable")
        value = envelope["data"]
        if isinstance(value,dict) and "code" in value:
            if value["code"] != 0:
                raise ValueError("unavailable")
            value = value["data"]
        elif isinstance(value,dict) and "data" in value:
            value = value["data"]
        return value
    except (ValueError, KeyError, AttributeError, subprocess.SubprocessError, OSError) as e:
        raise Conflict(f"{name} {operation} readback unavailable; keep the existing release ID") from e


def bound_revision(store, todo, stage, transport=None):
    if stage not in APPS:
        raise Conflict("expected a Rook Pipeline release stage")
    bound=handoff.meta(store.root).get("pipeline") or {}
    if bound.get("id")!=pipeline.ROOK or bound.get("ownerTodoId")!=todo or store.transferred_out(todo):
        raise Conflict("release is not owned by this Workspace task")
    target=delivery.target(store,todo)
    mr=delivery._remote_mr(transport or delivery.Transport(),target)
    merge=mr.get("merge_commit_sha")
    if mr["target_branch"]!="main" or (stage=="production" and (mr.get("state")!="merged" or not pipeline_observed._sha(merge))):
        raise Conflict("release must belong to the bound MR and target branch")
    return target,mr,merge if stage=="production" else mr["sha"]


def preflight(store,todo,stage,commit,transport=None):
    _,_,expected=bound_revision(store,todo,stage,transport)
    if expected!=commit:
        raise Conflict("release image does not match the exact bound MR revision")
    return {"stage":stage,"revision":expected,"app":APPS[stage]}


def observe(store, todo, stage, deployment_id, transport=None, read=read_connector):
    if type(deployment_id) is not int or deployment_id <= 0:
        raise Conflict("expected a positive Caster release ID")
    target,mr,sha=bound_revision(store,todo,stage,transport)
    app=APPS[stage]
    candidate,merge=mr["sha"],mr.get("merge_commit_sha")
    dep = read("caster","get_deployment",{"deployment_id":deployment_id})
    if (not isinstance(dep,dict) or dep.get("id")!=deployment_id or
        (dep.get("application") or {}).get("id")!=app or
        (dep.get("pod_template") or {}).get("version")!=sha+"-nyx"):
        raise Conflict("Caster release does not match the exact app and revision")
    remote_status = dep.get("status")
    states = {"init":"created","deploying":"deploying" if stage=="production" else "evaluating",
              "failed":"failed","paused":"blocked"}
    if remote_status=="finished":
        instances = read("casteron","instances",{"app_id":str(app),"zone":""})
        n = dep.get("scale_instances")
        if type(n) is not int or n <= 0 or not isinstance(instances,list):
            raise Conflict("finished rollout has no usable replica readback")
        count=sum(1 for item in instances if isinstance(item,dict) and
                  (item.get("version"),item.get("status"),item.get("health"))==(sha+"-nyx","Running","healthy"))
        status = ("live" if stage=="production" else "deployed") if count == len(instances) == n else (
            "deploying" if stage=="production" else "evaluating")
    else:
        status = states.get(remote_status)
        if not status:
            raise Conflict("unrecognized Caster state; keep the existing release ID")
        count = n = None
    with handoff.catalog_lock(store.root.parent),store.tx():
        bound=handoff.meta(store.root).get("pipeline") or {}
        if (bound.get("id")!=pipeline.ROOK or bound.get("ownerTodoId")!=todo or
            store.transferred_out(todo) or delivery.target(store,todo)!=target):
            raise Conflict("release ownership changed during readback")
        pipeline_observed.observe_forge(store,todo,target,mr)
        fact={"status":status,"candidate":candidate,"base":mr["diff_refs"]["base_sha"],
              "run":"caster:"+str(deployment_id),"source":"caster-readback",
              "app":app,"revision":sha,"healthy":count,"expected":n}
        if stage=="production":
            fact["mergeCommit"]=merge
        # Preserve the pinned proof expected by older readers. The fact and
        # catalog reference commit together; an interrupted write can leave only
        # an unreferenced, content-addressed JSON file, never a visible receipt.
        proof={"stage":stage,"target":target,"fact":fact}
        digest=sha256(encode(proof).encode()).hexdigest()
        receipt=store.root/"release-readbacks"/(digest+".json")
        atomic_json(receipt,proof)
        artifact=store.pin_artifact(
            todo,path=str(receipt.resolve()),title=f"Caster {stage} #{deployment_id} · {status}",
            category="report" if stage=="production" else "backtest",created_by="user",
            pinned_by="user",source_kind="user_attach",_already_in_tx=True)
        fact["artifact"]=artifact["versionId"]
        changed=pipeline_observed._save(store,todo,stage,target,fact)
        return {**fact,"changed":changed}
