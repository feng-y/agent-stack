"""Exact operator and opted-in Pipeline decisions for native Worker approvals."""
import fcntl
from hashlib import sha256
import json
import os
import re
import time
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


_RESOLVED = {"ran": "confirmed", "rejected": "declined"}
_PRIVATE = {"workerId", "workerBinding", "requestBinding", "resolution"}
_PENDING_DIGEST = re.compile(r"[a-f0-9]{64}")


def _fingerprint(binding):
    return sha256(encode(binding).encode()).hexdigest()


def _resolution(out, receipt):
    if (not isinstance(receipt, dict) or receipt.get("action") != "approval"
            or receipt.get("binding") != out["requestBinding"] or receipt.get("request_id") != out["request"]):
        return None
    result = receipt.get("native_outcome")
    return result if result in _RESOLVED and receipt.get("native_result") == _RESOLVED[result] else None


def _publish(s, key, out):
    """Atomically fence the old Worker binding and admit one durable observation."""
    with s.tx():
        if s.profile()["transfer_id"] or s.transferred_out(out["todo"]):
            return
        if not any(w["worker_id"] == out["workerId"] and w["todo_id"] == out["todo"]
                   and w["address"] == out["worker"] and w["route_state"] == "bound"
                   and _fingerprint(w["binding"]) == out["workerBinding"] for w in s.workers()):
            return
        s._event("native-approval-resolved:" + key, out["todo"], "worker.approval_resolved", {
            "address": out["worker"], "request": out["request"], "decision": out["decision"],
            "outcome": out["resolution"], "dispatch": out.get("dispatch"),
        })


def _complete(s, pending, key, out):
    if out.get("resolution") in _RESOLVED:
        _publish(s, key, out)
        pending.unlink(missing_ok=True)
    elif out["state"] == "refused":
        pending.unlink(missing_ok=True)


def _public(out):
    return {k: v for k, v in out.items() if k not in _PRIVATE}


def reconcile(s, h):
    """Recover the oldest due approval once per driver tick; read only, never resend."""
    if engine(s.root) == "superagent":
        return
    path = Path(s.root) / "native-approval-receipts"
    candidates = []
    for pending in path.glob("*.pending"):
        if _PENDING_DIGEST.fullmatch(pending.stem):
            try:
                candidates.append((pending.stat().st_mtime, pending))
            except FileNotFoundError:
                pass
    for stamp, pending in sorted(candidates):
        key = pending.stem
        if stamp > time.time():
            break
        with (path / (key + ".lock")).open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            if not pending.exists():
                continue
            record = path / (key + ".json")
            out = json.loads(record.read_text(encoding="utf-8"))
            if out.get("resolution") not in _RESOLVED and out["state"] != "refused":
                try:
                    w = _bound(s, h, out["todo"], out["worker"])
                    if w["worker_id"] != out["workerId"] or _fingerprint(w["binding"]) != out["workerBinding"]:
                        pending.unlink()
                        return
                    data = h.herdr_read("interaction-receipt", out["worker"],
                                        "--binding=" + out["requestBinding"], "--request=" + out["request"]).get("receipt")
                except (HCError, Conflict):
                    data = None
                resolved = _resolution(out, data)
                if resolved:
                    out.update(resolution=resolved, nativeOutcome=resolved)
                    atomic_json(record, out)
                else:
                    # The transcript can arrive after HC returns. Defer this item
                    # so one unresolved request cannot starve other receipts.
                    retry = time.time() + 30
                    os.utime(pending, (retry, retry))
            _complete(s, pending, key, out)
            return


def decide(s, h, todo, address, request, decision, *, delegated=None):
    if decision not in ("allow_once", "deny") or not request or len(request) > 256:
        raise Conflict("native approval requires an exact request and allow_once or deny")
    w = _bound(s, h, todo, address)
    key = sha256(encode([todo, w["worker_id"], address, request]).encode()).hexdigest()
    path = Path(s.root) / "native-approval-receipts"
    path.mkdir(mode=0o700, exist_ok=True)
    record = path / (key + ".json")
    pending = path / (key + ".pending")
    with (path / (key + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if record.is_file():
            prior = json.loads(record.read_text(encoding="utf-8"))
            if prior["decision"] != decision:
                raise Conflict("a decision already exists for this request")
            if prior["state"] == "admitted":
                prior["state"] = "unknown"  # the prior process may have sent the key
            return _public(prior)
        p = inspect(s, h, todo, address)
        if p["request"] != request:
            raise Conflict("native approval request changed; inspect again")
        h.checked(w["binding"])
        out = {"todo": todo, "worker": address, "request": request,
               "decision": decision, "state": "admitted", "workerId": w["worker_id"],
               "workerBinding": _fingerprint(w["binding"]), "requestBinding": p["binding"]}
        if delegated:
            out.update(delegated)
        atomic_json(record, out)
        atomic_json(pending, {})  # persist the replay anchor before sending a key
        try:
            receipt, refused = h.herdr_respond(address, p["binding"], request, decision)
        except HCError:
            out["state"] = "unknown"
        else:
            if refused:
                out.update(state="refused", reason=refused)
            elif (isinstance(receipt, dict) and receipt.get("request_id") == request
                  and receipt.get("binding") == p["binding"] and receipt.get("action") == "approval" and receipt.get("submission") == "hc_returned"):
                out.update(state="returned", nativeOutcome=receipt.get("native_outcome"))
            else:
                out["state"] = "unknown"
            if not refused and (resolved := _resolution(out, receipt)):
                out.update(resolution=resolved, nativeOutcome=resolved)
        atomic_json(record, out)
        _complete(s, pending, key, out)
        return _public(out)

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
