"""Verified Worker signals and separate delivery/processing receipts.

The existing Hoopoe inbox owns event bytes; SuperAgent owns processing.
Never infer acceptance or retry a native operation from these receipts.
"""
import hashlib
import json
import re

from .bridge import HCError
from .store import Conflict, decode, encode, engine, native_prompt, now

DDL = """
CREATE TABLE IF NOT EXISTS worker_inbox_receipts (
    id TEXT PRIMARY KEY REFERENCES inbox(id),
    state TEXT NOT NULL CHECK(state IN ('submitted','waiting','processing','processed','failed')),
    checked REAL NOT NULL,
    updated REAL NOT NULL
);
"""
KINDS = ("worker.reply", "worker.post", "worker.native_waiting", "worker.status_report")
ID = re.compile(r"(?:reply:|post:|native-wait:|native-status:)[A-Za-z0-9_.:-]{1,180}")


def checked_signal(store, hc, todo, worker):
    """Normalize a live port's Card only after verifying ownership, not from status text."""
    if engine(store.root)!="superagent":
        raise Conflict("Worker inbox requires the SuperAgent engine")
    w=store.row("SELECT * FROM workers WHERE todo_id=? AND address=? AND route_state='bound'",(todo,worker))
    if not w or store.transferred_out(todo):
        raise Conflict("worker is not bound to this Todo")
    binding=decode(w["binding"])
    hc.checked(binding)
    card=hc.herdr_read("card",worker)
    if not isinstance(card,dict) or card.get("state")!="ready":
        return None
    prompt=native_prompt(card)
    if not all(isinstance(prompt.get(k),str) and prompt[k] for k in ("call","binding","request")):
        raise Conflict("native prompt does not name a verified request")
    if not all(re.fullmatch(r"[0-9a-f]{64}",prompt[k]) for k in ("binding","request")):
        raise Conflict("native request does not have a Herdr binding")
    hc.checked(binding)
    key=encode([todo,w["worker_id"],prompt["binding"],prompt["request"]])
    event_id="native-wait:"+hashlib.sha256(key.encode()).hexdigest()
    signal={"source":"herdr","address":worker,"worker_id":w["worker_id"],
            "request":prompt["request"],"native_binding":prompt["binding"],"call":prompt["call"],
            "purpose":"ask" if prompt["tool"]=="question" else "approve"}
    with store.tx():
        current=store.row("SELECT * FROM workers WHERE todo_id=? AND address=? AND route_state='bound'",(todo,worker))
        if not current or current["worker_id"]!=w["worker_id"] or current["binding"]!=w["binding"] or store.transferred_out(todo):
            raise Conflict("worker binding changed during the observation")
        existing=store.row("SELECT todo_id,kind,payload FROM inbox WHERE id=?",(event_id,))
        if existing:
            if existing!={"todo_id":todo,"kind":"worker.native_waiting","payload":encode(signal)}:
                raise Conflict("native request ID was reused with another signal")
        else:
            store._event(event_id,todo,"worker.native_waiting",signal)
    return receipt(store,event_id)


def collect_waits(store,hc):
    """Recover current actionable status when no separate producer is running.

    Polling presents the exact current Herdr envelope, not a fabricated event
    from an HC status string. A real Card is still required for Ask/Approve.
    """
    for w in store.workers():
        if w["route_state"]!="bound" or (w["observed"] or {}).get("status") not in WAKE_STATES:
            continue
        if store.todo(w["todo_id"])["status"] in ("completed","cancelled") or store.transferred_out(w["todo_id"]):
            continue
        try:
            binding=w["binding"]
            hc.checked(binding)
            report=_validate_status(hc.herdr_read("status-event",w["address"]))
            if report["worker"]==w["address"] and report["state"] in WAKE_STATES:
                _ingest_status(store,hc,w["todo_id"],report,observed=(w,report))
        except (Conflict,HCError,OSError,ValueError):
            # An older helper may not have status-event; retain the Card path.
            pass
        try:checked_signal(store,hc,w["todo_id"],w["address"])
        except (Conflict,HCError,OSError,ValueError):continue


def receipt(store,event_id):
    if not isinstance(event_id,str) or not ID.fullmatch(event_id):
        raise Conflict("invalid Worker inbox message ID")
    r=store.row("SELECT * FROM inbox WHERE id=?",(event_id,))
    if not r or r["kind"] not in KINDS:return None
    p=store.row("SELECT state,updated FROM worker_inbox_receipts WHERE id=?",(event_id,))
    if p:state=p["state"]
    elif r["disposition"]=="superagent":state="submitted"
    elif r["settled"]:state="recorded" if r["disposition"] in ("observation only","stale observation") else "not_dispatched"
    else:state="received"
    return {"id":r["id"],"todo":r["todo_id"],"kind":r["kind"],"state":state,
            "receivedAt":r["created"],"confirmedAt":p["updated"] if p else None,
            "reason":r["disposition"] if state in ("not_dispatched","recorded") else None}


def pending_receipts(store):
    return store.rows("""SELECT i.id,i.todo_id AS todo FROM inbox i
        LEFT JOIN worker_inbox_receipts r ON r.id=i.id
        WHERE i.disposition='superagent' AND i.kind IN ('worker.reply','worker.post','worker.native_waiting','worker.status_report')
            AND (r.state IS NULL OR r.state IN ('submitted','processing','waiting'))
        ORDER BY COALESCE(r.checked,0), i.created,i.id LIMIT 128""")


def reconcile(store,updates):
    """Accept only a report scoped to an existing, submitted Worker inbox event."""
    if not isinstance(updates,list) or len(updates)>128:
        raise Conflict("invalid Worker receipt batch")
    accepted=0
    mapping={"pending":"submitted","claimed":"processing","retry":"submitted",
             "deferred":"waiting","done":"processed","failed":"failed",None:"submitted"}
    with store.tx():
        for item in updates:
            if not isinstance(item,dict) or set(item)!={"id","todo","state"}:
                raise Conflict("invalid Worker receipt")
            state=item["state"]
            if (state is not None and not isinstance(state,str)) or state not in mapping:
                raise Conflict("unknown SuperAgent event state")
            r=store.row("SELECT todo_id,kind,disposition FROM inbox WHERE id=?",(item["id"],))
            if (not r or r["todo_id"]!=item["todo"] or r["kind"] not in KINDS or r["disposition"]!="superagent"):
                raise Conflict("receipt does not name a submitted Worker event in this Todo")
            old=store.row("SELECT state FROM worker_inbox_receipts WHERE id=?",(item["id"],))
            if old and old["state"] in ("processed","failed"):continue
            stamp=now()
            store.db.execute("""INSERT INTO worker_inbox_receipts VALUES (?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET state=excluded.state,checked=excluded.checked,
                updated=CASE WHEN worker_inbox_receipts.state=excluded.state
                             THEN worker_inbox_receipts.updated ELSE excluded.updated END""",
                (item["id"],mapping[state],stamp,stamp))
            accepted+=1
    return {"updated":accepted}

STATUS_SCHEMA = "herdr.worker-status.v1"
OBSERVED_STATES = frozenset(("idle","working","done","blocked","error","waiting","needs_input","attention"))
WAKE_STATES = frozenset(("blocked","error","waiting","needs_input","attention"))
WORKER_ADDR = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9_.-]*/)?t[0-9a-z]+")
SHA = re.compile(r"[0-9a-f]{64}")


def _validate_status(value):
    if (not isinstance(value,dict) or set(value)!={"schema","eventId","worker","session","binding","state","turn","statusMs"}
            or value["schema"]!=STATUS_SCHEMA):
        raise Conflict("expected one Herdr worker status event")
    for key,pattern in (("worker",WORKER_ADDR),("session",re.compile(r"[A-Za-z0-9_.:-]{1,128}")),
                        ("binding",SHA),("eventId",SHA)):
        if not isinstance(value[key],str) or not pattern.fullmatch(value[key]):
            raise Conflict("invalid Herdr worker status " + key)
    if (not isinstance(value["state"],str) or value["state"] not in OBSERVED_STATES
        or type(value["turn"]) is not int or not 0<=value["turn"]<=9007199254740991
        or type(value["statusMs"]) is not int or not 0<value["statusMs"]<=9007199254740991):
        raise Conflict("invalid native status or epoch")
    canonical=json.dumps([value[k] for k in ("worker","session","binding","state","turn","statusMs")],separators=(",",":"))
    if hashlib.sha256(canonical.encode()).hexdigest()!=value["eventId"]:
        raise Conflict("Herdr status event id does not match its contents")
    return value


def ingest_status(store,hc,todo,value):
    return _ingest_status(store,hc,todo,value)


def _ingest_status(store,hc,todo,value,*,observed=None):
    """Admit a live local observation or an authenticated producer envelope."""
    if engine(store.root)!="superagent":raise Conflict("Worker inbox requires the SuperAgent engine")
    p=_validate_status(value); worker=p["worker"]
    with store.tx():
        t=store.todo(todo)
        if store.transferred_out(todo):raise Conflict("Todo ownership transferred")
        event_id="native-status:"+hashlib.sha256(encode([todo,p["eventId"]]).encode()).hexdigest()
        previous=store.row("SELECT todo_id,payload FROM inbox WHERE id=?",(event_id,))
        if previous:
            if previous["todo_id"]!=todo or decode(previous["payload"]).get("report")!=p:
                raise Conflict("Worker status event conflicts with its predecessor")
            return {"sourceEventId":p["eventId"],"receipt":receipt(store,event_id)}
        w=store.row("SELECT * FROM workers WHERE todo_id=? AND address=? AND route_state='bound'",(todo,worker))
        if not w:raise Conflict("worker is not bound to this Todo")
    expected=decode(w["binding"])
    hc.checked(expected)
    if observed is not None:
        sampled,verified=observed
        if sampled["worker_id"]!=w["worker_id"] or sampled["binding"]!=expected:
            raise Conflict("worker binding changed before poll admission")
    else:
        verified=_validate_status(hc.herdr_read("status-event",worker))
    if any(verified[k]!=p[k] for k in ("worker","binding","session")):
        raise Conflict("native binding changed before status admission")
    epoch=(p["statusMs"],p["turn"]); live=(verified["statusMs"],verified["turn"])
    if epoch>live or (epoch==live and verified["eventId"]!=p["eventId"]):
        raise Conflict("reported status contradicts the native epoch")
    hc.checked(expected)
    signal={"source":"herdr","address":worker,"worker_id":w["worker_id"],"report":p}
    with store.tx():
        current=store.row("SELECT * FROM workers WHERE todo_id=? AND address=? AND route_state='bound'",(todo,worker))
        if not current or current["worker_id"]!=w["worker_id"] or current["binding"]!=w["binding"] or store.transferred_out(todo):
            raise Conflict("worker binding changed during status admission")
        previous=store.row("SELECT payload FROM inbox WHERE id=?",(event_id,))
        if previous:
            if decode(previous["payload"]).get("report")!=p:
                raise Conflict("Worker status event conflicts with its predecessor")
        else:
            store._event(event_id,todo,"worker.status_report",signal)
            if epoch<live:
                store.db.execute("""UPDATE inbox SET settled=1,disposition='stale observation'
                                    WHERE id=? AND settled=0""",(event_id,))
            elif p["state"] not in WAKE_STATES:
                store.db.execute("""UPDATE inbox SET settled=1,disposition='observation only'
                                    WHERE id=? AND settled=0""",(event_id,))
    return {"sourceEventId":p["eventId"],"receipt":receipt(store,event_id)}
