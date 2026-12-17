"""Readbacks shown with, but never consumed as, Pipeline gates."""
from hashlib import sha256

from .store import Conflict, decode, encode, now
from .pipeline_proofs import _artifact, _sha, _text_id

DDL = """CREATE TABLE IF NOT EXISTS delivery_observations (
 todo_id TEXT NOT NULL REFERENCES todos(id), stage TEXT NOT NULL,
 target TEXT NOT NULL, fact TEXT NOT NULL, updated REAL NOT NULL,
 PRIMARY KEY(todo_id,stage))"""


def _save(s, todo, stage, target, fact):
    """Record a transition in the existing inbox and update its read model atomically."""
    if not s.db.in_transaction:
        raise RuntimeError("delivery observation requires a SQLite transaction")
    s.db.execute(DDL)
    target_ref, payload = encode(target), encode(fact)
    prior = s.row("SELECT target,fact,updated FROM delivery_observations WHERE todo_id=? AND stage=?", (todo,stage))
    if prior and prior["target"] == target_ref:
        previous = decode(prior["fact"])
        if prior["fact"] == payload:
            return False
        same = (previous.get("candidate"),previous.get("base")) == (fact.get("candidate"),fact.get("base"))
        if same and stage in ("multica","production"):
            before, after = previous.get("status"), fact.get("status")
            same_run = previous.get("run") == fact.get("run")
            terminals = {"multica":{"deployed","passed","failed"}, "production":{"live","failed"}}[stage]
            if before in terminals and same_run and before != after and not (stage == "multica" and before == "deployed" and after == "passed"):
                raise Conflict("stale observation cannot overwrite a terminal release")
            if stage == "production" and before in ("deploying","live") and after == "building":
                raise Conflict("stale build observation cannot overwrite a production release")
        if same and stage == "merge" and previous.get("status") == "merged" and fact.get("status") != "merged":
            raise Conflict("stale forge observation cannot overwrite a merged result")
    snapshot = {"stage":stage,"target":target,"previous":decode(prior["fact"]) if prior else None,"current":fact}
    # A repeated legitimate state cycle has a different predecessor; identical retries are no-ops.
    previous_at = prior["updated"] if prior else 0
    updated = max(now(),previous_at+0.000001)
    event_id = "pipeline-observed:" + sha256(encode([todo,previous_at,snapshot]).encode()).hexdigest()
    if s.row("SELECT 1 FROM inbox WHERE id=?", (event_id,)):
        return False
    s._event(event_id,todo,"pipeline.observed",snapshot)
    # History of observed facts is not an instruction to take release actions.
    s.db.execute("UPDATE inbox SET settled=1,disposition='delivery readback' WHERE id=?", (event_id,))
    s.db.execute("INSERT INTO delivery_observations VALUES(?,?,?,?,?) "
                 "ON CONFLICT(todo_id,stage) DO UPDATE SET target=excluded.target,fact=excluded.fact,updated=excluded.updated",
                 (todo,stage,target_ref,payload,updated))
    return True


def observe_forge(s,todo,target,mr):
    from . import handoff, pipeline
    bound=handoff.meta(s.root).get("pipeline") or {}
    if bound.get("id") != pipeline.ROOK or bound.get("ownerTodoId")!=todo:
        return
    merged=mr.get("merge_commit_sha")
    if mr["target_branch"]!="main":
        status="wrong-target"
    elif mr.get("state")=="merged":
        status="merged" if _sha(merged) else "missing-merge-sha"
    else:
        status=mr["state"] if mr.get("state") in ("opened","closed") else "unknown"
    _save(s,todo,"merge",target,{"status":status,"candidate":mr["sha"],
          "base":mr["diff_refs"]["base_sha"],"mergeCommit":merged if _sha(merged) else None,
          "source":mr["web_url"]})


def current(s,todo):
    if not todo or s.transferred_out(todo) or not s.row("SELECT 1 FROM sqlite_master WHERE name='delivery_observations'"):
        return {}
    from . import delivery
    expected=s.row("SELECT 1 FROM delivery_targets WHERE todo_id=?",(todo,))
    if expected is None:
        return {}
    target=delivery.target(s,todo)
    facts={r["stage"]:{**decode(r["fact"]),"updated":r["updated"]}
           for r in s.rows("SELECT * FROM delivery_observations WHERE todo_id=? AND target=?",(todo,encode(target)))}
    merge=facts.get("merge",{})
    for stage in ("multica","production"):
        d=facts.get(stage)
        if d and (d["candidate"]!=merge.get("candidate") or d["base"]!=merge.get("base")
                  or (d.get("source")!="caster-readback" and not _artifact(s,todo,d.get("artifact"),"report" if stage=="production" else "backtest")) or
                  (stage=="production" and (merge.get("status")!="merged" or d["mergeCommit"]!=merge.get("mergeCommit")))):
            facts.pop(stage)
    return facts


def record_release(s,todo,stage,payload):
    from . import delivery,handoff,pipeline
    allowed={"multica":{"deployed","evaluating","passed","failed","blocked"},"production":{"building","deploying","live","failed","blocked"}}
    categories={"multica":"backtest","production":"report"}
    shape={"status","candidate","run","artifact"}|({"mergeCommit"} if stage=="production" else set())
    if (stage not in allowed or not isinstance(payload,dict) or set(payload)!=shape or
        not all(isinstance(x,str) for x in payload.values()) or payload["status"] not in allowed[stage]
        or not _sha(payload["candidate"]) or not _text_id(payload["run"])):
        raise Conflict("invalid release observation")
    with handoff.catalog_lock(s.root.parent),s.tx():
        bound=handoff.meta(s.root).get("pipeline") or {}
        if bound.get("id")!=pipeline.ROOK or bound.get("ownerTodoId")!=todo:
            raise Conflict("release observation requires the bound Rook Pipeline")
        upstream=current(s,todo).get("merge",{})
        if (upstream.get("candidate")!=payload["candidate"] or
            (stage=="production" and (upstream.get("status")!="merged" or upstream.get("mergeCommit")!=payload["mergeCommit"]))):
            raise Conflict("release observation must match current bound forge readback")
        if not _artifact(s,todo,payload["artifact"],categories[stage]):
            raise Conflict("release observation needs a pinned evidence report")
        result={**payload,"base":upstream["base"],"source":"operator-readback"}
        _save(s,todo,stage,delivery.target(s,todo),result)
        return result
