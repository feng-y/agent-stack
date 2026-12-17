"""Explicit operator decisions for exact native-mode approvals."""
import fcntl
from hashlib import sha256
import json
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


def decide(s, h, todo, address, request, decision):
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
