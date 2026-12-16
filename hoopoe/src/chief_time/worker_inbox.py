"""Verified Worker signals and separate delivery/processing receipts.

The existing Hoopoe inbox owns event bytes; SuperAgent owns processing.
Never infer acceptance or retry a native operation from these receipts.
"""
import hashlib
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
KINDS = ("worker.reply", "worker.post", "worker.native_waiting")
ID = re.compile(r"(?:reply:|post:|native-wait:)[A-Za-z0-9_.:-]{1,180}")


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
    """A blocked observation only triggers a Card check; it cannot create an Ask."""
    for w in store.workers():
        if w["route_state"]!="bound" or (w["observed"] or {}).get("status")!="blocked":
            continue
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
    elif r["settled"]:state="not_dispatched"
    else:state="received"
    return {"id":r["id"],"todo":r["todo_id"],"kind":r["kind"],"state":state,
            "receivedAt":r["created"],"confirmedAt":p["updated"] if p else None,
            "reason":r["disposition"] if state=="not_dispatched" else None}


def pending_receipts(store):
    return store.rows("""SELECT i.id,i.todo_id AS todo FROM inbox i
        LEFT JOIN worker_inbox_receipts r ON r.id=i.id
        WHERE i.disposition='superagent' AND i.kind IN ('worker.reply','worker.post','worker.native_waiting')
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
