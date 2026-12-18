"""Native transcript parser used identically on the owner host and across hc exec."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from datetime import datetime

UUID=re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",re.I)
MARKER=re.compile(r"\[(chief-msg|chief-wake):([0-9a-f]{32,40})\]")
READ_BYTES=8*1024*1024

def key(*parts):
    return hashlib.sha256(json.dumps(parts,ensure_ascii=False,sort_keys=True).encode()).hexdigest()

def text_of(content):
    if isinstance(content,str):return content
    if not isinstance(content,list):return ""
    return "\n".join(c.get("text","") for c in content if isinstance(c,dict) and c.get("type") in ("text","input_text","output_text"))


def ts(value):
    try:return datetime.fromisoformat(value.replace("Z","+00:00")).timestamp()
    except (ValueError,AttributeError,TypeError):return None


def parse_record(d,fmt):
    """Only genuine final native assistant records; never tool/think/API blobs."""
    created=ts(d.get("timestamp"))
    if created is None:return None
    if fmt=="claude":
        if d.get("isSidechain") or d.get("isMeta"):return None
        typ=d.get("type");m=d.get("message") or {};sid=d.get("sessionId");rid=d.get("uuid")
        if not sid or not rid:return None
        content=m.get("content")
        if typ=="user" and m.get("role")=="user":
            if isinstance(content,list) and any(c.get("type")=="tool_result" for c in content if isinstance(c,dict)):return None
            body=text_of(content)
            origin=d.get("origin") or {}
            if d.get("promptSource")=="system" or (isinstance(origin,dict) and origin.get("kind") not in (None,"human")):
                return {"kind":"boundary","body":"","native_id":rid,"session_id":sid,"created":created,"cwd":d.get("cwd")}
            if not body or body.startswith(("<local-command","<system-reminder","<task-notification","<command-","<agent-message","[Request interrupted")):return None
            return {"kind":"input","body":body,"native_id":rid,"session_id":sid,"created":created,"cwd":d.get("cwd")}
        if typ=="assistant" and m.get("role")=="assistant" and m.get("stop_reason") in ("end_turn","stop_sequence"):
            body=text_of(content)
            if body and not (isinstance(content,list) and any(c.get("type")=="tool_use" for c in content if isinstance(c,dict))):
                return {"kind":"native_reply","body":body,"native_id":rid,"session_id":sid,"created":created,"cwd":d.get("cwd")}
    elif fmt=="codex":
        p=d.get("payload") or {}
        if d.get("type")=="response_item" and p.get("type")=="message" and p.get("role")=="user":
            body=text_of(p.get("content"))
            if body and not body.startswith(("<environment_context","<user_instructions","<permissions","<skills_instructions","<codex_internal_context")):
                return {"kind":"input","body":body,"native_id":p.get("id") or key(body,created),"created":created}
        if d.get("type")=="event_msg" and p.get("type")=="task_complete" and p.get("turn_id") and isinstance(p.get("last_agent_message"),str) and p["last_agent_message"]:
            return {"kind":"native_reply","body":p["last_agent_message"],"native_id":p["turn_id"],"created":created}
    return None


def roots():
    return (Path(os.environ.get("CLAUDE_CONFIG_DIR",str(Path.home()/".claude")))/"projects",
            Path(os.environ.get("CODEX_HOME",str(Path.home()/".codex")))/"sessions")


def format_for(binding):
    return {"claude-code":"claude","codex":"codex"}.get(binding.get("app"))


def session_id(path,fmt):
    if fmt=="claude":return path.stem if UUID.fullmatch(path.stem) else None
    m=re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$",path.name,re.I)
    return m.group(1) if m else None


def exact_paths(fmt,sid):
    if not UUID.fullmatch(sid):return []
    c,x=roots()
    return list(c.glob("*/"+sid+".jsonl")) if fmt=="claude" else list(x.glob("*/*/*/rollout-*-"+sid+".jsonl"))


def tail_records(path,fmt,start=None):
    """Bounded complete-line reader; offset advances only for complete lines."""
    size=path.stat().st_size
    with path.open("rb") as f:
        if start is None:
            start=max(0,size-READ_BYTES)
            f.seek(start)
            if start:f.readline()
        else:f.seek(start)
        records=[]
        while f.tell()<size:
            pos=f.tell()
            raw=f.readline()
            if not raw.endswith(b"\n"):
                f.seek(pos);break
            try:
                d=json.loads(raw)
                r=parse_record(d,fmt) if isinstance(d,dict) else None
            except (ValueError,TypeError,AttributeError):continue
            if r:records.append(r)
        return records,f.tell()


def candidates(fmt,cwd,joined):
    c,x=roots()
    if not cwd:return []
    if fmt=="claude":
        # Native project directory encoding; no cross-project history search.
        directory=c/re.sub(r"[^A-Za-z0-9]","-",cwd)
        paths=list(directory.glob("*.jsonl"))
    else:
        paths=[]
        for p in x.glob("*/*/*/rollout-*.jsonl"):
            try:
                if p.stat().st_mtime<joined-2:continue
                with p.open("rb") as f:d=json.loads(f.readline())
                if d.get("type")=="session_meta" and (d.get("payload") or {}).get("cwd")==cwd:paths.append(p)
            except (OSError,ValueError):continue
    return [p for p in paths if p.stat().st_mtime>=joined-2]


def exact(fmt,sid):
    paths=exact_paths(fmt,sid)
    return str(paths[0]) if len(paths)==1 else None


def scan(fmt,cwd,joined,allowed):
    hits=[]
    for path in candidates(fmt,cwd,joined):
        sid=session_id(path,fmt)
        if not sid:continue
        records,_=tail_records(path,fmt)
        inputs=[r for r in records if r["kind"]=="input" and r["created"]>=joined-2 and
                any(a+":"+b in allowed for a,b in MARKER.findall(r["body"]))]
        if inputs:hits.append({"session_id":sid,"path":str(path),"inputs":inputs})
    return hits


def scene_record(d,fmt):
    """Execution facts of one native record for a headless session: model, effort and tool steps, never text."""
    created=ts(d.get("timestamp"))
    if created is None:return None
    r={"created":created}
    p=d.get("payload") or {};m=d.get("message") or {}
    if fmt=="claude" and not d.get("isSidechain"):
        if d.get("type")=="assistant" and m.get("model"):r["model"]=m["model"]
        for c in m.get("content") if isinstance(m.get("content"),list) else []:
            if isinstance(c,dict) and c.get("type")=="tool_use":r.setdefault("calls",[]).append([c.get("id"),c.get("name")])
            if isinstance(c,dict) and c.get("type")=="tool_result":r.setdefault("results",[]).append(c.get("tool_use_id"))
    elif fmt=="codex":
        if d.get("type")=="turn_context":r.update({k:p[k] for k in ("model","effort") if p.get(k)})
        if d.get("type")=="response_item" and p.get("type") in ("function_call","custom_tool_call"):r["calls"]=[[p.get("call_id"),p.get("name")]]
        if d.get("type")=="response_item" and p.get("type") in ("function_call_output","custom_tool_call_output"):r["results"]=[p.get("call_id")]
    return r


def read_exact(fmt,sid,cursor=None,inode=None,parse=parse_record):
    value=exact(fmt,sid)
    if value is None:return None
    path=Path(value)
    start=cursor if cursor is not None else 0
    budget=400000;result=[];used=0;gap=None
    with path.open("rb") as f:
        # Bind offsets to the opened file, not a possibly replaced path.
        st=os.fstat(f.fileno());current=str(st.st_dev)+":"+str(st.st_ino)
        if cursor is not None and (inode!=current or cursor>st.st_size):
            return {"path":value,"inode":current,"cursor":cursor,"records":[],"reset":True,
                    "gap":{"reason":"source_replaced_or_truncated","offset":cursor}}
        # Each pass is bounded by source bytes and encoded transport bytes.
        f.seek(start)
        while f.tell()<min(st.st_size,start+READ_BYTES):
            pos=f.tell();raw=f.readline(READ_BYTES+1)
            if len(raw)>READ_BYTES:
                gap={"reason":"oversized_record","offset":pos};f.seek(pos);break
            if not raw.endswith(b"\n"):f.seek(pos);break
            try:
                obj=json.loads(raw)
            except (ValueError,UnicodeError):
                gap={"reason":"invalid_record","offset":pos};f.seek(pos);break
            try:
                r=parse(obj,fmt) if isinstance(obj,dict) else None
            except (ValueError,TypeError,AttributeError):
                gap={"reason":"invalid_record","offset":pos};f.seek(pos);break
            if not r:continue
            size=len(json.dumps(r,ensure_ascii=False).encode())
            if used+size>budget:
                if not result:gap={"reason":"oversized_record","offset":pos}
                f.seek(pos);break
            used+=size;result.append(r)
        end=f.tell()
    return {"path":value,"inode":current,"cursor":end,"records":result,"reset":cursor is None,"gap":gap}


def survey_records(fmt,sid):
    """Bounded first instruction plus recent native messages; no tools/reasoning."""
    value=exact(fmt,sid)
    if value is None:return None
    path=Path(value);size=path.stat().st_size
    initial=[]
    with path.open("rb") as f:
        # Only a bounded beginning is inspected. Never assert this is the
        # original goal if the native transcript is truncated or resumed.
        head=f.read(min(size,1024*1024))
    for raw in head.splitlines():
        try:r=parse_record(json.loads(raw),fmt)
        except (ValueError,TypeError,AttributeError):continue
        if r and r["kind"]=="input" and r.get("session_id") in (None,sid):
            initial=[r];break
    recent,_=tail_records(path,fmt)
    recent=[r for r in recent if r["kind"] in ("input","native_reply") and r.get("session_id") in (None,sid)]
    chosen=initial+[r for r in recent if r["kind"]=="input"][-4:]+[r for r in recent if r["kind"]=="native_reply"][-3:]
    result=[];seen=set()
    for r in sorted(chosen,key=lambda x:x["created"]):
        if r["native_id"] in seen:continue
        seen.add(r["native_id"])
        body=r["body"];cap=3000
        result.append({"kind":r["kind"],"native_id":r["native_id"],"created":r["created"],
                       "body":body if len(body)<=cap else body[:1000]+"\n[...bounded excerpt...]\n"+body[-1800:],
                       "truncated":len(body)>cap})
    return {"path":str(path),"records":result,"bounded":True}


def main():
    request=json.loads(sys.argv[1])
    mode=request["op"];fmt=request["format"]
    if fmt not in ("claude","codex"):raise ValueError("unsupported native format")
    if mode=="exact":result=exact(fmt,request["session_id"])
    elif mode=="scan":result=scan(fmt,request["cwd"],request["joined"],set(request["allowed"]))
    elif mode=="read":result=read_exact(fmt,request["session_id"],request.get("cursor"),request.get("inode"))
    elif mode=="survey":result=survey_records(fmt,request["session_id"])
    else:raise ValueError("unknown transcript operation")
    print(json.dumps(result,ensure_ascii=False))


if __name__=="__main__":main()
