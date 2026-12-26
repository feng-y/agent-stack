"""Operator-registered native runtime configurations on the owning Hoopoe Core."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import time

from .store import Conflict

CATALOG_FILE = ".runtimes.json"
TASK_FILE = ".runtime-bindings.json"
DEFAULTS_FILE = ".runtime-defaults.json"
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh")
DEFAULT_ROLES = ("chief", "development")
NAME = re.compile(r"[a-z][a-z0-9_-]{0,39}\Z")
KINDS = ("claude-code", "codex", "pi")


def _load(path):
    try:
        value = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise Conflict("Runtime configuration unreadable") from exc
    if not isinstance(value, dict):
        raise Conflict("Runtime configuration unreadable")
    return value


def _stamp(path):
    s = Path(path)
    try:
        a = s.stat()
    except OSError:
        return None
    if not stat.S_ISREG(a.st_mode) or not os.access(s, os.X_OK):
        return None
    return [a.st_dev, a.st_ino, a.st_size, a.st_mtime_ns]


def _resolve(executable):
    if not isinstance(executable, str) or not executable.strip():
        raise Conflict("Runtime requires an executable wrapper or binary, not an alias body")
    if not os.path.isabs(executable):
        if "/" in executable or not (executable := shutil.which(executable)):
            raise Conflict("Runtime is not on this Core's PATH; supply an absolute executable wrapper")
    return str(Path(executable).expanduser().absolute())


def register(catalog, name, kind, executable, args):
    from .core_peer import identity
    from .deployment import atomic_json
    from .handoff import catalog_lock
    if not NAME.fullmatch(name) or name.startswith(("built-in-","magpie-","direct-")) or kind not in KINDS:
        raise Conflict("invalid Runtime name or kind")
    if not isinstance(args, list) or len(args) > 32 or any(not isinstance(a, str) or len(a) > 512 or
             not a or any(ord(c) < 32 for c in a) for a in args):
        raise Conflict("Runtime arguments must be an explicit JSON string array")
    if any(re.search(r"(?i)(token|secret|password|api[-_]?key)", a) for a in args):
        raise Conflict("put credentials in the machine's provider configuration, not Runtime arguments")
    catalog = Path(catalog)
    exe = _resolve(executable)
    if Path(exe).name in ("sh","bash","zsh","fish","env"):
        raise Conflict("register a direct executable wrapper, not a shell/eval command")
    if kind == "codex" and "--no-daemon" not in args:
        raise Conflict("Codex Runtime requires --no-daemon for Herdr")
    stamp = _stamp(exe)
    if stamp is None:
        raise Conflict("Runtime entry is not an executable regular file")
    with catalog_lock(catalog):
        node = identity(catalog, create=True)
        stable = {"name":name, "kind":kind, "argv":[exe,*args], "stamp":stamp, "machine":node}
        version = hashlib.sha256(json.dumps(stable,sort_keys=True).encode()).hexdigest()[:16]
        ref = name + "@" + version
        path = catalog/CATALOG_FILE
        records = _load(path)
        if ref not in records or records[ref].get("retired"):
            records[ref] = {**stable, "version":version, "ref":ref, "registeredAt":int(time.time())}
            atomic_json(path,records)
        return public(records[ref])


def retire(catalog, ref):
    """No longer offered. The record stays, because Tasks that already use this exact version need it."""
    from .deployment import atomic_json
    from .handoff import catalog_lock
    catalog = Path(catalog)
    with catalog_lock(catalog):
        records = _load(catalog/CATALOG_FILE)
        if ref not in records or records[ref].get("source","custom") != "custom" or records[ref].get("retired"):
            raise Conflict("没有这个程序，请刷新")
        records[ref] = {**records[ref], "retired":True}
        atomic_json(catalog/CATALOG_FILE,records)
    return {"removed":ref}


def public(record):
    observed = _stamp(record["argv"][0])
    status = "missing" if observed is None else "entry-verified" if observed == record["stamp"] else "changed"
    return {**{k:record[k] for k in ("name","kind","version","ref","registeredAt")},
            "source":record.get("source","custom"),"model":record.get("model") or None,
            "entryStatus":status, "nativeStartup":"not-tested"}


def list_runtimes(catalog):
    values = [r for r in _load(Path(catalog)/CATALOG_FILE).values() if not r.get("retired")]
    return [public(r) for r in sorted(values,key=lambda r:(r["name"],-r["registeredAt"],r["ref"]))]


def validate_bindings(value):
    if not isinstance(value,dict) or len(value)>32:
        raise Conflict("invalid Task Runtime bindings")
    for role,item in value.items():
        if (not isinstance(role,str) or not NAME.fullmatch(role) or not isinstance(item,dict)
            or not {"ref","machine","kind"}.issubset(item) or set(item)-{"ref","machine","kind","source","model","effort"} or item["kind"] not in KINDS
            or item.get("source","custom") not in ("native","magpie","direct","custom")
            or ("effort" in item and (item["effort"] not in EFFORTS or item["kind"] != "codex"
                                     or item.get("source") != "native" or not item.get("model")))
            or ("model" in item and item["model"] is not None and (not isinstance(item["model"],str) or len(item["model"])>160))
            or not isinstance(item["ref"],str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}@[0-9a-f]{16}",item["ref"])
            or not isinstance(item["machine"],str) or not re.fullmatch(r"[0-9a-f]{32}",item["machine"])):
            raise Conflict("invalid Task Runtime binding")
    return value


def bindings(root):
    value = _load(Path(root)/TASK_FILE)
    validate_bindings(value)
    # The immutable Runtime owns the effort. Older releases must still read the Task after rollback.
    records = None
    for item in value.values():
        if item.get("source") == "native" and item["kind"] == "codex" and item.get("model"):
            if records is None:
                records = _load(Path(root).parent/CATALOG_FILE)
            effort = records.get(item["ref"], {}).get("effort")
            if effort in EFFORTS:
                item["effort"] = effort
    return value


def defaults(catalog):
    value=validate_bindings(_load(Path(catalog)/DEFAULTS_FILE))
    if set(value)-set(DEFAULT_ROLES):
        raise Conflict("invalid Core Runtime defaults")
    # Existing Tasks keep their pinned commands. New Tasks only inherit model selections.
    return {role: item for role, item in value.items() if item.get("source", "custom") != "custom"}


def set_default(catalog,role,ref,expected):
    from .core_peer import identity
    from .deployment import atomic_json
    from .handoff import catalog_lock
    if role not in DEFAULT_ROLES:
        raise ValueError("默认入口只支持主控或开发")
    catalog=Path(catalog)
    with catalog_lock(catalog):
        current=defaults(catalog)
        if current.get(role,{}).get("ref")!=(expected or None):
            raise Conflict("该工作区的默认入口已变化，请刷新后重试")
        if not ref:
            current.pop(role,None)
        else:
            record=_load(catalog/CATALOG_FILE).get(ref)
            if not record or record.get("retired") or record["machine"]!=identity(catalog) or public(record)["entryStatus"]!="entry-verified":
                raise Conflict("默认入口不是此 Core 上已登记的 Runtime 版本")
            if record.get("source", "custom") == "custom":
                raise Conflict("请选择 Provider 和模型")
            if record.get("source")=="direct":
                from .execution_choices import direct_provider
                if direct_provider(catalog,record["name"][7:])[0].get("revision","") != record.get("revision",""):
                    raise Conflict("Provider 已变更，请重新选择")
            current[role]={"ref":ref,"machine":record["machine"],"kind":record["kind"],
                           "source":record.get("source","custom"),"model":record.get("model") or None}
        atomic_json(catalog/DEFAULTS_FILE,current)
        return current


def select(root, role):
    bound=bindings(root).get(role)
    if not bound:
        raise Conflict("no Runtime pinned for task role: " + role)
    return select_exact(root,bound)


def bound_record(root, bound):
    from .core_peer import identity
    bound={k:v for k,v in bound.items() if k!="role"}
    validate_bindings({"dispatch":bound})
    catalog=Path(root).parent
    record=_load(catalog/CATALOG_FILE).get(bound["ref"])
    try:
        node=identity(catalog)
    except (OSError, ValueError) as exc:
        raise Conflict("owning Core identity unavailable for pinned Runtime") from exc
    if not record or node!=record["machine"] or node!=bound["machine"] or record["kind"]!=bound["kind"]:
        raise Conflict("pinned Runtime belongs to a different Core or is missing")
    state=public(record)["entryStatus"]
    if state!="entry-verified":
        raise Conflict("Runtime " + record["ref"] + " is " + state + "; no fallback to another version")
    return record


def select_exact(root, bound, native_session=None):
    """Use the immutable dispatch version, not a newer role binding, on recovery."""
    from .execution_choices import argv_for
    record=bound_record(root,bound)
    return {**{k:v for k,v in bound.items() if k!="role"},"argv":argv_for(Path(root).parent,record,native_session)}


def pin(root, role, ref, expected=None, enforce_expected=False, replace_stopped=False):
    from .core_peer import identity
    from .deployment import atomic_json
    from .handoff import catalog_lock
    from contextlib import closing
    from .store import Store
    root = Path(root)
    if not NAME.fullmatch(role):
        raise Conflict("invalid task role")
    catalog = root.parent
    with catalog_lock(catalog):
        record = _load(catalog/CATALOG_FILE).get(ref)
        try:
            node = identity(catalog)
        except (OSError, ValueError) as exc:
            raise Conflict("owning Core identity unavailable") from exc
        if not record or record["machine"] != node or public(record)["entryStatus"] != "entry-verified":
            raise Conflict("select an exact registered and verified executable version on this Core")
        old = validate_bindings(_load(root/TASK_FILE))
        previous=old.get(role,{}).get("ref")
        if enforce_expected and expected != previous and ref != previous:
            raise Conflict("Runtime binding changed; reload the Task first")
        with closing(Store(root)) as s:
            profile = s.profile()
            if profile["transfer_id"]:
                raise Conflict("exported task is fenced")
            if role == "chief" and profile["binding"] and old.get(role,{}).get("ref") != ref:
                if not replace_stopped or profile["mode"]!="stopped":
                    raise Conflict("existing Chief stays on its Runtime; stop it and explicitly replace the controller")
                if s.row("SELECT 1 FROM actions WHERE state IN ('prepared','unknown') LIMIT 1"):
                    raise Conflict("reconcile outstanding actions before changing Chief Runtime")
            if old.get(role,{}).get("ref") != ref:
                old[role] = {"ref":ref, "machine":node, "kind":record["kind"],
                             **({"source":record["source"],"model":record.get("model") or None} if "source" in record else {})}
                atomic_json(root/TASK_FILE,old)
        return {"role":role, "ref":ref, "kind":record["kind"],"source":record.get("source","custom"),
                "model":record.get("model") or None, **({"effort":record["effort"]} if "effort" in record else {})}
