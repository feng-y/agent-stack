"""Thin bridge to the installed hc CLI. No terminal/runtime implementation."""
import hashlib
import base64
import re
import json
import os
from pathlib import Path
import subprocess
import sys
import shutil

from .store import Conflict, encode

ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
# Codes herdr-tools approve throws only before its first key. Its CLI also reports any
# unexpected crash as "unavailable", so that code proves nothing about the keys.
PRE_KEY_REFUSALS = frozenset({"invalid","changed","not_agent","unresolved","ambiguous","unsupported","not_ready","limit"})


class HCError(RuntimeError):
    def __init__(self, message, kind=None):
        super().__init__(message)
        self.kind=kind


def same_identity(expected,actual):
    # Alma's verified native session label may arrive after a live process
    # was adopted. It may refine an unknown identity, never replace a known one.
    stable=("address","core","created_ms","pid","foreground_pid","app")
    return all(expected.get(k)==actual.get(k) for k in stable) and (
        expected.get("session") is None or expected.get("session")==actual.get("session"))


def terminal_ended(h,binding):
    """Whether this very terminal is over. Not being able to ask is no evidence of that."""
    try:
        t=h.read(binding["address"])
    except HCError as e:
        return e.kind=="not_found"
    return t.get("state")=="finished"


class HC:
    def __init__(self, executable=None):
        self.executable=executable or os.environ.get("CHIEF_HC") or shutil.which("hc") or str(Path.home()/".local/bin/hc")

    def call(self,*args,timeout=20,anonymous=False):
        try:
            env={k:v for k,v in os.environ.items() if k!="HC_TERMINAL_ID"} if anonymous else None
            p=subprocess.run([self.executable,*args],capture_output=True,text=True,timeout=timeout,env=env)
        except (OSError,subprocess.TimeoutExpired) as e:
            raise HCError(str(e)) from e
        if p.returncode:
            try:
                err=json.loads(p.stderr)["error"]
                raise HCError(err.get("message","hc failed"),err.get("kind"))
            except (ValueError,KeyError,TypeError):
                raise HCError((p.stderr or p.stdout or "hc failed")[-500:])
        try:
            return json.loads(p.stdout)
        except ValueError as e:
            raise HCError("hc returned non-JSON; outcome unconfirmed") from e

    def core(self,address):
        if "/" not in address:
            return self.call("server","status")["core"]["id"]
        name=address.split("/",1)[0]
        machines=self.call("machine","ls")["machines"]
        for m in machines:
            if m["name"]==name and m.get("state")=="connected":
                return m["id"]
        raise HCError("target machine is not connected")

    def exec_text(self,argv,machine=None,timeout=30):
        args=["exec","--json","--timeout",str(timeout)]
        if machine:args+=["--on",machine]
        r=self.call(*args,"--",*argv,timeout=timeout+5)
        if r.get("code")!=0 or r.get("truncated") or r.get("timed_out"):
            raise HCError("remote helper failed or returned incomplete data","helper_unavailable")
        try:return base64.b64decode(r["stdout"]).decode("utf-8")
        except (KeyError,ValueError,UnicodeError) as e:raise HCError("invalid helper output","helper_unavailable") from e

    def session_directory(self,machine=None):
        # The installed hc-session is the resolver. The adapter does not
        # reproduce its registry/title heuristics.
        if machine:
            try:raw=self.exec_text(["sh","-c",'PATH="$HOME/.local/bin:$PATH"; export PATH; exec hc-session list'],machine)
            except HCError:
                fallback=Path(__file__).resolve().parent/"tools/hc-session"
                if not fallback.is_file():raise
                raw=self.exec_text(["sh","-c",'PATH="$HOME/.local/bin:$PATH"; export PATH; exec python3 -B -c "$1" list',"chief-session",fallback.read_text()],machine)
        else:
            tool=os.environ.get("CHIEF_HC_SESSION") or shutil.which("hc-session") or str(Path.home()/".local/bin/hc-session")
            argv=[tool]
            if not Path(tool).is_file():
                fallback=Path(__file__).resolve().parent/"tools/hc-session"
                if fallback.is_file():argv=[sys.executable,"-B",str(fallback)]
            env=dict(os.environ)
            env["PATH"]=str(Path(self.executable).parent)+os.pathsep+env.get("PATH","")
            try:r=subprocess.run([*argv,"list"],capture_output=True,text=True,env=env,timeout=30)
            except (OSError,subprocess.TimeoutExpired) as e:raise HCError("hc-session unavailable","helper_unavailable") from e
            if r.returncode:raise HCError("hc-session list failed","helper_unavailable")
            raw=r.stdout
        rows={}
        for line in raw.splitlines():
            parts=line.split("\t",4)
            if len(parts)!=5:continue
            address,app,sid,cwd,_=parts
            if "/" in address or app not in ("claude-code","codex"):continue
            if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",sid,re.I):continue
            address=(machine+"/"+address) if machine else address
            rows[address]={"app":app,"native_session":("claude" if app=="claude-code" else "codex")+":id:"+sid,"cwd":cwd}
        return rows

    def herdr_read(self,*args):
        """Read-only shared native observations; never dispatch through this route."""
        if not args or args[0] not in ("list","inspect","history","search","resources","glance","status","commands","picture","queue","card","interaction-receipt","status-event"):
            raise HCError("unsupported Herdr read operation","invalid")
        env=dict(os.environ,HERDR_HC=self.executable)
        executable=os.environ.get("CHIEF_HERDR_TOOLS") or shutil.which("herdr-tools") or str(Path.home()/".local/bin/herdr-tools")
        try:
            p=subprocess.run([executable,*args],capture_output=True,text=True,timeout=100,env=env)
            value=json.loads(p.stdout)
            if value["protocol"]!=1:raise ValueError("protocol")
            if not value["ok"]:
                err=value["error"]
                raise HCError(err["message"],err["code"])
            if p.returncode or not isinstance(value["result"],dict):raise ValueError("result")
            return value["result"]
        except (OSError,ValueError,TypeError,KeyError,subprocess.TimeoutExpired) as e:
            raise HCError("Herdr observation unavailable; install herdr-tools on the HC host","helper_unavailable") from e

    def herdr_respond(self,address,binding,request,decision,answers=None):
        """One native approval, or with answers one native question answer, through herdr-tools. Returns (receipt, None),
        or (None, code) for a structured local refusal that sent no key. Anything else raises: the outcome is unknown."""
        env=dict(os.environ,HERDR_HC=self.executable)
        executable=os.environ.get("CHIEF_HERDR_TOOLS") or shutil.which("herdr-tools") or str(Path.home()/".local/bin/herdr-tools")
        verb,choice=("approve","--decision="+decision) if answers is None else ("answer","--answers="+answers)
        try:
            p=subprocess.run([executable,verb,address,"--binding="+binding,"--request="+request,choice],
                             capture_output=True,text=True,timeout=120,env=env)
            value=json.loads(p.stdout)
            if value["protocol"]!=1:raise ValueError("protocol")
        except (OSError,ValueError,TypeError,KeyError,subprocess.TimeoutExpired) as e:
            raise HCError("herdr-tools "+verb+" returned no receipt","unconfirmed") from e
        if value["ok"] and p.returncode==0 and isinstance(value.get("result"),dict):
            return value["result"],None
        code=(value.get("error") or {}).get("code")
        if not value["ok"] and p.returncode==1 and "/" not in address and code in PRE_KEY_REFUSALS:
            return None,code
        raise HCError("herdr-tools "+verb+" outcome unknown","unconfirmed")

    def locations(self):
        local=self.call("server","status")["core"]["id"]
        machines=self.call("machine","ls")["machines"]
        return {None:local,**{m["name"]:m["id"] for m in machines if m.get("state")=="connected"}}

    def read(self,address):
        if address.startswith("detached:"):raise Conflict("Worker must be associated on this installation")
        return self.call("get",address)

    def screen(self,address,lines=60,limit=12000,timeout=8):
        """Read the visible terminal screen, never its input path."""
        if address.startswith("detached:"):raise Conflict("Worker must be associated on this installation")
        r=self.call("read","--json","--lines",str(lines),address,timeout=timeout)
        if not isinstance(r,dict):raise HCError("hc read returned non-object")
        text=ANSI.sub("",str(r.get("text") or ""))
        return {"text":text[:limit],"complete":bool(r.get("complete")) and len(text)<=limit,
                "truncated":not bool(r.get("complete")) or len(text)>limit}

    def identify(self,address,terminal=None):
        t=terminal or self.read(address)
        status=t.get("status") or {}
        fg=t.get("foreground") or {}
        if t.get("state")!="live" or not status.get("app") or not t.get("reported"):
            raise Conflict("target is not a live reporting agent")
        canonical=t["address"]
        if "/" in address and "/" not in canonical:
            canonical=address.split("/",1)[0]+"/"+canonical
        labels=t.get("labels") or {}
        session=labels.get("alma.session") if fg.get("pid") and labels.get("alma.session.fg")==str(fg["pid"]) else None
        return {"address":canonical,"core":self.core(canonical),"created_ms":t["created_ms"],
                "pid":t.get("pid"),"foreground_pid":fg.get("pid"),"app":status["app"],"session":session}

    def checked(self,binding):
        t=self.read(binding["address"])
        if not same_identity(binding,self.identify(binding["address"],t)):
            raise Conflict("terminal identity changed; reconcile the logical member before dispatch")
        if binding.get("pi_ref"):
            from .pi_session import checked
            checked(binding,t)
        return t

    def observe(self,binding):
        try:
            t=self.read(binding["address"])
            if t.get("state")=="finished":
                return {"status":"finished","turn":t.get("turn"),"exit_code":t.get("exit_code")}
            if not same_identity(binding,self.identify(binding["address"],t)):
                return {"status":"identity_changed"}
            if binding.get("pi_ref"):
                from .pi_session import checked
                checked(binding,t)
            return {"status":(t.get("status") or {}).get("state"),"turn":t.get("turn"),
                    "status_ms":t.get("status_ms")}
        except Conflict:
            return {"status":"identity_changed"}
        except HCError as e:
            if e.kind=="not_found":
                return {"status":"missing"}
            raise

    def send(self,binding,message,*,ready_only=True,anonymous=False):
        t=self.checked(binding)
        status=(t.get("status") or {}).get("state")
        if ready_only and status not in ("idle","done"):
            raise HCError("target not ready","not_ready_before_call")
        args=["send","--json"]
        if status=="idle":
            args+=["--if","idle"]
        # hc 0.1.23 has no --if done. Never --force or send to a known busy
        # target. The message itself is inert until its durable claim succeeds.
        if anonymous:
            return self.call(*args,binding["address"],message,timeout=8,anonymous=True)
        return self.call(*args,binding["address"],message,timeout=80)

    def discover(self,project=None):
        result=[]
        for row in self.call("ls","--json")["terminals"]:
            if row.get("state")!="live" or not row.get("status"):continue
            try:
                t=self.read(row["address"])
                b=self.identify(row["address"],t)
            except (HCError,Conflict):
                continue
            cwd=(t.get("foreground") or {}).get("cwd") or t.get("cwd") or ""
            if project and not (cwd==project or cwd.startswith(project.rstrip("/")+"/")):continue
            labels=t.get("labels") or {}
            result.append({"binding":b,"worktree":cwd,"launch_cwd":t.get("cwd"),"name":t.get("name"),
                           "title":t.get("title"),"status":(t.get("status") or {}).get("state"),
                           "profile":labels.get("chief.profile"),"role":labels.get("chief.role"),
                           "todo":labels.get("chief.todo")})
        return result

    def launch(self,todo_id,action_id,cwd,argv,machine=None,profile_id=None):
        tag=hashlib.sha256(action_id.encode()).hexdigest()[:18]
        args=["run","--json","--bg","--no-parent","--outlive-parent",
              "--name","chief-w-"+tag,"--label","chief.action="+action_id,
              "--label","chief.todo="+todo_id,"--cwd",cwd]
        if profile_id:
            args+=["--label","chief.profile="+profile_id,"--label","chief.role=worker"]
        if machine:
            args+=["--on",machine]
        return self.call(*args,"--",*argv,timeout=80)


def action_key(todo_id,revision,kind,target,intent):
    # Ordinary progress revisions do not create a new external intent.
    # A deliberate repetition needs a new, evidence-grounded intent_ref.
    return hashlib.sha256(encode([todo_id,kind,target,intent]).encode()).hexdigest()[:40]
