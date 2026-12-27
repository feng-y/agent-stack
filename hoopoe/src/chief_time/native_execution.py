"""Owner-side bridge from a Hoopoe Todo to the direct Runtime host."""
import json
import os
from pathlib import Path
import socket
import stat
import uuid

from .store import Conflict, decode


def configured_socket():
    value=os.environ.get("HOOPOE_NATIVE_RUNTIME_SOCKET")
    if value:return value
    default=Path.home()/".local/state/hoopoe/native/runtime.sock"
    return str(default) if default.exists() else None


def local_request(path, request):
    path=Path(path).expanduser()
    try:
        inode=path.lstat()
        parent=path.parent.resolve()
        directory=parent.stat()
    except OSError as exc:
        raise Conflict("native host is not running on this Workspace") from exc
    if (not path.is_absolute() or path.parent != parent or inode.st_uid != os.getuid()
            or not stat.S_ISSOCK(inode.st_mode) or inode.st_mode & 0o077
            or directory.st_uid != os.getuid() or directory.st_mode & 0o077):
        raise Conflict("native host needs an owner-only local socket")
    ident=uuid.uuid4().hex
    body=json.dumps({**request,"id":ident},ensure_ascii=False).encode()+b"\n"
    if len(body)>600000:
        raise Conflict("native request exceeds size limit")
    try:
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as peer:
            peer.settimeout(5 if request.get("op") in ("state","inventory","instance") else 95)
            peer.connect(str(path))
            peer.sendall(body)
            # Leave the stream writable until a result is observed. A timeout
            # is uncertainty, not an instruction to replay a native send.
            with peer.makefile("rb") as stream:
                raw=stream.readline(8*1024*1024)
        result=json.loads(raw)
    except (OSError,ValueError,TypeError) as exc:
        raise Conflict("native command result unconfirmed; inspect before acting again") from exc
    if not isinstance(result,dict) or result.get("id")!=ident:
        raise Conflict("native command response did not match its request")
    if result.get("ok") is not True:
        raise Conflict(result.get("error") or "native command refused")
    data = result.get("data")
    if request.get("op") == "state":
        task = data.get("task") if isinstance(data, dict) else None
        if not isinstance(task, dict) or not task.get("id") or task["id"] != request.get("task"):
            raise Conflict("native state does not match the requested Task")
    return data


def owned_root(s,todo,path):
    from .lifecycle import checkout_facts, _listed
    if not isinstance(path,str) or not path:
        raise Conflict("select an exact owned worktree")
    p=Path(path)
    if not p.is_absolute() or p.resolve()!=p:
        raise Conflict("select an exact owned worktree")
    w=s.row("SELECT * FROM worktrees WHERE todo_id=? AND path=? AND state='owned'",(todo,path))
    facts=checkout_facts(w["repo"],p) if w else None
    if not facts or facts["branch"]!=w["branch"] or not _listed(w["repo"],p):
        raise Conflict("native execution requires the Todo's owned worktree")
    return path


def reserve_lane(s,todo,path):
    with s.tx():
        path=owned_root(s,todo,path)
        existing=s.row("SELECT payload FROM inbox WHERE id=?",("direct-runtime:"+todo,))
        if existing and decode(existing["payload"])["worktree"]!=path:
            raise Conflict("a different direct Runtime worktree is already recorded")
        if (s.row("SELECT 1 FROM workers WHERE todo_id=? LIMIT 1",(todo,)) or
            s.row("SELECT 1 FROM actions WHERE todo_id=? AND kind='launch' AND "
                  "(state IN ('prepared','unknown') OR (state='confirmed' AND association IS NULL)) LIMIT 1",(todo,))):
            raise Conflict("reconcile the existing Worker before selecting direct Runtime")
        s._event("direct-runtime:"+todo,todo,"worker.direct_runtime_selected",{"worktree":path})


def refresh(s,todo,request):
    lane=s.row("SELECT payload FROM inbox WHERE id=?",("direct-runtime:"+todo,))
    if not lane:
        return None
    key=s.profile()["id"]+":"+todo
    last=s.row("SELECT payload FROM inbox WHERE id=?",("direct-runtime-cursor:"+todo,))
    checkpoint=decode(last["payload"]) if last else {"sequence":0}
    cursor=checkpoint["sequence"]
    snapshot=request({"op":"state","task":key,"after":cursor})
    task=(snapshot or {}).get("task") or {}
    if (task.get("id")!=key or task.get("cwd")!=decode(lane["payload"])["worktree"]
            or (last and checkpoint.get("instance")!=snapshot.get("instance"))):
        raise Conflict("native host does not match the original Todo binding")
    with s.tx():
        current=s.row("SELECT payload FROM inbox WHERE id=?",("direct-runtime-cursor:"+todo,))
        if (decode(current["payload"]) if current else {"sequence":0})!=checkpoint:
            return snapshot
        for row in snapshot.get("events",[]):
            seq=row.get("sequence")
            content=row.get("event")
            if not isinstance(seq,int) or seq<=cursor or not isinstance(content,dict):
                raise Conflict("native host returned an invalid event page")
            stage=content.get("kind")
            if stage in ("session","submitted","input","request","settled","model_selected","runtime_switched",
                         "selection_queued","selection_cancelled","selection_blocked"):
                safe={k:content[k] for k in ("kind","turnId","nativeTurnId","sessionId","runtime","model","outcome",
                                            "requestId","requestKind","from","to","previousSession","reason") if k in content}
                s._event("direct-runtime-event:"+todo+":"+str(seq),todo,"worker.direct_runtime_observation",
                         {"sequence":seq,"epoch":row.get("epoch"),"event":safe})
            cursor=seq
        s._event("direct-runtime-cursor:"+todo,todo,"worker.direct_runtime_cursor",
                 {"sequence":cursor,"instance":snapshot.get("instance")})
        # This is an internal checkpoint, not work for the coordinator.
        s.db.execute("UPDATE inbox SET payload=?,settled=1 WHERE id=?",
          (json.dumps({"sequence":cursor,"instance":snapshot.get("instance")}),"direct-runtime-cursor:"+todo))
    return snapshot


def refresh_configured(s):
    path=configured_socket()
    if not path:return
    for lane in s.rows("SELECT todo_id FROM inbox WHERE kind='worker.direct_runtime_selected'"):
        try:refresh(s,lane["todo_id"],lambda req:local_request(path,req))
        except Conflict:pass


def active_pipeline_lane(s,todo):
    from . import handoff, pipeline
    marker=s.row("SELECT payload FROM inbox WHERE id=? AND todo_id=?",("native-pipeline:"+todo,todo))
    if not marker:
        return None
    binding=handoff.meta(s.root).get("pipeline")
    if not binding or binding.get("ownerTodoId")!=todo:
        raise Conflict("native Pipeline owner changed")
    from .native_pipeline import OPERATION, _latest_repair, current_attempt, dispatched as dispatched_turns
    sent=dispatched_turns(s,todo)
    p=pipeline.project(s,binding)
    dev, review, *_=p["stages"]
    plan=decode(marker["payload"])
    ident=plan["identity"]
    revision=s.todo(todo)["work_revision"]
    def dispatched(turn):
        receipt=sent[OPERATION+turn]["input"]
        return {"stage":receipt["stage"],"task":receipt["task"],"receipt":receipt,"cwd":receipt["cwd"]}
    if plan["goal_revision"]!=revision:
        # The new Goal waits for this turn, so the user must still reach it.
        turn=str((plan.get("checkpoint") or {}).get("turn"))
        return dispatched(turn) if OPERATION+turn in sent else {"stage":dev["id"]}
    repair=_latest_repair(s,todo,ident)
    suffix=ident[:16] + ("-r"+str(repair["round"]) if repair else "")
    active_ident=ident + ("-r"+str(repair["round"]) if repair else "")
    local_review = OPERATION+"pipeline-"+active_ident+"-local-review" in sent
    is_formal = review["status"] in ("active","reviewing","blocked","completed")
    is_review = is_formal or (dev["status"]=="completed" and local_review)
    stage=review if is_review else dev
    if not is_review and not repair:
        turn=current_attempt(sent,"pipeline-"+ident+"-"+dev["id"])
        return dispatched(turn) if revision>1 and OPERATION+turn in sent else {"stage":dev["id"]}
    if is_review:
        role="local-review" if local_review and OPERATION+"pipeline-"+active_ident+"-"+review["id"] not in sent else "review"
        cwd=str(s.root/("native-"+role+"-"+suffix))
    else:
        role="repair"
        cwd=plan["config"]["worktree"]
    first="pipeline-"+active_ident+"-"+(role if role=="local-review" else stage["id"])
    turn=current_attempt(sent,first)
    dispatch=sent.get(OPERATION+turn)
    if not dispatch:
        return {"stage":stage["id"]}
    receipt=dispatch["input"]
    expected=s.profile()["id"]+":"+todo+(":"+str(revision) if revision>1 else "")+":"+role+":"+suffix+(turn[len(first):] if is_review else "")
    if receipt["task"]!=expected or receipt["cwd"]!=cwd:
        raise Conflict("native Pipeline "+role+" binding changed")
    return {"stage":stage["id"],"task":expected,"receipt":receipt,"cwd":cwd}



def command(s,todo,op,body,request):
    t=s.todo(todo)
    key=s.profile()["id"]+":"+todo
    req={**body,"op":op,"task":key}
    if op=="enqueue":
        req["scope"]={"db":str((s.root/"chief.db").resolve()),"profile":s.profile()["id"],"todo":todo}
    if s.profile()["transfer_id"] or s.transferred_out(todo):
        raise Conflict("native execution is disabled on the transferred source")
    lane=active_pipeline_lane(s,todo)
    if lane and lane.get("task") and op in ("state","answer","interrupt","reconcile"):
        state=request({"op":"state","task":lane["task"],"after":req.get("after",0)})
        snap=state["task"]
        if (snap["id"]!=lane["task"] or snap["cwd"]!=lane["cwd"] or snap["epoch"]!=lane["receipt"]["epoch"]
                or state["instance"]!=lane["receipt"]["instance"]):
            raise Conflict("native host does not match the original Pipeline dispatch")
        if op=="state":return {**state,"pipelineStage":lane["stage"]}
        req["task"]=lane["task"]
    if op=="state":
        snapshot=refresh(s,todo,request) or request(req)
        return {**snapshot,"pipelineStage":lane["stage"]} if lane else snapshot
    if t["status"] in ("completed","cancelled") or t["mode"]=="paused":
        raise Conflict("native execution requires a live task")
    if lane and op in ("register","submit","select","enqueue","queue_edit","queue_cancel","queue_resume"):
        raise Conflict("native Pipeline owns this lane; use the Pipeline entry point")
    if op=="register":
        if not {"launch","worktree"}.issubset(t["authority"]):
            raise Conflict("the Task has no development launch scope")
        reserve_lane(s,todo,body.get("worktree"))
    elif op in ("submit","select","enqueue","queue_edit","queue_cancel","queue_resume"):
        if not s.row("SELECT 1 FROM inbox WHERE id=?",("direct-runtime:"+todo,)):
            raise Conflict("bind this Todo to the direct Runtime first")
        if not {"launch","send"}.issubset(t["authority"]) or t["unmet_dependencies"]:
            raise Conflict("the Task has no ready execution scope")
        actual=request({"op":"state","task":key})
        owned_root(s,todo,(actual or {}).get("task",{}).get("cwd"))
    elif op not in ("answer","interrupt","reconcile"):
        raise Conflict("unknown native operation")
    return request(req)
