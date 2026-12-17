"""Exact operator and opted-in Pipeline decisions for native Worker approvals."""
import fcntl
from hashlib import sha256
import json
import os
import stat
from pathlib import Path

from .bridge import HCError
from .deployment import atomic_json
from .store import Conflict, encode, engine, native_prompt


def _bound(s, h, todo, address):
    if engine(s.root) == "superagent":
        raise Conflict("SuperAgent profiles use the existing durable decision queue")
    if s.profile()["transfer_id"]:
        raise Conflict("transferred task cannot authorize a native prompt here")
    s.bound_worker(todo, address)
    matches = [w for w in s.workers() if w["todo_id"] == todo and w["address"] == address
               and w["route_state"] == "bound"]
    if len(matches) != 1 or not matches[0]["binding"]:
        raise Conflict("exactly one active bound worker is required")
    h.checked(matches[0]["binding"])
    return matches[0]


def inspect(s, h, todo, address):
    _bound(s, h, todo, address)
    p = native_prompt(h.herdr_read("card", address))
    if p["tool"] == "question" or not all(isinstance(p[k], str) and p[k] for k in ("binding", "request")):
        raise Conflict("no exact native approval is present")
    return {"todo": todo, "worker": address, **p}


def decide(s, h, todo, address, request, decision, *, delegated=None):
    if decision not in ("allow_once", "deny") or not request or len(request) > 256:
        raise Conflict("native approval requires an exact request and allow_once or deny")
    w = _bound(s, h, todo, address)
    key = sha256(encode([todo, w["worker_id"], address, request]).encode()).hexdigest()
    path = Path(s.root) / "native-approval-receipts"
    path.mkdir(mode=0o700, exist_ok=True)
    record = path / (key + ".json")
    with (path / (key + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if record.is_file():
            prior = json.loads(record.read_text(encoding="utf-8"))
            if prior["decision"] != decision:
                raise Conflict("a decision already exists for this request")
            if prior["state"] == "admitted":
                prior["state"] = "unknown"  # the prior process may have sent the key
            return prior
        p = inspect(s, h, todo, address)
        if p["request"] != request:
            raise Conflict("native approval request changed; inspect again")
        h.checked(w["binding"])
        out = {"todo": todo, "worker": address, "request": request,
               "decision": decision, "state": "admitted"}
        if delegated:
            out.update(delegated)
        atomic_json(record, out)
        try:
            receipt, refused = h.herdr_respond(address, p["binding"], request, decision)
        except HCError:
            out["state"] = "unknown"
        else:
            if refused:
                out.update(state="refused", reason=refused)
            elif (isinstance(receipt, dict) and receipt.get("request_id") == request
                  and receipt.get("action") == "approval" and receipt.get("submission") == "hc_returned"):
                out.update(state="returned", nativeOutcome=receipt.get("native_outcome"))
            else:
                out["state"] = "unknown"
        atomic_json(record, out)
        return out

POLICY_FILE = "pipeline-approval-policy.json"


def workspace_policy(catalog, new_value=None, *, expected=None):
    """Stored only on the owning Core; never inherited from a peer or task export."""
    from .core_peer import identity
    from .handoff import catalog_lock
    path = catalog / POLICY_FILE
    with catalog_lock(catalog):
        owner = identity(catalog)
        if new_value is not None:
            if expected is not None and _read_policy(path, owner)["allowCoordinator"] is not expected:
                raise Conflict("审批委托设置已变更，请刷新后再试")
            if type(new_value) is not bool:
                raise Conflict("invalid coordinator approval policy")
            atomic_json(path, {"machine": owner, "allowCoordinator": new_value})
        return _read_policy(path, owner)


def _read_policy(path, owner):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "r", encoding="utf-8") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise Conflict("invalid local approval policy file")
            r = json.loads(f.read(4096))
        if not isinstance(r, dict) or set(r) != {"machine", "allowCoordinator"} or r["machine"] != owner or type(r["allowCoordinator"]) is not bool:
            raise Conflict("invalid local approval policy")
        return r
    except FileNotFoundError:
        return {"machine": owner, "allowCoordinator": False}


def _dispatch_worker(s, h, dispatch, generation, wake):
    from .handoff import meta
    from .pipeline import TEMPLATES
    from .identity import labels_match
    if s.profile()["mode"] != "auto":
        raise Conflict("Pipeline coordinator is not active")
    w = s.open_wake()
    if not w or (w["id"], w["generation"], w["state"]) != (wake, generation, "running"):
        raise Conflict("current claimed Pipeline wake is required")
    a = s.row("SELECT * FROM actions WHERE id=? AND kind='launch' AND state='confirmed' AND association='bound'", (dispatch,))
    if not a or not a["worker_id"]:
        raise Conflict("active Pipeline dispatch is required")
    todo = a["todo_id"]
    binding = meta(s.root).get("pipeline") or {}
    if binding.get("id") not in TEMPLATES or binding.get("ownerTodoId") != todo:
        raise Conflict("dispatch does not belong to a bound Pipeline")
    t = s.todo(todo)
    if t["status"] not in ("active", "reviewing", "blocked") or t["mode"] != "auto":
        raise Conflict("Pipeline Todo is not active")
    if not s.row("SELECT 1 FROM inbox WHERE wake_id=? AND todo_id=? AND settled=0", (wake, todo)):
        raise Conflict("dispatch is outside this wake's Todo scope")
    latest = s.row("SELECT id FROM actions WHERE worker_id=? AND kind='launch' AND state='confirmed' AND association='bound' ORDER BY updated DESC, id DESC LIMIT 1", (a["worker_id"],))
    if not latest or latest["id"] != dispatch:
        raise Conflict("stale Pipeline dispatch")
    matches = [x for x in s.workers() if x["worker_id"] == a["worker_id"] and x["todo_id"] == todo and x["route_state"] == "bound"]
    if len(matches) != 1 or "/" in matches[0]["address"]:
        raise Conflict("approval belongs on the Worker execution Core")
    x = _bound(s, h, todo, matches[0]["address"])
    live = h.checked(x["binding"])
    labels = live.get("labels") or {}
    if labels.get("chief.action") != dispatch or not labels_match(labels, s.profile()["id"],
                        {"role":"worker", "member_id":x["worker_id"], "todo_id":todo}):
        raise Conflict("Pipeline Worker ownership is not verified")
    return todo, x["address"]


def dispatch_approval(s, h, dispatch, generation, wake, *, request=None, decision=None, reason=None):
    """Called only by the CLI's verified bound coordinator, never by a Worker."""
    from .core_peer import identity
    from .handoff import catalog_lock
    catalog = s.root.parent
    with catalog_lock(catalog):
        machine = identity(catalog)
        policy = _read_policy(catalog / POLICY_FILE, machine)
        s.check_generation(generation)
        todo, address = _dispatch_worker(s, h, dispatch, generation, wake)
        if decision is None:
            return {**inspect(s,h,todo,address), "dispatch": dispatch,
                    "allowCoordinator": policy["allowCoordinator"]}
        why = (reason or "").strip()
        if not why or len(why) > 1000:
            raise Conflict("a decision requires a reason (1–1000 characters)")
        if decision == "allow_once" and not policy["allowCoordinator"]:
            raise Conflict("human approval required by the Worker execution Core")
        return decide(s,h,todo,address,request,decision,delegated={
            "dispatch": dispatch, "coordinatorGeneration": generation,
            "decidedBy": "coordinator", "reason": why, "machine": machine,
        })
