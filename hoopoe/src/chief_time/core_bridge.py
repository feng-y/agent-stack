"""Use the installed TypeScript Core from the existing authenticated Web listener."""
import json
import os
import subprocess

MAX_RESPONSE = 4 * 1024 * 1024 + 8192

NATIVE_MUTATIONS = {
    "native-runtime-queue": ("native-runtime-queue", ("profile","action","epoch","turn","revision","text")),
    "native-runtime": ("native-runtime-select", ("profile","runtime","model","epoch","expectModel")),
    "native-runtime-message": ("native-runtime-submit", ("profile","epoch","turn","text")),
    "native-runtime-answer": ("native-runtime-answer", ("profile","request","kind","answers")),
    "native-runtime-interrupt": ("native-runtime-interrupt", ("profile","epoch","turn")),
}
MUTATIONS = {"message","decision","task-start","task-create","channel-link","magpie-connect","runtime-default","pipeline-default","bot-save",
             *(op for op, _ in NATIVE_MUTATIONS.values())}


def run(*argv, body=None):
    command = os.environ.get("HOOPOE_CORE_HELPER", "hoopoe-core")
    try:
        result = subprocess.run([command, *argv], input=json.dumps({} if body is None else body, ensure_ascii=False).encode(),
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=16, check=True)
        if len(result.stdout) > MAX_RESPONSE:
            raise ValueError
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def route(handler, method, parts, query):
    from .web_api import ApiError
    if query:
        raise ApiError(400, "invalid", "peer routes do not take query parameters")
    if parts == ["machines"] and method == "GET":
        peers = run("list")
        if not isinstance(peers, list):
            raise ApiError(503, "unavailable", "local hoopoe-core is not available")
        return handler.reply(200, [{"key": "local", "label": "本机", "local": True}, *peers])
    if len(parts) < 3 or not parts[1]:
        raise ApiError(404, "not_found", "no such peer route")
    key = parts[1]
    tail = parts[2:]
    op, args = "", {}
    if method == "GET" and tail in (["status"], ["goals"], ["channels"], ["runtimes"], ["runtime-choices"], ["task-options"]):
        op = tail[0]
    elif method == "POST" and tail == ["channels"]:
        op,args="channel-link",handler.body({"name":str,"repo":str,"worktreeRoot":str},
                                          optional={"expectRepo":str,"expectWorktreeRoot":str})
    elif method == "POST" and tail == ["pipeline-default"]:
        op,args="pipeline-default",handler.body({"template":str,"expect":str})
    elif tail == ["bot-settings"] or (len(tail) == 3 and tail[0] == "channels" and tail[2] == "bot-settings"):
        args = {"channel": tail[1] if len(tail) == 3 else ""}
        if method == "GET":
            op = "bot-settings"
        elif method == "POST":
            op = "bot-save"
            args.update(handler.body({"field":str,"text":str,"expect":str}))
    elif method == "POST" and tail == ["magpie"]:
        op,args="magpie-connect",handler.body({})
    elif method=="POST" and tail==["magpie-config"]:
        body=handler.body({"action":str,"port":int,"expect":int})
        # The existing Core peer CLI carries string-valued arguments.
        op,args="magpie-connect",{k:str(v) for k,v in body.items()}
    elif method=="POST" and tail==["runtime-default"]:
        op,args="runtime-default",handler.body({"role":str,"choice":str,"model":str,"expect":str})
    elif method=="POST" and tail==["tasks"]:
        op,args="task-create",handler.body({k:str for k in ("requestId","title","project","goal","acceptance","pipeline","scope","channel")})
        if not args["channel"]:
            del args["channel"]  # a Core without Channels still admits an unassigned Task
    elif len(tail) >= 3 and tail[0] == "goals" and tail[1]:
        args = {"goal": tail[1]}
        if method == "GET" and tail[2:] == ["state"]:
            op = "state"
        elif method == "GET" and len(tail) == 4 and tail[2] == "agents" and tail[3]:
            op, args = "agent", {**args, "agent": tail[3]}
        elif method == "GET" and len(tail) == 6 and tail[2] == "artifacts" and all(tail[3:]):
            op, args = "artifact", {**args, "artifact": tail[3], "version": tail[4], "profile": tail[5]}
        elif method == "POST" and tail[2:] == ["runtime-selection"]:
            op,args="runtime-select",{**args,**handler.body({"profile":str,"role":str,"choice":str,"model":str,"expect":str})}
        elif method == "GET" and tail[2:] == ["native-runtime"]:
            op = "native-runtime-state"
        elif method == "POST" and len(tail) == 3 and tail[2] in NATIVE_MUTATIONS:
            op, fields = NATIVE_MUTATIONS[tail[2]]
            args.update(handler.body(dict.fromkeys(fields, str)))
        elif method=="POST" and tail[2:]==["start-chief"]:
            op,args="task-start",{**args,**handler.body({"profile":str})}
        elif method == "POST" and tail[2:] == ["decisions"]:
            body = handler.body({"profile": str, "todoId": str, "decisionId": str, "expectedRevision": int, "answer": str})
            op, args = "decision", {**args, **body, "expectedRevision": str(body["expectedRevision"])}
        elif method == "POST" and tail[2:] == ["messages"]:
            from .web_api import MESSAGE_OPTIONS
            op, args = "message", {**args, **handler.body({"profile": str, "messageId": str, "body": str},
                                                          optional={**MESSAGE_OPTIONS,"recipient":str})}
    if not op:
        raise ApiError(404, "not_found", "no such peer route")
    if key == "local":
        from .core_peer import local_call
        reply = local_call(handler.server.catalog, op, args)
    else:
        reply = run("call", key, op, body=args)
    if not isinstance(reply, dict) or reply.get("status") not in (200, 400, 403, 404, 409, 502, 503):
        reply = {"status": 502 if op in MUTATIONS else 503, "error": "no Core receipt"}
    status = reply["status"]
    if status == 200 and "data" in reply:
        return handler.reply(200, reply["data"])
    if status == 200:
        status = 502 if op in MUTATIONS else 503
    code = {400: "invalid", 403: "forbidden", 404: "not_found", 409: "conflict", 502: "unknown", 503: "unavailable"}[status]
    raise ApiError(status, code, reply.get("error") or "peer request failed")
