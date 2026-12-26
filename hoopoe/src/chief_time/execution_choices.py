"""Choices published by the owning Core. Each Provider has its own launch configuration."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import shlex
import tempfile
import stat
import sys
import time

from . import runtime_catalog as rt
from .store import Conflict

GATEWAY_FILE = ".magpie-gateway.json"
NATIVE = {"codex": "codex", "claude-code": "claude"}
LABELS = {"codex": "Codex", "claude-code": "Claude Code"}
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+\-\[\]]{0,159}\Z")  # Claude Code names a context window as model[1m]
# Only directives with no executable content are accepted from a picker.
MAX_MODELS = 8000
MAX_RESPONSE = 2 * 1024 * 1024


def model_id(value):
    return isinstance(value, str) and bool(MODEL.fullmatch(value))


def _host_inventory():
    from .native_execution import configured_socket, local_request
    socket = configured_socket()
    if socket:
        try:
            value = local_request(socket, {"op": "inventory"})
        except Conflict:
            return None  # Old or unavailable host: preserve local Core discovery.
        if isinstance(value, dict) and set(value) == {"claude", "codex"}:
            return value
    return None


def executable(kind, *, inventory=None):
    command = NATIVE.get(kind)
    if not command:
        return None
    # Search the Core's store first. The well-known per-user locations address
    # GUI/launchd/supervisor PATH differences without executing shell init code.
    found = shutil.which(command)
    candidates = ([Path(found)] if found else []) + [
        Path.home()/".local/bin"/command, Path.home()/"bin"/command,
        Path("/opt/homebrew/bin")/command, Path("/usr/local/bin")/command,
    ]
    if kind == "codex":
        candidates.append(Path.home()/".codex/packages/app-server-daemon/current/bin/codex")
    core_entry = next((str(p) for p in candidates if rt._stamp(p)), None)
    if core_entry:
        return core_entry
    host_entry = inventory.get(command) if inventory is not None else None
    if isinstance(host_entry, str) and os.path.isabs(host_entry) and rt._stamp(host_entry):
        return host_entry
    return None


def claude_models(settings=None):
    """The models this machine's Claude Code offers: its three names, and what its own settings add to the picker.

    A machine may point a name at another model (ANTHROPIC_DEFAULT_SONNET_MODEL), so the label says where it goes."""
    if settings is None:
        settings = Path(os.environ.get("CLAUDE_CONFIG_DIR", str(Path.home()/".claude")))/"settings.json"
    try:
        with Path(settings).open("rb") as f:
            raw = f.read(MAX_RESPONSE+1)
        value = json.loads(raw) if len(raw) <= MAX_RESPONSE else {}
    except (OSError, ValueError):
        value = {}
    value = value if isinstance(value, dict) else {}
    env = value.get("env") if isinstance(value.get("env"), dict) else {}
    result, seen = [], set()
    for name, label in (("sonnet","Sonnet"),("opus","Opus"),("haiku","Haiku")):
        key = "ANTHROPIC_DEFAULT_%s_MODEL" % name.upper()
        target = env.get(key) or os.environ.get(key)
        result.append({"id": name, "label": label + (" → " + target[:120] if isinstance(target, str) and target.strip() else "")})
        seen.add(name)
    picker = value.get("modelPicker")
    options = picker.get("options") if isinstance(picker, dict) else None
    for option in (options if isinstance(options, list) else [])[:2000]:
        model = option.get("model") if isinstance(option, dict) else None
        if not model_id(model) or model in seen:
            continue
        seen.add(model)
        label = option.get("label")
        result.append({"id": model, "label": label[:120] if isinstance(label, str) and label.strip() else model})
    return result


def native_models(kind, cache=None):
    if kind == "claude-code":
        return claude_models(cache)
    if kind != "codex":
        return []
    if cache is None:
        cache = Path(os.environ.get("CODEX_HOME",str(Path.home()/".codex")))/"models_cache.json"
    try:
        with Path(cache).open("rb") as f:
            raw = f.read(MAX_RESPONSE+1)
        if len(raw)>MAX_RESPONSE:
            return []
        models = json.loads(raw).get("models",[])
    except (OSError,ValueError,AttributeError):
        return []
    seen = set()
    result = []
    if not isinstance(models,list):
        return result
    for model in models[:2000]:
        if not isinstance(model,dict):
            continue
        slug=model.get("slug")
        if not model_id(slug) or slug in seen or model.get("visibility") in ("hide","hidden"):
            continue
        seen.add(slug)
        name=model.get("display_name")
        levels = model.get("supported_reasoning_levels")
        efforts = [item["effort"] for item in levels if isinstance(item, dict)
                   and item.get("effort") in rt.EFFORTS] if isinstance(levels, list) else []
        result.append({"id":slug,"label":name[:120] if isinstance(name,str) and name.strip() else slug,
                       **({"efforts":list(dict.fromkeys(efforts))} if efforts else {})})
    return result


def configure_gateway(catalog, port, key_file=None):
    from .deployment import atomic_json
    from .handoff import catalog_lock
    if not isinstance(port,int) or isinstance(port,bool) or not 1<=port<=65535:
        raise Conflict("Magpie port must be 1..65535")
    if key_file:
        key_file=Path(key_file).expanduser()
        if not key_file.is_absolute():
            raise Conflict("Provider key file must be an absolute path")
        read_key(str(key_file))  # validate without storing or exposing its content
    value={"port":port,"keyFile":str(key_file) if key_file else None}
    with catalog_lock(Path(catalog)):
        atomic_json(Path(catalog)/GATEWAY_FILE,value)
    return {"configured":True,"host":"127.0.0.1","port":port}


def gateway(catalog):
    g=rt._load(Path(catalog)/GATEWAY_FILE)
    if not g:
        return None
    if set(g)!={"port","keyFile"} or not isinstance(g["port"],int) or not 1<=g["port"]<=65535:
        raise Conflict("invalid Magpie configuration on this Core")
    return g


def read_key(path):
    if not path:
        return ""
    fd=None
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        s=os.fstat(fd)
        if s.st_uid!=os.getuid() or not stat.S_ISREG(s.st_mode) or s.st_mode&0o077 or s.st_size>4096:
            raise ValueError
        secret=os.read(fd,4097).decode().strip()
        if not secret or len(secret)>4096 or any(ord(c)<33 or ord(c)>126 for c in secret):
            raise ValueError
        return secret
    except (OSError,ValueError,UnicodeError) as exc:
        raise Conflict("Provider key file must be a local owner-only regular file") from exc
    finally:
        if fd is not None:
            os.close(fd)


def _get(g,path,secret=""):
    # Never follow redirects/send credentials to a different machine.
    conn=http.client.HTTPConnection("127.0.0.1",g["port"],timeout=2)
    try:
        conn.request("GET",path,headers={"Authorization":"Bearer "+secret} if secret else {})
        res=conn.getresponse()
        if res.status!=200:
            raise Conflict("Magpie gateway HTTP "+str(res.status))
        raw=res.read(MAX_RESPONSE+1)
        if len(raw)>MAX_RESPONSE:
            raise Conflict("Magpie model catalog exceeds the read limit")
        return json.loads(raw)
    except (OSError,ValueError,http.client.HTTPException) as exc:
        raise Conflict("Magpie gateway unavailable on this Core") from exc
    finally:
        conn.close()


def magpie_models(g):
    hello=_get(g,"/api/hello")
    if not isinstance(hello,dict) or hello.get("name")!="magpie":
        raise Conflict("configured port is not a verified Magpie gateway")
    data=_get(g,"/v1/models",read_key(g.get("keyFile")))
    rows=data.get("data") if isinstance(data,dict) else None
    if not isinstance(rows,list) or len(rows)>MAX_MODELS:
        raise Conflict("Magpie model catalog is invalid or exceeds this Core's safe limit")
    seen=set(); models=[]
    for row in rows:
        k=row.get("id") if isinstance(row,dict) else None
        if not model_id(k) or k in seen:
            continue
        seen.add(k)
        models.append({"id":k,"label":k})
    return models


def connect_default_magpie(catalog):
    """Explicit browser action. Never overwrite a credentialed/custom-port connection."""
    from .deployment import atomic_json
    from .handoff import catalog_lock
    catalog=Path(catalog)
    with catalog_lock(catalog):
        g=gateway(catalog)
        if g is None:
            g={"port":3425,"keyFile":None}
            magpie_models(g)
            atomic_json(catalog/GATEWAY_FILE,g)
        return {"configured":True,"host":"127.0.0.1","port":g["port"]}


def edit_magpie(catalog, *, port, expected_port, save):
    """Validate on the owning Core. The browser can never supply a credential or host."""
    from .deployment import atomic_json
    from .handoff import catalog_lock
    if type(port) is not int or not 1<=port<=65535:
        raise ValueError("Magpie 端口必须是 1–65535 的整数")
    if type(expected_port) is not int or not 0<=expected_port<=65535:
        raise ValueError("缺少 Magpie 配置版本，请刷新")
    catalog=Path(catalog)
    with catalog_lock(catalog):
        current=gateway(catalog)
        if expected_port!=(current["port"] if current else 0):
            raise Conflict("Magpie 配置已变化，请刷新后再试")
        if current and current["keyFile"] and port!=current["port"]:
            raise Conflict("此连接使用本机凭据；请在所属 Core 的 CLI 上更改端口")
        candidate={"port":port,"keyFile":current["keyFile"] if current else None}
        models=magpie_models(candidate)
        if save and current!=candidate:
            atomic_json(catalog/GATEWAY_FILE,candidate)
        return {"saved":save,"port":port,"modelCount":len(models)}


def disconnect_magpie(catalog, *, expected_port):
    """Only the connection goes; the gateway and its key are not Hoopoe's."""
    from .handoff import catalog_lock
    catalog=Path(catalog)
    with catalog_lock(catalog):
        current=gateway(catalog)
        if not current or current["port"]!=expected_port:
            raise Conflict("Magpie 配置已变化，请刷新后再试")
        if current["keyFile"]:
            raise Conflict("这个连接使用了密钥，请在这台机器上用命令行处理")
        if any(bound.get("source")=="magpie" for bound in rt.defaults(catalog).values()):
            raise Conflict("主控或开发正在用 Magpie 的模型。先换成别的，再断开")
        (catalog/GATEWAY_FILE).unlink()
    return {"saved":True,"port":expected_port,"modelCount":0}


def direct_provider(catalog, name):
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,23}", name):
        raise Conflict("invalid Provider name")
    directory = Path(catalog)/".providers"/name
    config = rt._load(directory/"config.json")
    if (config.get("kind") not in ("codex","claude-code") or not isinstance(config.get("url"),str)
            or not isinstance(config.get("models"),list) or not config["models"] or not all(map(model_id,config["models"]))):
        raise Conflict("Provider 配置不可用")
    credential = config.get("credential","token")
    if config.get("retired") or not re.fullmatch(r"token(-[a-f0-9-]{36})?",credential):
        raise Conflict("Provider 不可用")
    return config, directory/credential


def discover(catalog):
    g=gateway(catalog)
    models=[]; problem=None
    if g:
        try:
            models=magpie_models(g)
        except Conflict as exc:
            problem=str(exc)
    entries=[]
    inventory=_host_inventory()
    for kind in NATIVE:
        exists=bool(executable(kind, inventory=inventory))
        entries.append({"id":"native:"+kind,"source":"native","kind":kind,"name":LABELS[kind],
                        "ready":exists,"models":native_models(kind) if exists else [],
                        "modelPolicy":"optional","reason":None if exists else "未在执行 Core 找到原生 CLI"})
        entries.append({"id":"magpie:"+kind,"source":"magpie","kind":kind,"name":LABELS[kind]+" · Magpie",
                        "ready":bool(g and exists and models and not problem),"models":models,
                        "modelPolicy":"required","reason":problem or ("未配置本机 Magpie 网关" if not g else
                          "未在执行 Core 找到原生 CLI" if not exists else "网关没有可选模型" if not models else None)})
    for path in sorted((Path(catalog)/".providers").glob("[a-z]*/config.json")):
        name = path.parent.name
        try:
            config, key = direct_provider(catalog, name)
        except Conflict:
            continue
        kind = config["kind"]
        reason = None if executable(kind, inventory=inventory) else "未安装 "+LABELS[kind]
        if not reason:
            try:
                read_key(key)
            except Conflict:
                reason = "Token 不可用"
        entries.append({"id":"direct-"+name,"source":"direct","kind":kind,"name":name,
                        "url":config["url"],"revision":config.get("revision",""),
                        "ready":not reason,"models":[{"id":m,"label":m} for m in config["models"]],
                        "modelPolicy":"required","reason":reason})
    for r in rt.list_runtimes(catalog):
        if r.get("source","custom")=="custom":
            entries.append({"id":r["ref"],"source":"custom","kind":r["kind"],"name":r["name"],
                            "ready":r["entryStatus"]=="entry-verified","models":[],"modelPolicy":"hidden",
                            "reason":None if r["entryStatus"]=="entry-verified" else "入口已变更或不可用"})
    from .provider_config import annotate
    annotate(entries, models, g)
    return {"choices":entries,"magpie":g is not None,"nativeStartup":"not-tested","defaults":rt.defaults(catalog),
            "magpieProvider":{"endpoint":"http://127.0.0.1:"+str(g["port"] if g else 3425),
                              "state":"unconfigured" if not g else "unavailable" if problem else "ready",
                              "port":g["port"] if g else 3425,"configuredPort":g["port"] if g else 0,
                              "credentialed":bool(g and g["keyFile"]),
                              "models":models,"error":problem}}


def _provider(g):
    # Stable per gateway, independent of model, login and transient probe state.
    return "hoopoe_magpie_"+hashlib.sha256(str(g["port"]).encode()).hexdigest()[:10]


def ensure_choice(catalog, choice, model, effort=""):
    from .core_peer import identity
    from .deployment import atomic_json
    from .handoff import catalog_lock
    if not isinstance(choice,str) or not isinstance(model,str) or (model and not model_id(model)):
        raise Conflict("invalid Runtime choice/model")
    if effort and (choice != "native:codex" or not model):
        raise Conflict("推理强度需要选择支持它的原生 Codex 模型")
    if choice.startswith("direct-") and "@" not in choice:
        config, key = direct_provider(catalog, choice[7:])
        if model not in config["models"]:
            raise Conflict("请选择该 Provider 的模型")
        read_key(key)
        source, kind = "direct", config["kind"]
    elif choice.startswith(("magpie:","native:")):
        source,kind=choice.split(":",1)
    else:
        if model:
            raise Conflict("custom Runtime owns its model; Hoopoe must not override it")
        record=rt._load(Path(catalog)/rt.CATALOG_FILE).get(choice)
        if not record or record.get("source","custom")!="custom":
            raise Conflict("unknown custom Runtime version")
        return choice
    exe=executable(kind, inventory=_host_inventory())
    if not exe:
        raise Conflict("native Runtime is not installed on this Core")
    g=None
    if source=="magpie":
        g=gateway(catalog)
        if not g or not model or model not in {m["id"] for m in magpie_models(g)}:
            raise Conflict("select a model served by the configured Magpie gateway")
    elif source=="native" and model:
        selected = next((m for m in native_models(kind) if m["id"] == model), None)
        if not selected:
            raise Conflict("model not in the native catalog; select the default or a listed model")
        if effort and effort not in selected.get("efforts", []):
            raise Conflict("模型不支持这个推理强度，请刷新后重试")
    catalog=Path(catalog)
    with catalog_lock(catalog):
        name=choice if source=="direct" else source.replace("native","built-in")+"-"+kind
        base=[exe,*(["--no-daemon"] if kind=="codex" else []),*(["--model",model] if model else [])]
        stable={"name":name,"kind":kind,"argv":base,"stamp":rt._stamp(exe),"machine":identity(catalog,create=True),
                "source":source,"model":model}
        if effort:
            base.extend(["-c", "model_reasoning_effort="+json.dumps(effort)])
            stable["effort"] = effort
        if source=="direct":
            if direct_provider(catalog,choice[7:])[0] != config:
                raise Conflict("Provider 已改变，请刷新后重试")
            stable.update(providerId="hoopoe_direct_"+choice[7:], url=config["url"],credential=key.name,
                          revision=config.get("revision",""))
        if g:
            stable["gateway"]=g
            stable["providerId"]=_provider(g)
        version=hashlib.sha256(json.dumps(stable,sort_keys=True).encode()).hexdigest()[:16]
        ref=name+"@"+version
        path=catalog/rt.CATALOG_FILE
        records=rt._load(path)
        if ref not in records:
            records[ref]={**stable,"version":version,"ref":ref,"registeredAt":int(time.time())}
            atomic_json(path,records)
        return ref


def validate_bound(catalog, record):
    if record.get("source")=="magpie":
        g=gateway(catalog)
        if not g or g!=record.get("gateway"):
            raise Conflict("pinned Magpie gateway changed; choose a new execution configuration")
        if record["model"] not in {m["id"] for m in magpie_models(g)}:
            raise Conflict("pinned Magpie model is no longer available on this Core")


def argv_for(catalog, record, native_session=None):
    validate_bound(catalog,record)
    kind=record["kind"]
    source=record.get("source","custom")
    session=None
    if native_session is not None:
        expected={"codex":"codex:id:","claude-code":"claude:id:"}.get(kind)
        if source=="custom" or not expected:
            raise Conflict("custom Runtime has no verified automatic resume contract")
        if not isinstance(native_session,str) or not native_session.startswith(expected):
            raise Conflict("missing exact native session; recovery must not start a new conversation")
        session=native_session[len(expected):]
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}",session):
            raise Conflict("invalid native session id")
    if source in ("magpie","direct"):
        base=[sys.executable,"-m","chief_time.magpie_exec",str(catalog),record["ref"]]
        return base+(["--resume",session] if session else [])
    base=list(record["argv"])
    return base+(["resume" if kind=="codex" else "--resume",session] if session else [])


def install_hc_bridge(runtime_home):
    """Keep the owner HC connection, not the owner's model configuration."""
    owner=Path.home().resolve()
    hc=os.environ.get("CHIEF_HC") or shutil.which("hc") or str(owner/".local/bin/hc")
    hc=Path(hc)
    if not hc.is_absolute() or not hc.is_file() or not os.access(hc,os.X_OK):
        return None
    base=(runtime_home/".local/bin")
    base.mkdir(mode=0o700,parents=True,exist_ok=True)
    if not base.resolve().is_relative_to(runtime_home.resolve()):
        raise Conflict("Magpie HC bridge leaves the isolated runtime home")
    target=base/"hc"
    body="#!/bin/sh\nHOME="+shlex.quote(str(owner))+" exec "+shlex.quote(str(hc))+' "$@"\n'
    return _launcher(base,target,body)


def _launcher(base,target,body):
    if target.is_file() and not target.is_symlink() and target.read_text()==body:
        return str(target)
    with tempfile.NamedTemporaryFile(mode="w",dir=base,delete=False) as f:
        temp=Path(f.name)
        f.write(body)
        f.flush()
        os.fchmod(f.fileno(),0o700)
    os.replace(temp,target)
    return str(target)


def magpie_home(catalog, record):
    catalog = Path(catalog)
    provider = record.get("providerId")
    kind = record.get("kind")
    pattern = {"magpie":r"hoopoe_magpie_[0-9a-f]{10}", "direct":r"hoopoe_direct_[a-z][a-z0-9_-]{0,23}"}.get(record.get("source"))
    if not pattern or not isinstance(provider,str) or not re.fullmatch(pattern, provider) or kind not in NATIVE:
        raise Conflict("invalid Provider session scope")
    home = catalog / ".magpie-sessions" / provider / kind
    if not home.resolve().is_relative_to(catalog.resolve()):
        raise Conflict("Provider session home leaves the owning Core")
    return home


def isolated_launch(catalog, ref, session=None):
    from .core_peer import identity
    catalog=Path(catalog)
    r=rt._load(catalog/rt.CATALOG_FILE).get(ref)
    if not r or r.get("source") not in ("magpie","direct") or r["machine"]!=identity(catalog) or rt.public(r)["entryStatus"]!="entry-verified":
        raise Conflict("Provider launch configuration is not available on this Core")
    if session and not re.fullmatch(r"[A-Za-z0-9_-]{8,128}",session):
        raise Conflict("invalid native session id")
    validate_bound(catalog,r)
    return _provider_command(catalog,r,session)


def _provider_command(catalog,r,session=None):
    direct = r["source"]=="direct"
    if direct:
        credential = r.get("credential","token")
        if not re.fullmatch(r"direct-[a-z][a-z0-9_-]{0,23}",r["name"]) or not re.fullmatch(r"token(-[a-f0-9-]{36})?",credential):
            raise Conflict("Provider 配置无效")
        base=r["url"]
        token=read_key(catalog/".providers"/r["name"][7:]/credential)
    else:
        g=r["gateway"]
        token=read_key(g.get("keyFile")) or "magpie"
        base=f"http://127.0.0.1:{g['port']}"
    # An isolated HOME plus explicit per-process endpoint: never rewrite ~/.codex
    # or ~/.claude, import provider accounts, or put a credential in argv.
    home=magpie_home(catalog,r)
    home.mkdir(mode=0o700,parents=True,exist_ok=True)
    env={k:v for k,v in os.environ.items() if not (k.startswith(("ANTHROPIC_","OPENAI_","CODEX_","CLAUDE_")) or
         k in ("HOOPOE_MAGPIE_TOKEN","HOME"))}
    env["HOME"]=str(home)
    if bridge:=install_hc_bridge(home):
        env["CHIEF_HC"]=bridge
    if r["kind"]=="codex":
        ident=r["providerId"]
        env["CODEX_HOME"]=str(home)
        # For unauthenticated loopback the header is harmless and remains isolated.
        env["HOOPOE_MAGPIE_TOKEN"]=token
        fields={"name":r["name"] if direct else "Magpie (Hoopoe)","base_url":base if direct else base+"/v1","env_key":"HOOPOE_MAGPIE_TOKEN",
                "wire_api":"responses","requires_openai_auth":False}
        argv=list(r["argv"])+["-c","model_provider="+json.dumps(ident)]
        for k,v in fields.items():
            argv.extend(["-c",f"model_providers.{ident}.{k}="+json.dumps(v)])
        if session:
            argv.extend(["resume",session])
    else:
        env["CLAUDE_CONFIG_DIR"]=str(home)
        env["ANTHROPIC_BASE_URL"]=base
        env["ANTHROPIC_API_KEY" if direct else "ANTHROPIC_AUTH_TOKEN"]=token
        argv=list(r["argv"])
        if session:
            argv.extend(["--resume",session])
    return argv,env


def app_providers(catalog, native):
    """Give Bots the same isolated provider arguments without storing credentials in Bot records."""
    if not native or not ((catalog/".providers").exists() or (catalog/GATEWAY_FILE).exists()):
        return
    base=catalog/".provider-bin"
    base.mkdir(mode=0o700,exist_ok=True)
    programs={r["id"]:r["program"] for r in native}
    for c in discover(catalog)["choices"]:
        if not c["ready"] or c["source"] not in ("direct","magpie"):
            continue
        kind=c["kind"]
        program=programs.get("native:"+kind)
        if not program:
            continue
        entry="import sys; sys.path.insert(0,sys.argv[1]); from chief_time.execution_choices import app_exec; app_exec(*sys.argv[2:])"
        args=[sys.executable,"-I","-c",entry,str(Path(__file__).resolve().parents[1]),str(catalog),c["id"],kind,program]
        target=base/(c["id"].replace(":","-"))
        command=_launcher(base,target,"#!/bin/sh\nexec "+shlex.join(args)+' "$@"\n')
        yield {"id":c["id"],"agent":NATIVE[kind],"program":command,"requiresModel":True,
               "models":[m["id"] for m in c["models"]]}


def app_exec(catalog,choice,kind,program,*args):
    catalog=Path(catalog)
    if choice.startswith("direct-"):
        config,key=direct_provider(catalog,choice[7:])
        if config["kind"]!=kind:
            raise Conflict("Provider 协议已改变")
        record=dict(name=choice,source="direct",providerId="hoopoe_direct_"+choice[7:],url=config["url"],credential=key.name)
        if "--model" in args and args[args.index("--model")+1] not in config["models"]:
            raise Conflict("模型已移除")
    else:
        g=gateway(catalog)
        if not g:
            raise Conflict("Magpie 已断开")
        record=dict(name=choice,source="magpie",providerId=_provider(g),gateway=g)
    argv,env=_provider_command(catalog,dict(record,kind=kind,argv=[program]))
    os.execve(program,[*argv,*args],env)
