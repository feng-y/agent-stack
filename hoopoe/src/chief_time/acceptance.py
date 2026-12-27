"""Which criteria of the Goal in force are proven, and who may accept it.

Core's own command runs and the user's word are stored here. A Review verdict stays in the record
that owns it and is only read. Every reader goes through `read`, which never returns evidence of an
earlier Goal or of a candidate that has been replaced.
"""
import hashlib
import re
import subprocess
from pathlib import Path

from .store import Conflict, decode, encode, now

DDL = """
CREATE TABLE IF NOT EXISTS criterion_evidence (
  id TEXT PRIMARY KEY, todo_id TEXT NOT NULL REFERENCES todos(id), goal_revision INTEGER NOT NULL,
  criterion TEXT NOT NULL, method TEXT NOT NULL CHECK(method IN ('command','person')),
  result TEXT NOT NULL CHECK(result IN ('passed','failed','waived')),
  candidate TEXT, workspace TEXT, repository TEXT, proof TEXT NOT NULL, created REAL NOT NULL,
  CHECK(method='person' OR (candidate IS NOT NULL AND workspace IS NOT NULL AND repository IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS criterion_evidence_goal ON criterion_evidence(todo_id,goal_revision);
CREATE INDEX IF NOT EXISTS inbox_todo_kind ON inbox(todo_id,kind);
"""
DIRTY = "工作区有未提交的改动"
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


def sent_back(s, t):
    """The user sent this Goal back. Accepting it stays theirs until they confirm the Goal again."""
    return bool(s.row("SELECT 1 FROM decisions d JOIN goal_revisions g ON g.todo_id=d.todo_id AND g.revision=? WHERE d.todo_id=?"
                      " AND d.kind='accept' AND d.state='answered' AND d.answer<>? AND d.updated>g.confirmed_at",
                      (t["goal_revision"], t["id"], ACCEPT)))


def chief_may_accept(s, t):
    """The grant was pinned by the confirmed Goal and is still bound: a later Pipeline cannot widen it.
    It covers only a fully proven Goal, all of it on the one commit that passed an independent Review in a place
    Core knows; anything else is the user's to judge."""
    if t["acceptance_pipeline"] is None or t["acceptance_pipeline"] != grant(s, t["id"]) or not home(s, t):
        return False
    if sent_back(s, t):
        return False
    rows = current(s, t)
    return (all(map(met, rows)) and not any(r.get("workflow") for r in rows)
            and rows[0]["reviewed"] is not None and rows[0]["reviewed"] == rows[0]["basis"])


def _reviews(s, t):
    from .delivery import MERGED_AFTER_PASS, contract
    basis = (t["work_revision"], contract(t))
    out = [{"candidate": r["head_sha"], "verdict": "failed" if r["state"] == "failed" else "passed", "created": r["updated"], "workspace": None, "repository": None, "ref": "review:" + r["id"]}
           for r in s.rows("SELECT id,head_sha,state,updated FROM delivery_reviews WHERE todo_id=? AND goal_revision=? AND contract=?"
                           " AND (state IN ('passed','failed') OR state='invalidated' AND reason=?) ORDER BY updated DESC,rowid DESC LIMIT 1",
                           (t["id"], *basis, MERGED_AFTER_PASS))]
    for r in s.rows("SELECT id,payload,created FROM inbox WHERE todo_id=? AND kind IN (?,?,?)", (t["id"], *RECEIPTS)):
        p = decode(r["payload"])
        if (p.get("goal_revision"), p.get("contract")) == basis:
            out.append({"candidate": p["candidate"], "verdict": p.get("verdict"), "created": r["created"],
                        "workspace": p["workspace"], "repository": p["repository"], "ref": r["id"], "answer": p.get("reviewed_answer"),
                        "criterionLines": p.get("criterionLines", {})})
    return out


def _heads(rows, reviews):
    """The current commit of each repository: the one the newest Review, Pipeline receipt or check of it names.

    A Review of an MR head names no repository. It speaks for the one that has the commit."""
    from .lifecycle import _read
    places = {r["repository"] for r in [*rows, *reviews]} - {None}
    heads = {}
    for r in sorted([*rows, *reviews], key=lambda r: r["created"]):
        if r["repository"] is None:
            r["repository"] = next((p for p in sorted(places) if _read(p, "cat-file", "-e", r["candidate"] + "^{commit}") is not None), "")
        heads[r["repository"]] = r["candidate"]
    return heads


def read(s, t):
    """One row per criterion of the Goal in force: its evidence for the current commit, or none.

    `basis` names the commits the rows were judged on and `reviewed` the one an independent Review passed.
    Reopening a Goal starts its evidence anew. So does a repair of a written answer: the commit stays the same, the delivery does not."""
    repaired = s.row("SELECT MAX(created) AS at FROM inbox WHERE todo_id=? AND kind='pipeline.native_repair_requested'"
                     " AND json_extract(payload,'$.answer') IS NOT NULL", (t["id"],))
    since = max(t["reopened"] or 0, repaired["at"] or 0)
    rows = [r for r in s.rows("SELECT * FROM criterion_evidence WHERE todo_id=? AND goal_revision=? ORDER BY created,rowid",
                              (t["id"], t["work_revision"])) if r["created"] > since]
    reviews = _reviews(s, t)
    heads = _heads([r for r in rows if r["method"] == "command"], reviews)
    basis = " ".join(sorted(set(heads.values()))) or None
    verdict = max((r for r in reviews if r["verdict"] and r["created"] > since and heads[r["repository"]] == r["candidate"]),
                  key=lambda r: r["created"], default=None)
    reviewed = verdict["candidate"] if verdict and verdict["verdict"] == "passed" else None
    review_exists = any(r["verdict"] for r in reviews) or bool(s.row(
        "SELECT 1 FROM delivery_reviews WHERE todo_id=? AND goal_revision=?", (t["id"], t["work_revision"])))
    # An overall PASS is unambiguous only when exactly one criterion relies on Review.
    review = None if reviewed and sum(not (c.get("check") or c.get("workflow")) for c in t["criteria"]) > 1 else verdict
    workflow = {}
    if any(c.get("workflow") for c in t["criteria"]):
        for r in s.rows("SELECT id,payload FROM inbox WHERE todo_id=? AND kind='workflow.receipt' AND created>?"
                        " ORDER BY created,rowid", (t["id"], since)):
            p = decode(r["payload"])
            if (p.get("workRevision") == t["work_revision"] and p.get("reopened") == t["reopened"]
                    and p.get("status") in ("succeeded", "failed", "cancelled")):
                workflow[(p["criterion"], p["workflow"])] = {
                    "id": r["id"], "method": "workflow", "result": "passed" if p["status"] == "succeeded" else "failed",
                    "candidate": None, "workspace": None}
    out = []
    for c in t["criteria"]:
        own = [r for r in reversed(rows) if r["criterion"] == c["id"]]
        person = next((r for r in own if r["method"] == "person" and r["candidate"] == basis), None)
        command = next((r for r in own if r["method"] == "command" and heads[r["repository"]] == r["candidate"]), None)
        line = verdict.get("criterionLines", {}).get(c["id"]) if reviewed else None
        scoped = {**verdict, "ref": verdict["ref"] + "#L" + str(line)} if line else review
        if c.get("workflow"):
            found = person or workflow.get((c["id"], c["workflow"]["version"]))
            method = "workflow"
        elif c.get("check"):
            found, method = person or command, "command"
        else:
            found, method = person or scoped, "review"
        if found is None:
            result, ref = None, None
        elif "method" in found:
            result, method, ref = found["result"], found["method"], found["id"]
        else:
            result, method, ref = "passed" if found["verdict"] == "passed" else "failed", "review", found["ref"]
        out.append({**c, "result": result, "method": method, "ref": ref, "basis": basis, "reviewed": reviewed,
                    "review_exists": review_exists,
                    "why": decode(found["proof"]).get("why") if found and "proof" in found else None,
                    "candidate": found["candidate"] if found else None, "workspace": found["workspace"] if found else None})
    if reviewed and verdict.get("answer"):
        for row in out:
            row["answer_turn"] = verdict["answer"]
    return out


def met(row):
    return row["result"] in ("passed", "waived")


def describe(row):
    if row["result"] == "waived":
        state = "用户接受未满足"
    elif row["method"] == "person":
        state = "用户已确认"
    elif row["method"] == "workflow":
        state = "Workflow " + row["workflow"]["version"]
        state += {"passed": " 通过", "failed": " 未通过", None: " 没有结果"}[row["result"]]
        if row["ref"]:
            state += " [" + row["ref"] + "]"
    else:
        what = "命令 " + " ".join(row["check"]) if row["method"] == "command" else "独立 Review"
        state = what + {"passed": " 通过", "failed": " 未通过", None: " 没有结果"}[row["result"]]
        state += " @" + row["candidate"][:12] if row["result"] else ""
        state += " 于 " + row["workspace"] if row["result"] and row["method"] == "command" else ""
        state += "，" + row["why"] if row["why"] else ""
    return "%s「%s」：%s" % (row["id"], row["text"], state)


def checklist(rows):
    """What the user is asked to judge."""
    lines = [describe(r) for r in rows]
    if rows[0]["review_exists"] and rows[0]["reviewed"] != rows[0]["basis"]:
        lines.append("注意：当前提交没有通过独立 Review")
    return lines


def refuse(rows):
    if rows:
        raise Conflict("these criteria have no qualified evidence: " + "; ".join(describe(r) for r in rows))


def _state(workspace):
    from .lifecycle import _read
    if not Path(workspace).is_dir():
        return None, None
    try:
        return _read(workspace, "rev-parse", "HEAD"), _read(workspace, "status", "--porcelain")
    except (OSError, subprocess.SubprocessError):
        return None, None  # a workspace that does not answer proves nothing, and must not take every reader down


def home(s, t):
    """Where this Todo's work lives: its owned worktrees, or else its project's checkout. Empty when Core knows neither."""
    from .lifecycle import _read
    owned = {r["path"] for r in s.rows("SELECT path FROM worktrees WHERE todo_id=? AND state='owned'", (t["id"],))}
    top = _read(t["project"], "rev-parse", "--show-toplevel") if not owned and Path(t["project"] or "").is_absolute() else None
    return owned or ({top} if top else set())


def current(s, t):
    return assess(s, t)[0]


def assess(s, t):
    """`read`, with every proof that names a workspace checked against what that workspace holds now."""
    rows, seen = read(s, t), {}
    for r in rows:
        path = r["workspace"]
        if path and path not in seen:
            seen[path] = _state(path)
        if path and seen[path][0] != r["candidate"]:
            r["result"] = r["why"] = None
        elif path and seen[path][1] != "" and r["result"] != "failed":
            r["result"], r["why"] = "failed", DIRTY
    if rows and rows[0].get("answer_turn"):
        from .native_pipeline import _recorded_answer
        try:
            answer = _recorded_answer(s, t["id"], rows[0]["answer_turn"])
        except Conflict as exc:
            for row in rows:
                row["reviewed"] = None
                if row["method"] == "review":
                    row["result"], row["why"] = "failed", str(exc)
        else:
            if all(head == rows[0]["reviewed"] and status == "" for head, status in seen.values()):
                return rows, answer
    return rows, None


def digest(rows):
    """What the user saw when they accepted: each criterion, its result and the commit it holds for."""
    return hashlib.sha256(encode([rows[0]["basis"], checklist(rows)]).encode()).hexdigest()


def ready(s, t, rows):
    """Whether accepting now would complete the Goal; a proven Goal may still have Pipeline stages or a dependency open."""
    from .pipeline import guard_completion
    from .rook import completion_ready
    if (t["goal_revision"] is None or t["status"] in ("completed", "cancelled", "blocked") or t["mode"] == "paused" or t["decision"]
            or t["unmet_dependencies"] or s.transferred_out(t["id"]) or not all(map(met, rows))
            or s.row("SELECT 1 FROM actions WHERE todo_id=? AND state='unknown'", (t["id"],))):
        return False
    try:
        guard_completion(s, t, t)
        completion_ready(s, t, fresh_only=False)
    except Conflict:
        return False
    return True


def record_checks(s, t, results, candidate, workspace, source):
    """Inside a tx: Core ran these commands on `candidate`; a `why` says what keeps a run from proving it. Each criterion takes the run of its own check."""
    from .lifecycle import _common
    for c in t["criteria"]:
        for r in results:
            if c.get("check") == r["argv"]:
                key = hashlib.sha256(encode([t["id"], t["work_revision"], c["id"], candidate, source, r["exit"], r.get("why")]).encode()).hexdigest()
                s.db.execute("INSERT OR IGNORE INTO criterion_evidence VALUES(?,?,?,?,'command',?,?,?,?,?,?)",
                             (key, t["id"], t["work_revision"], c["id"], "passed" if r["exit"] == 0 and not r.get("why") else "failed",
                              candidate, str(workspace), _common(workspace), encode({"source": source, **r}), now()))


UNITTEST = (("python3", "-m", "unittest"), ("python3", "-B", "-m", "unittest"))
TEST_COMMANDS = (*UNITTEST, ("python3", "-m", "pytest"), ("pytest",), ("node", "--test"), ("npm", "test"))


def is_test_command(argv):
    return (any(tuple(argv[:len(prefix)]) == prefix for prefix in TEST_COMMANDS)
            and not set(argv).intersection({"-h", "--help", "--version", "--collect-only", "--co", "--dry-run", "--listTests"}))


NO_TESTS = "unittest 没有运行任何测试"


def empty_unittest(argv, tail):
    if tuple(argv[:3]) != ("python3", "-m", "unittest") and tuple(argv[:4]) != ("python3", "-B", "-m", "unittest"):
        return False
    counts = re.findall(r"(?m)^-{70}\r?\nRan (\d+) tests? in [0-9.]+s\r?$", tail)
    return bool(counts) and counts[-1] == "0"


def run_check(s, todo_id, argv, workspace, source, runner):
    """Run one command and keep it as evidence when it is a criterion's check. The receipt says why it is not."""
    before, t = _state(workspace), s.todo(todo_id)
    result = runner(argv, workspace)
    if result["exit"] == 0 and empty_unittest(argv, result.get("tail", "")):
        result = {**result, "why": NO_TESTS}
    after = _state(workspace)
    if before[0] and after[0] != before[0]:
        return {**result, "evidence": "not recorded: the commit changed during the check, from %s to %s" % (before[0][:12], (after[0] or "none")[:12])}
    if (source and is_test_command(argv)
            and s.row("SELECT 1 FROM worktrees WHERE path=? AND todo_id=? AND state='owned'", (str(workspace), todo_id))
            and s.row("SELECT 1 FROM inbox WHERE id=?", ("direct-runtime:" + todo_id,))):
        with s.tx():
            ident = "chief-test:" + source
            s._event(ident, todo_id, "chief.test", {"workspace": str(workspace), "revision": t["work_revision"],
                     "candidate": before[0], "argv": argv, "exit": result["exit"] if before == after and before[1] == ""
                     and not result.get("why") else None})
            s.db.execute("UPDATE inbox SET settled=1 WHERE id=?", (ident,))
    if not any(c.get("check") == argv for c in t["criteria"]):
        return result
    from .lifecycle import _read
    top, places = _read(workspace, "rev-parse", "--show-toplevel"), home(s, t)
    if places and top not in places:
        return {**result, "evidence": "not recorded: the command must run in " + " or ".join(sorted(places))}
    if not before[0]:
        return {**result, "evidence": "not recorded: the check needs a committed candidate"}
    if before[1] != "":
        result = {**result, "why": DIRTY}
    elif result["exit"] is None:
        result = {**result, "why": "命令没有得出结果"}
    elif after != before:
        result = {**result, "why": "命令改动了工作区"}
    with s.tx():
        if s.todo(todo_id)["work_revision"] != t["work_revision"]:
            return {**result, "evidence": "not recorded: the Goal changed during the check"}
        record_checks(s, t, [{"argv": argv, **result}], after[0], top, source)
    return {**result, "candidate": after[0], "evidence": "recorded"}


def by_person(s, t, rows, proof, waive=False):
    """Inside a tx: the user's own word on criteria, for the candidate they were shown."""
    for r in rows:
        result = "waived" if waive else "passed"
        key = hashlib.sha256(encode([t["id"], t["work_revision"], r["id"], r["basis"], result, proof, t["reopened"]]).encode()).hexdigest()
        s.db.execute("INSERT OR IGNORE INTO criterion_evidence VALUES(?,?,?,?,'person',?,?,NULL,NULL,?,?)",
                     (key, t["id"], t["work_revision"], r["id"], result, r["basis"], encode(proof), now()))


def needs_work(rows):
    """What a request for the user's acceptance may not leave open: a check that Core has not run on this commit."""
    return [r for r in rows if (r.get("check") or r.get("workflow")) and r["result"] is None]
