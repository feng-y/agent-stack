"""Logical Chief/Worker ownership; resolve physical endpoints through hc-session and herdr-tools.

This layer stores the membership contract, not a second native session registry.
hc-session's Claude registry match is exact. Its Codex title match alone is not;
a Codex session is exact only through herdr-tools open_file or pid_bound_label evidence.
A persistent member label can identify a replacement conversation; only exact
native session evidence identifies an unchanged conversation.
"""
import fcntl
from .store import Conflict, decode, encode, native_key, without_route
from .bridge import HCError, same_identity

canonical=native_key

def machine_of(address):
    return address.split("/",1)[0] if "/" in address else None


# herdr-tools also resolves codex_rollout_start (the only rollout in this cwd
# since the terminal started), but another Codex in that cwd may have written it.
CODEX_EXACT=("open_file","pid_bound_label")
IDENTITY_KEYS=("core","created_ms","pid","foreground_pid","app")


class Ambiguous(Conflict):
    """herdr-tools found disagreeing native session evidence for one terminal."""


def native_identity(binding,terminal,directory,h=None):
    row=directory.get(binding["address"]) or {}
    label=canonical(binding.get("session"))
    if label:
        fmt="claude" if binding["app"]=="claude-code" else "codex" if binding["app"]=="codex" else None
        if fmt and label.startswith(fmt+":"):return label
    if binding["app"]=="claude-code" and row.get("app")=="claude-code":
        cwd=row.get("cwd")
        if cwd in ((terminal.get("foreground") or {}).get("cwd"),terminal.get("cwd")):
            return canonical(row.get("native_session"))
    # A Codex title match is discovery information, not an authority proof.
    reader=getattr(h,"herdr_read",None)
    if binding["app"]!="codex" or not reader:return None
    try:data=reader("inspect",binding["address"],"--limit","1")
    except HCError:return None
    ident=data.get("identity") or {};native=data.get("native") or {}
    if any(ident.get(k)!=binding.get(k) for k in IDENTITY_KEYS):return None
    if native.get("state")=="ambiguous":raise Ambiguous("native session evidence is ambiguous at "+binding["address"])
    if native.get("state")!="resolved" or native.get("source") not in CODEX_EXACT:return None
    return canonical("codex:id:"+str(native.get("session")))


def logical_members(s):
    p=s.profile();ms=[]
    if p["binding"] and p["mode"]!="stopped":
        ms.append({"member_id":p["id"],"role":"controller","todo_id":None,"binding":p["binding"],
                   "native_session":canonical(p["native_session"]),"worktree":p["worktree"]})
    for w in s.workers():
        if w["route_state"]!="bound":continue
        ms.append({"member_id":w["worker_id"],"role":"worker","todo_id":w["todo_id"],"binding":w["binding"],
                   "native_session":canonical(w["native_session"]),"worktree":w["worktree"]})
    return ms


def labels_match(labels,profile,m):
    return (labels.get("chief.profile")==profile and labels.get("chief.role")==m["role"] and
            labels.get("chief.member")==m["member_id"] and
            (m["role"]=="controller" or labels.get("chief.todo")==m["todo_id"]))


def owner_conflict(labels,profile,m):
    return (labels.get("chief.profile") not in (None,"",profile) or
            labels.get("chief.member") not in (None,"",m["member_id"]) or
            labels.get("chief.role") not in (None,"",m["role"]) or
            (m["role"]=="worker" and labels.get("chief.todo") not in (None,"",m["todo_id"])))


def tag(h,s,m,b,t):
    labels=t.get("labels") or {}
    if labels_match(labels,s.profile()["id"],m):return
    if owner_conflict(labels,s.profile()["id"],m):raise Conflict("terminal belongs to a different logical member")
    args=["chief.profile="+s.profile()["id"],"chief.role="+m["role"],"chief.member="+m["member_id"]]
    if m["todo_id"]:args.append("chief.todo="+m["todo_id"])
    h.checked(b)
    h.call("label",b["address"],*args)


def reconcile(s,h):
    if not hasattr(h,"session_directory"):return []
    with (s.root/"identity.lock").open("a") as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return []
        if s.profile()["transfer_id"]:return []
        return recover_detached(s,h)+_reconcile(s,h)


def attach(s,h,member_id,address):
    w=s.row("SELECT * FROM workers WHERE worker_id=?",(member_id,))
    if not w or w["route_state"]!="detached":raise Conflict("attach requires a migrated detached Worker")
    if decode(w["binding"]).get("pi_ref"):raise Conflict("release and explicitly bind the local Pi Session again")
    t=h.read(address);b=h.identify(address,t)
    m={"member_id":member_id,"role":"worker","todo_id":w["todo_id"]}
    if owner_conflict(t.get("labels") or {},s.profile()["id"],m):
        raise Conflict("target has a different owner")
    if b["app"]!=decode(w["binding"])["app"]:
        raise Conflict("runtime changed; explicitly adopt a new Worker instead")
    p=s.profile()
    if p["binding"] and p["binding"]["address"]==b["address"]:raise Conflict("target is Chief")
    other=s.row("SELECT worker_id FROM workers WHERE address=?",(b["address"],))
    if other and other["worker_id"]!=member_id:raise Conflict("target already belongs to another Worker")
    try:d=h.session_directory(machine_of(b["address"]))
    except HCError:d={}
    sid=native_identity(b,t,d,h)
    cwd=(t.get("foreground") or {}).get("cwd") or t.get("cwd") or ""
    tag(h,s,m,b,t)
    if not s.rebind_worker(member_id,decode(w["binding"]),b,sid,"explicit migrated Worker attachment",cwd):
        raise Conflict("Worker changed during attachment")
    return {"member":member_id,"address":b["address"],"native_session":sid}


def _ambiguous(s,m,addresses):
    addresses=sorted(set(addresses))
    s.event("member-ambiguous:"+m["member_id"]+":"+":".join(addresses),
            m["todo_id"],"identity.ambiguous",{"member":m["member_id"],"candidates":addresses})


def recover_detached(s,h):
    if not hasattr(h,"locations"):return []
    ws=[w for w in s.workers() if w["route_state"]=="detached"]
    if not ws:return []
    try:locations=h.locations();listing=h.call("ls","--json")["terminals"]
    except (HCError,KeyError,TypeError):return []
    dirs={};events=[]
    for w in ws:
        if w["binding"].get("pi_ref"):continue
        old=w["binding"];orig=old.get("origin_core") or old["core"]
        hosts=[name for name,core in locations.items() if core==orig]
        if len(hosts)!=1:continue
        host=hosts[0]
        if host not in dirs:
            try:dirs[host]=h.session_directory(host)
            except HCError:dirs[host]={}
        m={"member_id":w["worker_id"],"role":"worker","todo_id":w["todo_id"]}
        candidates=[];ambiguous=[]
        for row in listing:
            addr=row.get("address","")
            if not addr or machine_of(addr)!=host or row.get("state")!="live":continue
            try:t=h.read(addr);b=h.identify(addr,t)
            except (HCError,Conflict):continue
            if b["app"]!=old["app"] or b["core"]!=orig:continue
            labels=t.get("labels") or {}
            if owner_conflict(labels,s.profile()["id"],m):continue
            cwd=(t.get("foreground") or {}).get("cwd") or t.get("cwd") or ""
            if w["worktree"] and cwd!=w["worktree"]:continue
            try:sid=native_identity(b,t,dirs[host],h)
            except Ambiguous:ambiguous.append(addr);continue
            if labels_match(labels,s.profile()["id"],m) or (sid and sid==w["native_session"]):
                candidates.append((b,t,sid,cwd))
        if ambiguous:_ambiguous(s,m,ambiguous+[c[0]["address"] for c in candidates])
        if ambiguous or len(candidates)!=1:continue
        b,t,sid,cwd=candidates[0]
        try:
            tag(h,s,m,b,t)
            if s.rebind_worker(w["worker_id"],old,b,sid,"verified originating core after profile move",cwd):
                events.append({"member":w["worker_id"],"address":b["address"],"reason":"profile move"})
        except (Conflict,HCError):continue
    return events


def _reconcile(s,h):
    ms=logical_members(s);profile=s.profile()["id"]
    if not ms:return []
    cache={};dirs={};events=[];listing=None

    def directory(machine):
        if machine not in dirs:
            try:dirs[machine]=h.session_directory(machine)
            except HCError:dirs[machine]={}
        return dirs[machine]

    def terminal(address):
        if address not in cache:
            try:cache[address]=(h.read(address),None)
            except HCError as e:cache[address]=(None,e)
        return cache[address]

    def live(t):
        return t and t.get("state")=="live" and (t.get("status") or {}).get("app") and t.get("reported")

    for m in ms:
        old=m["binding"]
        if old.get("pi_ref"):continue
        address=old["address"];machine=machine_of(address)
        t,error=terminal(address)
        # Disconnection is not proof of absence. Do not adopt on another host.
        if error and error.kind!="not_found":continue
        try:h.core(address)
        except HCError:continue
        d=directory(machine)
        actual=None
        if live(t):
            try:actual=h.identify(address,t)
            except (HCError,Conflict):pass
        try:actual_sid=native_identity(actual,t,d,h) if actual else None
        except Ambiguous:
            _ambiguous(s,m,[address]);continue
        old_ok=actual and same_identity(old,actual)
        # An exact resolver may reveal a new conversation in the same process.
        if old_ok and (not m["native_session"] or not actual_sid or actual_sid==m["native_session"]):
            try:tag(h,s,m,old,t)
            except (HCError,Conflict):
                s.event("member-owner:"+m["member_id"],m["todo_id"],"identity.conflict",{"member":m["member_id"],"address":address})
                continue
            if actual_sid:s.remember_native(m["member_id"],old,actual_sid)
            if m["role"]=="controller" and not m["worktree"]:
                with s.tx():
                    s.db.execute("UPDATE chief SET worktree=? WHERE slot=1 AND binding=?",
                                 ((t.get("foreground") or {}).get("cwd") or t.get("cwd") or "",encode(old)))
            continue
        if listing is None:
            try:listing=h.call("ls","--json")["terminals"]
            except (HCError,KeyError,TypeError):return events
        candidates=[];ambiguous=[]
        for row in listing:
            candidate=row.get("address")
            if not candidate or machine_of(candidate)!=machine or row.get("state")!="live":continue
            ct,ce=terminal(candidate)
            if ce or not live(ct):continue
            try:b=h.identify(candidate,ct)
            except (HCError,Conflict):continue
            if b["app"]!=old["app"]:continue
            labels=ct.get("labels") or {}
            if owner_conflict(labels,profile,m):continue
            cwd={(ct.get("foreground") or {}).get("cwd"),ct.get("cwd")}
            if m["worktree"] and m["worktree"] not in cwd:continue
            try:sid=native_identity(b,ct,d,h)
            except Ambiguous:ambiguous.append(candidate);continue
            exact=bool(sid and sid==m["native_session"])
            managed=labels_match(labels,profile,m)
            if exact or managed:
                candidates.append((b,ct,sid,"hc-session/native session match" if exact else "persistent chief.member label"))
        if ambiguous or len(candidates)!=1:
            if ambiguous or len(candidates)>1:_ambiguous(s,m,ambiguous+[c[0]["address"] for c in candidates])
            continue
        b,ct,sid,reason=candidates[0]
        # Never switch to another live agent based on directory/title alone.
        if b==old and sid==m["native_session"]:continue
        try:
            tag(h,s,m,b,ct)
            changed=(s.rebind_chief(old,b,sid,reason) if m["role"]=="controller" else
                     s.rebind_worker(m["member_id"],old,b,sid,reason))
        except (Conflict,HCError):continue
        if changed:events.append({"member":m["member_id"],"previous":address,"address":b["address"],
                                   "native_session":sid,"reason":reason})
    return events


def adopt_worker(s, h, todo_id, address, pi_ref=None):
    """User handoff of one existing native terminal. Keep labels as ownership fence."""
    from pathlib import Path
    import os
    from . import pi_session
    from .bridge import action_key
    # Separate Goal Profiles have separate SQLite writers. Serialize adoption
    # on this host across Profiles, then check the existing hc ownership label.
    state = Path(os.environ.get("XDG_STATE_HOME", str(Path.home()/".local/state"))) / "chief"
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (state/"adopt.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        b=h.identify(address)
        t=h.checked(b);labels=t.get("labels") or {}
        if b==s.profile()["binding"] or labels.get("chief.role")=="controller":
            raise Conflict("a Chief controller cannot be adopted as a Worker")
        if labels.get("chief.profile") not in (None,"",s.profile()["id"]):
            raise Conflict("worker belongs to another Chief profile")
        if pi_ref:
            path=Path(pi_ref).expanduser().resolve()
            if "/" in b["address"] or b["app"]!="pi":
                raise Conflict("a Pi reference can only bind a local Pi terminal")
            pin,_=pi_session.live(t,path)
            b.update(pin)
        if "retire" in s.todo(todo_id)["authority"] and not b.get("pi_ref"):
            raise Conflict("normal retirement requires bind --pi-ref for a local Pi Worker")
        previous=s.row("SELECT binding FROM workers WHERE todo_id=? AND address=?",(todo_id,b["address"]))
        if previous and without_route(decode(previous["binding"]))!=b:
            raise Conflict("release the previous Worker identity before binding a replacement")
        s.bind(todo_id,b,(t.get("foreground") or {}).get("cwd") or t.get("cwd") or "")
        member=s.row("SELECT worker_id FROM workers WHERE address=?",(b["address"],))["worker_id"]
        h.call("label",b["address"],"chief.profile="+s.profile()["id"],"chief.todo="+todo_id,
               "chief.role=worker","chief.member="+member)
        s.event("adopt:"+action_key(todo_id,0,"bind",b,{}),todo_id,"worker.adopted",{"address":b["address"]})
    reconcile(s,h)
    return b
