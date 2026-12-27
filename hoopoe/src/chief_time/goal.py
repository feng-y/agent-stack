"""The Goal of a Todo as immutable revisions: only a revision the user confirmed is in force.

`goal_revisions` is the one store of goal, criteria, spec_ref and authority. Nothing here is a
second status: the Goal state is derived from these rows and the Todo.
"""
import hashlib
import re

from .store import Conflict, decode, encode, now

DDL = """
CREATE TABLE IF NOT EXISTS goal_revisions (
  todo_id TEXT NOT NULL REFERENCES todos(id), revision INTEGER NOT NULL CHECK(revision>0),
  goal TEXT NOT NULL, criteria TEXT NOT NULL, spec_ref TEXT NOT NULL, authority TEXT NOT NULL,
  proposed_by TEXT NOT NULL CHECK(proposed_by IN ('user','chief')), basis TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL, confirmed_at REAL, discarded_at REAL,
  acceptance_pipeline TEXT, -- the user's Pipeline that let the Chief accept when this revision was confirmed
  PRIMARY KEY(todo_id,revision), CHECK(confirmed_at IS NULL OR discarded_at IS NULL)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_goal_draft ON goal_revisions(todo_id)
 WHERE confirmed_at IS NULL AND discarded_at IS NULL;
CREATE TRIGGER IF NOT EXISTS goal_revision_is_immutable
BEFORE UPDATE ON goal_revisions
WHEN OLD.confirmed_at IS NOT NULL OR OLD.discarded_at IS NOT NULL
  OR NEW.todo_id IS NOT OLD.todo_id OR NEW.revision IS NOT OLD.revision OR NEW.goal IS NOT OLD.goal
  OR NEW.criteria IS NOT OLD.criteria OR NEW.spec_ref IS NOT OLD.spec_ref OR NEW.authority IS NOT OLD.authority
  OR NEW.proposed_by IS NOT OLD.proposed_by OR NEW.basis IS NOT OLD.basis OR NEW.created IS NOT OLD.created
BEGIN SELECT RAISE(ABORT, 'a goal revision is immutable'); END;
"""


def texts(acceptance):
    out = [acceptance] if isinstance(acceptance, str) else list(acceptance)
    if not out or any(not isinstance(x, str) or not x.strip() for x in out) or len(set(out)) != len(out):
        raise Conflict("goal and acceptance are required; each criterion is distinct text")
    return out


# Commands that succeed whatever the work looks like. This stops the obvious ones, not `sh -c true`:
# the user confirms every check, and accepting needs the user or an independent Review.
PROVES_NOTHING = (("true",), (":",), ("echo",), ("printf",), ("sleep",), ("git", "status"), ("git", "log"))


def items(acceptance, confirmed=()):
    """Text alone preserves the check the user confirmed for the same criterion."""
    rows = [{"text": x} if isinstance(x, str) else {k: x[k] for k in ("text", "check", "workflow") if x.get(k)}
            for x in ([acceptance] if isinstance(acceptance, str) else acceptance)]
    texts([r.get("text") for r in rows])
    known = {c["text"]: {k: c[k] for k in ("check", "workflow") if k in c} for c in confirmed}
    for given, r in zip([acceptance] if isinstance(acceptance, str) else acceptance, rows):
        if isinstance(given, str) and r["text"] in known:
            r.update(known[r["text"]])
        argv = r.get("check")
        workflow = r.get("workflow")
        if workflow is not None and (argv or not isinstance(workflow, dict)
                or set(workflow) != {"version", "bundleDigest", "inputsSha256"}
                or not isinstance(workflow["version"], str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]*@v[1-9][0-9]*", workflow["version"])
                or any(not isinstance(workflow[k], str) or not re.fullmatch(r"[0-9a-f]{64}", workflow[k])
                       for k in ("bundleDigest", "inputsSha256"))):
            raise Conflict("a Workflow criterion needs a published version, its content digest and an input digest")
        if argv is not None and (not isinstance(argv, list) or len(argv) > 64
                                 or any(not isinstance(a, str) or not a or "\0" in a for a in argv)):
            raise Conflict("a criterion's check is one command as a list of arguments")
        if argv and any((argv[0].rsplit("/", 1)[-1], *argv[1:len(p)]) == p for p in PROVES_NOTHING):
            raise Conflict("this check succeeds whatever the work looks like, so it proves nothing: " + " ".join(argv))
    return rows


def workflow_check(version, bundle_digest, inputs):
    return {"version": version, "bundleDigest": bundle_digest, "inputsSha256": hashlib.sha256(encode(inputs).encode()).hexdigest()}


def criteria(acceptance, previous=()):
    """Number the criteria. An unchanged one keeps its id across revisions; a retired id is not reused by its successor."""
    known = {c["text"]: c["id"] for c in previous}
    last = max((int(c["id"][1:]) for c in previous), default=0)
    out = []
    for item in items(acceptance):
        if item["text"] not in known:
            last += 1
        out.append({"id": known.get(item["text"]) or "c" + str(last), **item})
    return out


def _row(s, todo_id, where):
    r = s.row("SELECT * FROM goal_revisions WHERE todo_id=? AND " + where + " ORDER BY revision DESC LIMIT 1", (todo_id,))
    return {**r, "criteria": decode(r["criteria"]), "authority": decode(r["authority"])} if r else None


def latest(s, todo_id):
    return _row(s, todo_id, "1")


def current(s, todo_id):
    """The revision in force: the latest one the user confirmed."""
    return _row(s, todo_id, "confirmed_at IS NOT NULL")


def work_revision(s, live):
    """The revision delivery records bind to: where the goal, criteria and spec_ref in force began.

    A change of authority alone starts a new Goal revision but keeps the work done so far."""
    began = live["revision"]
    for r in s.rows("SELECT revision,goal,criteria,spec_ref FROM goal_revisions WHERE todo_id=? AND confirmed_at IS NOT NULL"
                    " AND revision<? ORDER BY revision DESC", (live["todo_id"], live["revision"])):
        if (r["goal"], decode(r["criteria"]), r["spec_ref"]) != (live["goal"], live["criteria"], live["spec_ref"]):
            break
        began = r["revision"]
    return began


def draft(s, todo_id):
    return _row(s, todo_id, "confirmed_at IS NULL AND discarded_at IS NULL")


def fields(s, todo_id):
    """What `Store.todo` shows. An unconfirmed Goal shows its latest text but grants no authority."""
    live, open_draft = current(s, todo_id), draft(s, todo_id)
    shown = live or open_draft or latest(s, todo_id)
    return {"goal": shown["goal"], "criteria": shown["criteria"],
            "acceptance": "\n".join(c["text"] for c in shown["criteria"]), "spec_ref": shown["spec_ref"],
            "authority": live["authority"] if live else [], "goal_revision": live["revision"] if live else None,
            "work_revision": work_revision(s, live) if live else None,
            "acceptance_pipeline": live["acceptance_pipeline"] if live else None,
            "goal_draft": {k: open_draft[k] for k in ("revision", "goal", "criteria", "spec_ref", "authority", "basis", "created")}
                          if open_draft else None}


def write(s, todo_id, goal, wanted, spec_ref, authority, proposed_by, basis="", confirmed=False, relayed=None):
    """Inside a tx: append the next revision. It replaces an open draft.

    `relayed` is the Todo whose change the Chief, not the user, puts in force: that carries the user's
    acceptance grant over, and neither renews one the user took back nor reads a new one."""
    from . import acceptance
    if not goal.strip():
        raise Conflict("goal and acceptance are required")
    last = latest(s, todo_id)
    number = last["revision"] + 1 if last else 1
    # Ids stay unique over the whole history, and a returning criterion gets its own id back.
    seen = {c["id"]: c for r in s.rows("SELECT criteria FROM goal_revisions WHERE todo_id=? ORDER BY revision", (todo_id,))
            for c in decode(r["criteria"])}
    replaced = draft(s, todo_id)
    if replaced:
        settle(s, todo_id, replaced["revision"], "discarded_at")
    s.db.execute("INSERT INTO goal_revisions(todo_id,revision,goal,criteria,spec_ref,authority,proposed_by,basis,created,confirmed_at,acceptance_pipeline)"
                 " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                 (todo_id, number, goal, encode(criteria(wanted, seen.values())), spec_ref, encode(list(authority)),
                  proposed_by, basis, now(), now() if confirmed else None,
                  None if not confirmed or relayed and acceptance.sent_back(s, relayed) else
                  relayed["acceptance_pipeline"] if relayed else acceptance.grant(s, todo_id)))
    return number


def settle(s, todo_id, revision, column):
    """Inside a tx: confirm or discard exactly the open draft the user read."""
    open_draft = draft(s, todo_id)
    if not open_draft or open_draft["revision"] != revision:
        raise Conflict("goal revision %s is not the open draft; read the Goal again" % revision)
    from . import acceptance
    s.db.execute("UPDATE goal_revisions SET " + column + "=?,acceptance_pipeline=? WHERE todo_id=? AND revision=?",
                 (now(), acceptance.grant(s, todo_id) if column == "confirmed_at" else None, todo_id, revision))
    s.db.execute("UPDATE outbox SET seen=1 WHERE id=?", ("goal:%s:%d" % (todo_id, revision),))
    return open_draft


def state(t):
    """The Goal state is derived, never stored."""
    from .acceptance import met
    if t["status"] == "cancelled":
        return "cancelled"
    if t["goal_revision"] is None:
        return "review" if t["goal_draft"] else "aligning"
    if t["status"] == "completed":
        return "complete"
    if t["mode"] == "paused":
        return "paused"
    if t["decision_kind"] == "accept" or not t["decision"] and t["status"] != "blocked" and all(map(met, t["criterion_evidence"])):
        return "acceptance"
    return "needs_you" if t["decision"] or t["status"] == "blocked" else "running"
