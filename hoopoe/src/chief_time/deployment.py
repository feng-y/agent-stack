"""Portable deployment and profile transfer; no new Agent runtime."""
from contextlib import ExitStack, contextmanager
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import plistlib
import re
import select
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile

from .store import Store, Conflict, decode, encode, now, SCHEMA_VERSION, ENGINE, engine
from .bridge import HCError
from . import identity

FORMAT=2
from . import __version__
from .resources import skill_path
READONLY_AFTER_EXPORT=frozenset({"doctor","status","brief","inspect","history","group","group-members",
                                  "group-message","notes","note-show","profiles","page","ui-state","profile-export"})

def sha(path):
    h=hashlib.sha256()
    with Path(path).open("rb") as f:
        for data in iter(lambda:f.read(1024*1024),b""):h.update(data)
    return h.hexdigest()

def atomic_json(path,data):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=path.parent,delete=False) as f:
        temp=Path(f.name)
        json.dump(data,f,ensure_ascii=False,indent=2);f.write("\n")
        f.flush();os.fsync(f.fileno())
    os.replace(temp,path)

@contextmanager
def quiescent(s):
    # Driver, identity and native capture must all be stopped before moving.
    with ExitStack() as stack:
        for name in ("driver.lock","identity.lock","group.lock","lifecycle.lock"):
            f=stack.enter_context((s.root/name).open("a"))
            try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise Conflict("profile still in use: "+name)
        if s.profile()["mode"]!="stopped":
            raise Conflict("stop Chief first; Worker sessions are not stopped")
        yield

def validate_db(db):
    if db.execute("PRAGMA quick_check").fetchone()[0]!="ok":raise Conflict("invalid profile database")
    if db.execute("PRAGMA foreign_key_check").fetchone():raise Conflict("profile has invalid references")
    version=db.execute("PRAGMA user_version").fetchone()[0]
    if version!=SCHEMA_VERSION:raise Conflict("unsupported profile schema")
    return version

TASK_SNAPSHOT_LIMIT = 512 * 1024
TASK_SNAPSHOT_FIELDS = {"project","title","source","summary","created","deliveryDueAt","deliveredAt","pipeline","artifacts","developmentBot"}


def _task_snapshot(value):
    """Carry the historical task view, never startup intents or live terminal pointers."""
    from . import pipeline
    from .views import valid_goal_name
    if not isinstance(value,dict) or set(value)-TASK_SNAPSHOT_FIELDS:
        raise Conflict("invalid task snapshot")
    for k in ("project","title","source","summary"):
        v=value.get(k)
        if v is not None and (not isinstance(v,str) or len(v)>16000):
            raise Conflict("invalid task snapshot text")
    for k in ("created","deliveryDueAt","deliveredAt"):
        v=value.get(k)
        if v is not None and (not isinstance(v,(int,float)) or isinstance(v,bool) or not 0<v<10**11):
            raise Conflict("invalid task snapshot time")
    binding=value.get("pipeline")
    if binding is not None:
        if not isinstance(binding,dict):
            raise Conflict("invalid Pipeline binding in task snapshot")
        owner=binding.get("ownerTodoId")
        if owner is not None and (not isinstance(owner,str) or not valid_goal_name(owner)):
            raise Conflict("invalid Pipeline owner in task snapshot")
        if not pipeline.valid_binding(binding):
            raise Conflict("snapshot does not match its pinned Pipeline version")
    if "developmentBot" in value:
        from .development_bot import _validated
        if not binding or _validated(value["developmentBot"]).get("origin") != "workspace":
            raise Conflict("invalid Workspace development Bot in task snapshot")
    assets=value.get("artifacts",[])
    if not isinstance(assets,list) or not all(isinstance(x,dict) and isinstance(x.get("title",""),str) for x in assets):
        raise Conflict("invalid task artifact records")
    return value


def _export_task(root):
    from .handoff import meta
    m=meta(root)
    snapshot = {k:v for k,v in m.items() if k in TASK_SNAPSHOT_FIELDS}
    if (snapshot.get("developmentBot") or {}).get("origin") != "workspace":
        snapshot.pop("developmentBot", None)  # do not newly transfer legacy Soul/Memory
    return _task_snapshot(snapshot)


def export_profile(s,archive):
    """A cutover artifact, not a live clone: the original stays fenced."""
    dest=Path(archive).expanduser().resolve()
    if dest.exists():raise Conflict("export archive already exists")
    if dest.is_relative_to(s.root):raise Conflict("export outside the live profile directory")
    dest.parent.mkdir(parents=True,exist_ok=True)
    # Validate portable metadata before fencing the current owner.
    snapshot=json.dumps(_export_task(s.root),sort_keys=True,ensure_ascii=False,allow_nan=False).encode()
    if len(snapshot)>TASK_SNAPSHOT_LIMIT:
        raise Conflict("task snapshot exceeds transfer limit")
    with quiescent(s):
        with s.tx(allow_frozen=True):
            p=s.profile()
            transfer=p["transfer_id"] or uuid.uuid4().hex
            if not p["transfer_id"]:
                w=s.open_wake()
                if w:
                    s._release_wake(w["id"])
                    s.db.execute("UPDATE wakes SET state='abandoned',summary='profile transfer',updated=? WHERE id=?",(now(),w["id"]))
                s.db.execute("UPDATE actions SET state='cancelled',updated=? WHERE state='prepared' AND sender='chief'",(now(),))
                s.db.execute("UPDATE chief SET generation=generation+1,transfer_id=?,health='exported; source fenced' WHERE slot=1",(transfer,))
        # Failure leaves source fenced rather than permitting a split brain;
        # export may be retried with the same transfer identity.
        with tempfile.TemporaryDirectory(dir=dest.parent,prefix=".chief-export-") as d:
            dbfile=Path(d)/"chief.db"
            conn=sqlite3.connect(dbfile)
            try:s.db.backup(conn);version=validate_db(conn)
            finally:conn.close()
            manifest={"format":"chief-time-profile","version":FORMAT,"schema":version,"profile_id":s.profile()["id"],
                      "transfer_id":transfer,"created":now(),"database_sha256":sha(dbfile),
                      "code_version":__version__,"task_sha256":hashlib.sha256(snapshot).hexdigest()}
            from .runtime_catalog import bindings
            pinned_runtimes=bindings(s.root)
            if pinned_runtimes:
                manifest["runtime_bindings"]=pinned_runtimes
            temp=Path(d)/"profile.zip"
            with zipfile.ZipFile(temp,"w",zipfile.ZIP_DEFLATED) as z:
                z.write(dbfile,"chief.db")
                z.writestr("manifest.json",json.dumps(manifest,ensure_ascii=False,indent=2))
                z.writestr("task.json",snapshot)
            os.chmod(temp,0o600)
            # Exclusive publication, no overwrite of an existing backup.
            os.link(temp,dest)
    return {"archive":str(dest),"sha256":sha(dest),"profile_id":manifest["profile_id"],"transfer_id":transfer,
            "source":"fenced","restore":"one destination only"}

def import_profile(root,archive):
    dest=Path(root).expanduser().resolve()
    if dest.exists():raise Conflict("import requires a new, nonexistent profile directory")
    dest.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    with tempfile.TemporaryDirectory(dir=dest.parent,prefix=".chief-import-") as d:
        staging=Path(d)/"profile";staging.mkdir(mode=0o700)
        dbfile=staging/"chief.db"
        try:
            with zipfile.ZipFile(Path(archive).expanduser()) as z:
                names=sorted(z.namelist())
                if names not in (["chief.db","manifest.json"],["chief.db","manifest.json","task.json"]):
                    raise Conflict("unexpected profile archive contents")
                if z.getinfo("manifest.json").file_size>16384:raise Conflict("invalid profile manifest")
                manifest=json.loads(z.read("manifest.json"))
                if not isinstance(manifest,dict) or manifest.get("format")!="chief-time-profile" or manifest.get("version") not in (1,FORMAT):
                    raise Conflict("unsupported profile archive")
                snapshot={}
                if manifest.get("version")==FORMAT:
                    if "task.json" not in names or z.getinfo("task.json").file_size>TASK_SNAPSHOT_LIMIT:
                        raise Conflict("missing or oversized task snapshot")
                    raw=z.read("task.json")
                    if hashlib.sha256(raw).hexdigest()!=manifest.get("task_sha256"):
                        raise Conflict("task snapshot checksum mismatch")
                    snapshot=_task_snapshot(json.loads(raw))
                elif "task.json" in names:
                    raise Conflict("legacy profile archives cannot contain a task snapshot")
                with z.open("chief.db") as src,dbfile.open("xb") as out:shutil.copyfileobj(src,out)
        except (zipfile.BadZipFile,KeyError,TypeError,ValueError) as e:raise Conflict("invalid profile archive") from e
        os.chmod(dbfile,0o600)
        if sha(dbfile)!=manifest.get("database_sha256"):raise Conflict("profile checksum mismatch")
        conn=sqlite3.connect(dbfile)
        try:
            if validate_db(conn)!=manifest.get("schema"):raise Conflict("profile schema mismatch")
        finally:conn.close()
        s=Store(staging)
        try:
            with s.tx(allow_frozen=True):
                p=s.profile()
                owner=(snapshot.get("pipeline") or {}).get("ownerTodoId")
                if owner and not s.row("SELECT 1 FROM todos WHERE id=?",(owner,)):
                    raise Conflict("Pipeline owner missing from imported task")
                if (not p["transfer_id"] or p["mode"]!="stopped" or
                    p["transfer_id"]!=manifest.get("transfer_id") or p["id"]!=manifest.get("profile_id")):
                    raise Conflict("archive is not a fenced export")
                if p["binding"]:
                    s._archive_binding(p["id"],None,p["binding"],p["native_session"],p["activated_at"],"profile transfer")
                w=s.open_wake()
                if w:
                    s._release_wake(w["id"])
                    s.db.execute("UPDATE wakes SET state='abandoned',summary='profile import',updated=? WHERE id=?",(now(),w["id"]))
                for w in s.rows("SELECT * FROM workers"):
                    b=decode(w["binding"]);wid=w["worker_id"]
                    if w["route_state"]=="bound":
                        s._archive_binding(wid,w["todo_id"],b,w["native_session"],w["joined_at"],"profile transfer")
                    route={**b,"address":"detached:"+wid,"origin_core":b.get("origin_core") or b["core"],"route_epoch":uuid.uuid4().hex}
                    s.db.execute("UPDATE workers SET address=?,binding=?,route_state='detached',observed=?,progress_at=? WHERE worker_id=?",
                                 (route["address"],encode(route),encode({"status":"detached","reason":"profile transfer"}),now(),wid))
                    s.db.execute("UPDATE actions SET target=?,updated=? WHERE worker_id=? AND state='prepared' AND sender='human'",
                                 (encode(route),now(),wid))
                s.db.execute("UPDATE actions SET state='cancelled',updated=? WHERE state='prepared' AND sender='chief'",(now(),))
                s.db.execute("UPDATE timers SET cancelled=1 WHERE id IN ('survey.watch','rook.poll')")
                # The Rook cache is from the source host; nothing dispatches until this host reads Rook again.
                s.db.execute("UPDATE rook_tasks SET error='profile transfer; rook-show --refresh on this host' WHERE error IS NULL")
                s.db.execute("UPDATE worktrees SET state='detached' WHERE state<>'removed'")
                s.db.execute("UPDATE delivery_reviews SET state='invalidated',reason='profile transfer' WHERE state IN ('open','passed')")
                s.db.execute("UPDATE chief SET transfer_id=NULL,binding=NULL,native_session=NULL,worktree='',generation=generation+1,mode='stopped',health='imported; activate and reconcile routes',observed_at=NULL,activated_at=NULL WHERE slot=1")
                s._event("profile-import:"+manifest["transfer_id"],None,"profile.imported",{"previous_generation":p["generation"],"transfer_id":manifest["transfer_id"]})
                detached=s.row("SELECT COUNT(*) n FROM workers WHERE route_state='detached'")["n"]
                unknown=s.row("SELECT COUNT(*) n FROM actions WHERE state='unknown'")["n"]
                result={"root":str(dest),"profile_id":p["id"],"generation":p["generation"]+1,"mode":"stopped",
                        "detached_workers":detached,"unknown_effects":unknown}
            s.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:s.close()
        from .runtime_catalog import TASK_FILE, validate_bindings
        pinned=validate_bindings(manifest.get("runtime_bindings",{}))
        if pinned:
            atomic_json(staging/TASK_FILE,pinned)
        if snapshot:
            atomic_json(staging/"thread.json",snapshot)
        # Atomic rename from a sibling, never merge independent databases.
        if dest.exists():raise Conflict("destination appeared during import")
        staging.rename(dest)
    return result

def driver_locked(s):
    return lock_held(s.root/"driver.lock")

def lock_held(path):
    with path.open("a") as f:
        try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return True
        return False

START_INTENT="thread.json"

def start_intent(root):
    """The unused start authorization recorded by a Thread; absent for plain Profiles."""
    try:return (json.loads((Path(root)/START_INTENT).read_text()) or {}).get("startIntent")
    except (OSError,ValueError,AttributeError):return None

def installed_driver_release():
    """The immutable release which loaded this interpreter, never the current symlink."""
    prefix=Path(sys.prefix).resolve().parent
    try:value=(prefix/"release-id").read_text().strip()
    except OSError:return None
    return value if re.fullmatch(r"[0-9a-f]{40}",value) else None


def _driver_record(root,name):
    try:
        value=json.loads((Path(root)/name).read_text())
        return value if isinstance(value,dict) else {}
    except (OSError,ValueError):return {}


def heartbeat(root, interval, instance=None, release=None, *, reconciled=True):
    atomic_json(Path(root)/"driver.heartbeat",{"at":now() if reconciled else None,
                  "pid":os.getpid(),"interval":interval,"instance":instance,"release":release})


def _driver_pid_live(hb):
    pid=hb.get("pid")
    if type(pid) is not int or not 0<pid<=2**31-1:return False
    try:os.kill(pid,0)
    except OSError:return False
    return True


def driver_gone(root):
    """The loop that last wrote here has ended. Trying its lock instead could take it from one that is just starting.

    shortcut: a new process with the same number hides it, until that one ends or the Task is started again."""
    hb=_driver_record(root,"driver.heartbeat")
    return bool(hb) and not _driver_pid_live(hb)


def driver_health(s):
    """A live PID is not observation: judge the last completed reconcile instead."""
    running=driver_locked(s)
    hb=_driver_record(s.root,"driver.heartbeat")
    try:limit=max(120,2*int(hb.get("interval") or 300)+60)
    except (ValueError,TypeError,OverflowError):limit=660
    age=(now()-hb["at"]) if isinstance(hb.get("at"),(int,float)) else None
    ok=bool(running and age is not None and age<=limit)
    loaded=hb.get("release") if ok and hb.get("instance") and _driver_pid_live(hb) else None
    requested=installed_driver_release()
    return {"ok":ok,"running":running,"last_reconcile":hb.get("at"),"age":age,"limit":limit,
            "loaded_release":loaded,"installed_release":requested,
            "release_matches":loaded==requested if loaded and requested else None,
            "reason":None if ok else ("not running" if not running else
                                      "no completed reconcile" if age is None else "last reconcile is stale")}


DRIVER_ROLLOUT="driver.rollout"


def _write_driver_rollout(root, record):
    atomic_json(root/DRIVER_ROLLOUT,record)
    # Persist the rename as well as file contents before recording an external start.
    descriptor=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(descriptor)
    finally:os.close(descriptor)


DRIVER_ROLLOUT_TTL=300


def _driver_rollout_expired(request):
    expires=request.get("expires")
    return (type(expires) not in (int,float)
            or (type(expires) is float and not math.isfinite(expires)) or now()>=expires)


@contextmanager
def _driver_rollout_guard(s):
    with (s.root/"driver.rollout.lock").open("a") as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


def driver_rollout_target(s, instance, release):
    """Read under the caller's rollout lock at the final handoff boundary."""
    if not release or not (s.root/DRIVER_ROLLOUT).is_file():
        return None
    request=_driver_record(s.root,DRIVER_ROLLOUT)
    target=request.get("target_release")
    if (request.get("source_instance")!=instance or request.get("source_release")!=release
            or request.get("error") or _driver_rollout_expired(request)
            or not isinstance(target,str) or not re.fullmatch(r"[0-9a-f]{40}",target)):
        return None
    prefix=Path(sys.prefix).resolve().parent
    # Accept only the exact sibling immutable release selected by the target CLI.
    candidate=prefix.parent/target
    command=candidate/"bin"/"hoopoe-cli"
    try:
        if (candidate.resolve()!=candidate or (candidate/"release-id").read_text().strip()!=target
                or not command.is_file() or not os.access(command,os.X_OK)):
            return None
    except OSError:return None
    with s.tx():
        if (start_intent(s.root) or s.open_wake()
                or s.row("SELECT 1 FROM actions WHERE state IN ('prepared','unknown') LIMIT 1")):
            return None
    return command


def exec_driver_rollout(s, lock, command, interval):
    """Replace only this driver; preserve the existing exclusive lock across exec."""
    fd=lock.fileno()
    env=dict(os.environ)
    prefix=str(Path(sys.prefix).resolve().parent)
    for key in ("CHIEF_HERDR_TOOLS","CHIEF_SUPERAGENT_HOST","CHIEF_SUPERAGENT_FOLLOWUP"):
        if env.get(key,"").startswith(prefix+"/"):
            env.pop(key,None)
    os.set_inheritable(fd,True)
    try:
        os.execve(command,[str(command),"--root",str(s.root),"driver","--interval",str(interval),
                           "--handoff-fd",str(fd)],env)
    finally:
        os.set_inheritable(fd,False)


def rollout_driver(s, *, retry=False):
    """Enqueue a scoped handoff; the running Driver owns completion."""
    native_only(s)
    release=installed_driver_release()
    if not release:raise Conflict("Driver rollout requires an installed Workbench release")
    with _driver_rollout_guard(s) as locked:
        if not locked:return {"state":"checking","target_release":release}
        health=driver_health(s)
        hb=_driver_record(s.root,"driver.heartbeat")
        request=_driver_record(s.root,DRIVER_ROLLOUT)
        if health["release_matches"]:
            return {"state":"verified","release":release,"last_reconcile":health["last_reconcile"]}
        if not health["running"]:
            return {"state":"not_running","target_release":release,
                    "reason":"Use start-driver for an ordinary start"}
        if (hb.get("release")==release and hb.get("instance") and hb.get("at") is None
                and _driver_pid_live(hb)):
            return {"state":"awaiting_reconcile","target_release":release}
        if not health["loaded_release"] or not hb.get("instance"):
            return {"state":"unconfirmed_driver","target_release":release,
                    "reason":"Driver lacks a fresh release-aware heartbeat; no attempt to stop it"}
        selection={"source_instance":hb["instance"],"source_release":hb["release"],
                   "target_release":release}
        if (any(request.get(key)!=value for key,value in selection.items())
                or (retry and (request.get("error") or _driver_rollout_expired(request)))):
            request={**selection,"expires":now()+DRIVER_ROLLOUT_TTL}
            _write_driver_rollout(s.root,request)
        elif request.get("error"):
            return {"state":"handoff_failed",**selection,"reason":request["error"]}
        elif _driver_rollout_expired(request):
            return {"state":"expired",**selection,"reason":"Driver did not reach a safe boundary"}
        return {"state":"draining",**selection,"expires":request["expires"]}


def runtime_environment_health():
    """Consume the shared native-host doctor; never grant runtime permission."""
    executable=shutil.which("superagent-environment")
    if not executable:
        return {"ok":False,"runtime":"claude-code","reason":"shared environment component not installed"}
    try:
        r=subprocess.run([executable,"doctor","--runtime","claude-code"],
                         capture_output=True,text=True,timeout=5,check=False)
        value=json.loads(r.stdout)
        if (not isinstance(value,dict) or value.get("schema")!=1
                or value.get("runtime")!="claude-code"
                or type(value.get("ok")) is not bool
                or (r.returncode==0)!=value["ok"]):
            raise ValueError("invalid environment doctor result")
        return value
    except (OSError,ValueError,subprocess.TimeoutExpired):
        return {"ok":False,"runtime":"claude-code","reason":"shared environment doctor unavailable or invalid"}

def doctor(s,h,runtime_profile=None):
    p=s.profile();items={}
    items["python"]={"ok":sys.version_info>=(3,10),"version":sys.version.split()[0]}
    items["profile"]={"ok":not p["transfer_id"],"root":str(s.root),"id":p["id"],"mode":p["mode"],"schema":s.db.execute("PRAGMA user_version").fetchone()[0],"driver_running":driver_locked(s)}
    items["driver"]=driver_health(s)
    items["runtime_environment"]=runtime_environment_health()
    try:
        core=h.call("server","status")
        items["hc"]={"ok":bool(core.get("core")),"version":core.get("version"),"core":core.get("core",{}).get("id"),"path":h.executable}
    except (HCError,KeyError) as e:items["hc"]={"ok":False,"reason":str(e)[:240]}
    try:directory=h.session_directory();items["hc_session"]={"ok":True,"resolved_sessions":len(directory)}
    except HCError as e:items["hc_session"]={"ok":False,"reason":str(e)[:240]}
    for name in ("claude","codex"):
        path=shutil.which(name)
        items[name]={"installed":bool(path),"path":path,"authenticated":"not tested"}
    if runtime_profile:
        try:
            argv=s.launch_profile(runtime_profile)
            items["runtime_profile"]={"ok":bool(shutil.which(argv[0])),"name":runtime_profile,"authentication":"requires native startup test"}
        except Conflict as e:items["runtime_profile"]={"ok":False,"reason":str(e)}
    items["detached_workers"]=[{"member":w["worker_id"],"todo":w["todo_id"]} for w in s.workers() if w["route_state"]=="detached"]
    items["unknown_effects"]=s.row("SELECT COUNT(*) n FROM actions WHERE state='unknown'")["n"]
    return {"version":__version__,"skill_path":str(skill_path()),"python_executable":sys.executable,"checks":items}

def native_only(s):
    if engine(s.root)=="superagent":
        raise Conflict("this Profile is managed by its SuperAgent host; native Chief commands are fenced")

def start_superagent(s,h,*,switch_wake=None):
    """Explicit user switch of this Profile's management to its SuperAgent host."""
    with (s.root/"lifecycle.lock").open("a") as f:
        try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise Conflict("Chief start already running")
        previous=engine(s.root)
        if switch_wake:
            from .handoff import clear_start
            s.stop_for_chief_switch(switch_wake)
            clear_start(s.root)
            deadline=time.monotonic()+4
            while driver_locked(s) and time.monotonic()<deadline:
                time.sleep(.05)
            if driver_locked(s):
                return {"state":"waiting_for_driver","reason":"旧 Driver 正在退出。退出后可以恢复 Hoopoe。"}
        if driver_locked(s):
            if previous=="superagent":return {"state":"already_running","engine":"superagent"}
            raise Conflict("stop this Profile's running Driver before switching it to SuperAgent")
        # Core's timer store can exist before a Chief switch has committed.
        owner=previous if s.profile()["health"]=="superagent" else "native"
        # The file goes first so native Chief commands are fenced while the Store checks for in-flight native work.
        atomic_json(s.root/ENGINE,{"engine":"superagent"})
        try:p=s.engage_superagent(resume=owner=="superagent")
        except Conflict:
            atomic_json(s.root/ENGINE,{"engine":owner})
            raise
        return {"state":"started","engine":"superagent","chief":p,"driver":start_driver(s,h)}

def supervise_superagent(s,lock,with_core=False):
    """Run this Profile's SuperAgent host until stop; the inherited lock keeps it the single owner."""
    def core_gone(seconds):
        """Wait up to this long. True when the Core that started this Driver has ended."""
        if not with_core:
            time.sleep(seconds)
            return False
        # The Host makes this shared pipe non-blocking, so an empty read is None; only b"" is its end.
        return bool(select.select([sys.stdin],[],[],seconds)[0]) and sys.stdin.buffer.raw.read(1)==b""
    host=Path(os.environ.get("CHIEF_SUPERAGENT_HOST") or skill_path()/"superagent-host"/"host.ts")
    env=dict(os.environ,CHIEF_PYTHON=sys.executable,PYTHONPATH=os.pathsep.join(filter(None,[str(Path(__file__).resolve().parents[1]),os.environ.get("PYTHONPATH")])))
    env["CHIEF_SUPERAGENT_SKILL"]=str(skill_path()/"SKILL.md")
    from . import bound_chief, handoff, runtime_catalog
    env.pop("CHIEF_CODEX_PROFILE", None)
    if handoff.meta(s.root).get("superagentChief") or bound_chief.supported(runtime_catalog.bindings(s.root).get("chief",{})):
        env.update(CHIEF_SUPERAGENT_RUNTIME="codex", CHIEF_CODEX_BIN=sys.executable,
                   CHIEF_CODEX_PROFILE=str(s.root))
    delay=1
    while not core_gone(0) and s.profile()["mode"]!="stopped" and engine(s.root)=="superagent":
        began=time.monotonic()
        child=subprocess.Popen([os.environ.get("CHIEF_SUPERAGENT_NODE","node"),str(host),"--root",str(s.root),
                                *(["--with-core"] if with_core else [])],env=env,pass_fds=(lock.fileno(),))
        try:
            while child.poll() is None and not core_gone(1):pass
        finally:
            if child.poll() is None:child.terminate()
            code=child.wait()
        if code==0:continue
        delay=1 if time.monotonic()-began>60 else min(delay*2,30)
        print(json.dumps({"error":"superagent host exited","code":code,"restartIn":delay}),flush=True)
        core_gone(delay)
    return {"state":"stopped","engine":"superagent"}

def driver_command(root):
    prefix=Path(sys.prefix).parent
    cli=prefix/"bin"/"hoopoe-cli"
    # A fresh process, wherever it starts. The installed CLI supplies its bundled host and Node.
    command=[str(cli)] if (prefix/"release-id").is_file() and cli.is_file() else [sys.executable,"-m","chief_time"]
    return [*command,"--root",str(root),"driver"]

def core_driver(root):
    """Whether the Core starts this Profile's Driver: it looks at its catalog and its own default Profile."""
    from . import cli, service
    from .views import goal_roots
    core=service.running(cli.CATALOG)
    default=((core.get("env") or {}).get("CHIEF_HOME") or cli.STATE/"default") if core else cli.ROOT
    if root.resolve() not in {Path(p).resolve() for p in (*goal_roots(cli.CATALOG),default)}:return {"state":"needs_driver","root":str(root)}
    return {"state":"core" if core else "waiting_for_core"}

def start_driver(s,h):
    if driver_locked(s):return {"state":"already_running"}
    p=s.profile()
    if engine(s.root)=="superagent":
        if p["mode"]=="stopped" or p["health"]!="superagent":raise Conflict("start the SuperAgent engine before starting its driver")
        return core_driver(s.root)
    elif (p["mode"]=="stopped" or not p["binding"]) and not start_intent(s.root):
        raise Conflict("activate a Chief before starting driver")
    return h.call("run","--json","--bg","--no-parent","--outlive-parent","--no-notify",
                  "--name","chief-loop-"+p["id"][:16],"--cwd",str(s.root),
                  "--",*driver_command(s.root),timeout=20)

def takeover(s, generation, reason):
    native_only(s)
    from .handoff import clear_start
    with (s.root/"lifecycle.lock").open("a") as f:
        try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise Conflict("Chief start or takeover already running")
        result=s.takeover(generation,reason)
        clear_start(s.root)
        return result


def start(s,h,terminal,profile,cwd,automatic,replace,pi_ref=None):
    """Explicit user start; discover a previously launched controller before launching another."""
    native_only(s)
    if pi_ref and not terminal:
        raise Conflict("--pi-ref requires an explicit Chief --terminal")
    with (s.root/"lifecycle.lock").open("a") as f:
        try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise Conflict("Chief start already running")
        p=s.profile()
        if p["transfer_id"]:raise Conflict("exported source cannot start")
        if not p["binding"] and s.row("SELECT 1 FROM binding_history WHERE member_id=? AND reason='operator takeover' LIMIT 1", (p["id"],)) and s.takeover_pending():
            raise Conflict("reconcile unknown external actions before starting a replacement")
        if profile and terminal:raise Conflict("choose --terminal or --profile")
        if not terminal:
            if p["binding"]:
                try:h.checked(p["binding"]);terminal=p["binding"]["address"]
                except (HCError,Conflict):pass
            if not terminal:
                rows=h.call("ls","--json")["terminals"];matches=[]
                for row in rows:
                    addr=row.get("address","")
                    if "/" in addr or row.get("state")!="live":continue
                    t=h.read(addr);labels=t.get("labels") or {}
                    if labels.get("chief.profile")==p["id"] and labels.get("chief.member")==p["id"] and labels.get("chief.role")=="controller":
                        try: candidate=h.identify(addr,t)
                        except (HCError,Conflict):candidate=None
                        if candidate is None or not s.takeover_retired(candidate):matches.append(addr)
                if len(matches)>1:raise Conflict("multiple controller terminals; select explicitly")
                if matches:terminal=matches[0]
        if not terminal:
            if not profile:raise Conflict("provide an existing --terminal or configured --profile")
            default_work=s.root/"workspace"
            if profile.startswith("runtime:"):
                from .runtime_catalog import select
                plan=select(s.root,profile.split(":",1)[1])
                argv=plan["argv"]
                if profile=="runtime:chief" and plan["kind"]=="codex" and plan["source"] in ("native","magpie","direct"):
                    # Codex must write the Task database within its workspace from startup.
                    default_work=s.root
            else:
                argv=s.launch_profile(profile)
            work=Path(cwd or default_work).expanduser().resolve()
            work.mkdir(parents=True,exist_ok=True,mode=0o700)
            r=h.call("run","--json","--bg","--no-parent","--outlive-parent","--name","chief-ctl-"+p["id"][:16],
                     "--cwd",str(work),"--label","chief.profile="+p["id"],"--label","chief.role=controller",
                     "--label","chief.member="+p["id"],"--",*argv,timeout=30)
            terminal=r["address"]
        # A not-yet-ready native provider remains visible in hc. A later start
        # resolves the same tagged terminal; never force sends or double launch.
        deadline=time.monotonic()+15
        while True:
            try:t=h.read(terminal);b=h.identify(terminal,t);break
            except (Conflict,HCError):
                if time.monotonic()>=deadline:
                    return {"state":"waiting_for_native_readiness","address":terminal,"next":"inspect hc terminal; retry start"}
                time.sleep(.5)
        if "/" in b["address"] or b["app"] not in ("claude-code","codex","pi"):raise Conflict("Chief must be a local native runtime")
        m={"member_id":p["id"],"role":"controller","todo_id":None}
        if identity.owner_conflict(t.get("labels") or {},p["id"],m):raise Conflict("controller has different ownership")
        if p["binding"] and p["binding"]!=b and p["mode"]=="auto":
            # An automatic replacement requires the existing verified logical mapping.
            identity.reconcile(s,h)
            p=s.profile()
        if p["binding"] and p["binding"]["address"]==b["address"]:
            from .bridge import same_identity
            if same_identity(p["binding"],b):b=p["binding"]
        if pi_ref:
            from .pi_session import live
            if b["app"]!="pi":
                raise Conflict("--pi-ref requires a local Pi Chief")
            pin,_=live(t,Path(pi_ref).expanduser().resolve())
            if b.get("pi_ref") and any(b.get(k)!=v for k,v in pin.items()):
                raise Conflict("Pi Chief reference changed; select a new terminal and explicitly replace the binding")
            b={**b,**pin}
        if b.get("pi_ref"):
            h.checked(b)
        r=s.activate(b,automatic,replace,(t.get("foreground") or {}).get("cwd") or t.get("cwd") or "")
        identity.tag(h,s,m,b,t)
        identity.reconcile(s,h)
        # Explicit start is the wake source, so a newly selected Chief loads
        # the installed skill even when no external event has yet occurred.
        if automatic:s.event("product-start:"+uuid.uuid4().hex,None,"chief.started",{"generation":r["generation"]})
        driver=start_driver(s,h)
        return {"state":"started","chief":s.profile(),"driver":driver}

def service_spec(s,platform,out):
    """Render host-specific Driver supervision config. Does not enable a service."""
    path=Path(out).expanduser().resolve()
    if path.exists():raise Conflict("service specification already exists")
    args=[sys.executable,"-m","chief_time","--root",str(s.root),"driver"]
    if platform=="linux":
        def q(v):return '"'+v.replace("\\","\\\\").replace('"','\\"').replace("%","%%")+'"'
        body="[Unit]\nDescription=Chief Time driver\n\n[Service]\nType=simple\nExecStart="+" ".join(q(v) for v in args)+"\nRestart=on-failure\nRestartSec=5\n\n[Install]\nWantedBy=default.target\n"
        data=body.encode()
    elif platform=="macos":
        data=plistlib.dumps({"Label":"local.chief-time."+s.profile()["id"],"ProgramArguments":args,
                             "RunAtLoad":True,"KeepAlive":{"SuccessfulExit":False},"ThrottleInterval":5})
    else:raise Conflict("unsupported service platform")
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("xb") as f:f.write(data)
    return {"path":str(path),"enabled":False,"scope":"driver only; native controller recovery remains hc-owned"}
