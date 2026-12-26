"""Private stdio endpoint. The SSH identity is the local OS user, just like hoopoe-cli."""
import json
import os
import re
import sqlite3
import tempfile
import sys
import uuid
from contextlib import closing
from pathlib import Path

VERSION = "hoopoe-core.v1"
HEX = re.compile(r"[a-f0-9]{32}")
MAX = 512 * 1024  # a Workflow draft with its conversation, as JSON inside JSON
MAX_RESPONSE = 4 * 1024 * 1024


def identity(catalog, create=False):
    catalog = Path(catalog)
    path = catalog / ".core-peer-id"
    if create and not path.exists():
        catalog.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=catalog, mode="w", encoding="ascii") as temp:
            temp.write(uuid.uuid4().hex + "\n")
            temp.flush()
            os.fsync(temp.fileno())
            try:
                os.link(temp.name, path)
            except FileExistsError:
                pass
    value = path.read_text(encoding="ascii").strip()
    if not HEX.fullmatch(value):
        raise ValueError("invalid Core identity")
    return value


def execute(catalog, req):
    if not isinstance(req, dict) or not isinstance(req.get("id"), str) or not HEX.fullmatch(req["id"]):
        return {"v": VERSION, "status": 400, "error": "invalid request id"}
    reply = {"v": VERSION, "id": req["id"]}
    def fail(status, error):
        return {**reply, "status": status, "error": error}
    try:
        node = identity(catalog)
    except (OSError, ValueError):
        return fail(503, "peer is not initialized")
    reply["node"] = node
    if set(req) != {"v", "id", "node", "op", "args"} or req["v"] != VERSION or not isinstance(req["args"], dict):
        return fail(400, "invalid request")
    if req["node"] != node:
        return fail(409, "peer identity changed")
    return {**reply, **local_call(catalog, req["op"], req["args"])}


def local_call(catalog, op, args):
    """The owning Core's work; share it with the authenticated local Web path."""
    from . import __version__, group, web_api as web
    from .store import Conflict
    def fail(status, error):
        return {"status": status, "error": error}

    try:
        if op == "magpie-connect":
            from .execution_choices import connect_default_magpie, disconnect_magpie, edit_magpie
            if not args:
                data=connect_default_magpie(catalog)  # compatibility with older Web clients
            elif set(args)=={"action","port","expect"} and args["action"] in ("probe","save","remove"):
                try:
                    def port_value(value):
                        return int(value) if isinstance(value,str) and re.fullmatch(r"[0-9]{1,5}",value) else value
                    data=disconnect_magpie(catalog,expected_port=port_value(args["expect"])) if args["action"]=="remove" else edit_magpie(catalog,port=port_value(args["port"]),expected_port=port_value(args["expect"]),save=args["action"]=="save")
                except ValueError as e:
                    return fail(400,str(e))
            else:
                return fail(400,"invalid Magpie configuration request")
        elif op in ("status", "goals", "runtimes", "runtime-choices"):
            if args:
                return fail(400, "invalid arguments")
            if op == "runtimes":
                from .runtime_catalog import list_runtimes
                data=list_runtimes(catalog)
            elif op == "runtime-choices":
                from .execution_choices import discover
                data=discover(catalog)
            else:
                from .service import version
                data = {"version": version() or __version__} if op == "status" else web.list_threads(catalog)
        elif op=="runtime-default":
            from .execution_choices import ensure_choice
            from .runtime_catalog import DEFAULT_ROLES, set_default
            if set(args)!={"role","choice","model","expect"} or not all(isinstance(v,str) for v in args.values()):
                return fail(400,"invalid Runtime defaults request")
            if args["role"] not in DEFAULT_ROLES or (not args["choice"] and args["model"]):
                return fail(400,"invalid Runtime default role or model")
            ref=ensure_choice(catalog,args["choice"],args["model"]) if args["choice"] else ""
            data=set_default(catalog,args["role"],ref,args["expect"])
        elif op == "task-options":
            if args:
                return fail(400, "invalid arguments")
            from . import development_bot, pipeline, workspace_bots, workspace_pipelines
            try:
                bot = development_bot.task_context(catalog)[0]
            except (Conflict, OSError, UnicodeError):
                bot = None
            data = {
                "pipelines": list(pipeline.TEMPLATES.values()) + workspace_pipelines.choices(catalog),
                "defaultPipeline": pipeline.default_for(catalog),
                "developmentBot": development_bot.public(bot) if bot else None,
                "developmentBotVersions": workspace_bots.choices(catalog),
            }
        elif op in ("pipeline-templates", "pipeline-template-write", "bot-templates", "bot-template-write"):
            from . import workspace_bots, workspace_pipelines
            assets = workspace_pipelines if op.startswith("pipeline-") else workspace_bots
            if op.endswith("-templates"):
                if args:
                    return fail(400,"invalid arguments")
                data = {"templates": assets.rows(catalog)}
            else:
                if assets is workspace_pipelines:
                    from .group import human_only_in
                    human_only_in(catalog)
                try:
                    if set(args)!={"payload"} or not isinstance(args["payload"],str):
                        return fail(400,"invalid Workspace template request")
                    body = json.loads(args["payload"])
                    if assets is workspace_bots and isinstance(body,dict) and isinstance(body.get("definition"),dict):
                        why = workspace_bots.problem(body["definition"])
                        if why:
                            return fail(400,why)
                    data = assets.update(catalog,body)
                except ValueError as exc:
                    return fail(400,str(exc))
        elif op == "pipeline-default":
            from .pipeline import set_default
            if set(args)!={"template","expect"} or not all(isinstance(v,str) for v in args.values()):
                return fail(400,"invalid Pipeline default request")
            from .group import human_only_in
            human_only_in(catalog)
            data={"defaultPipeline":set_default(catalog,args["template"],args["expect"])}
        elif op in ("bot-settings", "bot-save"):
            from . import development_bot
            fields = {"channel"} if op == "bot-settings" else {"channel", "field", "text", "expect"}
            if set(args) != fields or not all(isinstance(v,str) for v in args.values()):
                return fail(400, "invalid Bot settings request")
            try:
                data = (development_bot.settings(catalog,args["channel"]) if op == "bot-settings"
                        else development_bot.save_setting(catalog,args["field"],args["channel"],args["text"],args["expect"]))
            except ValueError as e:
                return fail(400,str(e))
        elif op == "app":
            from . import apps
            if set(args) != {"method", "path", "body"} or not all(isinstance(v, str) for v in args.values()):
                return fail(400, "invalid App request")
            try:
                body = json.loads(args["body"] or "{}")
            except ValueError:
                body = None
            if not isinstance(body, dict):
                return fail(400, "invalid App request")
            try:
                answer = apps.call_running(catalog, args["method"], args["path"], body)
            except apps.Unavailable as e:
                return fail(503, str(e))
            if not answer:
                return fail(404, "no such route")
            status, value = answer
            if status != 200:
                return fail(status if status in (400, 404, 409, 503) else 502, value["error"])
            data = value
        elif op == "discover":
            if args:
                return fail(400, "invalid arguments")
            from .discovery import discover as found
            data = found(catalog)
        elif op == "channels":
            if args:
                return fail(400, "invalid arguments")
            from .channels import list_channels
            data=list_channels(catalog)
        elif op == "channel-unlink":
            from .channels import unlink
            if set(args) != {"name","repo"} or not all(isinstance(v,str) for v in args.values()):
                return fail(400,"invalid Channel request")
            data = unlink(catalog,args["name"],args["repo"])
        elif op == "provider-add":
            from .core_bridge import run
            from .handoff import catalog_lock
            from .runtime_catalog import defaults
            fields = {"name","url","protocol","token","models"}
            if not fields <= set(args) <= fields | {"action","expect","admin"} or not all(isinstance(v,str) for v in args.values()):
                return fail(400,"invalid Provider request")
            if args.get("admin") and (args.get("action")!="save" or args.get("expect")):
                return fail(400,"invalid Magpie request")
            if args.get("action","save") in ("save","delete") and not args.get("admin"):
                with catalog_lock(Path(catalog)):
                    if args.get("expect") and any(b.get("source")=="direct" and b["ref"].split("@")[0]=="direct-"+args["name"] for b in defaults(catalog).values()):
                        return fail(409,"请先切换或清除使用这个 Provider 的默认模型。")
                    data = run("save-provider", str(catalog), body=args)
            else:
                data = run("save-provider", str(catalog), body=args)
            if not isinstance(data, dict):
                return fail(503,"无法确认 Provider 是否已保存，请刷新后核对。")
            if "error" in data:
                return fail(400,data["error"])
        elif op == "runtime-add":
            from .runtime_catalog import register
            if set(args) != {"name","kind","executable","args"} or not all(isinstance(v,str) for v in args.values()):
                return fail(400,"invalid Runtime request")
            words = args["args"].split()
            if args["kind"] == "codex" and "--no-daemon" not in words:
                words.append("--no-daemon")
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}",args["name"]):
                return fail(400,"名字用小写字母开头，可以有数字、- 和 _，最多 40 个字")
            if not os.path.isabs(args["executable"]) or not os.access(args["executable"],os.X_OK) or not os.path.isfile(args["executable"]):
                return fail(400,"请填写这台机器上一个可以执行的程序的完整路径")
            data = register(catalog,args["name"],args["kind"],args["executable"],words)
        elif op == "runtime-remove":
            from .runtime_catalog import retire
            if set(args) != {"ref"} or not isinstance(args["ref"],str):
                return fail(400,"invalid Runtime request")
            data = retire(catalog,args["ref"])
        elif op == "channel-link":
            from .channels import link
            fields = {"name","repo","worktreeRoot"}
            if set(args) not in (fields, fields | {"expectRepo","expectWorktreeRoot"}) or not all(isinstance(v,str) for v in args.values()):
                return fail(400,"invalid Channel request")
            expected = {"name":args["name"],"repo":args["expectRepo"],"worktreeRoot":args["expectWorktreeRoot"]} if "expectRepo" in args else None
            try:
                data=link(catalog,args["name"],args["repo"],args["worktreeRoot"],expected)
            except ValueError as e:
                return fail(400,str(e))
        elif op == "task-create":
            fields={"requestId","title","project","goal","acceptance","pipeline","scope"}
            if not isinstance(args,dict) or set(args)-{"channel","bot"}!=fields or not all(isinstance(v,str) for v in args.values()):
                return fail(400,"invalid Task request")
            data=web.register_workbench_task(catalog,args)
        elif op in ("native-runtime-state","native-runtime-select","native-runtime-submit","native-runtime-answer","native-runtime-interrupt","native-runtime-queue"):
            from . import native_execution
            fields={
                "native-runtime-state":{"goal"},
                "native-runtime-select":{"goal","profile","runtime","model","epoch","expectModel"},
                "native-runtime-submit":{"goal","profile","epoch","turn","text"},
                "native-runtime-answer":{"goal","profile","request","kind","answers"},
                "native-runtime-interrupt":{"goal","profile","epoch","turn"},
                "native-runtime-queue":{"goal","profile","action","epoch","turn","revision","text"},
            }[op]
            if set(args)!=fields or not all(isinstance(v,str) for v in args.values()):
                return fail(400,"invalid direct Runtime request")
            root=web.goal_root(catalog,args["goal"])
            if not (root/"chief.db").is_file():
                return fail(404,"unknown Goal")
            path=native_execution.configured_socket()
            if not path:
                return fail(503,"this Workspace has no direct Runtime host")
            with closing(web.open_store(root,write=True)) as store:
                if "profile" in args and store.profile()["id"]!=args["profile"]:
                    return fail(409,"Goal identity changed")
                if store.profile()["transfer_id"]:
                    return fail(409,"the Task moved to another Workspace")
                from .handoff import meta
                todo=(meta(root).get("pipeline") or {}).get("ownerTodoId")
                if not todo or not store.row("SELECT 1 FROM inbox WHERE id IN (?,?)",("direct-runtime:"+todo,"native-pipeline:"+todo)):
                    return fail(409,"bind this Todo to direct Runtime on its owning Workspace first")
                def request(req):return native_execution.local_request(path,req)
                if op=="native-runtime-select":
                    group.human_only(store)
                    if not re.fullmatch(r"[0-9]{1,9}",args["epoch"]) or args["runtime"] not in ("claude","codex"):
                        return fail(400,"invalid Runtime selection")
                    task=native_execution.command(store,todo,"select",{"runtime":args["runtime"],"model":args["model"] or None,
                        "epoch":int(args["epoch"]),"expectedModel":args["expectModel"] or None},request)
                    data={"runtime":task["runtime"],"model":task["model"],"epoch":task["epoch"],"pending":task.get("pending",False),"selection":task.get("selection")}
                elif op=="native-runtime-submit":
                    group.human_only(store)
                    if (not re.fullmatch(r"[0-9]{1,9}",args["epoch"]) or not re.fullmatch(r"[a-f0-9]{32}",args["turn"])
                            or not args["text"].strip() or len(args["text"])>web.MAX_TEXT):
                        return fail(400,"invalid direct Runtime turn")
                    native_execution.command(store,todo,"submit",
                        {"turn":args["turn"],"text":args["text"],"epoch":int(args["epoch"])},request)
                    data={"admitted":True}
                elif op=="native-runtime-answer":
                    group.human_only(store)
                    kind=args["kind"]
                    if not re.fullmatch(r"[a-f0-9]{64}",args["request"]) or kind not in ("allow","deny","input"):
                        return fail(400,"invalid native answer")
                    reply={"kind":kind}
                    if kind=="input":
                        try:
                            answers=json.loads(args["answers"])
                        except (ValueError,RecursionError):
                            return fail(400,"invalid native answer")
                        if (not isinstance(answers,list) or not 1<=len(answers)<=12 or any(
                                not isinstance(row,list) or not 1<=len(row)<=12 or any(
                                    not isinstance(value,str) or not value.strip() or len(value)>4000 for value in row)
                                for row in answers)):
                            return fail(400,"invalid native answer")
                        reply["answers"]=answers
                    elif args["answers"]:
                        return fail(400,"approval does not take text")
                    native_execution.command(store,todo,"answer",{"request":args["request"],"answer":reply},request)
                    data={"admitted":True}
                elif op=="native-runtime-interrupt":
                    group.human_only(store)
                    if not re.fullmatch(r"[0-9]{1,9}",args["epoch"]) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,159}",args["turn"]):
                        return fail(400,"invalid native interrupt")
                    native_execution.command(store,todo,"interrupt",{"epoch":int(args["epoch"]),"turn":args["turn"]},request)
                    data={"admitted":True}
                elif op=="native-runtime-queue":
                    group.human_only(store)
                    action=args["action"]
                    actions={"enqueue":"enqueue","edit":"queue_edit","cancel":"queue_cancel","resume":"queue_resume"}
                    if action not in actions or not re.fullmatch(r"[a-f0-9]{32}",args["turn"]):
                        return fail(400,"invalid queued follow-up request")
                    numeric="epoch" if action=="enqueue" else "revision"
                    if not re.fullmatch(r"[0-9]{1,9}",args[numeric]):
                        return fail(400,"invalid queued follow-up version")
                    body={"turn":args["turn"],numeric:int(args[numeric])}
                    if action in ("enqueue","edit"):
                        if not args["text"].strip() or len(args["text"].encode())>16384:
                            return fail(400,"invalid queued follow-up text")
                        body["text"]=args["text"]
                    data=native_execution.command(store,todo,actions[action],body,request)
                else:
                    snapshot=native_execution.command(store,todo,"state",{"after":2147483647},request)
                    task=snapshot["task"]
                    data={"cwd":task["cwd"],"readOnly":bool(task["readOnly"]) if "readOnly" in task else None,
                          "permissionMode":task.get("permissionMode"),
                          "runtime":task["runtime"],"model":task["model"],"epoch":task["epoch"],"pending":bool(snapshot["pending"]),"selection":snapshot.get("selection"),"turns":snapshot.get("turns",[]),"requests":snapshot.get("requests",[]),"stop":snapshot.get("stop"),"queue":snapshot.get("queue",[]),"queueBlock":snapshot.get("queueBlock"),"pipelineStage":snapshot.get("pipelineStage")}
        else:
            fields = {"state": {"goal"}, "skills": {"goal"}, "agent": {"goal", "agent"}, "message": {"goal", "profile", "messageId", "body"},
                      "artifact": {"goal", "profile", "artifact", "version"},
                      "decision": {"goal", "profile", "todoId", "decisionId", "expectedRevision", "answer"},
                      "goal": {"goal", "profile", "todoId", "action", "revision", "seen"},
                      "runtime-select":{"goal","profile","role","choice","model","expect"},"task-start":{"goal","profile"}}
            optional = {"effort"} if op == "runtime-select" else set()
            if op == "message":
                optional = web.MESSAGE_OPTIONS.keys() - {"profile"} | {"recipient"}
            if (not isinstance(op,str) or op not in fields or not fields[op] <= set(args) <= fields[op] | optional
                    or not all(isinstance(x,str) and (x or k in optional or k in ("model","expect","seen")) for k,x in args.items())):
                return fail(400, "invalid arguments")
            root = web.goal_root(catalog, args["goal"])
            if not (root / "chief.db").is_file():
                return fail(404, "unknown Goal")
            with closing(web.open_store(root, write=op in ("message","decision","goal","runtime-select","task-start"))) as store:
                if op == "task-start":
                    if store.profile()["id"] != args["profile"] or store.profile()["transfer_id"]:
                        return fail(409,"task identity changed or was transferred")
                    data = web.ensure_task_chief(store, require_binding=True)
                elif op == "runtime-select":
                    from .execution_choices import ensure_choice
                    from .runtime_catalog import pin
                    if store.profile()["id"] != args["profile"]:
                        return fail(409, "Goal identity changed")
                    group.human_only(store)
                    ref=ensure_choice(catalog,args["choice"],args["model"],args.get("effort",""))
                    data=pin(root,args["role"],ref,args["expect"] or None,enforce_expected=True)
                elif op == "skills":
                    data = goal_skills(store)
                elif op == "artifact":
                    from urllib.parse import urlencode
                    if store.profile()["id"] != args["profile"]:
                        return fail(409, "Goal identity changed")
                    item = store.artifact(args["artifact"], args["version"])
                    if not item or (item["id"], item["versionId"]) != (args["artifact"], args["version"]):
                        return fail(404, "unknown pinned artifact version")
                    data = web.get_artifact(store, item["id"], urlencode({"version": item["versionId"]}))
                elif op == "decision":
                    if store.profile()["id"] != args["profile"]:
                        return fail(409, "Goal identity changed")
                    revision = args["expectedRevision"]
                    if len(args["answer"]) > web.MAX_TEXT or len(revision) > 16 or not revision.isascii() or not revision.isdecimal():
                        return fail(400, "invalid decision")
                    group.human_only(store)
                    data = web.post_decision(store, {"todoId": args["todoId"], "decisionId": args["decisionId"],
                                                     "expectedRevision": int(revision), "answer": args["answer"]})
                elif op == "goal":
                    if store.profile()["id"] != args["profile"]:
                        return fail(409, "Goal identity changed")
                    if not re.fullmatch(r"[0-9]{1,16}", args["revision"], re.ASCII):
                        return fail(400, "invalid Goal action")
                    data = web.post_goal(store, {**{k: args[k] for k in ("todoId", "action", "seen")}, "revision": int(args["revision"])})
                elif op == "message":
                    if store.profile()["id"] != args["profile"]:
                        return fail(409, "Goal identity changed")
                    if len(args["body"]) > web.MAX_TEXT:
                        return fail(400, "message too long")
                    group.human_only(store)
                    data = web.post_message(store, {"recipient":"@chief", **{k:v for k,v in args.items() if k != "goal"}})
                else:
                    store.db.execute("BEGIN")
                    data = web.get_state(store, "") if op == "state" else web.get_agent(store, args["agent"])
        return {"status": 200, "data": data}
    except web.ApiError as e:
        return fail(e.status, str(e))
    except Conflict as e:
        return fail(409, str(e))
    except (OSError, sqlite3.Error):
        return fail(502 if op in ("message", "decision", "goal") else 503, "Goal unavailable; read back before sending again")


def goal_skills(store):
    from . import core_bridge, execution_choices, handoff, runtime_catalog
    from .store import Conflict
    from .web_api import ApiError

    profile = store.profile()
    if profile["transfer_id"]:
        raise Conflict("the Task moved to another Workspace")
    metadata = handoff.meta(store.root)
    kind = (profile["binding"] or {}).get("app")
    binding = runtime_catalog.bindings(store.root).get("chief")
    if not kind:
        if binding:
            kind = binding["kind"]
        else:
            launch = store.row("SELECT 1 FROM launch_profiles WHERE name=?", (handoff.CHIEF_PROFILE,))
            executable = Path(store.launch_profile(handoff.CHIEF_PROFILE)[0]).name if launch else ""
            kind = {"claude": "claude-code"}.get(executable, executable)
    prefix = {"codex": "$", "claude-code": "/", "pi": "/skill:"}.get(kind, "$")
    if kind not in ("codex", "claude-code", "pi"):
        return {"skills": [], "prefix": prefix}
    home = ""
    if binding:
        record = runtime_catalog.bound_record(store.root, binding)
        if record.get("source") in ("magpie", "direct"):
            if record["kind"] != kind:
                raise Conflict("pinned Runtime differs from the active Chief")
            home = str(execution_choices.magpie_home(store.root.parent, record))
    result = core_bridge.run("skill-catalog", kind, body={
        "cwd": profile["worktree"] or str(store.root / "workspace"),
        "project": (metadata.get("channel") or {}).get("repo", ""),
        "isolatedHome": home,
    }, timeout=5)
    if not isinstance(result, dict) or not isinstance(result.get("skills"), list):
        raise ApiError(503, "unavailable", "Skill catalog unavailable on the owning Workspace")
    return {"skills": result["skills"], "prefix": prefix}


def stdio(catalog):
    try:
        raw = sys.stdin.buffer.read(MAX + 1)
        if len(raw) > MAX:
            raise ValueError
        req = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        req = None
    result = execute(catalog, req)
    output = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    if len(output.encode()) > MAX_RESPONSE:
        result.pop("data", None)
        output = json.dumps({**result, "status": 503, "error": "response exceeds size limit"})
    print(output)
    return 0
