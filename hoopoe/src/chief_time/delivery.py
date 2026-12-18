"""Version-bound independent review and authorized GitLab MR or GitHub PR delivery.

The remote forge owns head/target/check/merge facts; group_native owns the
reviewer's words; the actions ledger owns the merge effect. This module only
binds them together and adds no second merge engine or effect state machine.
GhTransport normalizes a GitHub PR into the GitLab MR vocabulary the gates use.
"""
import hashlib
import json
import re
import shutil
import subprocess
import time
import uuid
from urllib.parse import quote, urlparse

from .store import Conflict, now, encode, decode
from .bridge import action_key

DDL = """
CREATE TABLE IF NOT EXISTS delivery_targets (
  todo_id TEXT PRIMARY KEY REFERENCES todos(id),
  host TEXT NOT NULL, project TEXT NOT NULL, mr INTEGER NOT NULL CHECK(mr>0),
  required_checks TEXT NOT NULL, registered REAL NOT NULL,
  UNIQUE(host,project,mr)
);
CREATE TABLE IF NOT EXISTS delivery_reviews (
  id TEXT PRIMARY KEY, todo_id TEXT NOT NULL REFERENCES todos(id),
  target TEXT NOT NULL, head_sha TEXT NOT NULL, target_branch TEXT NOT NULL,
  base_sha TEXT NOT NULL, contract TEXT NOT NULL, reviewer TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('open','passed','failed','invalidated')),
  message_id TEXT, reason TEXT, created REAL NOT NULL, updated REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_live_review ON delivery_reviews(todo_id)
 WHERE state IN ('open','passed');
"""

SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
HOST = re.compile(r"(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+")
PROJECT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)+")
VERDICT = re.compile(r"\[chief-review:([0-9a-f]{32}) sha=([0-9a-f]{40}(?:[0-9a-f]{24})?) verdict=(pass|fail)\]")
# The forge rejects these before merging; anything else after the call is unknown.
REJECTED = {401, 403, 404, 405, 406, 409, 422}
# shortcut: the forge is derived from the host, so a GHES host fails closed at the URL check; register an explicit forge when one is needed.
GITHUB = "github.com"


class TransportError(RuntimeError):
    pass


class GateBlocked(Conflict):
    """A merge gate is blocked; `stale=False` means the check could not be read, so the Ask survives."""

    def __init__(self, message, stale=True):
        super().__init__(message)
        self.stale = stale


class GlabTransport:
    """Reads and the one merge call through the user's installed, authenticated glab."""

    def __init__(self, executable=None):
        self.executable = executable or shutil.which("glab") or "glab"

    def _run(self, host, args, timeout):
        return subprocess.run([self.executable, "api", "--hostname", host, *args],
                              capture_output=True, text=True, timeout=timeout)

    def _get(self, host, path, *extra):
        try:
            p = self._run(host, [path, *extra], 60)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise TransportError(str(e)) from e
        if p.returncode:
            raise TransportError((p.stderr or p.stdout or "api call failed").strip()[-300:])
        try:
            return json.loads(p.stdout)
        except ValueError as e:
            raise TransportError("api returned non-JSON") from e

    def mr(self, host, project, iid):
        return self._get(host, f"projects/{quote(project, safe='')}/merge_requests/{iid}")

    def jobs(self, host, project, pipeline_id):
        return self._get(host, f"projects/{quote(project, safe='')}/pipelines/{pipeline_id}/jobs?per_page=100", "--paginate")

    def _put(self, host, path, sha):
        """Return (HTTP status or None, body, response head). None means no status was observed."""
        try:
            p = self._run(host, ["-i", "-X", "PUT", path, "-f", "sha=" + sha], 120)
        except (OSError, subprocess.TimeoutExpired) as e:
            return None, {"error": str(e)}, ""
        m = re.match(r"HTTP/[\d.]+ (\d{3})", p.stdout)
        if not m:
            return None, {"error": (p.stderr or p.stdout or "no HTTP status").strip()[-300:]}, ""
        parts = re.split(r"\r?\n\r?\n", p.stdout, maxsplit=1)
        try:
            body = json.loads(parts[1]) if len(parts) > 1 else None
        except ValueError:
            body = None
        return int(m.group(1)), body, parts[0]

    def merge(self, host, project, iid, sha):
        """Return (HTTP status or None, body). None means no status was observed."""
        return self._put(host, f"projects/{quote(project, safe='')}/merge_requests/{iid}/merge", sha)[:2]

    def mrs(self, host, project, branch):
        """Open MRs whose source is `branch`."""
        return self._get(host, f"projects/{quote(project, safe='')}/merge_requests?state=opened&per_page=100"
                               f"&source_branch={quote(branch, safe='')}")

    def create_mr(self, host, project, branch, target_branch, title):
        return self._get(host, f"projects/{quote(project, safe='')}/merge_requests", "-X", "POST",
                         "-f", "source_branch=" + branch, "-f", "target_branch=" + target_branch, "-f", "title=" + title)


class GhTransport(GlabTransport):
    """The same reads and merge through the user's installed, authenticated gh (its `api` matches glab's),
    normalized into the GitLab MR vocabulary: a PR's head SHA stands in for the pipeline id."""

    MERGEABLE = {"clean", "has_hooks", "unstable"}

    def __init__(self, executable=None, sleep=time.sleep):
        self.executable = executable or shutil.which("gh") or "gh"
        self.sleep = sleep

    def mr(self, host, project, number):
        path = f"repos/{project}/pulls/{number}"
        pr = self._get(host, path)
        for _ in range(3):  # GitHub computes mergeability lazily; the first read of an open PR is often null
            if not isinstance(pr, dict) or pr.get("state") != "open" or pr.get("mergeable") is not None:
                break
            self.sleep(2)
            pr = self._get(host, path)
        if not isinstance(pr, dict):
            raise TransportError("pull request response is not an object")
        head, base = pr.get("head") or {}, pr.get("base") or {}
        if (base.get("repo") or {}).get("full_name") != project:
            raise TransportError("pull request base repository is not " + project)
        mb = self._get(host, f"repos/{project}/compare/{quote(str(base.get('ref')), safe='/')}...{head.get('sha')}",
                       "--jq", ".merge_base_commit")
        merged = bool(pr.get("merged_at"))
        return {"iid": pr.get("number"), "state": "opened" if pr.get("state") == "open" else "merged" if merged else "closed",
                "sha": head.get("sha"), "target_branch": base.get("ref"), "web_url": pr.get("html_url"),
                "diff_refs": {"base_sha": mb.get("sha") if isinstance(mb, dict) else None},
                "detailed_merge_status": "draft" if pr.get("draft") else "mergeable" if (
                    pr.get("mergeable") is True and pr.get("mergeable_state") in self.MERGEABLE) else pr.get("mergeable_state"),
                "head_pipeline": {"id": head.get("sha"), "sha": head.get("sha")},
                "merge_commit_sha": pr.get("merge_commit_sha") if merged else None, "merged_at": pr.get("merged_at")}

    def jobs(self, host, project, sha):
        """Check runs and commit statuses of one head SHA as GitLab-shaped jobs; same-named ones stay duplicates."""
        runs = self._get(host, f"repos/{project}/commits/{sha}/check-runs?per_page=100", "--paginate", "--slurp")
        statuses = self._get(host, f"repos/{project}/commits/{sha}/status?per_page=100", "--paginate", "--slurp")
        return ([{"id": r.get("id"), "name": r.get("name"), "pipeline": {"id": sha}, "commit": {"id": r.get("head_sha")},
                  "status": "success" if (r.get("status"), r.get("conclusion")) == ("completed", "success")
                  else r.get("conclusion") or r.get("status")}
                 for page in runs for r in page.get("check_runs") or []] +
                [{"id": c.get("id"), "name": c.get("context"), "status": c.get("state"),
                  "pipeline": {"id": sha}, "commit": {"id": page.get("sha")}}
                 for page in statuses for c in page.get("statuses") or []])

    def mrs(self, host, project, branch):
        head = quote(project.split("/")[0] + ":" + branch, safe="")
        return [{"iid": p.get("number"), "state": "opened", "sha": (p.get("head") or {}).get("sha"),
                 "target_branch": (p.get("base") or {}).get("ref"), "web_url": p.get("html_url")}
                for p in self._get(host, f"repos/{project}/pulls?state=open&per_page=100&head={head}")]

    def create_mr(self, host, project, branch, target_branch, title):
        return self._get(host, f"repos/{project}/pulls", "-X", "POST",
                         "-f", "head=" + branch, "-f", "base=" + target_branch, "-f", "title=" + title)

    def merge(self, host, project, number, sha):
        status, body, head = self._put(host, f"repos/{project}/pulls/{number}/merge", sha)
        if status in (401, 403, 404) and isinstance(body, dict):
            m = re.search(r"(?im)^x-accepted-github-permissions:[ \t]*(.*?)\s*$", head)
            if m:
                body["accepted_permissions"] = m.group(1)
        if status != 200 or not isinstance(body, dict) or body.get("merged") is not True:
            return status, body
        # The PUT response `sha` is the merge commit, not the head; confirm both from the PR itself.
        try:
            pr = self.mr(host, project, number)
        except Exception as e:
            return None, {"merge": body, "error": "read-back failed: " + str(e)}
        if pr["state"] == "merged" and pr["sha"] == sha and pr["merge_commit_sha"] == body.get("sha"):
            return 200, pr
        return None, {"merge": body, "read_back": pr, "error": "read-back does not match the merge"}


class Transport:
    """Route each call by host: gh for GitHub, glab for every other host."""

    def _for(self, host):
        return GhTransport() if host == GITHUB else GlabTransport()

    def mr(self, host, *a):
        return self._for(host).mr(host, *a)

    def jobs(self, host, *a):
        return self._for(host).jobs(host, *a)

    def merge(self, host, *a):
        return self._for(host).merge(host, *a)

    def mrs(self, host, *a):
        return self._for(host).mrs(host, *a)

    def create_mr(self, host, *a):
        return self._for(host).create_mr(host, *a)


def contract(t):
    # A linked Rook Spec version (content@revision) is part of the reviewed contract; unlinked Todos keep their hash.
    parts = [t["goal"], t["acceptance"], t["spec_ref"]] + ([t["rook"]["spec_version"]] if t.get("rook") else [])
    return hashlib.sha256(encode(parts).encode()).hexdigest()


def _check_project(host, project):
    if not isinstance(host, str) or not HOST.fullmatch(host):
        raise Conflict("host must be an exact lower-case hostname")
    if not isinstance(project, str) or not PROJECT.fullmatch(project) or ".." in project:
        raise Conflict("project must be an exact namespace/project path")
    if host == GITHUB and project.count("/") != 1:
        raise Conflict("GitHub project must be exactly owner/repo")


def _check_names(required_checks):
    if (not isinstance(required_checks, list) or not required_checks or
            any(not isinstance(c, str) or not c.strip() for c in required_checks) or
            len(set(required_checks)) != len(required_checks)):
        raise Conflict("required checks must be a nonempty list of distinct job names")


def register_target(s, todo_id, host, project, mr, required_checks, read_back=None):
    """Human-only: bind one Todo to one exact MR and its required check names.

    Registration is not merge authority; that is the Todo's separate "merge" scope.
    `read_back` is push_open's read of the MR it opened: a passed branch review whose head,
    target branch, base and contract all match it moves onto the MR; every other review is voided.
    """
    _check_project(host, project)
    if not isinstance(mr, int) or isinstance(mr, bool) or mr <= 0:
        raise Conflict("mr must be a positive MR iid")
    _check_names(required_checks)
    with s.tx():
        s.todo(todo_id)
        if s.row("SELECT id FROM actions WHERE todo_id=? AND kind='merge' AND state IN ('prepared','unknown')",(todo_id,)):
            raise Conflict("reconcile the current merge before changing its target")
        old = s.row("SELECT 1 FROM delivery_targets WHERE todo_id=?", (todo_id,)) and _target_ref(s, todo_id)
        other = s.row("SELECT todo_id FROM delivery_targets WHERE host=? AND project=? AND mr=?", (host, project, mr))
        if other and other["todo_id"] != todo_id:
            raise Conflict("this MR is registered to another Todo")
        s.db.execute("INSERT INTO delivery_targets(todo_id,host,project,mr,required_checks,registered) VALUES(?,?,?,?,?,?)"
                     " ON CONFLICT(todo_id) DO UPDATE SET host=excluded.host,project=excluded.project,mr=excluded.mr,"
                     "required_checks=excluded.required_checks,registered=excluded.registered",
                     (todo_id, host, project, mr, encode(required_checks), now()))
        new = _target_ref(s, todo_id)
        if read_back and read_back.get("state") == "opened":
            b = _binding(s.todo(todo_id), new, read_back)
            for r in s.rows("SELECT * FROM delivery_reviews WHERE todo_id=? AND state='passed'", (todo_id,)):
                c = decode(r["target"])
                if (_is_branch(r["target"]) and (c["host"], c["project"]) == (host, project) and
                        all(r[k] == b[k] for k in ("head_sha", "target_branch", "base_sha", "contract"))):
                    s.db.execute("UPDATE delivery_reviews SET target=?,updated=? WHERE id=?", (new, now(), r["id"]))
        if old != new:
            _invalidate(s, todo_id, {"target": new}, "delivery target changed")
    return target(s, todo_id)


def target(s, todo_id):
    r = s.row("SELECT * FROM delivery_targets WHERE todo_id=?", (todo_id,))
    if not r:
        raise Conflict("no user-registered delivery target for this Todo")
    return {"host": r["host"], "project": r["project"], "mr": r["mr"], "required_checks": decode(r["required_checks"])}


def _target_ref(s, todo_id):
    return encode(target(s, todo_id))


def _registered_ref(s, todo_id):
    return _target_ref(s, todo_id) if s.row("SELECT 1 FROM delivery_targets WHERE todo_id=?", (todo_id,)) else None


def _is_branch(ref):
    """A review bound to a worktree branch before any MR exists, rather than to a registered MR."""
    return "source_branch" in decode(ref)


def _branch_candidate(s, todo_id, host, project, remote, target_branch):
    """The Todo's owned worktree branch head as an MR-shaped candidate, before any push.

    The base is the merge-base with the remote target branch as fetched now, the same commit
    the forge reports as the MR base once the branch is opened against an unchanged target.
    """
    from .lifecycle import _read, checkout_facts, git
    _check_project(host, project)
    if not isinstance(remote, str) or not remote or remote.startswith("-"):
        raise Conflict("remote must be a git remote name or URL")
    if not isinstance(target_branch, str) or git(".", "check-ref-format", "refs/heads/" + target_branch).returncode:
        raise Conflict("target branch must be a valid branch name")
    rows = s.rows("SELECT * FROM worktrees WHERE todo_id=? AND state='owned'", (todo_id,))
    if len(rows) != 1:
        raise Conflict("the Todo needs exactly one owned worktree to review or push")
    w = rows[0]
    facts = checkout_facts(w["repo"], w["path"])
    if not facts or facts["branch"] != w["branch"] or not SHA.fullmatch(facts["head"] or ""):
        raise Conflict("worktree is missing or its owned checkout identity changed")
    p = git(w["path"], "fetch", "--quiet", "--no-tags", remote, "refs/heads/" + target_branch)
    if p.returncode:
        raise Conflict("blocked: cannot fetch the remote target branch: " + p.stderr.strip()[-300:])
    base = _read(w["path"], "merge-base", facts["head"], "FETCH_HEAD")
    if not base:
        raise Conflict("blocked: the branch has no merge base with the remote target branch")
    ref = {"host": host, "project": project, "repo": w["repo"], "remote": remote,
           "source_branch": w["branch"], "target_branch": target_branch}
    return ref, {"sha": facts["head"], "target_branch": target_branch, "diff_refs": {"base_sha": base}}


def _remote_mr(transport, tgt):
    try:
        mr = transport.mr(tgt["host"], tgt["project"], tgt["mr"])
    except Exception as e:
        raise Conflict("blocked: cannot read remote MR: " + str(e)) from e
    if not isinstance(mr, dict):
        raise Conflict("blocked: remote MR response is not an object")
    url = urlparse(str(mr.get("web_url", "")))
    path = f"/{tgt['project']}/pull/{tgt['mr']}" if tgt["host"] == GITHUB else f"/{tgt['project']}/-/merge_requests/{tgt['mr']}"
    if mr.get("iid") != tgt["mr"] or url.hostname != tgt["host"] or url.path != path:
        raise Conflict("blocked: remote MR is not the registered host/project/MR")
    refs = mr.get("diff_refs") or {}
    if not SHA.fullmatch(str(mr.get("sha"))) or not SHA.fullmatch(str(refs.get("base_sha"))) or not mr.get("target_branch"):
        raise Conflict("blocked: remote MR lacks an exact head/base SHA or target branch")
    return mr


def _binding(t, tgt_ref, mr):
    return {"target": tgt_ref, "head_sha": mr["sha"], "target_branch": mr["target_branch"],
            "base_sha": mr["diff_refs"]["base_sha"], "contract": contract(t)}


def _same(r, b):
    return all(r[k] == v for k, v in b.items())


def _invalidate(s, todo_id, binding, reason):
    """Inside a tx: void live reviews that do not bind `binding` (all of them when None)."""
    changed = False
    for r in s.rows("SELECT * FROM delivery_reviews WHERE todo_id=? AND state IN ('open','passed')", (todo_id,)):
        if binding and _same(r, binding):
            continue
        s.db.execute("UPDATE delivery_reviews SET state='invalidated',reason=?,updated=? WHERE id=?", (reason, now(), r["id"]))
        s._event("review-void:" + r["id"], todo_id, "review.invalidated", {"review": r["id"], "reason": reason})
        changed = True
    # A decision that authorized the old candidate is stale with its review. Clear only the
    # merge Ask; a product/scope decision on the same Todo is still the user's to answer.
    if changed:
        s.supersede_decisions(todo_id, reason, kind="merge", bump=True)


def refresh(s, transport, todo_id):
    """Read the actual remote MR and void any live review it no longer matches."""
    tgt = target(s, todo_id)
    mr = _remote_mr(transport, tgt)
    with s.tx():
        if _target_ref(s,todo_id)!=encode(tgt):raise Conflict("delivery target changed during observation")
        if mr.get("state") != "opened":
            # A merged or closed MR cannot be merged again; its review and any
            # authorization Ask are history, not an actionable gate.
            _invalidate(s, todo_id, None, "remote MR is " + str(mr.get("state")))
        else:
            b = _binding(s.todo(todo_id), encode(tgt), mr)
            _invalidate(s, todo_id, b, "candidate head, target or contract changed")
    return mr


def _check_independent(s, todo_id, reviewer):
    w = s.row("SELECT * FROM workers WHERE worker_id=? AND route_state='bound'", (reviewer,))
    if not w:
        raise Conflict("reviewer must be a currently bound Worker")
    rt=s.todo(w["todo_id"])
    if not s.ready(rt) or "send" not in rt["authority"]:
        raise Conflict("reviewer must belong to a currently delegated review goal")
    members = s.rows("SELECT worker_id AS id,binding,native_session FROM workers WHERE todo_id=?"
                     " UNION ALL SELECT member_id,binding,native_session FROM binding_history WHERE todo_id=?",
                     (todo_id, todo_id))
    rb = decode(w["binding"])
    process = lambda b: (b.get("core"), b.get("created_ms"), b.get("pid"))
    if (w["todo_id"] == todo_id or any(m["id"] == reviewer or process(decode(m["binding"])) == process(rb) or
                                       (w["native_session"] and m["native_session"] == w["native_session"]) for m in members)):
        raise Conflict("reviewer is an implementation member of this Todo")


def open_review(s, transport, todo_id, reviewer, branch=None):
    """Bind a review to the actual remote candidate and an independent bound Worker.

    With `branch` = (host, project, remote, target_branch) and no registered MR, the candidate
    is the Todo's worktree branch head before anything is pushed (see push_open).
    Returns the review with `request`, the text to deliver through the existing send action.
    """
    if branch:
        if _registered_ref(s, todo_id):
            raise Conflict("this Todo has a registered MR; review the MR")
        tgt, mr = _branch_candidate(s, todo_id, *branch)
        expected, where = None, f"Branch: {tgt['source_branch']} in {tgt['repo']}"
    else:
        tgt = target(s, todo_id)
        mr = _remote_mr(transport, tgt)
        if mr.get("state") != "opened":
            raise Conflict("blocked: remote MR is " + str(mr.get("state")))
        expected, where = encode(tgt), f"MR: {mr['web_url']}"
    with s.tx():
        t = s.todo(todo_id)
        if _registered_ref(s, todo_id) != expected:
            raise Conflict("delivery target changed during review opening")
        _check_independent(s, todo_id, reviewer)
        b = _binding(t, encode(tgt), mr)
        _invalidate(s, todo_id, b, "candidate head, target or contract changed")
        if any(_same(r, b) for r in s.rows("SELECT * FROM delivery_reviews WHERE todo_id=? AND state='failed'", (todo_id,))):
            raise Conflict("this candidate failed independent review; a new head or contract is required")
        live = s.row("SELECT * FROM delivery_reviews WHERE todo_id=? AND state IN ('open','passed')", (todo_id,))
        if live and live["reviewer"] != reviewer:
            raise Conflict("a live review already binds this candidate to another reviewer")
        if not live:
            rid = uuid.uuid4().hex
            s.db.execute("INSERT INTO delivery_reviews(id,todo_id,target,head_sha,target_branch,base_sha,contract,reviewer,state,created,updated)"
                         " VALUES(?,?,?,?,?,?,?,?,'open',?,?)",
                         (rid, todo_id, b["target"], b["head_sha"], b["target_branch"], b["base_sha"], b["contract"], reviewer, now(), now()))
            live = s.row("SELECT * FROM delivery_reviews WHERE id=?", (rid,))
    live["request"] = (
        f"Independent review {live['id']} for Todo {todo_id}\n"
        f"{where}\nCandidate SHA: {live['head_sha']} -> {live['target_branch']} (base {live['base_sha']})\n"
        f"Goal: {t['goal']}\nAcceptance: {t['acceptance']}\n"
        "Review exactly this SHA against the acceptance. In the reply body state these labelled lines "
        "(write 'none' when a field is empty), then the verdict:\n"
        "Method: <how it was reviewed>\nResult: <what passed or failed; include real check names>\n"
        "Omissions: <not covered, or none>\nRisks: <residual risk, or none>\n"
        "Recommendation: <merge / rework / follow-up>\n"
        f"[chief-review:{live['id']} sha={live['head_sha']} verdict=<pass|fail>]")
    return live


def collect_verdicts(s):
    """Record pass/fail only from a persisted reviewer message naming the review and candidate SHA."""
    recorded = []
    with s.tx():
        for r in s.rows("SELECT * FROM delivery_reviews WHERE state='open' ORDER BY created,id"):
            t = s.todo(r["todo_id"])
            registered = _registered_ref(s, r["todo_id"])
            bound = registered == r["target"] or (registered is None and _is_branch(r["target"]))
            if not bound or contract(t) != r["contract"]:
                _invalidate(s, r["todo_id"], None, "contract or delivery target changed")
                continue
            for m in s.rows("SELECT id,body FROM group_native WHERE worker_id=? AND role='worker'"
                            " AND kind IN ('native_reply','worker_post') AND created>=? AND instr(body,?)>0 ORDER BY created,id",
                            (r["reviewer"], r["created"], "[chief-review:" + r["id"])):
                # Exactly one marker for this review, alone on its line; remarks may follow it.
                marks = [x for x in VERDICT.finditer(m["body"]) if x.group(1) == r["id"]]
                lines = [l.strip() for l in m["body"].strip().splitlines()]
                if len(marks) != 1 or len(lines) < 2 or marks[0].group(0) not in lines:
                    continue
                sha, verdict = marks[0].group(2, 3)
                if sha != r["head_sha"]:
                    continue
                state = "passed" if verdict == "pass" else "failed"
                s.db.execute("UPDATE delivery_reviews SET state=?,message_id=?,updated=? WHERE id=? AND state='open'",
                             (state, m["id"], now(), r["id"]))
                s._event("review:" + r["id"], r["todo_id"], "review.verdict",
                         {"review": r["id"], "state": state, "sha": sha, "message_id": m["id"]})
                recorded.append({"review": r["id"], "state": state, "message_id": m["id"]})
                break
    return recorded


def _verify_checks(transport, tgt, mr):
    if mr.get("detailed_merge_status") != "mergeable":
        raise GateBlocked("blocked: remote merge status is " + str(mr.get("detailed_merge_status")))
    p = mr.get("head_pipeline") or {}
    if not p.get("id") or p.get("sha") != mr["sha"]:
        raise GateBlocked("blocked: no head pipeline for the candidate SHA; required checks cannot be verified")
    try:
        jobs = transport.jobs(tgt["host"], tgt["project"], p["id"])
    except Exception as e:
        raise GateBlocked("blocked: cannot read required checks: " + str(e), stale=False) from e
    verified = {}
    for name in tgt["required_checks"]:
        js = [j for j in jobs or [] if j.get("name") == name]
        if len(js) != 1:
            raise GateBlocked(f"blocked: required check {name!r} is missing or ambiguous")
        j = js[0]
        if (j.get("status") != "success" or (j.get("pipeline") or {}).get("id") != p["id"] or
                (j.get("commit") or {}).get("id") != mr["sha"]):
            raise GateBlocked(f"blocked: required check {name!r} is {j.get('status')} for the candidate")
        verified[name] = j.get("id")
    return {"pipeline": p["id"], "jobs": verified}


PASSED = {"success"}
FAILED = {"failed", "failure", "error", "canceled", "cancelled", "timed_out"}
RUNNING = {"created", "pending", "running", "preparing", "waiting_for_resource", "scheduled",
           "queued", "in_progress", "requested", "waiting"}


def ci_status(s, transport, todo_id, sha):
    """Each required check of the registered target at exactly `sha`: passed, failed, running,
    missing or unreadable. Read only; uses the same MR and head-pipeline reads as the merge gate.

    unreadable means the forge was not read or its answer cannot be classified, never failed or passed.
    """
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise Conflict("sha must be an exact commit id")
    tgt = target(s, todo_id)
    out = {"target": tgt, "sha": sha, "head_sha": None, "pipeline": None, "checks": {}, "error": None}
    unreadable = lambda e: {**out, "checks": {n: "unreadable" for n in tgt["required_checks"]}, "error": e}
    try:
        mr = _remote_mr(transport, tgt)
    except Conflict as e:
        return unreadable(str(e))
    out["head_sha"] = mr["sha"]
    if mr["sha"] != sha:
        return unreadable("remote MR head is " + mr["sha"] + ", so its head pipeline is not this SHA's")
    p = mr.get("head_pipeline") or {}
    if not p.get("id") or p.get("sha") != sha:
        return {**out, "checks": {n: "missing" for n in tgt["required_checks"]}}
    try:
        jobs = transport.jobs(tgt["host"], tgt["project"], p["id"])
    except Exception as e:
        return unreadable("cannot read required checks: " + str(e))
    out["pipeline"] = p["id"]
    for name in tgt["required_checks"]:
        js = [j for j in jobs or [] if j.get("name") == name]
        if not js:
            state = "missing"
        elif len(js) > 1:
            state = "unreadable"  # same-named jobs: no single answer
        elif (js[0].get("pipeline") or {}).get("id") != p["id"] or (js[0].get("commit") or {}).get("id") != sha:
            state = "missing"
        else:
            st = js[0].get("status")
            state = ("passed" if st in PASSED else "failed" if st in FAILED
                     else "running" if st in RUNNING else "unreadable")
        out["checks"][name] = state
    return out


def merge(s, transport, generation, todo_id, wake_id=None, expected=None):
    """Conditionally merge the reviewed exact SHA through the existing actions ledger."""
    tgt = target(s, todo_id)
    mr = refresh(s, transport, todo_id)
    review = s.row("SELECT * FROM delivery_reviews WHERE todo_id=? AND state='passed'", (todo_id,))
    if not review:
        raise Conflict("blocked: no passed independent review for the current candidate")
    if mr.get("state") != "opened":
        raise Conflict("blocked: remote MR is " + str(mr.get("state")))
    try:
        checks = _verify_checks(transport, tgt, mr)
    except GateBlocked as e:
        # A merge Ask is only valid while the gates hold. A read error is not proof the
        # gate failed, so keep the Ask actionable until the check can be read.
        if not e.stale:
            raise
        with s.tx():
            s.supersede_decisions(todo_id, "merge gate is not satisfied; merge Ask is stale", kind="merge", bump=True)
        raise
    t = s.todo(todo_id)
    if expected is not None and t["revision"]!=expected:raise Conflict("Todo revision changed")
    if not _same(review,_binding(t,encode(tgt),mr)) or _target_ref(s,todo_id)!=encode(tgt):
        raise Conflict("review no longer binds the current delivery target")
    ref = {"host": tgt["host"], "project": tgt["project"], "mr": tgt["mr"]}
    intent = {"sha": review["head_sha"], "review": review["id"]}
    key = action_key(todo_id, t["revision"], "merge", ref, intent)
    s.prepare_action(generation, todo_id, t["revision"], key, "merge", ref, intent, wake_id)
    try:
        s.begin_action(key, generation)
    except Conflict:
        s.cancel_action(key, "admission failed before external invocation")
        raise
    try:
        latest=_remote_mr(transport,tgt)
        current=s.todo(todo_id)
        valid=(s.profile()["generation"]==generation and s.profile()["mode"]=="auto"
               and current["revision"]==t["revision"] and s.ready(current)
               and "merge" in current["authority"] and _target_ref(s,todo_id)==encode(tgt)
               and s.row("SELECT state FROM delivery_reviews WHERE id=?",(review["id"],))["state"]=="passed"
               and _same(review,_binding(current,encode(tgt),latest))
               and latest.get("state")=="opened" and latest.get("detailed_merge_status")=="mergeable"
               and (latest.get("head_pipeline") or {}).get("id")==checks["pipeline"])
    except Conflict:
        valid=False
    if not valid:
        s.action_result(key,"absent",{"reason":"review, authority or actual remote target changed before merge invocation"})
        raise Conflict("blocked: recheck review and remote target before merging")
    try:
        status, body = transport.merge(tgt["host"], tgt["project"], tgt["mr"], review["head_sha"])
    except Exception as e:
        status, body = None, {"error": str(e)}
    body = body if isinstance(body, dict) else {"body": body}
    if status == 200 and body.get("state") == "merged" and body.get("sha") == review["head_sha"] and (body.get("merge_commit_sha") or body.get("squash_commit_sha")):
        state = "confirmed"
        receipt = {"remote": "merge response", "sha": body["sha"], "merge_commit_sha": body.get("merge_commit_sha") or body.get("squash_commit_sha"),
                   "web_url": body.get("web_url"), "checks": checks}
    elif status in REJECTED:
        state, receipt = "absent", {"remote": "merge rejected", "status": status, "message": body.get("message")}
        if status in (401, 403, 404):
            receipt["reason"] = "not found or insufficient permission" if status == 404 else "insufficient permission"
            if body.get("accepted_permissions"):
                receipt["accepted_permissions"] = body["accepted_permissions"]
    else:
        state, receipt = "unknown", {"status": status, "response": body, "reconcile": "reconcile_merge"}
    s.action_result(key, state, receipt)
    return {"action": key, "state": state, "receipt": receipt}


def push_open(s, transport, todo_id, required_checks, authorization):
    """Push the Todo's worktree branch at its passed-review SHA and open one MR/PR, as one ledger action.

    Never forces and never merges. The outcome is read back from the remote branch head and the
    open MRs of the source branch (reconcile_push_open); an unreadable outcome stays unknown.
    """
    from .lifecycle import _admit, git
    _check_names(required_checks)
    if _registered_ref(s, todo_id):
        raise Conflict("this Todo already has a delivery target")
    review = s.row("SELECT * FROM delivery_reviews WHERE todo_id=? AND state='passed'", (todo_id,))
    if not review or not _is_branch(review["target"]):
        raise Conflict("blocked: no passed independent review of the branch candidate")
    c = decode(review["target"])
    ref, head = _branch_candidate(s, todo_id, c["host"], c["project"], c["remote"], c["target_branch"])
    with s.tx():
        _invalidate(s, todo_id, _binding(s.todo(todo_id), encode(ref), head), "candidate head, target or contract changed")
    if s.row("SELECT state FROM delivery_reviews WHERE id=?", (review["id"],))["state"] != "passed":
        raise Conflict(f"blocked: branch head {head['sha']} is not the reviewed candidate {review['head_sha']}; review it again")
    intent = {"op": "push-open", "sha": review["head_sha"], "review": review["id"], "required_checks": required_checks}
    key = action_key(todo_id, 0, "push", ref, intent)
    state = reconcile_push_open(s, transport, key)["state"] if s.row("SELECT 1 FROM actions WHERE id=?", (key,)) else None
    if state in (None, "absent", "cancelled"):
        _admit(s, key, todo_id, ref, intent, authorization, None, None, None, kind="push")
        p = git(ref["repo"], "push", "--porcelain", ref["remote"], f"{intent['sha']}:refs/heads/{ref['source_branch']}")
        if p.returncode == 0:
            try:
                transport.create_mr(ref["host"], ref["project"], ref["source_branch"], ref["target_branch"],
                                    s.todo(todo_id)["goal"].strip().splitlines()[0][:200])
            except Exception:
                pass  # the MR list read back below is the evidence, not this response
        state = reconcile_push_open(s, transport, key)["state"]
        if p.returncode and state == "absent":
            raise Conflict("push rejected: " + (p.stderr or p.stdout).strip()[-300:])
    a = s.row("SELECT * FROM actions WHERE id=?", (key,))
    out = {"action": key, "state": a["state"], "receipt": decode(a["receipt"])}
    if a["state"] == "confirmed":
        tgt = {"host": ref["host"], "project": ref["project"], "mr": out["receipt"]["mr"]}
        out["target"] = register_target(s, todo_id, ref["host"], ref["project"], tgt["mr"], required_checks,
                                        read_back=_remote_mr(transport, tgt))
    return out


def reconcile_push_open(s, transport, action_id):
    """Settle a push-open only from the remote branch head and the open MRs of its source branch.

    One open MR at the pushed SHA and target is confirmed; no open MR is absent (a retry re-pushes
    the same SHA, a no-op, and creates); anything else stays unknown for a person to inspect.
    """
    from .lifecycle import git
    a = s.row("SELECT * FROM actions WHERE id=? AND kind='push'", (action_id,))
    if not a:
        raise Conflict("unknown push-open action")
    if a["state"] != "unknown":
        return {"action": action_id, "state": a["state"], "receipt": decode(a["receipt"])}
    ref, intent = decode(a["target"]), decode(a["intent"])
    p = git(ref["repo"], "ls-remote", ref["remote"], "refs/heads/" + ref["source_branch"])
    if p.returncode:
        raise Conflict("cannot read the remote branch head: " + p.stderr.strip()[-300:])
    try:
        mrs = transport.mrs(ref["host"], ref["project"], ref["source_branch"])
        if not isinstance(mrs, list) or not all(isinstance(m, dict) for m in mrs):
            raise TransportError("MR list response is not a list of objects")
    except Exception as e:
        raise Conflict("cannot read the MRs of the source branch: " + str(e)) from e
    observed = {"remote_head": (p.stdout.split() or [None])[0],
                "mrs": [{k: m.get(k) for k in ("iid", "sha", "target_branch", "web_url")} for m in mrs]}
    if not mrs:
        state = "absent"
    elif (len(mrs) == 1 and observed["remote_head"] == intent["sha"] == mrs[0].get("sha")
          and mrs[0].get("target_branch") == ref["target_branch"] and isinstance(mrs[0].get("iid"), int)):
        state, observed["mr"] = "confirmed", mrs[0]["iid"]
    else:
        return {"action": action_id, "state": "unknown", "receipt": observed}
    s.action_result(action_id, state, observed)
    return {"action": action_id, "state": state, "receipt": observed}


def reconcile_merge(s, transport, action_id):
    """Resolve an unknown merge only from the actual remote MR; otherwise it stays unknown."""
    a = s.row("SELECT * FROM actions WHERE id=? AND kind='merge'", (action_id,))
    if not a:
        raise Conflict("unknown merge action")
    if a["state"] != "unknown":
        return {"action": action_id, "state": a["state"], "receipt": decode(a["receipt"])}
    tgt, intent = decode(a["target"]), decode(a["intent"])
    mr = _remote_mr(transport, tgt)
    observed = {"remote": "MR state", "state": mr.get("state"), "sha": mr.get("sha"),
                "merge_commit_sha": mr.get("merge_commit_sha") or mr.get("squash_commit_sha"), "merged_at": mr.get("merged_at")}
    if mr.get("state") == "merged" and mr["sha"] == intent["sha"] and observed["merge_commit_sha"]:
        state = "confirmed"
    elif mr.get("state") == "closed" or (mr.get("state") in ("opened", "merged") and mr["sha"] != intent["sha"]):
        state = "absent"  # a sha-conditional merge cannot have merged a different head
    else:
        return {"action": action_id, "state": "unknown", "receipt": observed}
    s.action_result(action_id, state, observed)
    return {"action": action_id, "state": state, "receipt": observed}

# Explicit refusal of closure. A narrow phrase check, not a general semantic parser.
NO_CLOSURE = re.compile(
    r"(?:暂|先|暂时|现在)?(?:不要|不|别|勿|暂勿|不能|不可以|无需|不需要)(?:再)?(?:结案|关闭|收口)"
    r"|(?:先)?别(?:结案|关闭)|do\s+not\s+(?:close|complete)|don't\s+close|not\s+close",
    re.I)


def _delivery_evidence(s,t,ref):
    """An unregistered delivery is a milestone fact naming the read-back version.
    A stable artifact id with any pinned version only proves a record exists; the
    fact must cite a repository/PR URL artifact pinned at that exact version."""
    kind,sep,rest=ref.partition(":") if isinstance(ref,str) else ("","","")
    fid,at,version=rest.partition("@")
    if kind!="fact" or not sep or not fid or not at or not version:
        raise Conflict("delivery evidence must be fact:<id>@<read-back version>")
    f=s.row("SELECT * FROM management_facts WHERE id=? AND todo_id=? AND kind='milestone'",(fid,t["id"]))
    if not f:
        raise Conflict("delivery evidence must be a milestone fact of this Todo")
    if f["source_kind"] not in ("action","message"):
        raise Conflict("delivery fact must come from a read-back receipt")
    if f["source_kind"]=="action" and not s.row(
            "SELECT 1 FROM actions WHERE id=? AND todo_id=? AND state='confirmed'",(f["source_id"],t["id"])):
        raise Conflict("delivery fact must come from a confirmed read-back action")
    if version not in f["result"]:
        raise Conflict("delivery fact must state the read-back version")
    if not s.row("SELECT 1 FROM management_fact_refs WHERE fact_id=? AND ref_kind='artifact'",(fid,)):
        raise Conflict("delivery fact must cite the repository/PR artifact")
    # The management link names the version the fact wrote, so appending a newer
    # artifact version after the fact cannot satisfy the delivery.
    if not s.row("SELECT 1 FROM management_fact_refs r JOIN artifacts a ON a.id=r.ref_id"
                 " JOIN artifact_links l ON l.artifact_id=a.id AND l.link_kind='management' AND l.link_id=r.fact_id"
                 " JOIN artifact_versions v ON v.id=l.version_id"
                 " WHERE r.fact_id=? AND r.ref_kind='artifact' AND a.todo_id=?"
                 " AND a.source_key LIKE 'url:%' AND (v.version=? OR v.sha256=?)",(fid,t["id"],version,version)):
        raise Conflict("delivery fact must cite the repository/PR artifact version it saw")
    return f,version


def _confirmed_delivery(s,t,message_id,delivery_evidence,fact_id,version,confirmation_basis,confirmed):
    if confirmed is not True:
        raise Conflict("the user's message does not confirm this delivery")
    if not message_id or not re.fullmatch(r"[0-9a-f]{32}",message_id):
        raise Conflict("delivery completion needs the user's confirmation message id")
    w=s.open_wake()
    e=s.row("SELECT * FROM inbox WHERE id=?",("group:"+message_id,))
    body=s.row("SELECT body FROM group_inputs WHERE id=?",(message_id,))
    if (not w or w["state"]!="running" or not body or not e or e["kind"]!="human.message"
            or e["wake_id"]!=w["id"] or e["settled"]):
        raise Conflict("delivery confirmation must be the user's own unsettled message in this wake")
    # Quoting the message is not enough when the message itself refuses closure.
    if NO_CLOSURE.search(body["body"]):
        raise Conflict("the user's message explicitly refuses closure")
    if not s.row("SELECT 1 FROM management_fact_refs WHERE fact_id=? AND ref_kind='message' AND ref_id=?",
                 (fact_id,message_id)):
        raise Conflict("delivery fact must cite this user's confirmation message")
    if not isinstance(confirmation_basis,str) or not confirmation_basis.strip() or confirmation_basis not in body["body"]:
        raise Conflict("confirmation basis must quote the human message")
    if s.row("SELECT id FROM inbox WHERE id=?",("confirm:"+message_id,)):
        raise Conflict("delivery confirmation already used")
    s.db.execute("INSERT INTO inbox(id,todo_id,topic_id,kind,payload,created,settled,disposition)"
                 " VALUES(?,?,?,'delivery.confirmed',?,?,1,'user confirmation receipt')",
                 ("confirm:"+message_id,t["id"],t["topic_id"],
                  encode({"message_id":message_id,"evidence":delivery_evidence,
                          "version":version,"body":body["body"],
                          "basis":confirmation_basis}),now()))


def completion_ready(s,t,*,delivery_evidence=None,confirmed_by=None,
                     confirmation_basis=None,confirmed=None):
    """A registered delivery target keeps its exact merged-SHA gate. Without one, completion
    needs a milestone fact for this Todo's read-back version, cited by the user's own
    confirmation message, so a stable artifact alone cannot close the Todo."""
    if not s.row("SELECT todo_id FROM delivery_targets WHERE todo_id=?",(t["id"],)):
        f,version=_delivery_evidence(s,t,delivery_evidence)
        _confirmed_delivery(s,t,confirmed_by,delivery_evidence,f["id"],version,
                            confirmation_basis,confirmed)
        return True
    tgt=target(s,t["id"]);ref={k:tgt[k] for k in ("host","project","mr")}
    for a in s.rows("SELECT * FROM actions WHERE todo_id=? AND kind='merge' AND state='confirmed'",(t["id"],)):
        intent=decode(a["intent"]);receipt=decode(a["receipt"]) or {}
        r=s.row("SELECT * FROM delivery_reviews WHERE id=? AND state='passed'",(intent.get("review"),))
        if (r and decode(a["target"])==ref and r["target"]==encode(tgt)
                and r["contract"]==contract(t) and r["head_sha"]==intent.get("sha")
                and receipt.get("sha")==r["head_sha"] and receipt.get("merge_commit_sha")):
            return True
    raise Conflict("completion requires a confirmed exact-SHA merge receipt for the reviewed current contract")
