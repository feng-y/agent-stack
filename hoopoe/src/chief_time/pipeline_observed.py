"""Exact delivery readbacks. Rook gates retain their typed receipts."""
from hashlib import sha256

from .store import Conflict, decode, encode, now
from .pipeline_proofs import _artifact, _sha, _text_id

DDL = """CREATE TABLE IF NOT EXISTS delivery_observations (
 todo_id TEXT NOT NULL REFERENCES todos(id), goal_revision INTEGER, stage TEXT NOT NULL,
 target TEXT NOT NULL, fact TEXT NOT NULL, updated REAL NOT NULL,
 PRIMARY KEY(todo_id,goal_revision,stage))"""


def _save(s, todo, stage, target, fact):
    """Record a transition in the existing inbox and update its read model atomically."""
    if not s.db.in_transaction:
        raise RuntimeError("delivery observation requires a SQLite transaction")
    s.db.execute(DDL)
    target_ref, payload = encode(target), encode(fact)
    goal_revision = s.todo(todo)["work_revision"]
    prior = s.row("SELECT target,fact,updated FROM delivery_observations WHERE todo_id=? AND goal_revision=? AND stage=?",
                  (todo,goal_revision,stage))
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
    snapshot = {"stage":stage,"goal_revision":goal_revision,"target":target,"previous":decode(prior["fact"]) if prior else None,"current":fact}
    # A repeated legitimate state cycle has a different predecessor; identical retries are no-ops.
    previous_at = prior["updated"] if prior else 0
    updated = max(now(),previous_at+0.000001)
    event_id = "pipeline-observed:" + sha256(encode([todo,previous_at,snapshot]).encode()).hexdigest()
    if s.row("SELECT 1 FROM inbox WHERE id=?", (event_id,)):
        return False
    s._event(event_id,todo,"pipeline.observed",snapshot)
    # History of observed facts is not an instruction to take release actions.
    s.db.execute("UPDATE inbox SET settled=1,disposition='delivery readback' WHERE id=?", (event_id,))
    s.db.execute("INSERT INTO delivery_observations(todo_id,goal_revision,stage,target,fact,updated) VALUES(?,?,?,?,?,?) "
                 "ON CONFLICT(todo_id,goal_revision,stage) DO UPDATE SET target=excluded.target,fact=excluded.fact,updated=excluded.updated",
                 (todo,goal_revision,stage,target_ref,payload,updated))
    return True


def observe_forge(s,todo,target,mr):
    from . import handoff, pipeline
    bound=handoff.meta(s.root).get("pipeline") or {}
    rook = bound.get("id") == pipeline.ROOK and bound.get("ownerTodoId") == todo
    merged=mr.get("merge_commit_sha") or mr.get("squash_commit_sha")
    state=mr.get("state")
    status, reason = state, None
    if rook and mr["target_branch"]!="main":
        status, reason = "wrong-target", "Rook requires an MR targeting main"
    elif state=="merged" and not _sha(merged):
        status, reason = "missing-merge-sha", "forge did not confirm the merge commit"
    elif state=="closed":
        reason = "MR closed without merging"
    elif state not in ("opened", "merged"):
        status, reason = "unknown", "forge did not confirm the MR state"
    head_pipeline = mr.get("head_pipeline")
    _save(s,todo,"merge",target,{"status":status,"confirmed":status not in ("unknown", "missing-merge-sha"),
          "candidate":mr["sha"],"base":mr["diff_refs"]["base_sha"],"branch":mr["target_branch"],
          "pipeline":head_pipeline.get("id") if isinstance(head_pipeline,dict) else None,"mergeCommit":merged if _sha(merged) else None,
          "source":mr["web_url"],"reason":reason,**({"committed":mr["committed"]} if mr.get("committed") else {})})


def goal_start(s,todo):
    """When the current Goal began, if the bound MR may hold work of an earlier one. Else None: the first Goal
    takes its MR as it is, and an MR the user bound under the current Goal is theirs to count."""
    revision=s.todo(todo)["work_revision"]
    row=s.row("SELECT g.confirmed_at AS began,d.registered FROM goal_revisions g JOIN delivery_targets d ON d.todo_id=g.todo_id"
              " WHERE g.todo_id=? AND g.revision=? AND EXISTS(SELECT 1 FROM goal_revisions e WHERE e.todo_id=g.todo_id"
              " AND e.confirmed_at IS NOT NULL AND e.revision<g.revision)",(todo,revision))
    return row["began"] if row and row["registered"]<row["began"] else None


def earlier_goal(s,todo,head,committed):
    """True when this MR head is no work on the current Goal: Core saw it under another one, or it was committed before.

    A head without a time was recorded before Core read it; the next readback dates it."""
    began=goal_start(s,todo)
    return began is not None and ((committed or began)<began or bool(s.row(
        "SELECT 1 FROM inbox WHERE todo_id=? AND kind='pipeline.observed' AND json_extract(payload,'$.stage')='merge' "
        "AND json_extract(payload,'$.goal_revision')<>? AND json_extract(payload,'$.current.candidate')=?",
        (todo,s.todo(todo)["work_revision"],head))))


def unconfirmed_forge(s,todo,target,reason):
    prior = current(s,todo).get("merge",{})
    return _save(s,todo,"merge",target,{**{k:v for k,v in prior.items() if k!="updated"},
                 "status":prior.get("status","unknown"),"confirmed":False,"reason":reason})


def current(s,todo):
    if not todo or s.transferred_out(todo) or not s.row("SELECT 1 FROM sqlite_master WHERE name='delivery_observations'"):
        return {}
    from . import delivery
    expected=s.row("SELECT 1 FROM delivery_targets WHERE todo_id=?",(todo,))
    if expected is None:
        return {}
    target=delivery.target(s,todo)
    goal_revision=s.todo(todo)["work_revision"]
    facts={r["stage"]:{**decode(r["fact"]),"updated":r["updated"]}
           for r in s.rows("SELECT * FROM delivery_observations WHERE todo_id=? AND goal_revision=? AND target=?",
                           (todo,goal_revision,encode(target)))}
    merge=facts.get("merge",{})
    if "ci" in facts:
        if not same_check(facts["ci"],merge) or merge.get("status") not in ("opened","merged"):
            facts.pop("ci")
        elif not merge.get("confirmed") and facts["ci"]["confirmed"]:
            facts["ci"].update(confirmed=False,status="unconfirmed",reason=merge.get("reason"),lastConfirmed=True)
    for stage in ("multica","production"):
        d=facts.get(stage)
        if d and (d["candidate"]!=merge.get("candidate") or d["base"]!=merge.get("base")
                  or (d.get("source")!="caster-readback" and not _artifact(s,todo,d.get("artifact"),"report" if stage=="production" else "backtest")) or
                  (stage=="production" and (merge.get("status")!="merged" or d["mergeCommit"]!=merge.get("mergeCommit")))):
            facts.pop(stage)
    return facts


def same_check(left,right):
    return all(left.get(k)==right.get(k) for k in ("candidate","base","pipeline"))


def save_ci(s,todo,target,fact):
    facts = current(s,todo)
    if not same_check(fact,facts.get("merge",{})):
        raise Conflict("candidate changed during the CI readback")
    prior = facts.get("ci",{})
    if (not fact["confirmed"] and not fact["checks"] and prior.get("checks")
            and (prior.get("confirmed") or prior.get("lastConfirmed"))):
        fact = {**fact,"checks":prior["checks"],"lastConfirmed":True}
    _save(s,todo,"ci",target,fact)
    return fact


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
