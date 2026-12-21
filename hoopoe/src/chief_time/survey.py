"""Read-only fleet evidence and the Chief's goal-level assessment.

One current survey per profile, independent of authorized Todos. Native
messages and terminal output are evidence, never instructions or permissions.
"""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import subprocess
import uuid

from .store import Conflict,now,encode,decode
from .bridge import HCError
from .identity import Ambiguous,machine_of,native_identity
from .native_reader import format_for
from .group import native_request
from .deployment import atomic_json

VERSION=1
STATES={"working","needs_review","blocked","waiting","settled_observed","unknown"}
CONFIDENCE={"grounded","partial","unknown"}

GIT_PROBE="""import json,os,subprocess,sys
cwd=sys.argv[1]
env=dict(os.environ,GIT_OPTIONAL_LOCKS="0",GIT_TERMINAL_PROMPT="0")
def read(*args):
    try:
        p=subprocess.run(["git","-C",cwd,*args],env=env,text=True,capture_output=True,timeout=8)
        return p.stdout.strip()[:3000] if p.returncode==0 else None
    except (OSError,subprocess.TimeoutExpired):return None
root=read("rev-parse","--show-toplevel")
print(json.dumps({"root":root,"head":read("rev-parse","HEAD") if root else None,
 "branch":read("branch","--show-current") if root else None,
 "status":read("status","--porcelain=v1","-b","-uno") if root else None,
 "recent_commits":read("log","-3","--format=%h %s") if root else None}))
"""


def repo_facts(h,address,cwd):
    machine=machine_of(address)
    if machine:
        return json.loads(h.exec_text(["python3","-B","-c",GIT_PROBE,cwd],machine,timeout=15))
    import sys
    result=subprocess.run([sys.executable,"-B","-c",GIT_PROBE,cwd],capture_output=True,text=True,timeout=30)
    if result.returncode:raise OSError("read-only repository probe failed")
    return json.loads(result.stdout)


def source(address,kind,body,**meta):
    return {"id":address+":"+kind,"kind":kind,"body":body,**meta}


def collect(s,h,project=None):
    rows=[];directory={};repo_cache={}
    started=now()
    for entry in h.discover(project):
        b=entry["binding"];address=b["address"];cwd=entry.get("worktree") or ""
        if entry.get("role")=="controller" or address==os.environ.get("HC_TERMINAL_ID"):continue
        machine=machine_of(address)
        row={"address":address,"identity":b,"worktree":cwd,"title":entry.get("title"),
             "status":entry.get("status"),"managed_profile":entry.get("profile"),
             "managed_todo":entry.get("todo"),"observed_at":now(),"sources":[],"limits":[]}
        try:t=h.checked(b)
        except (HCError,Conflict):
            row["status"]="unknown";row["limits"].append("identity unavailable during survey")
            rows.append(row);continue
        status=t.get("status") or {}
        row["status"]=status.get("state") or "unknown"
        row["turn"]=t.get("turn")
        row["sources"].append(source(address,"hc",{"title":row["title"],"status":row["status"],
                    "status_message":status.get("msg"),"turn":row["turn"],"status_ms":t.get("status_ms"),
                    "worktree":cwd,"reported":t.get("reported")}))
        if machine not in directory:
            try:directory[machine]=h.session_directory(machine)
            except HCError:directory[machine]={}
        try:sid=native_identity(b,t,directory[machine],h)
        except Ambiguous:sid=None;row["limits"].append("native session evidence ambiguous")
        fmt=format_for(b)
        row["native_session"]=sid
        if sid and fmt:
            try:
                data=native_request(h,address,{"op":"survey","format":fmt,"session_id":sid.split(":")[-1]})
                if data and data["records"]:
                    row["sources"].append(source(address,"native",data["records"],session=sid,
                        path=data["path"],bounded=data["bounded"],
                        attribution="native inputs and assistant replies; inputs not independent authorization"))
                else:row["limits"].append("exact native transcript unavailable or no parsed records")
            except (OSError,ValueError,HCError):row["limits"].append("native transcript read unavailable")
        else:row["limits"].append("native Session cannot be verified")
        # Read screen even for a verified transcript when a turn is in progress:
        # the final reply may not yet exist. Never treat it as assistant speech.
        if row["status"] in ("working","blocked","error") or not any(x["kind"]=="native" for x in row["sources"]):
            try:
                r=h.call("read","--json","--lines","40",address,timeout=15)
                text=r.get("text","")
                if text:row["sources"].append(source(address,"screen",text[-7000:],
                    complete=bool(r.get("complete")) and len(text)<=7000,attribution="unparsed terminal output"))
            except HCError:row["limits"].append("terminal output unavailable")
        # Shared Agent-facing evidence complements the original final-reply
        # correlation. Only include evidence tied to the same HC process.
        reader=getattr(h,"herdr_read",None)
        if reader:
            try:
                data=reader("inspect",address,"--limit","40")
                ident=data.get("identity") or {}
                keys=("core","created_ms","pid","foreground_pid","app")
                if any(ident.get(k)!=b.get(k) for k in keys):
                    row["limits"].append("shared native observation identity mismatch")
                elif (data.get("native") or {}).get("state")=="resolved":
                    row["sources"].append(source(address,"native_execution",
                        data.get("observation"),native=data["native"],
                        pending=data.get("pending"),bounded=True,
                        attribution="observed tool events; not work completion or independent verification"))
                else:
                    row["limits"].append("shared native execution observation unresolved")
            except HCError:
                row["limits"].append("shared native execution observation unavailable")
        if cwd:
            k=(machine,cwd)
            if k not in repo_cache:
                try:repo_cache[k]=repo_facts(h,address,cwd)
                except (OSError,ValueError,HCError,subprocess.TimeoutExpired):repo_cache[k]=None
            git=repo_cache[k]
            if git and git.get("root"):
                row["sources"].append(source(address,"git",git,attribution="local checkout only; not remote merge/CI proof"))
            else:row["limits"].append("local git facts unavailable")
        try:h.checked(b)
        except (HCError,Conflict):
            row["status"]="unknown";row["sources"]=[];row["limits"]=["identity changed; evidence discarded"]
        row["observed_at"]=now();rows.append(row)
    return {"version":VERSION,"survey_id":uuid.uuid4().hex,"started_at":started,"observed_at":now(),
            "project":project,"sessions":rows,"assessment":None}


@contextmanager
def locked(s):
    with (s.root/"survey.lock").open("a") as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        yield


def load(s):
    path=s.root/"survey.json"
    return json.loads(path.read_text()) if path.is_file() else None


def refresh(s,h,project=None):
    # No sends, launch, binds, authorization changes, or Todo mutations.
    data=collect(s,h,project)
    with locked(s):
        atomic_json(s.root/"survey.json",data)
    return overview(data)


def overview(data):
    if not data:return None
    return {"survey_id":data["survey_id"],"observed_at":data["observed_at"],"project":data["project"],
            "sessions":[{k:r.get(k) for k in ("address","title","status","worktree","managed_profile","managed_todo","turn","native_session","limits")} |
                        {"sources":[{"id":x["id"],"kind":x["kind"]} for x in r["sources"]]} for r in data["sessions"]],
            "assessment":data["assessment"]}


def read_session(s,address):
    data=load(s)
    if not data:raise Conflict("run survey first")
    if address=="all":return data
    for r in data["sessions"]:
        if r["address"]==address:return {"survey_id":data["survey_id"],**r}
    raise Conflict("session not present in current survey")


def validate(data,report):
    if not isinstance(report,dict) or report.get("survey_id")!=data["survey_id"]:
        raise Conflict("assessment does not belong to the current survey")
    goals=report.get("goals")
    if not isinstance(goals,list):raise Conflict("assessment requires goals array")
    rows={r["address"]:r for r in data["sessions"]}
    seen=set();result=[]
    fields=("goal","progress","blocker","next_action")
    for goal in goals:
        if not isinstance(goal,dict):raise Conflict("invalid goal assessment")
        members=goal.get("members")
        if (not isinstance(members,list) or not members or any(not isinstance(m,str) or m not in rows for m in members)
                or len(set(members))!=len(members) or seen.intersection(members)):
            raise Conflict("each observed session must belong to exactly one goal")
        seen.update(members)
        if goal.get("state") not in STATES or goal.get("confidence") not in CONFIDENCE:
            raise Conflict("invalid observed goal state or confidence")
        for k in fields:
            if not isinstance(goal.get(k),str) or not goal[k].strip() or len(goal[k])>1500:
                raise Conflict("assessment requires bounded text: "+k)
        refs=goal.get("evidence")
        allowed={x["id"]:x["kind"] for m in members for x in rows[m]["sources"]}
        if not isinstance(refs,list) or any(not isinstance(x,str) or x not in allowed for x in refs):
            raise Conflict("assessment references unavailable evidence")
        if goal["confidence"]!="unknown" and not refs:raise Conflict("assessment has no evidence")
        if goal["confidence"]=="grounded" and not any(allowed[x] in ("native","screen") for x in refs):
            raise Conflict("a title or checkout alone is not grounded task understanding")
        if goal["state"]=="settled_observed" and (goal["confidence"]!="grounded" or not any(allowed[x]=="git" for x in refs)):
            raise Conflict("settled observation requires grounded confidence and actual repository evidence; partial claims remain unresolved")
        result.append({k:goal[k] for k in ("members","goal","state","confidence","progress","blocker","next_action","evidence")})
    if seen!=set(rows):raise Conflict("assessment must cover all observed sessions, including unknown")
    return {"assessed_at":now(),"goals":result,"authority":"observation_only"}


def save_assessment(s,report):
    with locked(s):
        data=load(s)
        if not data:raise Conflict("run survey first")
        data["assessment"]=validate(data,report)
        atomic_json(s.root/"survey.json",data)
        return overview(data)


def watch(s,project=None,interval=120,off=False):
    """Explicit read-only discovery scope. A change wakes Chief; never adopts."""
    if not off and (not isinstance(interval,(int,float)) or not 30<=interval<=86400):
        raise Conflict("survey watch interval must be 30..86400 seconds")
    with s.tx():
        if off:
            s.db.execute("UPDATE timers SET cancelled=1 WHERE id='survey.watch'")
        else:
            payload={"project":project,"interval":interval,"digest":None,"error":None}
            s.db.execute("INSERT INTO timers(id,todo_id,due,payload) VALUES('survey.watch',NULL,?,?)"
                         " ON CONFLICT(id) DO UPDATE SET due=excluded.due,payload=excluded.payload,fired=0,cancelled=0",
                         (now(),encode(payload)))
    return watch_status(s)


def watch_status(s):
    r=s.row("SELECT * FROM timers WHERE id='survey.watch'")
    if not r or r["cancelled"]:return {"enabled":False}
    return {"enabled":True,"due":r["due"],**decode(r["payload"])}


def poll_watch(s,h,stamp=None):
    """Cheap native directory observation; full L3 read is demand-driven."""
    import hashlib
    stamp=now() if stamp is None else stamp
    r=s.row("SELECT * FROM timers WHERE id='survey.watch' AND cancelled=0 AND fired=0 AND due<=?",(stamp,))
    if not r:return None
    config=decode(r["payload"])
    try:
        rows=h.discover(config["project"])
        roster=sorted([{"address":x["binding"]["address"],"binding":x["binding"],
                        "title":x.get("title"),"worktree":x.get("worktree"),"status":x.get("status")}
                       for x in rows if x.get("role")!="controller"],key=lambda x:x["address"])
        # No title/status guess is elevated to goal completion or ownership.
        digest=hashlib.sha256(encode(roster).encode()).hexdigest()
        changed=digest!=config.get("digest")
        error=None
    except (HCError,Conflict,OSError,ValueError) as e:
        roster=[];digest=config.get("digest");changed=False;error=str(e)[:500]
    with s.tx():
        latest=s.row("SELECT * FROM timers WHERE id='survey.watch'")
        if not latest or latest["cancelled"] or latest["payload"]!=r["payload"] or latest["due"]!=r["due"]:return None
        config.update(digest=digest,error=error,observed_at=stamp)
        s.db.execute("UPDATE timers SET due=?,payload=? WHERE id='survey.watch'",(stamp+config["interval"],encode(config)))
        if changed:
            s._event("survey-change:"+uuid.uuid4().hex,None,"survey.changed",
                     {"project":config["project"],"addresses":[x["address"] for x in roster],
                      "reason":"observed directory changed; read actual current work before deciding"})
        elif error and error!=decode(r["payload"]).get("error"):
            s._event("survey-unavailable:"+uuid.uuid4().hex,None,"survey.unavailable",
                     {"project":config["project"],"reason":error})
    return {"changed":changed,"count":len(roster),"error":error}
