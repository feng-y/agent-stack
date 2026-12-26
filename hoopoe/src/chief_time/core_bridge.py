"""Use the installed TypeScript Core from the existing authenticated Web listener."""
import json
import os
import re
import subprocess

MAX_RESPONSE = 4 * 1024 * 1024 + 8192

NATIVE_MUTATIONS = {
    "native-runtime-queue": ("native-runtime-queue", ("profile","action","epoch","turn","revision","text")),
    "native-runtime": ("native-runtime-select", ("profile","runtime","model","epoch","expectModel")),
    "native-runtime-message": ("native-runtime-submit", ("profile","epoch","turn","text")),
    "native-runtime-answer": ("native-runtime-answer", ("profile","request","kind","answers")),
    "native-runtime-interrupt": ("native-runtime-interrupt", ("profile","epoch","turn")),
}
MUTATIONS = {"channel-unlink","provider-add","runtime-add","runtime-remove","message","decision","goal","task-start","task-create","channel-link","magpie-connect","runtime-default","pipeline-default","pipeline-template-write","bot-template-write","bot-save",
             *(op for op, _ in NATIVE_MUTATIONS.values())}


def run(*argv, body=None, timeout=16):
    command = os.environ.get("HOOPOE_CORE_HELPER", "hoopoe-core")
    try:
        result = subprocess.run([command, *argv], input=json.dumps({} if body is None else body, ensure_ascii=False).encode(),
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout, check=True)
        if len(result.stdout) > MAX_RESPONSE:
            raise ValueError
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


LONGEST = 160 * 1024  # characters of a Bot's role or memory a page may send; the Core says what is too long
ALIAS = r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}"
TARGET = r"(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,31}@)?" + ALIAS  # an alias, or user@host


def good_label(label):
    return bool(label.strip()) and len(label) <= 80 and not re.search(r"[\x00-\x1f\x7f]", label)


def local_only(handler):
    from urllib.parse import urlsplit
    from .web_api import ApiError
    # Enrollment uses the local application's SSH account. Do not offer
    # enrollment through a reverse-proxied or public Workbench session.
    origin = urlsplit(handler.headers.get("Origin", ""))
    if origin.hostname not in ("localhost", "127.0.0.1", "::1") or handler.client_address[0] not in ("127.0.0.1", "::1"):
        raise ApiError(403, "forbidden", "只能从本机工作台添加已配对的 SSH 工作区")


def find_core(catalog, alias, add):
    """Report the Core one SSH host runs; on add, pin the identity that same connection returned."""
    from .core_peer import identity
    from .web_api import ApiError
    if not re.fullmatch(TARGET, alias) or alias == "local":
        raise ApiError(400, "invalid", "请写 SSH 配置里的名字，或者 user@host")
    found, peers = run("probe", alias, *(["init"] if add else [])), run("list")
    if not isinstance(found, dict) or not isinstance(peers, list):
        raise ApiError(503, "unavailable", "本机的 hoopoe-core 没有响应，请重试")
    if found.get("state") != "found":
        return {"state": found.get("state")}
    try:
        here = identity(catalog)
    except (OSError, ValueError):
        here = None
    if found["node"] == here:
        return {"state": "local"}
    known = next((p for p in peers if p["node"] == found["node"]), None)
    if known:
        return {"state": "registered", "key": known["key"], "label": known["label"]}
    if not add:
        return {"state": "found"}
    key = alias.replace("@", ".")[:64]
    saved = run("add", key, alias, alias, found["node"], found["cli"])
    if not isinstance(saved, dict) or saved.get("key") != key:
        raise ApiError(502, "unknown", "未确认新增。先刷新工作区列表；若未出现，再重新检测")
    return {"state": "registered", "key": key, "label": alias}


def route(handler, method, parts, query):
    from .web_api import ApiError
    if query:
        raise ApiError(400, "invalid", "peer routes do not take query parameters")
    if parts == ["machines"] and method == "GET":
        peers = run("list")
        if not isinstance(peers, list):
            raise ApiError(503, "unavailable", "本机的 hoopoe-core 没有响应，请重试")
        return handler.reply(200, [{"key": "local", "label": "本机", "local": True}, *peers])
    if parts == ["machines", "ssh-hosts"] and method == "GET":
        hosts = run("ssh-hosts")
        if not isinstance(hosts, list):
            raise ApiError(503, "unavailable", "本机的 hoopoe-core 没有响应，请重试")
        return handler.reply(200, hosts)
    if parts in (["machines", "ssh-probe"], ["machines", "ssh-add"]) and method == "POST":
        local_only(handler)
        return handler.reply(200, find_core(handler.server.catalog, handler.body({"ssh": str})["ssh"], parts[1] == "ssh-add"))
    if parts == ["machines", "check-update"] and method == "POST":
        from . import web_update
        local_only(handler)
        handler.body({})
        return handler.reply(200, web_update.state(handler.server.catalog, refresh=True))
    if parts == ["machines", "update"]:
        from . import web_update
        if method == "GET":
            return handler.reply(200, web_update.state(handler.server.catalog))
        local_only(handler)
        body = handler.body({"key": str, "version": str})
        if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", body["version"]) or not re.fullmatch(ALIAS, body["key"]):
            raise ApiError(400, "invalid", "版本号格式是 v0.2.0")
        if body["key"] == "local":
            web_update.start(handler.server.catalog, body["version"])
            return handler.reply(200, {"started": True})
        done = run("update-peer", body["key"], body["version"], timeout=350)
        if not isinstance(done, dict):
            raise ApiError(502, "unknown", "没有收到结果。稍后看这里显示的版本")
        return handler.reply(200, done)
    if parts == ["machines", "reconnect"] and method == "POST":
        local_only(handler)
        key = handler.body({"key": str})["key"]
        if not re.fullmatch(ALIAS, key) or key == "local":
            raise ApiError(400, "invalid", "没有这个工作区")
        done = run("reconnect-peer", key, timeout=45)
        if not isinstance(done, dict):
            raise ApiError(502, "unknown", "没有收到结果。刷新后再看")
        return handler.reply(200, done)
    if parts in (["machines", "rename"], ["machines", "remove"]) and method == "POST":
        local_only(handler)
        body = handler.body({"key": str, "label": str} if parts[1] == "rename" else {"key": str})
        if not re.fullmatch(ALIAS, body["key"]) or not good_label(body.get("label", "-")):
            raise ApiError(400, "invalid", "名字最多 80 个字，只能一行")
        done = run(parts[1], *body.values())
        if not isinstance(done, dict) or done.get("key") != body["key"]:
            raise ApiError(502, "unknown", "没有确认改动。刷新后再看")
        return handler.reply(200, done)
    if parts == ["machines"] and method == "POST":
        local_only(handler)
        p = handler.body(dict.fromkeys(("key","label","ssh","node","cli"), str))
        if (p["key"] == "local" or not all(re.fullmatch(ALIAS,p[k])
                for k in ("key","ssh")) or not re.fullmatch(r"[0-9a-f]{32}",p["node"])
                or not re.fullmatch(r"/[a-zA-Z0-9_./-]+/hoopoe-core",p["cli"]) or len(p["cli"]) > 600
                or not good_label(p["label"])):
            raise ApiError(400, "invalid", "工作区名称、SSH 别名、Core ID 或安装路径格式不正确")
        saved = run("add", *(p[k] for k in ("key","label","ssh","node","cli")))
        if not isinstance(saved,dict) or saved.get("key") != p["key"]:
            raise ApiError(502, "unknown", "未确认新增。先刷新工作区列表；若未出现，再核对 SSH 和 Core ID")
        return handler.reply(201,saved)
    if len(parts) < 3 or not parts[1]:
        raise ApiError(404, "not_found", "no such peer route")
    key = parts[1]
    tail = parts[2:]
    if tail[0] == "apps":
        from . import apps
        path = "/".join(tail[1:])
        args = {"method": method, "path": path, "body": json.dumps(handler.json_object(apps.MAX), ensure_ascii=False) if method == "POST" else ""}
        reply = run("call", key, "app", body=args, timeout=apps.TURN + 10 if path.endswith("/chat") else 45)
        if not isinstance(reply, dict):
            reply = {"status": 502 if method == "POST" else 503, "error": "那台机器没有回应"}
        if reply.get("error") == "invalid arguments":  # a Core from before this request existed
            reply = {"status": 503, "error": "那台机器上的 Hoopoe 版本太旧，不能从这里看它的 Bots 和 Workflow。先在那台机器上更新"}
        return finish(handler, reply, method == "POST")
    op, args = "", {}
    if method == "GET" and tail in (["status"], ["goals"], ["channels"], ["runtimes"], ["discover"], ["runtime-choices"], ["task-options"], ["pipeline-templates"], ["bot-templates"]):
        op = tail[0]
    elif method == "POST" and tail == ["channels"]:
        op,args="channel-link",handler.body({"name":str,"repo":str,"worktreeRoot":str},
                                          optional={"expectRepo":str,"expectWorktreeRoot":str})
    elif method == "POST" and tail == ["channels","remove"]:
        op,args="channel-unlink",handler.body({"name":str,"repo":str})
    elif method == "POST" and tail == ["providers"]:
        op,args="provider-add",handler.body({"name":str,"url":str,"protocol":str,"token":str,"models":str}, optional={"action":str,"expect":str,"admin":str})
    elif method == "POST" and tail == ["runtimes"]:
        op,args="runtime-add",handler.body({"name":str,"kind":str,"executable":str,"args":str})
    elif method == "POST" and tail == ["runtimes","remove"]:
        op,args="runtime-remove",handler.body({"ref":str})
    elif method == "POST" and tail in (["pipeline-templates"],["bot-templates"]):
        body=handler.body({"action":str,"slug":str,"expect":int},optional={"definition":dict,"version":int},longest=LONGEST)
        op,args=tail[0].removesuffix("s")+"-write",{"payload":json.dumps(body,ensure_ascii=False)}
    elif method == "POST" and tail == ["pipeline-default"]:
        op,args="pipeline-default",handler.body({"template":str,"expect":str})
    elif tail == ["bot-settings"] or (len(tail) == 3 and tail[0] == "channels" and tail[2] == "bot-settings"):
        args = {"channel": tail[1] if len(tail) == 3 else ""}
        if method == "GET":
            op = "bot-settings"
        elif method == "POST":
            op = "bot-save"
            args.update(handler.body({"field":str,"text":str,"expect":str},longest=LONGEST))
    elif method == "POST" and tail == ["magpie"]:
        op,args="magpie-connect",handler.body({})
    elif method=="POST" and tail==["magpie-config"]:
        body=handler.body({"action":str,"port":int,"expect":int})
        # The existing Core peer CLI carries string-valued arguments.
        op,args="magpie-connect",{k:str(v) for k,v in body.items()}
    elif method=="POST" and tail==["runtime-default"]:
        op,args="runtime-default",handler.body({"role":str,"choice":str,"model":str,"expect":str})
    elif method=="POST" and tail==["tasks"]:
        op,args="task-create",handler.body({k:str for k in ("requestId","title","project","goal","acceptance","pipeline","scope","channel")},optional={"bot":str})
        if not args["channel"]:
            del args["channel"]  # a Core without Channels still admits an unassigned Task
    elif len(tail) >= 3 and tail[0] == "goals" and tail[1]:
        args = {"goal": tail[1]}
        if method == "GET" and len(tail) == 3 and tail[2] in ("state", "skills"):
            op = tail[2]
        elif method == "GET" and len(tail) == 4 and tail[2] == "agents" and tail[3]:
            op, args = "agent", {**args, "agent": tail[3]}
        elif method == "GET" and len(tail) == 6 and tail[2] == "artifacts" and all(tail[3:]):
            op, args = "artifact", {**args, "artifact": tail[3], "version": tail[4], "profile": tail[5]}
        elif method == "POST" and tail[2:] == ["runtime-selection"]:
            op,args="runtime-select",{**args,**handler.body({"profile":str,"role":str,"choice":str,"model":str,"expect":str},optional={"effort":str})}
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
        elif method == "POST" and tail[2:] == ["goal"]:
            body = handler.body({"profile": str, "todoId": str, "action": str, "revision": int, "seen": str})
            op, args = "goal", {**args, **body, "revision": str(body["revision"])}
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
        reply = {"status": 502 if op in MUTATIONS else 503, "error": "那台机器没有回应"}
    return finish(handler, reply, op in MUTATIONS)


def finish(handler, reply, wrote):
    from .web_api import ApiError
    status = reply["status"]
    if status == 200 and "data" in reply:
        return handler.reply(200, reply["data"])
    if status == 200:
        status = 502 if wrote else 503
    code = {400: "invalid", 403: "forbidden", 404: "not_found", 409: "conflict", 502: "unknown", 503: "unavailable"}[status]
    raise ApiError(status, code, reply.get("error") or "请求没有成功，请重试")
