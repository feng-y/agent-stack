"""Which criteria of the Goal in force are proven, and who may accept it.

Core's own command runs and the user's word are stored here. A Review verdict stays in the record
that owns it and is only read. Every reader goes through `read`, which never returns evidence of an
earlier Goal or of a candidate that has been replaced.
"""
import hashlib
import subprocess
from pathlib import Path

from .store import Conflict, decode, encode, now

DDL = """
CREATE TABLE IF NOT EXISTS criterion_evidence (
  id TEXT PRIMARY KEY, todo_id TEXT NOT NULL REFERENCES todos(id), goal_revision INTEGER NOT NULL,
  criterion TEXT NOT NULL, method TEXT NOT NULL CHECK(method IN ('command','person')),
  result TEXT NOT NULL CHECK(result IN ('passed','failed','waived')),
  candidate TEXT, workspace TEXT, proof TEXT NOT NULL, created REAL NOT NULL,
  CHECK(method='person' OR (candidate IS NOT NULL AND workspace IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS criterion_evidence_goal ON criterion_evidence(todo_id,goal_revision);
CREATE INDEX IF NOT EXISTS inbox_todo_kind ON inbox(todo_id,kind);
"""
ACCEPT, REJECT = "验收通过", "暂不通过"
RECEIPTS = ("pipeline.native_verified", "pipeline.native_local_review", "pipeline.native_review_verdict")


def grant(s, todo_id):
    """The user's Pipeline that lets the Chief accept this Todo's Goal, read when the Goal is confirmed."""
    from . import handoff, pipeline
    binding = handoff.meta(s.root).get("pipeline")
    if (pipeline.valid_binding(binding) and binding.get("ownerTodoId") == todo_id
            and binding.get("chiefAccepts") is True):
        return binding["id"]
    return None


def chief_may_accept(s, t):
    """Pinned by the confirmed Goal and still bound: a later Pipeline cannot widen it."""
    return t["acceptance_pipeline"] is not None and t["acceptance_pipeline"] == grant(s, t["id"])


def _reviews(s, t):
    from .delivery import contract
    basis = (t["work_revision"], contract(t))
    out = [{"candidate": r["head_sha"], "verdict": r["state"], "created": r["updated"], "workspace": None, "ref": "review:" + r["id"]}
           for r in s.rows("SELECT id,head_sha,state,updated FROM delivery_reviews WHERE todo_id=? AND goal_revision=? AND contract=?"
                           " AND state IN ('passed','failed')", (t["id"], *basis))]
    for r in s.rows("SELECT id,payload,created FROM inbox WHERE todo_id=? AND kind IN (?,?,?)", (t["id"], *RECEIPTS)):
        p = decode(r["payload"])
        if (p.get("goal_revision"), p.get("contract")) == basis:
            out.append({"candidate": p["candidate"], "verdict": p.get("verdict"), "created": r["created"],
                        "workspace": p.get("workspace"), "ref": r["id"]})
    return out


def read(s, t):
    """One row per criterion of the Goal in force: its evidence for the current candidate, or none."""
    rows = s.rows("SELECT * FROM criterion_evidence WHERE todo_id=? AND goal_revision=? ORDER BY created,rowid",
                  (t["id"], t["work_revision"]))
    reviews = sorted(_reviews(s, t), key=lambda r: r["created"])
    seen = sorted([r for r in rows if r["method"] == "command"] + reviews, key=lambda r: r["created"])
    candidate = seen[-1]["candidate"] if seen else None
    verdict = next((r for r in reversed(reviews) if r["candidate"] == candidate and r["verdict"]), None)
    out = []
    for c in t["criteria"]:
        own = [r for r in rows if r["criterion"] == c["id"] and r["candidate"] == candidate]
        person = next((r for r in reversed(own) if r["method"] == "person"), None)
        command = next((r for r in reversed(own) if r["method"] == "command"), None)
        found = person or command if c.get("check") else person or verdict
        if found is None:
            result, method, ref = None, "command" if c.get("check") else "review", None
        elif "method" in found:
            result, method, ref = found["result"], found["method"], found["id"]
        else:
            result, method, ref = "passed" if found["verdict"] == "passed" else "failed", "review", found["ref"]
        out.append({**c, "result": result, "method": method, "ref": ref, "candidate": candidate,
                    "workspace": found["workspace"] if found else None})
    return out


def met(row):
    return row["result"] in ("passed", "waived")


def describe(row):
    if row["result"] == "waived":
        state = "用户接受未满足"
    elif row["method"] == "person":
        state = "用户已确认"
    else:
        what = "命令 " + " ".join(row["check"]) if row["method"] == "command" else "独立 Review"
        state = what + {"passed": " 通过", "failed": " 未通过", None: " 没有结果"}[row["result"]]
        state += " @" + row["candidate"][:12] if row["result"] else ""
    return "%s「%s」：%s" % (row["id"], row["text"], state)


def refuse(rows):
    if rows:
        raise Conflict("these criteria have no qualified evidence: " + "; ".join(describe(r) for r in rows))


def _state(workspace):
    from .lifecycle import _read
    if not Path(workspace).is_dir():
        return None, None
    return _read(workspace, "rev-parse", "HEAD"), _read(workspace, "status", "--porcelain")


def current(s, t):
    """`read`, with every proof that names a workspace checked against what that workspace holds now."""
    rows, seen = read(s, t), {}
    for r in rows:
        path = r["workspace"]
        if path and path not in seen:
            seen[path] = _state(path)
        if path and seen[path] != (r["candidate"], ""):
            r["result"] = None
    return rows


def record_checks(s, t, results, candidate, workspace, source):
    """Inside a tx: Core ran these commands on a clean `candidate`. Each criterion takes the run of its own check."""
    for c in t["criteria"]:
        for r in results:
            if c.get("check") == r["argv"]:
                key = hashlib.sha256(encode([t["id"], t["work_revision"], c["id"], candidate, source]).encode()).hexdigest()
                s.db.execute("INSERT OR IGNORE INTO criterion_evidence VALUES(?,?,?,?,'command',?,?,?,?,?)",
                             (key, t["id"], t["work_revision"], c["id"], "passed" if r["exit"] == 0 else "failed",
                              candidate, str(workspace), encode({"source": source, **r}), now()))


def run_check(s, todo_id, argv, workspace, source, runner):
    """Run one command and keep it as evidence when it is a criterion's check. The receipt says why it is not."""
    before, t = _state(workspace), s.todo(todo_id)
    result = runner(argv, workspace)
    if not any(c.get("check") == argv for c in t["criteria"]):
        return result
    if result["exit"] is None:
        return {**result, "evidence": "not recorded: the command has no result"}
    if not before[0] or before[1] != "" or _state(workspace) != before:
        return {**result, "evidence": "not recorded: the check needs a clean committed candidate that it does not change"}
    with s.tx():
        if s.todo(todo_id)["work_revision"] != t["work_revision"]:
            return {**result, "evidence": "not recorded: the Goal changed during the check"}
        record_checks(s, t, [{"argv": argv, **result}], before[0], workspace, source)
    return {**result, "candidate": before[0], "evidence": "recorded"}


def by_person(s, t, rows, proof, result="passed"):
    """Inside a tx: the user's own word on criteria, for the candidate they were shown."""
    for r in rows:
        key = hashlib.sha256(encode([t["id"], t["work_revision"], r["id"], r["candidate"], result, proof]).encode()).hexdigest()
        s.db.execute("INSERT OR IGNORE INTO criterion_evidence VALUES(?,?,?,?,'person',?,?,NULL,?,?)",
                     (key, t["id"], t["work_revision"], r["id"], result, r["candidate"], encode(proof), now()))


def needs_work(rows):
    """What a request for the user's acceptance may not leave open: a check Core can run, or a failed Review."""
    return [r for r in rows if not met(r) and (r.get("check") or r["result"] == "failed")]
