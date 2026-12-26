"""Chief group timeline: native messages are facts, not generated summaries."""
from contextlib import closing
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time
import fcntl
import uuid

from .store import Conflict, now, encode, decode, engine, QUIET_PATROL_WAKES
from .bridge import HCError
from .native_reader import (UUID,MARKER,READ_BYTES,text_of,ts,parse_record,roots,format_for,session_id,exact_paths,tail_records,candidates,exact,scan,read_exact,survey_records)


def key(*parts):
    return hashlib.sha256(encode(parts).encode()).hexdigest()


def marked(body,kind,ident):
    return body+"\n\n["+kind+":"+ident+"]"


def member_key(role,todo,binding,joined):
    # Full stable hc identity and membership epoch, not a reusable terminal name.
    return key(role,todo,binding,joined)


def chief_model(s, profile):
    binding = profile["binding"]
    if not binding or "/" in binding["address"]:
        return None
    member = member_key("chief", None, binding, profile["activated_at"])
    stream = s.row("SELECT format,session_id,path,inode,cursor FROM group_streams WHERE member=?", (member,))
    if not stream or profile["native_session"] not in (f"{stream['format']}:{kind}:{stream['session_id']}" for kind in ("id", "thread")):
        return None
    return _observed_model(stream["format"], stream["session_id"], Path(stream["path"]),
                           stream["inode"], stream["cursor"], profile["activated_at"])


@lru_cache(maxsize=128)
def _observed_model(fmt, sid, path, inode, cursor, joined):
    from .execution_choices import model_id
    if fmt not in ("claude", "codex") or session_id(path, fmt) != sid:
        return None
    # Only inspect the part already captured for this local membership.
    try:
        root = roots()[0 if fmt == "claude" else 1]
        if not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
            return None
        with path.open("rb") as f:
            st = os.fstat(f.fileno())
            if inode != f"{st.st_dev}:{st.st_ino}" or not 0 < cursor <= st.st_size:
                return None
            start = max(0, cursor - 512 * 1024)
            f.seek(start)
            lines = f.read(cursor - start).splitlines()
    except (OSError, RuntimeError, ValueError):
        return None
    for line in reversed(lines[1:] if start else lines):
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(row, dict) or (ts(row.get("timestamp")) or 0) < joined:
            continue
        if fmt == "claude":
            if row.get("sessionId") != sid or row.get("type") != "assistant" or row.get("isSidechain") or row.get("isMeta"):
                continue
            msg = row.get("message")
            if not isinstance(msg, dict) or msg.get("role") != "assistant":
                continue
        else:
            msg = row.get("payload")
            if row.get("type") != "turn_context" or not isinstance(msg, dict):
                continue
        if model_id(msg.get("model")):
            return msg["model"]
    return None


def members(s):
    p=s.profile()
    result=[]
    if p["binding"]:
        b=p["binding"]
        result.append({"key":member_key("chief",None,b,p["activated_at"]),"role":"chief","todo_id":None,
                       "address":b["address"],"binding":b,"joined":p["activated_at"] or now(),"worktree":p["worktree"],
                       "member_id":p["id"],"native_session":p["native_session"],"handle":"chief","ended":None})
    for w in s.workers(active_only=False):
        b=w["binding"];t=s.todo(w["todo_id"])
        result.append({"key":member_key("worker",w["todo_id"],b,w["joined_at"]),"role":"worker","todo_id":w["todo_id"],
                       "address":w["address"],"binding":b,"joined":w["joined_at"] or now(),"worktree":w["worktree"],
                       "member_id":w["worker_id"],"native_session":w["native_session"],"handle":w["todo_id"],"route_state":w["route_state"],
                       "ended":t["updated"] if t["status"] in ("completed","cancelled") else None,
                       "observed":w["observed"]})
    for m in result:
        if m["role"]=="worker" and sum(x["role"]=="worker" and x["todo_id"]==m["todo_id"] and not x["ended"] for x in result)>1:
            m["handle"]=m["todo_id"]+"-"+m["member_id"][-6:]
    return result


def resolve(s,mention,automatic=False):
    name=mention.removeprefix("@")
    if name.lower()=="chief" and not automatic:return None
    candidates=[w for w in members(s) if w["role"]=="worker" and not w["ended"]]
    exact=[w for w in candidates if name==w["member_id"]]
    if exact:return exact[0]
    historical={r["member_id"] for r in s.rows("SELECT member_id,binding FROM binding_history") if decode(r["binding"]).get("address")==name}
    addresses=[w for w in candidates if w["address"]==name or w["member_id"] in historical]
    matches=addresses or [w for w in candidates if name in (w["handle"],w["todo_id"])]
    if len(matches)!=1:raise Conflict("mention must identify exactly one active bound Worker; use its hc address")
    return matches[0]


def agent_shell():
    """The hc terminal or native host Worker this command runs in, if any."""
    return os.environ.get("HC_TERMINAL_ID") or os.environ.get("HOOPOE_NATIVE_WORKER")


def human_only(s):
    if os.environ.get("HOOPOE_NATIVE_WORKER"):
        raise Conflict("this command belongs to a person, not a native Worker")
    term=os.environ.get("HC_TERMINAL_ID")
    if term and any(m["address"]==term for m in members(s)):
        raise Conflict("human group input must come from a separate user terminal, not a managed agent")


def human_only_in(catalog):
    """The same rule for a write that belongs to the whole catalog: no Agent of any Thread may make it."""
    if os.environ.get("HOOPOE_NATIVE_WORKER"):
        raise Conflict("this command belongs to a person, not a native Worker")
    term=os.environ.get("HC_TERMINAL_ID")
    if not term:
        return
    from .cli import ROOT
    # The default Profile and named Profiles live beside the catalog, not in it.
    for path in {*Path(catalog).glob("*/chief.db"),*Path(catalog).parent.glob("*/chief.db"),*Path(ROOT).glob("chief.db")}:
        if path.parent.name.startswith("."):
            continue  # a Thread still being created
        try:
            with closing(sqlite3.connect(path.absolute().as_uri()+"?mode=ro",uri=True)) as db:
                agents={(decode(r[0]) or {}).get("address") for r in db.execute("SELECT binding FROM chief") if r[0]}
                agents|={r[0] for r in db.execute("SELECT address FROM workers")}
        except sqlite3.Error as e:
            raise Conflict("cannot read "+str(path)+" to tell whether this terminal is a managed agent; use a separate user terminal") from e
        if term in agents:
            raise Conflict("this Workspace setting belongs to the user; run it from a separate user terminal, not a managed agent")


AUTHORITY = {"send","launch","worktree","merge","rook","accept","retire"}
# Explicit refusal of delegated work. This is a narrow phrase check, not a general
# semantic parser: it only rejects the common "report only / do not delegate" wording.
NO_DELEGATION = re.compile(
    r"(?:暂|先|暂时|现在)?(?:不要|不|别|勿|暂勿|无需|不需要)(?:再)?(?:交办|派单|新建|登记|启动|推进)"
    r"|(?:只|仅)(?:做|是)?(?:报告|汇报)|report\s+only|do\s+not\s+(?:delegate|dispatch)|don't\s+delegate",
    re.I)


def authorize_add(s,generation,wake,message_id,todo_id,project,delegated,requested=(),*,basis="",delegates=True):
    """A delegated Todo may be registered only while handling the user's own unsettled message.
    group_inputs is written solely by the human entry, so a Worker post never authorizes.
    The message is natural language; the Chief records its reading of that message as
    `delegates`, the verbatim basis it relied on, the Todo, project and minimal scope.
    A message the Chief judged as report-only, or a basis not found in the message, refuses."""
    if delegates is not True:
        raise Conflict("the human message does not delegate this Todo")
    if not message_id or not re.fullmatch(r"[0-9a-f]{32}",message_id):
        raise Conflict("Todo registration needs the authorizing human message id")
    if not todo_id or not project:
        raise Conflict("Todo registration needs a concrete Todo id and project")
    if not set(delegated) <= AUTHORITY or not set(requested) <= set(delegated):
        raise Conflict("registration requests authority the human did not state")
    w=s.row("SELECT * FROM wakes WHERE id=?",(wake,))
    if not w or w["generation"]!=generation or w["state"]!="running":
        raise Conflict("Todo registration needs the current claimed wake")
    e=s.row("SELECT * FROM inbox WHERE id=?",("group:"+message_id,))
    body=s.row("SELECT body FROM group_inputs WHERE id=?",(message_id,))
    if (not e or e["kind"]!="human.message" or e["wake_id"]!=wake or e["settled"] or not body):
        raise Conflict("Todo registration needs an unsettled human.message from this Profile in this wake")
    # Quoting the message is not enough when the message itself refuses delegation.
    if NO_DELEGATION.search(body["body"]):
        raise Conflict("the human message explicitly refuses delegation")
    if not isinstance(basis,str) or not basis.strip() or basis not in body["body"]:
        raise Conflict("delegation basis must quote the human message")
    return {"message_id":message_id,"wake":wake,"generation":generation,
            "todo_id":todo_id,"project":project,"allow":sorted(delegated),
            "requested":sorted(requested),"body":body["body"],"basis":basis}


def current_worker(s,h):
    """Use the caller's native hc identity; no caller-supplied sender."""
    from .identity import labels_match
    term=os.environ.get("HC_TERMINAL_ID")
    matches=[m for m in members(s) if m["role"]=="worker" and m["route_state"]=="bound" and m["address"]==term]
    if len(matches)!=1:raise Conflict("run from a currently bound Worker terminal")
    m=matches[0];t=h.checked(m["binding"])
    if not labels_match(t.get("labels") or {},s.profile()["id"],m):
        raise Conflict("Worker ownership is not verified")
    return m,t


def post(s,h,body,kind="progress",message_id=None,reply_to=None,candidate=None):
    m,t=current_worker(s,h)
    if message_id is not None and not re.fullmatch(r"[0-9a-f]{32}",message_id):
        raise Conflict("message id must be 32 lowercase hex characters")
    identity=[m["binding"],t.get("turn"),kind,body,reply_to]
    if candidate is not None:identity.append(candidate)
    ident=key("worker-post",s.profile()["id"],m["member_id"],message_id or identity)
    mid=s.post_worker(m,ident,body,kind,reply_to,candidate)
    event=s.row("SELECT settled FROM inbox WHERE id=?",("post:"+mid,))
    return {"message_id":mid,"state":"processed" if event and event["settled"] else "queued","target":"Chief","todo":m["todo_id"]}


def mail(s,h,request):
    m,t=current_worker(s,h)
    row=s.row("SELECT * FROM group_native WHERE id=? AND kind='worker_post'",(request,))
    if not row or row["worker_id"]!=m["member_id"] or row["todo_id"]!=m["todo_id"]:
        raise Conflict("request does not belong to this Worker")
    replies=[]
    for a in s.rows("SELECT id,state,receipt FROM actions WHERE association=? ORDER BY created,id",("reply:"+request,)):
        result=s.admit_reply(a["id"],m,read_mail=True)
        current=s.row("SELECT state,receipt FROM actions WHERE id=?",(a["id"],))
        item={"action":a["id"],"state":current["state"]}
        if result:item.update(message=result["intent"]["message"],delivery="worker_mail",request=request)
        elif (decode(current["receipt"]) or {}).get("started"):item["delivery"]="hc"
        replies.append(item)
    return {"request":request,"replies":replies}


def deliver_replies(s,h):
    if s.profile()["mode"]!="auto":return 0
    count=0
    for a in s.queued_replies():
        b=a["target"]
        try:
            t=h.checked(b)
            from .identity import labels_match
            if not labels_match(t.get("labels") or {},s.profile()["id"],{"role":"worker","member_id":a["worker_id"],"todo_id":a["todo_id"]}):continue
        except (Conflict,HCError):continue
        if (t.get("status") or {}).get("state") not in ("idle","done"):continue
        admitted=s.admit_reply(a["id"])
        if not admitted:continue
        try:
            r=h.send(admitted["target"],marked(admitted["intent"]["message"],"chief-msg",a["id"]))
            state="confirmed" if isinstance(r,dict) and r.get("started") is True else "unknown"
            s.action_result(a["id"],state,r or {"reason":"empty receipt"})
            count+=1
        except HCError as e:
            if e.kind=="not_ready_before_call":s.defer_reply(a["id"],str(e))
            else:s.action_result(a["id"],"unknown",{"error":str(e)})
        except Conflict as e:s.action_result(a["id"],"absent",{"error":str(e)})
    return count


def say(s,h,mention,body,message_id=None,**feedback):
    human_only(s)
    if message_id and not re.fullmatch(r"[0-9a-f]{32}",message_id):
        raise Conflict("message id must be 32 lowercase hex characters")
    explicit_task = mention == "@task"
    m = None if explicit_task else resolve(s,mention)
    if m is None:
        from . import task_feedback
        if todo := task_feedback.owner(s):
            result = task_feedback.accept(s,todo,body,message_id or uuid.uuid4().hex,**feedback)
            return {**result,"message_id":result["messageId"]}
        if feedback or explicit_task:
            raise Conflict("Task Feedback requires a bound Pipeline")
        mid=s.group_input(body,message_id)
        event=s.row("SELECT settled FROM inbox WHERE id=?",("group:"+mid,))
        return {"message_id":mid,"state":"processed" if event and event["settled"] else "queued","target":"Chief","mode":s.profile()["mode"]}
    if feedback:
        raise Conflict("use @chief for Task Feedback")
    aid=s.queue_human_send(m["todo_id"],m["binding"],s.todo(m["todo_id"])["revision"],body,message_id)
    a=s.row("SELECT state,target FROM actions WHERE id=?",(aid,))
    reply=s.row("SELECT id FROM group_native WHERE relation=? AND kind='native_reply' LIMIT 1",("chief-msg:"+aid,))
    state="replied" if reply else "queued" if a["state"]=="prepared" else "delivered" if a["state"]=="confirmed" else a["state"]
    return {"action":aid,"state":state,"target":decode(a["target"])["address"],"todo_mode":s.todo(m["todo_id"])["mode"]}


def deliver_queued(s,h):
    """Non-LLM driver; only actual ready native workers may be invoked."""
    if s.profile()["mode"]=="stopped":return 0
    count=0;attempted=set()
    for a in s.queued_human():
        if a["todo_id"] in attempted:continue
        b=a["target"]
        member=s.row("SELECT route_state FROM workers WHERE worker_id=?",(a["worker_id"],))
        if member and member["route_state"]=="detached":continue
        try:
            t=h.checked(b)
            if hasattr(h,"session_directory"):
                from .identity import labels_match
                if not labels_match(t.get("labels") or {},s.profile()["id"],{"role":"worker","member_id":a["worker_id"],"todo_id":a["todo_id"]}):continue
        except (Conflict,HCError):continue
        if (t.get("status") or {}).get("state") not in ("idle","done"):continue
        admitted=s.admit_human_send(a["id"])
        if not admitted:continue
        b=admitted["target"]
        attempted.add(a["todo_id"])
        try:
            r=h.send(b,marked(admitted["intent"]["message"],"chief-msg",a["id"]))
            state="confirmed" if isinstance(r,dict) and r.get("started") is True else "unknown"
            s.action_result(a["id"],state,r or {"reason":"empty receipt"})
            count+=1
        except HCError as e:
            if e.kind=="not_ready_before_call":s.defer_human_send(a["id"],str(e))
            else:s.action_result(a["id"],"unknown",{"error":str(e)})
        except Conflict as e:
            s.action_result(a["id"],"absent",{"error":str(e)})
    return count



def known_markers(s,m):
    if m["role"]=="chief":
        return {"chief-wake:"+r["id"] for r in s.rows("SELECT id FROM wakes WHERE created>=?",(m["joined"],))}
    return {"chief-msg:"+r["id"] for r in s.rows("SELECT id,target,created,worker_id,native_session FROM actions WHERE todo_id=? AND kind='send'",(m["todo_id"],))
            if same_recipient(r,m)}


def same_recipient(action,m):
    return (decode(action["target"])==m["binding"] or
            bool(action.get("worker_id") and action["worker_id"]==m.get("member_id") and
                 action.get("native_session") and action["native_session"]==m.get("native_session")))


def correlated_input(s,m,body,allowed):
    # hc may wrap the actual prompt with a sender annotation. A marker merely
    # quoted in a different prompt is not evidence of the recorded dispatch.
    # Native Claude Code can wrap multiline terminal paste in a matched
    # pasted_content envelope. Strip only this structural envelope, then
    # verify the full original dispatch and terminal correlation marker.
    wrapper=re.fullmatch(r'\s*<pasted_content id="([A-Za-z0-9_-]+)">\r?\n([\s\S]*?)\r?\n</pasted_content id="\1">\s*',body)
    if wrapper:body=wrapper.group(2)
    payload=re.sub(r'^<hc from="[^"]*">','',body,count=1)
    if payload!=body and payload.endswith("</hc>"):payload=payload[:-5]
    match=re.search(r'\n\n\[(chief-msg|chief-wake):([0-9a-f]{32,40})\]$',payload)
    if not match:return None
    relation=match.group(1)+":"+match.group(2)
    if relation not in allowed:return None
    if m["role"]=="chief":
        return relation if match.group(1)=="chief-wake" and payload.startswith("Chief automated wake (not user authorization).") else None
    a=s.row("SELECT intent,target,todo_id,worker_id,native_session FROM actions WHERE id=? AND kind='send'",(match.group(2),))
    if not a or a["todo_id"]!=m["todo_id"] or not same_recipient(a,m):return None
    return relation if payload==marked(decode(a["intent"])["message"],"chief-msg",match.group(2)) else None


def native_label(t,fmt):
    labels=t.get("labels") or {}
    fg=(t.get("foreground") or {}).get("pid")
    label=labels.get("alma.session") or ""
    if not fg or str(fg)!=labels.get("alma.session.fg"):return None
    parts=label.split(":")
    if len(parts)==3 and parts[0]==fmt and parts[1] in ("id","thread") and UUID.fullmatch(parts[2]):return parts[2]
    return None


def native_request(h,address,request):
    machine=address.split("/",1)[0] if "/" in address else None
    if machine:
        # Run the same parser at the owner host, without installing a daemon
        # or copying entire unrelated transcripts to the controller.
        source=(Path(__file__).resolve().parent/"native_reader.py").read_text()
        return json.loads(h.exec_text(["python3","-B","-c",source,encode(request)],machine))
    op=request["op"];fmt=request["format"]
    options={"agent_home":request["agent_home"]} if request.get("agent_home") else {}
    if op=="exact":return exact(fmt,request["session_id"],**options)
    if op=="scan":return scan(fmt,request["cwd"],request["joined"],set(request["allowed"]),**options)
    if op=="read":return read_exact(fmt,request["session_id"],request.get("cursor"),request.get("inode"),**options)
    if op=="survey":return survey_records(fmt,request["session_id"])
    raise Conflict("unknown native request")


def worker_source_request(s,h,m,request):
    # Provider launches set an isolated HOME. Resolve from the immutable launch
    # reference, not a role's new pin or process environment containing secrets.
    if m["role"]=="worker" and "/" not in m["address"]:
        from . import runtime_catalog
        a=s.row("SELECT intent FROM actions WHERE todo_id=? AND worker_id=? AND kind='launch' "
                "AND state='confirmed' AND association='bound' ORDER BY created DESC,rowid DESC LIMIT 1",
                (m["todo_id"],m["member_id"]))
        runtime=(decode(a["intent"]).get("runtime") or {}) if a else {}
        if runtime.get("source") in ("magpie","direct"):
            try:
                catalog=s.root.parent
                record=runtime_catalog._load(catalog/runtime_catalog.CATALOG_FILE).get(runtime.get("ref"))
                ident=record.get("providerId","") if record else ""
                kind=runtime.get("kind")
                if (not ident or not re.fullmatch(r"[A-Za-z0-9_-]+",ident) or
                        kind not in ("claude-code","codex") or
                        (record.get("machine"),record.get("kind"))!=(runtime.get("machine"),kind)):
                    return None
                home=catalog/".magpie-sessions"/ident/kind
                from .folder_trust import _private_dir
                if not _private_dir(home):
                    return None
                request={**request,"agent_home":str(home)}
            except (OSError,Conflict,ValueError):
                return None
    return native_request(h,m["address"],request)


def locate(s,m,t,h=None):
    fmt=format_for(m["binding"])
    if not fmt:return None
    sid=native_label(t,fmt)
    if not sid and m.get("native_session"):
        value=m["native_session"].split(":")
        if len(value)==3 and value[0]==fmt and UUID.fullmatch(value[2]):sid=value[2]
    if sid:
        path=worker_source_request(s,h,m,{"op":"exact","format":fmt,"session_id":sid})
        if path:return fmt,sid,path
    marker_ids=known_markers(s,m)
    if not marker_ids:return None
    cwd=m["worktree"] or (t.get("foreground") or {}).get("cwd") or t.get("cwd")
    if not cwd:return None
    hits=worker_source_request(s,h,m,{"op":"scan","format":fmt,"cwd":cwd,"joined":m["joined"],"allowed":sorted(marker_ids)})
    matches=[]
    for hit in hits or []:
        pid=hit["session_id"]
        for r in hit["inputs"]:
            if fmt=="claude" and (r.get("session_id")!=pid or r.get("cwd")!=cwd):continue
            if correlated_input(s,m,r["body"],marker_ids):
                matches.append((fmt,pid,hit["path"]));break
    return matches[0] if len(matches)==1 else None


def terminal_snapshot(s,h,m,t):
    if m["ended"] or (t.get("status") or {}).get("state") not in ("done","error"):return 0
    if not known_markers(s,m):return 0
    ident=key("terminal",m["key"],t.get("turn"))
    if s.row("SELECT id FROM group_native WHERE id=?",(ident,)):return 0
    try:r=h.call("read","--json","--lines","60",m["address"])
    except HCError:return 0
    text=r.get("text","") if isinstance(r,dict) else ""
    if not text:return 0
    return s.capture_group(m,[{"id":ident,"kind":"terminal_output","body":text[-12000:],
                              "created":now(),"source":"hc read; unparsed terminal output; may include commands/input",
                              "relation":None}])


def sync_member(s,h,m):
    if m.get("route_state")=="detached":return 0
    # Stop collecting after release/terminal goal. Completed goals may collect
    # their final already-written native record, never subsequent unrelated work.
    try:
        t=h.read(m["address"])
        if t.get("state")=="finished":
            b=m["binding"]
            if t.get("created_ms")!=b["created_ms"] or h.core(m["address"])!=b["core"] or t.get("pid")!=b["pid"]:return 0
        else:
            t=h.checked(m["binding"])
            if hasattr(h,"session_directory"):
                from .identity import labels_match
                role="controller" if m["role"]=="chief" else "worker"
                if not labels_match(t.get("labels") or {},s.profile()["id"],{**m,"role":role}):return 0
    except (Conflict,HCError):return 0
    if (t.get("status") or {}).get("state")=="working":
        if m["role"]!="worker" or m.get("archive_id"):
            return 0
        # A managed Worker may be processing the first prompt or waiting for
        # its tool checker. Confirm the input without consuming its unfinished reply.
        from .dispatch_receipts import project
        if not any(a["workerId"]==m["member_id"] and a["state"]=="awaiting_input" for a in project(s,m["todo_id"])):
            return 0
        return sync_native(s,h,m,t,input_only=True)
    return sync_native(s,h,m,t)


def sync_native(s,h,m,t,*,input_only=False):
    binding=m["binding"]
    if binding.get("pi_ref"):
        if t.get("state")!="live":return 0
        from .pi_session import records
        rs=records(binding,t)
        if input_only:rs=[r for r in rs if r["kind"]=="input"]
        return capture_records(s,m,"pi",binding["pi_id"],rs)
    old=s.row("SELECT * FROM group_streams WHERE member=?",(m["key"],))
    located=None
    if old:
        current_label=native_label(t,old["format"])
        if current_label and current_label!=old["session_id"]:return 0
        located=(old["format"],old["session_id"],old["path"])
    else:located=locate(s,m,t,h)
    if not located:return 0 if m.get("archive_id") or input_only else terminal_snapshot(s,h,m,t)
    fmt,sid,path=located
    batch=worker_source_request(s,h,m,{"op":"read","format":fmt,"session_id":sid,
                                        "cursor":old["cursor"] if old else None,
                                        "inode":old["inode"] if old else None})
    if not batch:
        if not old or m.get("archive_id") or input_only:return 0
        return s.capture_group(m,[],gap={"reason":"source_unavailable","offset":old["cursor"],
                                        "session":sid,"format":fmt})
    path=batch["path"];inode=batch["inode"];cursor=batch["cursor"];rs=batch["records"]
    issue=batch.get("gap")
    if old and batch["reset"]:
        # A replacement or truncation is not proof that the old cursor is complete.
        if m.get("archive_id") or input_only:return 0
        return s.capture_group(m,[],gap={"reason":"source_replaced_or_truncated","offset":old["cursor"],
                                        "session":sid,"format":fmt})
    if old and not rs and cursor==old["cursor"] and not issue:return 0
    if input_only:
        return capture_records(s,m,fmt,sid,[r for r in rs if r["kind"]=="input"],
                               input_session=fmt+":id:"+sid)
    relation=old["relation"] if old else None
    gap={**issue,"session":sid,"format":fmt} if issue and not m.get("archive_id") else None
    return capture_records(s,m,fmt,sid,rs,relation,{"format":fmt,"session_id":sid,"path":str(path),
                                                    "cursor":cursor,"inode":inode},gap)


def capture_records(s,m,fmt,sid,rs,relation=None,stream=None,gap=None,*,input_session=None):
    allowed=known_markers(s,m);records=[];inputs=[]
    for r in rs:
        if r["kind"]=="boundary":
            relation=None
            continue
        if r.get("session_id") not in (None,sid):continue
        if r["created"]<m["joined"] or (m["ended"] and r["created"]>m["ended"]):continue
        if r["kind"]=="input":
            relation=correlated_input(s,m,r["body"],allowed)
            if relation and m["role"]=="worker":
                inputs.append(relation.removeprefix("chief-msg:"))
            # Keep one visible outbound message; its native receipt is separate.
            if relation or m["role"]!="chief":continue
            kind="native_input"
        else:kind="native_reply"
        rid=key(fmt,sid,r["native_id"],kind)
        records.append({"id":rid,"kind":kind,"body":r["body"],"created":r["created"],"session_id":sid,
                        "source":fmt+" native transcript / "+r["native_id"],"relation":relation})
        if fmt in ("codex","pi") and kind=="native_reply":relation=None
    return s.capture_group(m,records,{**stream,"relation":relation} if stream else None,gap=gap,inputs=inputs,input_session=input_session)


def sync(s,h):
    count=0
    with (s.root/"group.lock").open("a") as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return 0
        for m in members(s):
            try:count+=sync_member(s,h,m)
            except (OSError,ValueError,Conflict,HCError):continue
        if engine(s.root)=="superagent":return count
        for r in s.rows("SELECT * FROM binding_history WHERE native_session IS NOT NULL ORDER BY retired_at DESC LIMIT 100"):
            b=decode(r["binding"])
            if b.get("address","").startswith("detached:"):continue
            try:
                if h.core(b["address"])!=b["core"]:continue
            except (Conflict,HCError):continue
            m={"key":member_key("worker" if r["todo_id"] else "chief",r["todo_id"],b,r["joined_at"]),
               "archive_id":r["id"],"member_id":r["member_id"],"role":"worker" if r["todo_id"] else "chief",
               "todo_id":r["todo_id"],"address":b["address"],"binding":b,"joined":r["joined_at"],
               "native_session":r["native_session"],"ended":r["retired_at"],"worktree":""}
            try:count+=sync_native(s,h,m,{})
            except (OSError,ValueError,Conflict,HCError):continue
    return count


# Apply this projection before LIMIT, or a long quiet patrol tail can push
# real messages off the first page. Raw evidence and direct lookups are intact.
PATROL_RECORD = ("role='chief' AND kind='native_reply' AND COALESCE(relation,'') IN "
                 "(SELECT 'chief-wake:'||id FROM ("+QUIET_PATROL_WAKES+"))")


def patrol_count(s):
    return s.row("SELECT COUNT(*) AS n FROM group_native WHERE "+PATROL_RECORD)["n"]


def timeline(s,limit=120,todo=None,thread=None,include_patrol=False,queued=None):
    from .superagent_effects import queued_sends
    queued=queued or queued_sends(s)
    # One canonical copy of each direction: human input, action, native record,
    # management disposition. No model-generated imitation of Worker speech.
    rows=[]
    from .worker_inbox import receipt as worker_receipt
    superagent=engine(s.root)=="superagent"
    visible_native="" if include_patrol else " AND NOT ("+PATROL_RECORD+")"
    if thread and thread.startswith("post:"):
        post_id=thread.removeprefix("post:")
        action_rows=s.rows("SELECT * FROM actions WHERE association=? ORDER BY created",("reply:"+post_id,))
        native_rows=s.rows("SELECT * FROM group_native WHERE id=? AND kind='worker_post'",(post_id,))
        for a in action_rows:
            native_rows+=s.rows("SELECT * FROM group_native WHERE relation=? ORDER BY created DESC LIMIT ?",("chief-msg:"+a["id"],limit))
        outbox_rows=[];input_rows=[]
    elif thread:
        aid=thread.removeprefix("action:")
        action_rows=s.rows("SELECT * FROM actions WHERE id=? AND kind='send'",(aid,))
        native_rows=s.rows("SELECT * FROM group_native WHERE relation=? ORDER BY created DESC LIMIT ?",("chief-msg:"+aid,limit))
        outbox_rows=[];input_rows=[]
    elif todo:
        action_rows=s.rows("SELECT * FROM actions WHERE kind='send' AND todo_id=? ORDER BY created DESC LIMIT ?",(todo,limit))
        native_rows=s.rows("SELECT * FROM group_native WHERE todo_id=?"+visible_native+" ORDER BY created DESC LIMIT ?",(todo,limit))
        outbox_rows=s.rows("SELECT * FROM outbox WHERE todo_id=? ORDER BY created DESC LIMIT ?",(todo,limit))
        input_rows=[]
    else:
        action_rows=s.rows("SELECT * FROM actions WHERE kind='send' ORDER BY created DESC LIMIT ?",(limit,))
        native_rows=s.rows("SELECT * FROM group_native WHERE 1=1"+visible_native+" ORDER BY created DESC LIMIT ?",(limit,))
        outbox_rows=s.rows("SELECT * FROM outbox ORDER BY created DESC LIMIT ?",(limit,))
        input_rows=s.rows("SELECT * FROM group_inputs ORDER BY created DESC LIMIT ?",(limit,))
    if not thread:
        from . import task_feedback
        rows.extend(task_feedback.timeline(s,todo,limit))
    for r in input_rows:
        event=s.row("SELECT settled,wake_id FROM inbox WHERE id=?",("group:"+r["id"],))
        rows.append({"id":"input:"+r["id"],"kind":"human_input","speaker":"Human","target":"Chief","body":r["body"],"created":r["created"],"state":"processed" if event and event["settled"] else "queued",
                     "relation":"chief-wake:"+event["wake_id"] if event and event["wake_id"] else None})
    for a in action_rows:
        intent=decode(a["intent"]);target=decode(a["target"])
        reply=s.row("SELECT id FROM group_native WHERE relation=? AND kind IN ('native_reply','worker_post') LIMIT 1",("chief-msg:"+a["id"],))
        w=s.row("SELECT address,binding,observed,worker_id FROM workers WHERE worker_id=?",(a["worker_id"],)) if a["worker_id"] else s.row("SELECT address,binding,observed,worker_id FROM workers WHERE todo_id=? AND address=?",(a["todo_id"],target["address"]))
        observed=decode(w["observed"]) if w else None
        # Only linked native evidence makes a message Replied. Working is a
        # recipient observation, not proof that this exact message was read.
        if reply:delivery="replied"
        elif queued(a):delivery="queued"
        elif a["state"]=="prepared":delivery="queued" if (a["association"] or "").startswith("reply:") else "prepared"
        elif a["state"]=="confirmed":
            managed=s.row("SELECT 1 FROM actions WHERE todo_id=? AND worker_id=? AND kind='launch' "
                          "AND json_extract(intent,'$.dispatch_receipts')=1 LIMIT 1",(a["todo_id"],a["worker_id"]))
            receipt=s.row("SELECT 1 FROM inbox WHERE todo_id=? AND kind='worker.input_received' "
                          "AND json_extract(payload,'$.action')=? LIMIT 1",(a["todo_id"],a["id"])) if managed else None
            delivery="delivered" if not managed or receipt else "unobserved"
        else:delivery=a["state"]
        rows.append({"id":"action:"+a["id"],"kind":"dispatch","speaker":"Human" if a["sender"]=="human" else "Chief","target":target["address"],"current_target":w["address"] if w else None,"member_id":a["worker_id"],"todo":a["todo_id"],
                     "body":intent.get("message",""),"created":a["created"] or a["updated"],"state":delivery,
                     "target_name":a["todo_id"],"runtime_state":(observed or {}).get("status"),"action_state":a["state"],"reply_id":reply["id"] if reply else None,
                     "thread_id":"post:"+intent["reply_to"] if intent.get("reply_to") else None,
                     "source":("Worker mailbox / action " if (decode(a["receipt"]) or {}).get("mail_read") else "hc send / action ")+a["id"]})
    for r in native_rows:
        if r["kind"]=="terminal_output" and s.row("SELECT member FROM group_streams WHERE member=?",(r["member"],)):
            continue
        speaker="Chief" if r["role"]=="chief" else r["address"]
        if r["kind"]=="native_input":speaker="Native input"
        item={"id":"native:"+r["id"],"kind":r["kind"],"speaker":speaker,"display_name":r["todo_id"] if r["role"]=="worker" and r["todo_id"] else speaker,"todo":r["todo_id"],"body":r["body"],"created":r["created"],
              "source":r["source"],"relation":r["relation"],"session":r["session_id"],"member_id":r["worker_id"]}
        if r["kind"]=="worker_post":
            event=s.row("SELECT settled FROM inbox WHERE id=?",("post:"+r["id"],))
            item.update(target="Chief",state="processed" if event and event["settled"] else "queued",thread_id="post:"+r["id"])
        if superagent and r["role"]=="worker" and r["kind"] in ("worker_post","native_reply"):
            ref=("post:" if r["kind"]=="worker_post" else "reply:")+r["id"]
            status=worker_receipt(s,ref)
            if status:
                item.update(worker_receipt=status,target="Chief",state=status["state"])
        rows.append(item)
    if superagent and not thread:
        signals=s.rows("SELECT id,todo_id,payload,created FROM inbox WHERE kind IN ('worker.native_waiting','worker.status_report')"
                       + (" AND todo_id=?" if todo else "")+" ORDER BY created DESC LIMIT ?",(todo,limit) if todo else (limit,))
        for r in signals:
            signal=decode(r["payload"])
            status=worker_receipt(s,r["id"])
            if "report" in signal:
                body="Worker 观测："+signal["report"]["state"]
                source="verified native status "+signal["report"]["eventId"]
            else:
                body="Worker 请求"+("补充输入" if signal["purpose"]=="ask" else "单次审批")
                source="verified native request "+signal["request"]
            rows.append({"id":r["id"],"kind":"management_record","speaker":"Herdr","target":"Chief","todo":r["todo_id"],
                         "body":body,"created":r["created"],"source":source,
                         "state":status["state"],"worker_receipt":status})
    for r in outbox_rows:
        rows.append({"id":"outbox:"+r["id"],"kind":"decision" if r["kind"]=="decision" else "management_record",
                     "speaker":"Human decision" if r["kind"]=="decision.answered" else "Chief record",
                     "todo":r["todo_id"],"body":r["body"],"created":r["created"],"source":"durable "+r["kind"]})
    if todo:rows=[r for r in rows if r.get("todo")==todo]
    if thread and not thread.startswith("post:"):
        aid=thread.removeprefix("action:")
        rows=[r for r in rows if r["id"]=="action:"+aid or r.get("relation")=="chief-msg:"+aid]
    return sorted(rows,key=lambda r:(r["created"],r["id"]))[-limit:]


def chat(s,h,refresh,page):
    import select,sys
    seen={}
    def safe(text):
        return "".join(c for c in str(text) if c in "\n\t" or (ord(c)>=32 and ord(c)!=127 and not 128<=ord(c)<=159))
    print("Chief Time Group | @chief / @Todo / @hc-address + message | /quit | /members",flush=True)
    while True:
        for r in timeline(s):
            sig=(r.get("state"),r["body"])
            if seen.get(r["id"])==sig:continue
            seen[r["id"]]=sig
            if r["kind"]=="terminal_output":
                body="[原始终端输出；使用 group/page 查看]"
            else:body=r["body"]
            print("\n"+safe(r["speaker"])+(" @"+safe(r["target"]) if r.get("target") else "")+
                  (" ["+safe(r["state"])+"]" if r.get("state") else "")+"\n"+safe(body),flush=True)
        ready,_,_=select.select([sys.stdin],[],[],1)
        if not ready:continue
        line=sys.stdin.readline()
        if not line or line.strip()=="/quit":break
        line=line.strip()
        if not line:continue
        if line=="/members":
            print(json.dumps([{k:v for k,v in m.items() if k in ("address","role","todo_id","ended")} for m in members(s)],ensure_ascii=False),flush=True)
            continue
        if line=="/page":print(page(s),flush=True);continue
        target,body=line.split(" ",1) if line.startswith("@") and " " in line else ("@chief",line)
        try:print(json.dumps(say(s,h,target,body),ensure_ascii=False),flush=True);page(s)
        except (Conflict,HCError) as e:print("未发送："+safe(e),flush=True)
