"""P0 lifecycle primitives: explicit batch adoption, managed Worker worktrees, recovery plans.

hc owns execution facts, Git owns checkout facts, Store owns transitions.
Nothing here launches, kills or retries; only what an interrupted creation left is force-removed.
"""
from contextlib import contextmanager, nullcontext
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess

from .store import Conflict, decode, encode, now
from .bridge import HCError, action_key
from . import identity, survey

DDL = """
CREATE TABLE IF NOT EXISTS worktrees (
  path TEXT PRIMARY KEY, todo_id TEXT NOT NULL REFERENCES todos(id),
  repo TEXT NOT NULL, branch TEXT NOT NULL, base TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('creating','owned','removing','removed','detached')),
  action_id TEXT NOT NULL, evidence TEXT, updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS transfers (
  request TEXT PRIMARY KEY, todo_id TEXT NOT NULL,
  direction TEXT NOT NULL CHECK(direction IN ('out','in')),
  peer_profile TEXT NOT NULL, peer_root TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('fenced','delivered')),
  revision INTEGER NOT NULL, authorization TEXT NOT NULL,
  payload TEXT, evidence TEXT, created REAL NOT NULL, updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS transfers_todo ON transfers(todo_id,direction,state);
"""
PLAN_FIELDS = ("id","goal","acceptance","authority","priority","project","spec_ref","depends_on","addresses")
TERMINAL = ("completed","cancelled")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
SHA = re.compile(r"[0-9a-f]{40}")
MAX_RECOVERY_LAUNCHES = 2
CHECKOUT_TIMEOUT = 600


# ---------------------------------------------------------------- adoption

def _plan(plan):
    if not isinstance(plan,dict) or not isinstance(plan.get("survey_id"),str) or not isinstance(plan.get("todos"),list) or not plan["todos"]:
        raise Conflict("adoption plan requires survey_id and a nonempty todos list")
    ids=set();addresses=set()
    for item in plan["todos"]:
        if not isinstance(item,dict) or set(PLAN_FIELDS)-set(item) or set(item)-set(PLAN_FIELDS)-{"auto"}:
            raise Conflict("each planned Todo states exactly: "+", ".join(PLAN_FIELDS)+" (optional auto)")
        strings=all(isinstance(item[k],str) for k in ("id","goal","acceptance","project","spec_ref"))
        lists=all(isinstance(item[k],list) and all(isinstance(v,str) and v for v in item[k]) for k in ("authority","depends_on","addresses"))
        if (not strings or not item["id"] or not lists or not item["addresses"] or type(item["priority"]) is not int
                or type(item.get("auto",False)) is not bool):
            raise Conflict("invalid planned Todo: "+str(item.get("id")))
        if item["id"] in ids or addresses.intersection(item["addresses"]) or len(set(item["addresses"]))!=len(item["addresses"]):
            raise Conflict("each Todo and address appears once in a plan")
        ids.add(item["id"]);addresses.update(item["addresses"])
    # Batch-internal dependencies are created before their dependents.
    pending=list(plan["todos"]);ordered=[];placed=set()
    while pending:
        ready=[i for i in pending if all(d not in ids or d in placed for d in i["depends_on"])]
        if not ready:raise Conflict("cyclic Todo dependency in plan")
        for i in ready:ordered.append(i);placed.add(i["id"]);pending.remove(i)
    return ordered


def _create_todo(s,item):
    args=(item["id"],item["goal"],item["acceptance"],item["authority"],item["priority"],item.get("auto",False),
          item["project"],item["spec_ref"],item["depends_on"])
    return s._create_todo(*args)


def _same_todo(s,item):
    t=s.todo(item["id"])
    want=(item["goal"],item["acceptance"],sorted(item["authority"]),item["priority"],item["project"],item["spec_ref"],
          list(dict.fromkeys(item["depends_on"])),"auto" if item.get("auto") else "manual")
    have=(t["goal"],t["acceptance"],sorted(t["authority"]),t["priority"],t["project"],t["spec_ref"],t["depends_on"],t["mode"])
    if t["status"] in TERMINAL or want!=have:
        raise Conflict("Todo "+item["id"]+" already exists with a different definition")


def adopt_batch(s,h,plan):
    """Adopt surveyed sessions under an explicit user plan: all or nothing in Store, labels afterwards."""
    items=_plan(plan)
    data=survey.load(s)
    if not data or plan["survey_id"]!=data["survey_id"]:raise Conflict("plan does not belong to the current survey")
    rows={r["address"]:r for r in data["sessions"]}
    p=s.profile();chief=(p["binding"] or {}).get("address")
    checked=[]
    for item in items:
        for address in item["addresses"]:
            row=rows.get(address)
            if not row or not row.get("identity"):raise Conflict(address+": not an identified session in the current survey")
            if address in (chief,os.environ.get("HC_TERMINAL_ID")):raise Conflict(address+": the Chief controller cannot be adopted")
            try:
                t=h.checked(row["identity"]);b=h.identify(address,t)
            except (HCError,Conflict) as e:
                raise Conflict(address+": surveyed identity is stale or unreachable: "+str(e))
            cwd=(t.get("foreground") or {}).get("cwd") or t.get("cwd") or ""
            if cwd!=row["worktree"]:raise Conflict(address+": worktree changed since the survey")
            labels=t.get("labels") or {}
            if labels.get("chief.role")=="controller":raise Conflict(address+": terminal is a Chief controller")
            if labels.get("chief.profile") not in (None,"",p["id"]):raise Conflict(address+": terminal belongs to another Chief")
            bound=s.row("SELECT todo_id FROM workers WHERE address=?",(b["address"],))
            other=labels.get("chief.todo")
            if (bound and bound["todo_id"]!=item["id"]) or (other not in (None,"",item["id"]) and
                    (s.row("SELECT status FROM todos WHERE id=?",(other,)) or {}).get("status") not in TERMINAL):
                raise Conflict(address+": Worker belongs to another Todo")
            checked.append((item,b,cwd))
    with survey.locked(s),s.tx():
        current=survey.load(s)
        if not current or current["survey_id"]!=data["survey_id"]:
            raise Conflict("survey replaced during adoption; refresh the plan")
        for item in items:
            if s.row("SELECT id FROM todos WHERE id=?",(item["id"],)):_same_todo(s,item)
            else:_create_todo(s,item)
        changed={b["address"]:s._bind(item["id"],b,cwd) for item,b,cwd in checked}
        for item,b,cwd in checked:
            s._event("adopt:"+action_key(item["id"],0,"bind",b,{}),item["id"],"worker.adopted",
                     {"address":b["address"],"survey_id":data["survey_id"],"worktree":cwd})
    result=[]
    for item,b,cwd in checked:
        wid=s.row("SELECT worker_id FROM workers WHERE address=?",(b["address"],))["worker_id"]
        entry={"todo":item["id"],"address":b["address"],"worker_id":wid,"worktree":cwd,"bound":"bound" if changed[b["address"]] else "unchanged"}
        m={"member_id":wid,"role":"worker","todo_id":item["id"]}
        try:
            t=h.checked(b)
            if identity.labels_match(t.get("labels") or {},p["id"],m):entry["label"]="unchanged"
            else:
                identity.tag(h,s,m,b,t)
                entry["label"]="applied"
        except (HCError,Conflict) as e:
            entry["label"]="failed: "+str(e)
            s.event("adopt-label:"+wid+":"+b["address"],item["id"],"worker.label_failed",{"address":b["address"],"error":str(e)})
        result.append(entry)
    return {"survey_id":data["survey_id"],"workers":result,"partial":any(e["label"].startswith("failed") for e in result)}


# ---------------------------------------------------------------- worktrees

def git(cwd,*args,lock=None):
    env={k:v for k,v in os.environ.items() if k not in ("GIT_DIR","GIT_WORK_TREE","GIT_INDEX_FILE")}
    # LANGUAGE: `_finished` reads a word that Git translates.
    env={**env,"GIT_TERMINAL_PROMPT":"0","GIT_OPTIONAL_LOCKS":"0","LANGUAGE":"en"}
    if lock is None:
        return subprocess.run(["git","-C",str(cwd),*args],capture_output=True,text=True,timeout=60,env=env)
    # Git inherits the worktree lock, so it outlives a killed caller exactly as long as Git still writes. Git's own daemons must not.
    argv=["git","-C",str(cwd),"-c","core.fsmonitor=false","-c","gc.auto=0","-c","maintenance.auto=false",*args]
    p=subprocess.Popen(argv,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env,pass_fds=(lock,),start_new_session=True)
    try:
        out,err=p.communicate(timeout=CHECKOUT_TIMEOUT)
    except BaseException as exc:
        _end_group(p)
        out,err=p.communicate()
        if not isinstance(exc,subprocess.TimeoutExpired):raise
        err+="git did not finish in "+str(CHECKOUT_TIMEOUT)+" seconds"
    if p.returncode:_end_group(p)
    return subprocess.CompletedProcess(argv,p.returncode,out,err)


def _end_group(p):
    try:os.killpg(p.pid,signal.SIGKILL)
    except ProcessLookupError:pass


class Busy(Conflict):
    """Another process still writes this worktree."""


@contextmanager
def worktree_lock(s,path):
    """Held from the first read to the last commit about one worktree path. Holding it proves nothing else writes there."""
    fd=os.open(s.root/("worktree-"+Path(path).name+".lock"),os.O_RDWR|os.O_CREAT,0o600)
    try:
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise Busy("another process is still creating or removing worktree "+str(path))
        yield fd
    finally:os.close(fd)


def _read(cwd,*args):
    if args[:2] in (("status","--porcelain"),("status","--porcelain=v1")):
        # Git passes -c to submodules too. Display preferences must not hide uncommitted files.
        args=("-c","status.showUntrackedFiles=normal",*args,"--ignore-submodules=none")
    p=git(cwd,*args)
    return p.stdout.strip() if p.returncode==0 else None


def _common(cwd):
    d=_read(cwd,"rev-parse","--path-format=absolute","--git-common-dir")
    return str(Path(d).resolve()) if d else None


def checkout_facts(repo,path):
    """Actual facts of path as a checkout of repo, or None when path is not one."""
    if not Path(path).is_dir() or _read(path,"rev-parse","--show-toplevel")!=str(path) or _common(path)!=_common(repo):
        return None
    return {"path":str(path),"head":_read(path,"rev-parse","HEAD"),"branch":_read(path,"branch","--show-current")}


def _branch_exists(repo,branch):
    return _read(repo,"rev-parse","--verify","--quiet","refs/heads/"+branch) is not None


def _listed(repo,path):
    return ("worktree "+str(path)) in (_read(repo,"worktree","list","--porcelain") or "").splitlines()


def worktrees(s,todo_id=None):
    q="SELECT * FROM worktrees"+(" WHERE todo_id=?" if todo_id else "")+" ORDER BY updated"
    return s.rows(q,(todo_id,) if todo_id else ())


def _admit(s,key,todo_id,target,intent,authorization,generation,revision,wake):
    """Record the in-flight effect in the existing action ledger before touching Git."""
    if generation is not None:
        # Automatic Chief: the Todo's authority must name 'worktree'.
        s.prepare_action(generation,todo_id,revision,key,"worktree",target,intent,wake)
        s.begin_action(key,generation)
        return
    if not isinstance(authorization,str) or not authorization.strip():
        raise Conflict("worktree effects need explicit user authorization or an authorized Chief generation")
    with s.tx():
        t=s.todo(todo_id)
        if t["status"] in TERMINAL and intent["op"]=="create":raise Conflict("Todo has ended")
        if s.row("SELECT id FROM actions WHERE todo_id=? AND state='unknown' AND id<>? LIMIT 1",(todo_id,key)):
            raise Conflict("reconcile unresolved effects on this Todo first")
        prev=s.row("SELECT state FROM actions WHERE id=?",(key,))
        if prev and prev["state"] not in ("absent","cancelled"):raise Conflict("action already recorded: "+prev["state"])
        stamped=encode({**intent,"authorization":authorization})
        if prev:
            s.db.execute("UPDATE actions SET state='unknown',intent=?,receipt=NULL,generation=?,revision=?,updated=? WHERE id=?",
                         (stamped,s.profile()["generation"],t["revision"],now(),key))
        else:
            s.db.execute("INSERT INTO actions(id,todo_id,generation,revision,kind,target,intent,state,updated,sender,created)"
                         " VALUES(?,?,?,?,'worktree',?,?,'unknown',?,'human',?)",
                         (key,todo_id,s.profile()["generation"],t["revision"],encode(target),stamped,now(),now()))


def _settle(s,key,state,receipt,path,worktree_state):
    with s.tx(allow_frozen=True):
        s.db.execute("UPDATE actions SET state=?,receipt=?,updated=? WHERE id=? AND state IN ('prepared','unknown')",(state,encode(receipt),now(),key))
        if worktree_state is None:s.db.execute("DELETE FROM worktrees WHERE path=? AND action_id=?",(str(path),key))
        else:s.db.execute("UPDATE worktrees SET state=?,evidence=?,updated=? WHERE path=?",(worktree_state,encode(receipt),now(),str(path)))
    return s.row("SELECT * FROM worktrees WHERE path=?",(str(path),))


def _finished(top,path,branch):
    """Facts of a checkout Git finished, or None. What changed since is somebody's work.

    Git holds `locked` with the reason `initializing` until the last file is written. Nobody can lock the worktree before that,
    so any other reason is a person's."""
    facts=checkout_facts(top,path)
    if not facts:return None
    locked=Path(_read(path,"rev-parse","--path-format=absolute","--git-dir") or "")/"locked"
    if locked.exists() and locked.read_text().strip()=="initializing":return None
    if facts["branch"]!=branch:
        raise Conflict("worktree "+str(path)+" is on "+(facts["branch"] or "a detached HEAD")+" instead of "+branch+
                       "; switch it back to "+branch+", or remove it with git worktree remove, then try again")
    return facts


def _last_action(s,path,op):
    """The latest confirmed create or remove of path. The worktrees row is overwritten by a rebuild; the ledger is not."""
    row=s.row("SELECT id FROM actions WHERE kind='worktree' AND state='confirmed' AND json_extract(target,'$.path')=?"
              " AND json_extract(intent,'$.op')=? ORDER BY updated DESC LIMIT 1",(str(path),op))
    return row and row["id"]


def _discard(s,top,path,lock):
    """Remove what an unfinished creation left. Keeps the branch."""
    if path.parent!=s.root/"worktrees" or s.row("SELECT 1 FROM worktrees WHERE path=? AND state IN ('owned','removing')",(str(path),)):
        raise Conflict("not an unfinished managed worktree: "+str(path))
    git(top,"worktree","remove","--force","--force",str(path),lock=lock)
    if path.is_symlink():path.unlink()
    elif path.exists():shutil.rmtree(path)
    # Git refuses to remove a directory whose .git file is missing, but not a registration whose directory is.
    if _listed(top,path):git(top,"worktree","remove","--force","--force",str(path),lock=lock)


def _settle_interrupted(s,todo_id,held,lock):
    """Settle this Todo's unfinished creations from Git facts, whichever commit the interruption came after."""
    unfinished=("SELECT * FROM actions WHERE todo_id=? AND kind='worktree' AND json_extract(intent,'$.op')='create' AND "
                "(state IN ('prepared','unknown') OR id IN (SELECT action_id FROM worktrees WHERE state='creating'))")
    for found in s.rows(unfinished,(todo_id,)):
        path=Path(decode(found["target"])["path"])
        with nullcontext(lock) if path==held else worktree_lock(s,path) as own:
            a=s.row(unfinished+" AND id=?",(todo_id,found["id"]))
            if not a:continue
            key,top,intent=a["id"],decode(a["target"])["repo"],decode(a["intent"])
            # Git starts only after this action has reserved the path. Someone else may own it by now.
            if not s.row("SELECT 1 FROM worktrees WHERE path=? AND action_id=? AND state='creating'",(str(path),key)):
                _settle(s,key,"cancelled" if a["state"]=="prepared" else "absent",{"evidence":"checkout never started"},path,None)
                continue
            if path.exists() and not _common(top):raise Conflict("cannot read repository "+top+"; worktree "+str(path)+" is kept")
            facts=_finished(top,path,intent["branch"])
            if facts:
                _settle(s,key,"confirmed",{**facts,"recovered":True},path,"owned")
            else:
                _discard(s,top,path,own)
                _settle(s,key,"cancelled" if a["state"]=="prepared" else "absent",{"evidence":"unfinished checkout removed after interruption"},path,None)


def _creating(s,path,todo_id,top,branch,commit,key):
    s.db.execute("INSERT OR REPLACE INTO worktrees(path,todo_id,repo,branch,base,state,action_id,updated) VALUES(?,?,?,?,?,'creating',?,?)",
                 (str(path),todo_id,top,branch,commit,key,now()))


def create_worktree(s,todo_id,repo,commit,name,*,authorization=None,generation=None,revision=None,wake=None):
    """Create <profile>/worktrees/<name> on branch chief/<name> at an exact commit."""
    if not NAME.fullmatch(name or ""):raise Conflict("worktree name must be a simple directory name")
    path=s.root/"worktrees"/name
    with worktree_lock(s,path) as lock:
        _settle_interrupted(s,todo_id,path,lock)
        return _create(s,todo_id,repo,commit,path,lock,authorization,generation,revision,wake)


def fetch_origin(repo,*refs):
    from .delivery import _said
    fetched=git(repo,"fetch","origin",*refs)
    if fetched.returncode:raise Conflict("git fetch "+" ".join(("origin",*refs))+" failed: "+_said(fetched.stderr)[-300:])


def ensure_worktree(s,todo_id,repo,name,*,generation,revision):
    """The Todo's owned worktree, created from the fetched origin/main when it has none."""
    fetch_origin(repo)
    path=s.root/"worktrees"/name
    with worktree_lock(s,path) as lock:
        _settle_interrupted(s,todo_id,path,lock)
        owned=s.row("SELECT * FROM worktrees WHERE todo_id=? AND state='owned'",(todo_id,))
        if owned:return owned
        commit=_read(repo,"rev-parse","--verify","--quiet","refs/remotes/origin/main^{commit}")
        return _create(s,todo_id,repo,commit,path,lock,None,generation,revision,None)


def _create(s,todo_id,repo,commit,path,lock,authorization,generation,revision,wake):
    if not SHA.fullmatch(commit or ""):raise Conflict("worktree base must be an exact 40-hex commit id")
    if not Path(repo).is_absolute():raise Conflict("repo must be an explicit absolute path")
    top=_read(repo,"rev-parse","--show-toplevel")
    if not top or top!=str(Path(repo).resolve()):raise Conflict("repo must be the top level of a Git checkout")
    if _read(top,"rev-parse","--verify","--quiet",commit+"^{commit}")!=commit:raise Conflict("commit does not exist in repo")
    from .handoff import meta
    from .pipeline import ROOK
    pipeline=meta(s.root).get("pipeline")
    if pipeline and pipeline.get("id")==ROOK and pipeline.get("ownerTodoId") in (None,todo_id):
        if _read(top,"rev-parse","--verify","--quiet","refs/remotes/origin/main^{commit}")!=commit:
            raise Conflict("Rook development worktree must start at the locally fetched origin/main; refresh main before creating it")
    branch="chief/"+path.name
    if path.parent.is_symlink() or path.parent.resolve()!=path.parent:
        raise Conflict("managed worktree parent is not the private profile directory")
    row=s.row("SELECT * FROM worktrees WHERE path=?",(str(path),))
    if row and row["state"]=="owned" and (row["todo_id"],row["repo"],row["base"],row["branch"])==(todo_id,top,commit,branch):
        return row
    if row and row["state"]!="removed":
        raise Conflict("path is already managed as "+row["state"])
    if path.exists() or os.path.lexists(path):raise Conflict("path exists and is not a managed worktree")
    existing=_branch_exists(top,branch)
    if existing and git(top,"merge-base","--is-ancestor","refs/heads/"+branch,commit).returncode:
        raise Conflict("分支上有没合入的提交: "+branch)
    target={"repo":top,"path":str(path)};intent={"op":"create","commit":commit,"branch":branch}
    cleaned=_last_action(s,path,"remove")
    if cleaned:intent["after_cleanup"]=cleaned
    key=action_key(todo_id,0,"worktree",target,intent)
    _admit(s,key,todo_id,target,intent,authorization,generation,revision,wake)
    with s.tx():_creating(s,path,todo_id,top,branch,commit,key)
    path.parent.mkdir(mode=0o700,exist_ok=True)
    # Quiet, so Git does not die writing to the pipe of a killed caller.
    p=git(top,"worktree","add","--quiet","-B" if existing else "-b",branch,str(path),commit,lock=lock)
    facts=_finished(top,path,branch)
    if facts:
        return _settle(s,key,"confirmed",facts,path,"owned")
    _discard(s,top,path,lock)
    _settle(s,key,"absent",{"error":p.stderr.strip()[-500:]},path,None)
    raise Conflict("worktree not created: "+p.stderr.strip()[-300:])


def _inside(cwd,path):
    return bool(cwd) and (cwd==str(path) or cwd.startswith(str(path)+"/"))


def _live_in(h,path,machine="*"):
    """Addresses of live terminals (on machine; "*" = every machine) whose cwd is inside path. hc errors propagate: unverifiable is not empty."""
    found=[]
    for r in h.call("ls","--json")["terminals"]:
        if r.get("state")!="live" or machine!="*" and identity.machine_of(r["address"])!=machine:continue
        t=h.read(r["address"])
        if t.get("state")=="live" and any(_inside(c,path) for c in ((t.get("foreground") or {}).get("cwd"),t.get("cwd"))):
            found.append(r["address"])
    return found


def _lane_idle(s,todo_id):
    """The Todo's native lane and its Pipeline's, if it has them, must be readable and have no turn in flight."""
    from . import native_execution
    lane=native_execution.active_pipeline_lane(s,todo_id) or {}
    own=s.row("SELECT 1 FROM inbox WHERE id=?",("direct-runtime:"+todo_id,)) and s.profile()["id"]+":"+todo_id
    for task in filter(None,(own,lane.get("task"))):
        try:pending=native_execution.local_request(native_execution.configured_socket() or "",{"op":"state","task":task})["pending"]
        except Conflict as e:
            if str(e)=="native_task_not_registered":continue
            raise Conflict("cannot verify that no native Worker uses this worktree: "+str(e))
        if pending:raise Conflict("a native Worker turn is still running in this worktree")


def cleanup_worktree(s,h,path,ref,*,authorization=None,generation=None,revision=None,wake=None):
    """Remove an owned, clean worktree whose HEAD is integrated into ref. Keeps the branch; never forces."""
    path=Path(path)
    with worktree_lock(s,path) as lock:
        return _cleanup(s,h,path,ref,lock,authorization,generation,revision,wake)


def _cleanup(s,h,path,ref,lock,authorization,generation,revision,wake):
    row=s.row("SELECT * FROM worktrees WHERE path=?",(str(path),))
    if not row or row["state"] not in ("owned","removing"):raise Conflict("not an owned managed worktree")
    top=row["repo"]
    if row["state"]=="removing":
        if not path.exists() and not _listed(top,path):
            return _settle(s,row["action_id"],"confirmed",{"removed":str(path),"recovered":True,"branch_kept":_branch_exists(top,row["branch"])},path,"removed")
        if not (path.exists() and _listed(top,path)):raise Conflict("interrupted removal left partial state; inspect "+str(path))
        _settle(s,row["action_id"],"absent",{"evidence":"checkout still present after interruption"},path,"owned")
    for w in s.workers():
        if _inside(w["worktree"],path):raise Conflict("Worker "+w["worker_id"]+" is still bound to this worktree; release it first")
    # Any live terminal in the path blocks removal, bound or not; unverifiable means refuse.
    try:occupants=_live_in(h,path)
    except (HCError,KeyError,TypeError) as e:
        raise Conflict("cannot verify that no live terminal uses this worktree: "+str(e))
    if occupants:raise Conflict("live terminal "+occupants[0]+" is in this worktree")
    _lane_idle(s,row["todo_id"])
    if s.row("SELECT id FROM actions WHERE todo_id=? AND state IN ('prepared','unknown') LIMIT 1",(row["todo_id"],)):
        raise Conflict("reconcile unresolved effects on this Todo first")
    facts=checkout_facts(top,path)
    if not facts or not facts["head"] or facts["branch"]!=row["branch"]:
        raise Conflict("worktree is missing or its owned checkout identity changed")
    status=_read(path,"status","--porcelain=v1","--untracked-files=all")
    if status is None or status:raise Conflict("worktree has uncommitted or untracked changes")
    ref_commit=_read(top,"rev-parse","--verify","--quiet",ref+"^{commit}")
    if not ref_commit:raise Conflict("integration ref does not resolve to a commit")
    if git(top,"merge-base","--is-ancestor",facts["head"],ref_commit).returncode!=0:
        raise Conflict("worktree HEAD "+facts["head"]+" is not integrated into "+ref)
    target={"repo":top,"path":str(path)}
    intent={"op":"remove","head":facts["head"],"ref":ref,"ref_commit":ref_commit}
    created=_last_action(s,path,"create")
    if created:intent["created_by"]=created
    key=action_key(row["todo_id"],0,"worktree",target,intent)
    _admit(s,key,row["todo_id"],target,intent,authorization,generation,revision,wake)
    with s.tx():
        s.db.execute("UPDATE worktrees SET state='removing',action_id=?,updated=? WHERE path=?",(key,now(),str(path)))
    p=git(top,"worktree","remove",str(path),lock=lock)
    if not path.exists() and not _listed(top,path):
        return _settle(s,key,"confirmed",{**intent,"removed":str(path),"branch_kept":_branch_exists(top,row["branch"])},path,"removed")
    if path.exists() and _listed(top,path):
        _settle(s,key,"absent",{"error":p.stderr.strip()[-500:]},path,"owned")
        raise Conflict("worktree not removed: "+p.stderr.strip()[-300:])
    raise Conflict("worktree removal "+key+" is uncertain; inspect "+str(path))


# ---------------------------------------------------------------- recovery

def recovery_plan(s,h,worker_id,profile=None):
    """Read-only: classify a Worker from hc facts and return grounded next steps. Never kills or relaunches."""
    w=s.row("SELECT * FROM workers WHERE worker_id=?",(worker_id,))
    if not w:raise Conflict("unknown Worker")
    b=decode(w["binding"])
    t=s.todo(w["todo_id"])
    machine=identity.machine_of(w["address"]);cwd=w["worktree"]
    plan={"worker_id":worker_id,"todo_id":t["id"],"address":w["address"],"native_session":w["native_session"],
          "worktree":cwd,"diagnosis":None,"observed":None,"steps":[],"launch":None}
    if w["route_state"]!="bound":
        plan["diagnosis"]="detached";plan["steps"].append("Verify the migrated Worker route before recovery.");return plan
    try:
        if h.core(b["address"])!=b["core"]:
            plan["diagnosis"]="identity_changed";plan["steps"].append("Originating hc core changed; reconcile identity before relaunch.");return plan
        obs=h.observe(b)
        if obs.get("status")=="finished":
            term=h.read(b["address"])
            if term.get("created_ms")!=b["created_ms"] or term.get("pid")!=b["pid"]:
                plan["diagnosis"]="identity_changed";plan["steps"].append("Finished terminal identity differs; reconcile before relaunch.");return plan
    except HCError as e:
        plan.update(diagnosis="unreachable",observed={"error":str(e),"kind":e.kind})
        plan["steps"].append("hc cannot reach "+(machine or "the local server")+"; this is not evidence the Worker ended. Restore connectivity and re-run.")
        return plan
    plan["observed"]=obs;status=obs.get("status")
    if status=="identity_changed":
        plan["diagnosis"]="identity_changed"
        plan["steps"].append("A different process now answers at "+w["address"]+"; run identity reconciliation (chief-time tick) so hc-session continuity decides. Do not relaunch.")
        return plan
    if status not in ("finished","missing"):
        plan["diagnosis"]=status or "unknown"
        if status in ("blocked","error","unavailable"):
            plan["steps"].append("Inspect actual terminal/native failure; resolve the cause before retrying.")
        return plan
    plan["diagnosis"]=status
    if w["native_session"]:
        try:directory=h.session_directory(machine)
        except HCError:
            plan["steps"].append("hc-session unavailable; native session continuity not checked. Do not relaunch.")
            return plan
        elsewhere=[a for a,r in (directory or {}).items() if r.get("native_session")==w["native_session"] and a!=w["address"]]
        if elsewhere:
            plan["steps"].append("Native session continues at "+", ".join(sorted(elsewhere))+"; run identity reconciliation instead of relaunching.")
            return plan
    blockers=[]
    if t["status"] in TERMINAL:blockers.append("Todo has ended; release the binding: chief-time unbind "+shlex.join([t["id"],w["address"]]))
    if s.row("SELECT id FROM actions WHERE todo_id=? AND state IN ('prepared','unknown') LIMIT 1",(t["id"],)):
        blockers.append("An effect on this Todo is unresolved; wait for its native receipt or ask the person to run chief-time reconcile-action before any relaunch.")
    if any(x["todo_id"]==t["id"] for x in s.pending_launches()):
        blockers.append("A confirmed launch is still being associated; do not launch again.")
    used=s.row("SELECT COUNT(*) AS n FROM actions WHERE todo_id=? AND kind='launch' AND state IN ('confirmed','unknown') AND intent LIKE ?",
               (t["id"],'%"intent_ref": "recover:%'))["n"]
    if used>=MAX_RECOVERY_LAUNCHES:blockers.append(f"{used} recovery launches already used for this Todo; ask the user instead of relaunching.")
    if "launch" not in t["authority"]:blockers.append("Todo does not authorize launch; ask the user.")
    try:facts=survey.repo_facts(h,w["address"],cwd) if cwd else None
    except (OSError,ValueError,HCError,subprocess.TimeoutExpired):facts=None
    if not facts or facts.get("root")!=cwd:blockers.append("Recorded worktree "+repr(cwd)+" is not a verified checkout; choose one explicitly.")
    # Without verified native session continuity, any live agent in the worktree may be this Worker resumed elsewhere.
    if cwd:
        try:occupants=_live_in(h,cwd,machine)
        except (HCError,KeyError,TypeError):occupants=["(hc listing unverifiable)"]
        if occupants:blockers.append("Live terminal "+", ".join(occupants)+" is in the recorded worktree; identify it (bind/reconcile) before any relaunch.")
    managed=s.row("SELECT state FROM worktrees WHERE path=?",(cwd,)) if s.row("SELECT name FROM sqlite_master WHERE name='worktrees'") else None
    if managed and managed["state"]!="owned":blockers.append("Managed worktree is "+managed["state"]+"; it cannot host a relaunch.")
    if blockers:
        plan["steps"]+=blockers;return plan
    # A confirmed managed launch identifies the logical Worker, not just a terminal address.
    # Never use a newer Task pin or fall back to a requested legacy profile.
    launches=s.rows("SELECT intent,worker_id FROM actions WHERE todo_id=? AND kind='launch' "
                    "AND state='confirmed' AND association='bound' ORDER BY updated DESC,id DESC", (t["id"],))
    exact=next((decode(a["intent"]) for a in launches if a["worker_id"]==worker_id),None)
    if exact and exact.get("runtime"):
        configured=exact["runtime"]
        if profile:
            plan["steps"].append("Managed Worker must recover from its original Runtime receipt, not --profile.")
            return plan
        if machine or not w["native_session"]:
            plan["steps"].append("Managed Worker needs its owning Core and exact native session; do not launch a fresh one.")
            return plan
        try:
            from .runtime_catalog import select_exact
            argv=select_exact(s.root,configured,w["native_session"])["argv"]
        except Conflict as exc:
            plan["steps"].append(str(exc))
            return plan
    elif not exact and any(decode(a["intent"]).get("runtime") for a in launches):
        plan["steps"].append("Managed launch has no exact Worker association; reconcile before recovering.")
        return plan
    else:
        configured=None
        if not profile:
            plan["steps"].append("Legacy Worker requires an explicit launch profile.")
            return plan
        argv=s.launch_profile(profile)
    ref="recover:"+worker_id+":"+action_key(t["id"],t["revision"],"route",b,{})[:12]
    plan["launch"]={"profile":profile,"argv":argv,"cwd":cwd,"machine":machine,"intent_ref":ref,"git":facts}
    if configured:
        plan["launch"].update(runtime=configured,expected_native_session=w["native_session"])
        if exact.get("bot"):plan["launch"]["bot"]=exact["bot"]
    plan["previous_binding"]=b
    plan["steps"]+=["Use recover-worker with the current Todo revision and claimed wake; keep the logical Worker binding."]
    return plan


# ---------------------------------------------------------------- ownership transfer

TRANSFER_REQUEST = re.compile(r"[A-Za-z0-9._:-]{1,200}")
# Copy order respects foreign keys and the work-item binding trigger.
TRANSFER_TABLES = ("topics", "todos", "goal_revisions", "workers", "decisions", "artifacts", "artifact_versions",
                   "artifact_links", "artifact_aliases", "actions", "group_native", "phases", "work_items", "criterion_evidence")
TRANSFER_ROWS = {
    "todos": "id=?", "goal_revisions": "todo_id=?", "workers": "todo_id=?", "decisions": "todo_id=?", "artifacts": "todo_id=?",
    "actions": "todo_id=?", "group_native": "todo_id=?", "phases": "todo_id=?", "work_items": "todo_id=?",
    "criterion_evidence": "todo_id=?",
}


def _transfer_snapshot(s, todo_id, revision):
    """Everything a target Taskbook needs to continue this Todo without a second ledger."""
    t = s.row("SELECT * FROM todos WHERE id=?", (todo_id,))
    worker = s.row("SELECT * FROM workers WHERE todo_id=?", (todo_id,))
    artifact_ids = [r["id"] for r in s.rows("SELECT id FROM artifacts WHERE todo_id=?", (todo_id,))]
    payload = {"source_profile": s.profile()["id"], "source_root": str(s.root),
               "todo_revision": revision, "rows": {}}
    for table, where in TRANSFER_ROWS.items():
        payload["rows"][table] = [dict(r) for r in s.rows("SELECT * FROM " + table + " WHERE " + where, (todo_id,))]
    topic = t.get("topic_id")
    payload["rows"]["topics"] = [dict(r) for r in s.rows("SELECT * FROM topics WHERE id=?", (topic,))] if topic else []
    marks = ",".join("?" for _ in artifact_ids) or "NULL"
    payload["rows"]["artifact_versions"] = [dict(r) for r in s.rows(
        "SELECT * FROM artifact_versions WHERE artifact_id IN (" + marks + ")", tuple(artifact_ids))]
    payload["rows"]["artifact_links"] = [dict(r) for r in s.rows(
        "SELECT * FROM artifact_links WHERE artifact_id IN (" + marks + ")", tuple(artifact_ids))]
    payload["rows"]["artifact_aliases"] = [dict(r) for r in s.rows(
        "SELECT * FROM artifact_aliases WHERE artifact_id IN (" + marks + ")", tuple(artifact_ids))]
    payload["worker"] = dict(worker) if worker else None
    return payload


def _transfer_blockers(s, todo_id):
    pending = s.row("SELECT id FROM actions WHERE todo_id=? AND state IN ('prepared','unknown') LIMIT 1", (todo_id,))
    if pending:
        return "reconcile action " + pending["id"] + " before transfer"
    wake = s.row("SELECT i.id FROM inbox i JOIN wakes w ON w.id=i.wake_id WHERE i.todo_id=? AND i.settled=0"
                 " AND w.state IN ('sending','awaiting','uncertain','running') LIMIT 1", (todo_id,))
    if wake:
        return "claim and settle the open wake containing " + wake["id"] + " before transfer"
    return None


def _target_conflicts(target, payload):
    rows = payload["rows"]
    checks = (
        ("todos", "id"), ("workers", "address"), ("workers", "worker_id"), ("decisions", "id"),
        ("artifacts", "id"), ("artifact_versions", "id"), ("group_native", "id"),
        ("phases", "id"), ("work_items", "id"), ("actions", "id"),
    )
    for table, column in checks:
        for row in rows.get(table, []):
            if row.get(column) and target.row("SELECT 1 FROM " + table + " WHERE " + column + "=?", (row[column],)):
                raise Conflict("target already has " + table + "." + column + " " + str(row[column]))
    for row in rows.get("topics", []):
        existing = target.row("SELECT goal,brief FROM topics WHERE id=?", (row["id"],))
        if existing and (existing["goal"], existing["brief"]) != (row["goal"], row["brief"]):
            raise Conflict("target topic " + row["id"] + " has a different direction")
    for row in rows.get("artifact_links", []):
        if target.row("SELECT 1 FROM artifact_links WHERE artifact_id=? AND version_id=? AND link_kind=? AND link_id=?",
                      (row["artifact_id"], row["version_id"], row["link_kind"], row["link_id"])):
            raise Conflict("target already has artifact link " + row["link_id"])
    for row in rows.get("artifact_aliases", []):
        if target.row("SELECT 1 FROM artifact_aliases WHERE alias=?", (row["alias"],)):
            raise Conflict("target already has artifact alias " + row["alias"])
    deps = decode(rows["todos"][0]["depends_on"]) if rows.get("todos") else []
    missing = [d for d in deps if not target.row("SELECT 1 FROM todos WHERE id=?", (d,))]
    if missing:
        raise Conflict("target lacks Todo dependencies: " + ", ".join(missing))


def _insert_rows(target, payload):
    for table in TRANSFER_TABLES:
        for row in payload["rows"].get(table, []):
            row = {k: v for k, v in row.items() if not (table == "actions" and k == "wake_id")}
            columns = list(row)
            target.db.execute("INSERT INTO " + table + "(" + ",".join(columns) + ") VALUES("
                              + ",".join("?" for _ in columns) + ")", [row[c] for c in columns])


def _label_owner(h, source, target, worker, todo_id):
    """Read-only ownership check; the exact same check gates the label write after fencing.

    A finished terminal still carries its ownership labels and history, so it can move too;
    its process identity must match the recorded binding even though no status is reported.
    """
    binding = decode(worker["binding"])
    terminal = h.read(binding["address"])
    if terminal.get("state") == "finished":
        if (terminal.get("created_ms"), terminal.get("pid"), h.core(binding["address"])) != (
                binding.get("created_ms"), binding.get("pid"), binding.get("core")):
            raise Conflict("finished Worker terminal identity changed; inspect " + binding["address"])
    else:
        terminal = h.checked(binding)
    labels = terminal.get("labels") or {}
    dst = {"member_id": worker["worker_id"], "role": "worker", "todo_id": todo_id}
    if identity.labels_match(labels, target.profile()["id"], dst):
        return binding, "target"
    if identity.labels_match(labels, source.profile()["id"], dst):
        return binding, "source"
    raise Conflict("Worker labels changed before transfer; inspect " + binding["address"])


def _retag(h, source, target, worker, todo_id):
    binding, owner = _label_owner(h, source, target, worker, todo_id)
    if owner == "target":
        return "unchanged"
    h.call("label", binding["address"], "chief.profile=" + target.profile()["id"], "chief.role=worker",
           "chief.member=" + worker["worker_id"], "chief.todo=" + todo_id)
    terminal = h.read(binding["address"])
    if not identity.labels_match(terminal.get("labels") or {}, target.profile()["id"],
                                 {"member_id": worker["worker_id"], "role": "worker", "todo_id": todo_id}):
        raise Conflict("Worker labels did not move to " + target.root.name + "; inspect " + binding["address"])
    return "applied"


def _copy_to_target(target, payload, request, source, revision, authorization, todo_id):
    existing = target.row("SELECT * FROM transfers WHERE request=?", (request,))
    if existing:
        if (existing["direction"], existing["todo_id"], existing["peer_profile"]) != (
                "in", todo_id, source.profile()["id"]):
            raise Conflict("target request id belongs to another transfer")
        if existing["state"] != "delivered":
            raise Conflict("target transfer is " + existing["state"])
    else:
        _target_conflicts(target, payload)
    with target.tx():
        if existing:
            if not target.row("SELECT 1 FROM todos WHERE id=?", (todo_id,)):
                raise Conflict("target transfer record has no Todo; inspect before retrying")
            worker = payload.get("worker")
            if worker and not target.row("SELECT 1 FROM workers WHERE todo_id=? AND worker_id=? AND address=?",
                                         (todo_id, worker["worker_id"], worker["address"])):
                raise Conflict("target transfer record has no Worker; inspect before retrying")
        else:
            _insert_rows(target, payload)
            evidence = {"request": request, "source_profile": source.profile()["id"], "source_root": str(source.root)}
            target.db.execute("INSERT INTO transfers(request,todo_id,direction,peer_profile,peer_root,state,revision,"
                              "authorization,payload,evidence,created,updated) VALUES(?,?,'in',?,?,'delivered',?,?,NULL,?,?,?)",
                              (request, todo_id, source.profile()["id"], str(source.root), revision,
                               authorization, encode(evidence), now(), now()))
            target._event("transfer:" + request, todo_id, "todo.transferred",
                          {"request": request, "from": source.profile()["id"], "from_thread": source.root.name,
                           "worker": (payload.get("worker") or {}).get("address")})
    try:
        cache = target.sync_artifact_cache()
    except (OSError, ValueError) as e:
        cache = {"state": "failed", "error": str(e)[:300]}
    return cache


def transfer_todo(source, target, todo_id, revision, request, authorization, h):
    """Move one Todo and its original Worker to an existing Profile; the source is fenced first.

    hc identity and labels are checked before and after. The source records the exact payload, so a
    retry after a target failure resumes from the same snapshot instead of re-reading a fenced Todo.
    """
    if source.root == target.root:
        raise Conflict("source and target Profiles must differ")
    if not isinstance(request, str) or not TRANSFER_REQUEST.fullmatch(request):
        raise Conflict("request must be a stable id of letters, digits, . _ : -")
    if not isinstance(authorization, str) or not authorization.strip():
        raise Conflict("ownership transfer needs explicit user authorization")
    if not isinstance(revision, int) or revision < 1:
        raise Conflict("transfer needs the current Todo revision")
    p_src, p_dst = source.profile(), target.profile()
    if p_src["transfer_id"] or p_dst["transfer_id"]:
        raise Conflict("an exported Profile cannot transfer ownership")
    existing = source.row("SELECT * FROM transfers WHERE request=?", (request,))
    if existing:
        if (existing["direction"], existing["todo_id"], existing["peer_profile"]) != (
                "out", todo_id, p_dst["id"]):
            raise Conflict("request id belongs to another transfer")
        payload = decode(existing["payload"]) or {}
        if payload.get("worker"):
            _retag(h, source, target, payload["worker"], todo_id)
        result = _copy_to_target(target, payload, request, source, revision, authorization, todo_id)
        source.db.execute("UPDATE transfers SET state='delivered',updated=? WHERE request=?", (now(), request))
        return {"state": "unchanged", "request": request, "todo": todo_id, "from": p_src["id"], "to": p_dst["id"],
                "worker": (payload.get("worker") or {}).get("address"), "artifactCache": result}
    t = source.todo(todo_id)
    if t["revision"] != revision:
        raise Conflict("Todo revision changed; read the current Todo before transfer")
    if t["status"] in TERMINAL:
        raise Conflict("a finished Todo is not transferred")
    other = source.row("SELECT request FROM transfers WHERE todo_id=? AND direction='out'", (todo_id,))
    if other:
        raise Conflict("Todo is already transferred by request " + other["request"])
    blocker = _transfer_blockers(source, todo_id)
    if blocker:
        raise Conflict(blocker)
    if source.row("SELECT 1 FROM rook_tasks WHERE todo_id=?", (todo_id,)):
        raise Conflict("Rook-linked Todo transfer is not implemented; keep this Todo in its Profile")
    if source.row("SELECT 1 FROM delivery_targets WHERE todo_id=?", (todo_id,)):
        raise Conflict("delivery-linked Todo transfer is not implemented; keep this Todo in its Profile")
    all_workers = source.rows("SELECT * FROM workers WHERE todo_id=?", (todo_id,))
    workers = [w for w in all_workers if w["route_state"] == "bound"]
    if len(workers) > 1 or len(all_workers) != len(workers):
        raise Conflict("transfer one bound Worker per Todo; release or migrate the additional rows first")
    if workers:
        _label_owner(h, source, target, workers[0], todo_id)
    payload = _transfer_snapshot(source, todo_id, revision)
    if not payload["rows"].get("todos"):
        raise Conflict("unknown Todo")
    if payload["rows"].get("work_items") and not workers:
        raise Conflict("Todo has checklist items but no bound Worker to carry them")
    _target_conflicts(target, payload)
    with source.tx():
        current = source.row("SELECT revision,status FROM todos WHERE id=?", (todo_id,))
        if not current or current["revision"] != revision or current["status"] in TERMINAL:
            raise Conflict("Todo changed while the transfer was being prepared")
        blocker = _transfer_blockers(source, todo_id)
        if blocker:
            raise Conflict(blocker)
        if workers:
            worker = source.row("SELECT * FROM workers WHERE todo_id=? AND address=?", (todo_id, workers[0]["address"]))
            if not worker or worker["binding"] != workers[0]["binding"]:
                raise Conflict("Worker binding changed while the transfer was being prepared")
            # Keep the source history address but remove native capture: a second owner must not read it.
            source._archive_binding(worker["worker_id"], todo_id, decode(worker["binding"]), None,
                                    worker["joined_at"], "ownership transfer to " + target.root.name)
            source.db.execute("DELETE FROM workers WHERE todo_id=? AND address=?", (todo_id, worker["address"]))
        source.db.execute("UPDATE inbox SET settled=1,disposition=? WHERE todo_id=? AND settled=0",
                          ("ownership transfer to " + target.root.name, todo_id))
        source.db.execute("UPDATE timers SET cancelled=1 WHERE todo_id=? AND fired=0", (todo_id,))
        source.db.execute("INSERT INTO transfers(request,todo_id,direction,peer_profile,peer_root,state,revision,"
                          "authorization,payload,evidence,created,updated) VALUES(?,?,'out',?,?,'fenced',?,?,?,?,?,?)",
                          (request, todo_id, p_dst["id"], str(target.root), revision, authorization.strip(),
                           encode(payload), encode({"action": "source fenced at " + str(now())}), now(), now()))
    # Source no longer owns the Worker before its labels move to the target.
    if workers:
        _retag(h, source, target, workers[0], todo_id)
    try:
        cache = _copy_to_target(target, payload, request, source, revision, authorization, todo_id)
    except (Conflict, KeyError, ValueError, OSError):
        # The source stays fenced with the snapshot; the same request resumes.
        raise
    source.db.execute("UPDATE transfers SET state='delivered',updated=? WHERE request=?", (now(), request))
    return {"state": "transferred", "request": request, "todo": todo_id, "from": p_src["id"], "to": p_dst["id"],
            "worker": (payload.get("worker") or {}).get("address"),
            "counts": {k: len(v) for k, v in payload["rows"].items() if v}, "artifactCache": cache}
