"""Version-bound independent review and authorized GitLab MR or GitHub PR delivery.

The remote forge owns head/target/check/merge facts; group_native owns the
reviewer's words; the actions ledger owns the merge effect. This module only
binds them together and adds no second merge engine or effect state machine.
GhTransport normalizes a GitHub PR into the GitLab MR vocabulary the gates use.
"""
from datetime import datetime
import hashlib
import json
import re
import shutil
import subprocess
import time
import uuid
from contextlib import nullcontext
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
  goal_revision INTEGER,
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
REVIEW_REQUEST = re.compile(r"\[chief-review:([0-9a-f]{32}) sha=([0-9a-f]{40}(?:[0-9a-f]{24})?) verdict=<pass\|fail>\]")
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


class PendingDiffRefs(Conflict):
    pass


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
            raise TransportError(_said(p.stderr or p.stdout or "api call failed")[-300:])
        try:
            return json.loads(p.stdout)
        except ValueError as e:
            raise TransportError("api returned non-JSON") from e

    def mr(self, host, project, iid):
        return self._get(host, f"projects/{quote(project, safe='')}/merge_requests/{iid}")

    def project(self, host, project):
        return self._get(host, f"projects/{quote(project, safe='')}")

    def committed(self, host, project, sha):
        return self._get(host, f"projects/{quote(project, safe='')}/repository/commits/{sha}")["committed_date"]

    def mrs(self, host, project, branch, state="opened", limit=2):
        return self._get(host, f"projects/{quote(project, safe='')}/merge_requests?state={state}&per_page={limit}"
                               f"&source_branch={quote(branch, safe='')}")

    def create_mr(self, host, project, branch, title):
        return self._get(host, f"projects/{quote(project, safe='')}/merge_requests", "-X", "POST",
                         "-f", "source_branch=" + branch, "-f", "target_branch=main", "-f", "title=" + title)

    def request_mr(self, host, project, branch, title):
        """`create_mr` that tells a refusal from a lost response: (HTTP status or None, body)."""
        return self._send(host, "POST", f"projects/{quote(project, safe='')}/merge_requests", 60,
                          "source_branch=" + branch, "target_branch=main", "title=" + title)[:2]

    def jobs(self, host, project, pipeline_id):
        return self._get(host, f"projects/{quote(project, safe='')}/pipelines/{pipeline_id}/jobs?per_page=100", "--paginate")

    def _put(self, host, path, sha):
        return self._send(host, "PUT", path, 120, "sha=" + sha)

    def _send(self, host, method, path, timeout, *fields):
        """Return (HTTP status or None, body, response head). None means no status was observed."""
        try:
            p = self._run(host, ["-i", "-X", method, path, *(arg for field in fields for arg in ("-f", field))], timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            return None, {"error": str(e)}, ""
        m = re.match(r"HTTP/[\d.]+ (\d{3})", p.stdout)
        if not m:
            return None, {"error": _said(p.stderr or p.stdout or "no HTTP status")[-300:]}, ""
        parts = re.split(r"\r?\n\r?\n", p.stdout, maxsplit=1)
        try:
            body = json.loads(parts[1]) if len(parts) > 1 else None
        except ValueError:
            body = None
        return int(m.group(1)), body, parts[0]

    def merge(self, host, project, iid, sha):
        """Return (HTTP status or None, body). None means no status was observed."""
        return self._put(host, f"projects/{quote(project, safe='')}/merge_requests/{iid}/merge", sha)[:2]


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

    def committed(self, host, project, sha):
        return self._get(host, f"repos/{project}/commits/{sha}")["commit"]["committer"]["date"]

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

    def committed(self, host, *a):
        return self._for(host).committed(host, *a)

    def merge(self, host, *a):
        return self._for(host).merge(host, *a)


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


def use_up_grant(s, todo_id):
    """Inside a tx: one grant is for one MR, whoever opened or registers it and also when a person changed the grant meanwhile."""
    # `web_api.open_store` creates no tables, and the native Pipeline registers MRs in Profiles written before this one.
    if s.row("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mr_grants'"):
        s.db.execute("UPDATE mr_grants SET revoked=? WHERE todo_id=? AND revoked IS NULL", (now(), todo_id))


def register_target(s, todo_id, host, project, mr, required_checks, *, _already_in_tx=False):
    """Bind one Todo to an exact MR under explicit user authority."""
    _check_project(host, project)
    if type(mr) is not int or mr <= 0:
        raise Conflict("mr must be a positive MR iid")
    _check_names(required_checks)
    with nullcontext() if _already_in_tx else s.tx():
        s.todo(todo_id)
        if s.row("SELECT 1 FROM actions WHERE todo_id=? AND kind='push' AND state='unknown'", (todo_id,)):
            raise Conflict("reconcile the authorized MR creation before changing its target")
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
        use_up_grant(s, todo_id)
        if old != _target_ref(s, todo_id):
            _invalidate(s, todo_id, None, "delivery target changed")
    return target(s, todo_id)


def target(s, todo_id):
    r = s.row("SELECT * FROM delivery_targets WHERE todo_id=?", (todo_id,))
    if not r:
        raise Conflict("no user-registered delivery target for this Todo")
    return {"host": r["host"], "project": r["project"], "mr": r["mr"], "required_checks": decode(r["required_checks"])}


def _target_ref(s, todo_id):
    return encode(target(s, todo_id))


def check_open_mr(config):
    if not isinstance(config, dict) or set(config) != {"host", "project", "required_checks"}:
        raise Conflict("open_mr requires host, project and required_checks")
    _check_project(config["host"], config["project"])
    _check_names(config["required_checks"])
    if config["host"] == GITHUB:
        raise Conflict("MR creation requires GitLab")


def _push_url(root, host, project):
    from .lifecycle import _read
    remotes = (_read(root, "remote", "get-url", "--push", "--all", "origin") or "").splitlines()
    endpoints = {prefix + project + suffix for prefix in
                 ("https://" + host + "/", "ssh://git@" + host + "/", "git@" + host + ":")
                 for suffix in ("", ".git")}
    if len(remotes) != 1 or remotes[0] not in endpoints:
        raise Conflict("origin push URL does not match the authorized GitLab project")
    # `git push URL` rewrites the URL once more, and a Worker can write this configuration.
    rewrites = (_read(root, "config", "-z", "--get-regexp", r"^url\..*\.(push)?insteadof$") or "").split("\0")
    if any(remotes[0].startswith(r.partition("\n")[2]) for r in rewrites if r):
        raise Conflict("Git would push to another address than the authorized GitLab project: remove its url.*.pushInsteadOf or insteadOf")
    return remotes[0]


def _project_id(transport, host, project):
    owner = transport.project(host, project)
    project_id = owner.get("id") if isinstance(owner, dict) and owner.get("path_with_namespace") == project else None
    if type(project_id) is not int or project_id <= 0:
        raise Conflict("GitLab did not confirm the authorized project")
    return project_id


def _open_mr(transport, host, project, project_id, branch):
    """The iid of the one open MR of this source branch, or None."""
    matches = transport.mrs(host, project, branch)
    if (not isinstance(matches, list) or len(matches) > 1
            or (matches and not _owned_mr(matches[0], project_id, branch))):
        raise Conflict("ambiguous GitLab MR ownership for the Todo's source branch")
    return matches[0]["iid"] if matches else None


def _record_push(s, ident, current, ref, intent, receipt, sender, state="unknown"):
    """Inside a tx: the row that stands for one push and one MR, written before either happens."""
    if state == "unknown" and s.row("SELECT 1 FROM actions WHERE todo_id=? AND state IN ('prepared','unknown')", (current["id"],)):
        raise Conflict("reconcile unresolved Todo actions before creating a GitLab MR")
    s.db.execute("INSERT INTO actions(id,todo_id,generation,revision,kind,target,intent,state,receipt,updated,sender,created)"
                 " VALUES(?,?,?,?,'push',?,?,?,?,?,?,?)",
                 (ident, current["id"], s.profile()["generation"], current["revision"], encode(ref),
                  encode(intent), state, encode(receipt), now(), sender, now()))


def _push(root, url, sha, branch):
    from .lifecycle import git
    return git(root, "push", "--porcelain", "--no-follow-tags", url, sha + ":refs/heads/" + branch)


def _title(t):
    return t["goal"].strip().splitlines()[0][:200]


def _bind_mr(s, todo, ident, grant, project_id, mr):
    """Inside a tx: settle the push and register the MR it opened."""
    from . import pipeline_observed
    receipt = {"mr": mr["iid"], "project_id": project_id, "head": mr["sha"],
               "base": mr["diff_refs"]["base_sha"], "target_branch": mr["target_branch"]}
    if not s.db.execute("UPDATE actions SET state='confirmed',receipt=?,updated=? WHERE id=? AND state='unknown'",
                        (encode(receipt), now(), ident)).rowcount:
        raise Conflict("the original MR action is no longer in flight")
    register_target(s, todo, grant["host"], grant["project"], mr["iid"], grant["required_checks"], _already_in_tx=True)
    pipeline_observed.observe_forge(s, todo, {**grant, "mr": mr["iid"]}, mr)


def open_candidate_mr(s, todo, root, grant, local, transport):
    """Resume one explicitly authorized GitLab MR action for a local Review receipt."""
    from . import lifecycle
    host, project = grant["host"], grant["project"]
    worktree = s.row("SELECT * FROM worktrees WHERE path=? AND todo_id=? AND state='owned'", (root, todo))
    facts = lifecycle.checkout_facts(worktree["repo"], root) if worktree else None
    if (not facts or (facts["head"], facts["branch"], worktree["base"]) !=
            (local["candidate"], worktree["branch"], local["base"])
            or lifecycle._read(root, "status", "--porcelain") != ""):
        raise Conflict("MR creation requires the locally reviewed candidate in the clean owned worktree")
    branch = worktree["branch"]
    url = _push_url(root, host, project)
    ref = {**grant, "source_branch": branch, "target_branch": "main", "worktree": root}
    intent = {"op": "push-open", "sha": local["candidate"], "base": local["base"],
              "contract": local["contract"], "review_turn": local["turn"]}
    ident = action_key(todo, 0, "push", ref, intent)
    action = s.row("SELECT state,receipt FROM actions WHERE id=?", (ident,))
    try:
        project_id = _project_id(transport, host, project)
        receipt = decode(action["receipt"]) if action else None
        if receipt and receipt["project_id"] != project_id:
            raise Conflict("the GitLab MR's project identity changed")
        iid = receipt["mr"] if receipt else None
        if iid is None:
            iid = _open_mr(transport, host, project, project_id, branch)
    except TransportError as exc:
        raise Conflict("cannot read GitLab MR ownership: " + str(exc)) from exc
    if action and action["state"] != "unknown":
        raise Conflict("authorized MR action is already recorded: " + action["state"])
    with s.tx():
        current = s.todo(todo)
        if (not s.ready(current) or contract(current) != local["contract"]
                or s.row("SELECT 1 FROM delivery_targets WHERE todo_id=?", (todo,))
                or lifecycle._read(root, "rev-parse", "HEAD") != local["candidate"]):
            raise Conflict("Todo, target or candidate changed during MR readback")
        receipt = {"mr": iid, "project_id": project_id}
        if action:
            s.db.execute("UPDATE actions SET receipt=?,updated=? WHERE id=? AND state='unknown' AND receipt<>?",
                         (encode(receipt), now(), ident, encode(receipt)))
        else:
            _record_push(s, ident, current, ref, intent, receipt, "human")
    if iid is None:
        if not action:
            try:
                if _push(root, url, local["candidate"], branch).returncode:
                    raise Conflict("Git push unconfirmed; reading back the original MR action only")
                transport.create_mr(host, project, branch, _title(current))
            except (OSError, subprocess.TimeoutExpired, TransportError):
                pass  # Only the next readback can settle the in-flight action.
        return "waiting for the authorized GitLab MR to appear"
    tgt = {**grant, "mr": iid}
    try:
        mr = _remote_mr(transport, tgt, owned=(project_id, branch))
    except PendingDiffRefs as exc:
        return str(exc)
    if (mr["sha"], mr["diff_refs"].get("head_sha")) != (local["candidate"], local["candidate"]):
        raise Conflict("GitLab MR head differs from the locally reviewed candidate")
    if mr["diff_refs"]["base_sha"] != local["base"]:
        raise Conflict("GitLab MR base differs from the locally reviewed candidate")
    with s.tx():
        current = s.todo(todo)
        if (not s.ready(current) or contract(current) != local["contract"]
                or s.row("SELECT 1 FROM delivery_targets WHERE todo_id=?", (todo,))
                or lifecycle._read(root, "rev-parse", "HEAD") != local["candidate"]):
            raise Conflict("Todo, target or candidate changed before binding the GitLab MR")
        _bind_mr(s, todo, ident, grant, project_id, mr)
    return None


# Longer than the time limits of one push and one creation together. A push that outlived its killed bridge has no limit,
# but it only pushes the same commit again.
RETRY_AFTER = 150


def _said(text):
    """Remove URL userinfo, private tokens and Authorization values before truncating Git or GitLab errors."""
    text = re.sub(r"(\w+://)[^/\s]+@", r"\1", text)
    return re.sub(r"(?i)(private-token:[ \t]*|private_token=)[^\s&\"'\\]+|(authorization:)[^\r\n\"'\\]+", r"\1\2", text).strip()[-1000:]


def _chief_push(todo, pinned):
    """The ledger row of one `hoopoe.open_mr`: (id, target, intent). The turn is the Effect's own."""
    ref = {**pinned["grant"], "source_branch": pinned["branch"], "target_branch": "main", "worktree": pinned["worktree"]}
    intent = {"op": "push-open", "sha": pinned["candidate"], "base": pinned["base"],
              "contract": pinned["contract"], "review_turn": pinned["turn"]}
    return action_key(todo, 0, "push", ref, intent), ref, intent


def _push_and_create(root, url, pinned, title, transport):
    """What the ledger row learns from one push and one creation. `unclear` is the answer that left their outcome unknown."""
    try:
        pushed = _push(root, url, pinned["candidate"], pinned["branch"])
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"unclear": _said(str(exc))}
    if pushed.returncode > 0:
        return {"refused": _said(pushed.stdout + pushed.stderr) or "git push failed"}
    if pushed.returncode:
        return {"unclear": "signal %d ended git push" % -pushed.returncode}
    status, body = transport.request_mr(pinned["grant"]["host"], pinned["grant"]["project"], pinned["branch"], title)
    if status == 201 and isinstance(body, dict) and type(body.get("iid")) is int:
        return {"mr": body["iid"]}
    said = "(%s): %s" % ("HTTP %d" % status if status else "no HTTP status", _said(encode(body)))
    # 408 and 429 say try again, not no.
    if status and 400 <= status < 500 and status not in (408, 429):
        return {"refused": "GitLab refused the MR " + said}
    return {"unclear": "GitLab did not confirm the MR " + said}


def settle_chief_push(s, todo, pinned, outcome="absent", evidence=None):
    """A probe may only fence a missing push. A person can also settle an unknown push."""
    ident, ref, intent = _chief_push(todo, pinned)
    with s.tx(allow_frozen=True):
        row = s.row("SELECT state FROM actions WHERE id=?", (ident,))
        receipt = {"evidence": evidence} if evidence else {}
        if not row:
            _record_push(s, ident, s.todo(todo), ref, intent, {"mr": None, **receipt}, "chief", outcome)
        elif evidence and row["state"] == "unknown":
            s.db.execute("UPDATE actions SET state=?,receipt=json_patch(receipt,?),updated=? WHERE id=?",
                         (outcome, encode(receipt), now(), ident))
        else:
            return {"action": ident, "state": row["state"]}
        if outcome == "confirmed":
            use_up_grant(s, todo)
        return {"action": ident, "state": outcome}


def open_chief_mr(s, todo, pinned, permit, admit, transport=None):
    """Push the commit the Chief pinned and open its MR, or read back what became of that.

    None: the MR is registered. A string: nobody can tell yet. A Conflict: this request opened no MR to register.
    `permit` raises unless this commit may be pushed now, and `admit` is the part of it that the transaction before a push
    asks again. A readback asks neither: the push may have happened."""
    transport = transport or GlabTransport()
    host, project, root, branch = pinned["grant"]["host"], pinned["grant"]["project"], pinned["worktree"], pinned["branch"]
    ident, ref, intent = _chief_push(todo, pinned)

    def note(facts):
        with s.tx():
            s.db.execute("UPDATE actions SET receipt=json_patch(receipt,?) WHERE id=? AND state='unknown'",
                         (encode(facts), ident))

    if not s.row("SELECT 1 FROM actions WHERE id=?", (ident,)):
        permit()
        url = _push_url(root, host, project)
        try:
            project_id = _project_id(transport, host, project)
            iid = _open_mr(transport, host, project, project_id, branch)
        except TransportError as exc:
            raise Conflict("cannot read GitLab MR ownership: " + _said(str(exc))) from exc
        # Those reads take long enough for a person to revoke the grant or change the Todo.
        permit()
        with s.tx():
            admit()
            current = s.todo(todo)
            _record_push(s, ident, current, ref, intent, {"mr": iid, "project_id": project_id}, "chief")
        if iid is None:
            note(_push_and_create(root, url, pinned, _title(current), transport))
    while True:
        row = s.row("SELECT state,receipt,updated FROM actions WHERE id=?", (ident,))
        receipt = decode(row["receipt"])
        if row["state"] == "confirmed":
            return None
        if row["state"] != "unknown":
            raise Conflict(receipt.get("reason") or "this MR request is already settled")
        # Another bridge may start a retry or find the MR during this readback.
        unchanged = " WHERE id=? AND state='unknown' AND updated=? AND receipt=?"
        snapshot = (ident, row["updated"], row["receipt"])
        try:
            iid = receipt["mr"] or _open_mr(transport, host, project, receipt["project_id"], branch)
            if not iid and receipt.get("refused"):
                raise Conflict(receipt["refused"])
            expired = now() - row["updated"] > RETRY_AFTER
            # A push that may still run can open its MR: a closed one says nothing about it yet.
            if not iid and (expired or receipt.get("unclear")):
                iid = _closed_mr(s, todo, transport, pinned, receipt["project_id"])
            if iid and not receipt["mr"]:
                with s.tx():
                    s.db.execute("UPDATE actions SET receipt=json_patch(receipt,?)" + unchanged, (encode({"mr": iid}), *snapshot))
                continue
            if iid:
                waiting = _register_chief_mr(s, todo, ident, pinned, receipt["project_id"], transport.mr(host, project, iid))
                if waiting:
                    return waiting
                continue
            if not expired:
                return "waiting for the authorized GitLab MR to appear"
            if receipt.get("retried"):
                raise Conflict("no MR appeared after the push and the creation were tried twice; the last answer: "
                               + receipt.get("unclear", receipt["retried"]))
            permit()
            url = _push_url(root, host, project)
            with s.tx():
                retrying = s.db.execute("UPDATE actions SET receipt=json_patch(receipt,?),updated=?" + unchanged,
                                        (encode({"retried": receipt.get("unclear", "none"), "unclear": None}), now(), *snapshot)).rowcount
                if retrying:
                    admit()
        except TransportError as exc:
            return "cannot read the GitLab MR: " + _said(str(exc))
        except Conflict as exc:
            with s.tx():
                s.db.execute("UPDATE actions SET state='absent',receipt=json_patch(receipt,?)" + unchanged,
                             (encode({"reason": str(exc)}), *snapshot))
            continue
        if retrying:
            note(_push_and_create(root, url, pinned, _title(s.todo(todo)), transport))


def _closed_mr(s, todo, transport, pinned, project_id):
    """The newest MR of the pinned commit that is no longer open and that no earlier request of this Todo ended on."""
    ended = {decode(r["receipt"]).get("mr") for r in s.rows(
        "SELECT receipt FROM actions WHERE todo_id=? AND kind='push' AND state='absent'", (todo,))}
    for mr in transport.mrs(pinned["grant"]["host"], pinned["grant"]["project"], pinned["branch"], "all", 100):
        if (mr["sha"] == pinned["candidate"] and mr["iid"] not in ended
                and _owned_mr({**mr, "state": "opened"}, project_id, pinned["branch"])):
            return mr["iid"]
    return None


def _register_chief_mr(s, todo, ident, pinned, project_id, mr):
    """Register the MR if it is what was pinned. Returns what GitLab has not computed yet; a contradiction is a Conflict."""
    grant, name = pinned["grant"], "GitLab MR !%s" % mr["iid"]
    if mr["state"] != "opened":
        raise Conflict(name + " is " + mr["state"])
    if mr.get("sha") and mr["sha"] != pinned["candidate"]:
        raise Conflict(name + " is at another commit: " + mr["sha"])
    try:
        mr = _exact_mr(mr, {**grant, "mr": mr["iid"]}, owned=(project_id, pinned["branch"]))
    except PendingDiffRefs as exc:
        return str(exc)
    if mr["diff_refs"].get("head_sha") != pinned["candidate"]:
        return "waiting for the diff_refs of " + name + " at its current head"
    if mr["diff_refs"]["base_sha"] != pinned["base"]:
        raise Conflict(name + " has another base: " + mr["diff_refs"]["base_sha"])
    with s.tx():
        _bind_mr(s, todo, ident, grant, project_id, mr)
        # The MR belongs to the Goal that asked for it. A later Goal gets its own once this one is merged.
        s.db.execute("UPDATE delivery_targets SET registered=(SELECT created FROM actions WHERE id=?) WHERE todo_id=?", (ident, todo))


def _owned_mr(mr, project_id, branch):
    return (isinstance(mr, dict) and type(mr.get("iid")) is int and mr["iid"] > 0
            and mr.get("state") == "opened" and mr.get("source_branch") == branch and mr.get("target_branch") == "main"
            and mr.get("source_project_id") == mr.get("target_project_id") == project_id)


def _remote_mr(transport, tgt, *, owned=None):
    try:
        mr = transport.mr(tgt["host"], tgt["project"], tgt["mr"])
    except Exception as e:
        raise Conflict("blocked: cannot read remote MR: " + str(e)) from e
    return _exact_mr(mr, tgt, owned=owned)


def _exact_mr(mr, tgt, *, owned=None):
    if not isinstance(mr, dict):
        raise Conflict("blocked: remote MR response is not an object")
    url = urlparse(str(mr.get("web_url", "")))
    path = f"/{tgt['project']}/pull/{tgt['mr']}" if tgt["host"] == GITHUB else f"/{tgt['project']}/-/merge_requests/{tgt['mr']}"
    if mr.get("iid") != tgt["mr"] or url.hostname != tgt["host"] or url.path != path:
        raise Conflict("blocked: remote MR is not the registered host/project/MR")
    if owned and not _owned_mr(mr, *owned):
        raise Conflict("GitLab MR no longer matches the Todo's owned source and target")
    refs = mr.get("diff_refs")
    if tgt["host"] != GITHUB and (refs is None or (isinstance(refs, dict) and not refs.get("base_sha"))):
        raise PendingDiffRefs(f"waiting for the known GitLab MR !{tgt['mr']} diff_refs")
    if (not isinstance(refs,dict) or not SHA.fullmatch(str(mr.get("sha"))) or
            not SHA.fullmatch(str(refs.get("base_sha"))) or not isinstance(mr.get("target_branch"),str) or not mr["target_branch"]):
        raise Conflict("blocked: remote MR lacks an exact head/base SHA or target branch")
    return mr


def _dated(s, todo_id, transport, tgt, mr):
    """The MR, with the time its head was committed when the head may belong to an earlier Goal."""
    from . import pipeline_observed
    if pipeline_observed.goal_start(s, todo_id) is None:
        return mr
    prior = pipeline_observed.current(s, todo_id).get("merge", {})
    if prior.get("candidate") == mr["sha"] and prior.get("committed"):
        return {**mr, "committed": prior["committed"]}
    try:
        at = datetime.fromisoformat(transport.committed(tgt["host"], tgt["project"], mr["sha"]).replace("Z", "+00:00"))
        return {**mr, "committed": at.timestamp()}
    except (TransportError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise Conflict("blocked: cannot read when the MR head was committed: " + str(exc)) from exc


def _binding(t, tgt_ref, mr):
    return {"goal_revision": t["work_revision"], "target": tgt_ref, "head_sha": mr["sha"],
            "target_branch": mr["target_branch"], "base_sha": mr["diff_refs"]["base_sha"],
            "contract": contract(t)}


def _same(r, b):
    return all(r[k] == v for k, v in b.items())


# The merge ends the Review's authority to merge again; its verdict on that head still stands as evidence.
MERGED_AFTER_PASS = "remote MR is merged; this Review had passed its head"


def _invalidate(s, todo_id, binding, reason, merged_head=None):
    """Inside a tx: void live reviews that do not bind `binding` (all of them when None)."""
    changed = False
    for r in s.rows("SELECT * FROM delivery_reviews WHERE todo_id=? AND state IN ('open','passed')", (todo_id,)):
        if binding and _same(r, binding):
            continue
        why = MERGED_AFTER_PASS if r["state"] == "passed" and r["head_sha"] == merged_head else reason
        s.db.execute("UPDATE delivery_reviews SET state='invalidated',reason=?,updated=? WHERE id=?", (why, now(), r["id"]))
        s._event("review-void:" + r["id"], todo_id, "review.invalidated", {"review": r["id"], "reason": why})
        changed = True
    # A decision that authorized the old candidate is stale with its review. Clear only the
    # merge Ask; a product/scope decision on the same Todo is still the user's to answer.
    if changed:
        s.supersede_decisions(todo_id, reason, kind="merge", bump=True)


def _apply_refresh(s, todo_id, tgt, mr):
    if _target_ref(s,todo_id) != encode(tgt):
        raise Conflict("delivery target changed during observation")
    state = mr.get("state")
    if state == "opened":
        binding = _binding(s.todo(todo_id), encode(tgt), mr)
        _invalidate(s, todo_id, binding, "candidate head, target or contract changed")
    elif state in ("merged", "closed"):
        _invalidate(s, todo_id, None, "remote MR is " + state, mr["sha"] if state == "merged" else None)
    from .pipeline_observed import earlier_goal, observe_forge
    observe_forge(s,todo_id,tgt,mr)
    if (state == "merged" and earlier_goal(s, todo_id, mr["sha"], mr.get("committed"))
            and not s.row("SELECT 1 FROM actions WHERE todo_id=? AND (kind IN ('merge','push') AND state IN ('prepared','unknown')"
                          " OR kind='merge' AND state='confirmed' AND goal_revision=?)", (todo_id, s.todo(todo_id)["work_revision"]))):
        # That MR delivered an earlier Goal. It can take no commit of this one, which needs its own.
        s.db.execute("DELETE FROM delivery_targets WHERE todo_id=?", (todo_id,))
        ident = "mr-spent:%s:%d:%s" % (todo_id, s.todo(todo_id)["work_revision"], mr["sha"])
        s._event(ident, todo_id, "delivery.target_spent", {**tgt, "goal_revision": s.todo(todo_id)["work_revision"],
                                                           "candidate": mr["sha"], "branch": mr["target_branch"],
                                                           "mergeCommit": mr.get("merge_commit_sha") or mr.get("squash_commit_sha")})
        s.db.execute("UPDATE inbox SET settled=1 WHERE id=?", (ident,))
        s._publish(ident, todo_id, "attention", "MR %s was merged for an earlier Goal and is released. The current Goal needs its own MR."
                   % mr["web_url"])


def refresh(s, transport, todo_id, *, tgt=None):
    """Read the actual remote MR and void any live review it no longer matches."""
    from . import pipeline_observed
    tgt = tgt if tgt is not None else target(s, todo_id)
    prior = pipeline_observed.current(s,todo_id).get("merge")
    try:
        mr = _dated(s, todo_id, transport, tgt, _remote_mr(transport, tgt))
    except Conflict as exc:
        with s.tx():
            if (_target_ref(s,todo_id) == encode(tgt)
                    and pipeline_observed.current(s,todo_id).get("merge") == prior):
                pipeline_observed.unconfirmed_forge(s,todo_id,tgt,str(exc))
        raise
    with s.tx():
        _apply_refresh(s, todo_id, tgt, mr)
    return mr


def reconcile(s, transport, todo_id):
    from . import handoff, pipeline, pipeline_observed
    tgt = target(s, todo_id)
    prior = pipeline_observed.current(s,todo_id)
    prior_contract = contract(s.todo(todo_id))
    mr, reason, ci = None, None, None
    try:
        mr = _dated(s, todo_id, transport, tgt, _remote_mr(transport, tgt))
    except Conflict as exc:
        reason = str(exc)
    if mr and mr.get("state") in ("opened", "merged"):
        ci = {**_read_checks(transport,tgt,mr),"candidate":mr["sha"],"base":mr["diff_refs"]["base_sha"]}
    with s.tx():
        if _target_ref(s,todo_id) != encode(tgt):
            raise Conflict("delivery target changed during reconciliation")
        if s.profile()["mode"] != "auto" or s.transferred_out(todo_id) or s.todo(todo_id)["status"] in ("completed","cancelled"):
            return {"status":"deferred"}
        facts = pipeline_observed.current(s,todo_id)
        fresh = (contract(s.todo(todo_id)) == prior_contract
                 and all(facts.get(key) == prior.get(key) for key in ("merge","ci")))
        review, advanced = [], []
        bound = handoff.meta(s.root).get("pipeline")
        if fresh:
            if reason:
                pipeline_observed.unconfirmed_forge(s,todo_id,tgt,reason)
            else:
                _apply_refresh(s,todo_id,tgt,mr)
            forge = pipeline_observed.current(s,todo_id).get("merge",{})
            if ci and forge.get("confirmed"):
                pipeline_observed.save_ci(s,todo_id,tgt,ci)
            if mr and forge.get("status") == "opened" and forge.get("confirmed"):
                binding = _binding(s.todo(todo_id),encode(tgt),mr)
                review = _collect_verdicts(s,todo_id,binding)
            facts = pipeline_observed.current(s,todo_id)
            advanced = pipeline.advance_readback(s,bound,todo_id,facts.get("merge",{}),facts.get("ci"))
        projected = pipeline.project(s,bound) if bound and bound.get("ownerTodoId")==todo_id else None
    return {"todo":todo_id,"forge":facts.get("merge"),"review":review,"ci":facts.get("ci"),
            "advanced":advanced,"pipeline":projected}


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


def open_review(s, transport, todo_id, reviewer):
    """Bind a review to the actual remote candidate and an independent bound Worker.

    Returns the review with `request`, the text to deliver through the existing send action.
    """
    tgt = target(s, todo_id)
    mr = refresh(s, transport, todo_id, tgt=tgt)
    if mr.get("state") != "opened":
        raise Conflict("blocked: remote MR is " + str(mr.get("state")))
    with s.tx():
        t = s.todo(todo_id)
        if _target_ref(s,todo_id)!=encode(tgt):raise Conflict("delivery target changed during review opening")
        _check_independent(s, todo_id, reviewer)
        b = _binding(t, encode(tgt), mr)
        from . import handoff, pipeline, pipeline_proofs
        bound = handoff.meta(s.root).get("pipeline") or {}
        if bound.get("id") == pipeline.ROOK and bound.get("ownerTodoId") == todo_id:
            dev, review, *_ = pipeline.project(s,bound)["stages"]
            proof = dev.get("receipt") or {}
            if (dev["status"] != "completed" or review["status"] not in ("active","reviewing")
                    or (proof.get("candidate"),proof.get("base")) != (b["head_sha"],b["base_sha"])
                    or b["target_branch"] != "main" or not pipeline_proofs.still_current(s,todo_id,proof)):
                raise Conflict("Rook Review requires the current MR to match the sealed Development proof")
        _invalidate(s, todo_id, b, "candidate head, target or contract changed")
        if any(_same(r, b) for r in s.rows("SELECT * FROM delivery_reviews WHERE todo_id=? AND state='failed'", (todo_id,))):
            raise Conflict("this candidate failed independent review; a new head or contract is required")
        live = s.row("SELECT * FROM delivery_reviews WHERE todo_id=? AND state IN ('open','passed')", (todo_id,))
        if live and live["reviewer"] != reviewer:
            raise Conflict("a live review already binds this candidate to another reviewer")
        if not live:
            rid = uuid.uuid4().hex
            s.db.execute("INSERT INTO delivery_reviews(id,todo_id,goal_revision,target,head_sha,target_branch,base_sha,contract,reviewer,state,created,updated)"
                         " VALUES(?,?,?,?,?,?,?,?,?,'open',?,?)",
                         (rid, todo_id, b["goal_revision"], b["target"], b["head_sha"], b["target_branch"], b["base_sha"], b["contract"], reviewer, now(), now()))
            live = s.row("SELECT * FROM delivery_reviews WHERE id=?", (rid,))
    live["request"] = (
        f"Independent review {live['id']} for Todo {todo_id}\n"
        f"MR: {mr['web_url']}\nCandidate SHA: {live['head_sha']} -> {live['target_branch']} (base {live['base_sha']})\n"
        f"Goal: {t['goal']}\nAcceptance: {t['acceptance']}\n"
        "Review exactly this SHA against the acceptance. If the UI changed, compare it with the base and list every "
        "visible change the Goal did not ask for. In the reply body state these labelled lines "
        "(write 'none' when a field is empty), then the verdict:\n"
        "Method: <how it was reviewed>\nResult: <what passed or failed; include real check names>\n"
        "Omissions: <not covered, or none>\nRisks: <residual risk, or none>\n"
        "Recommendation: <merge / rework / follow-up>\n"
        f"[chief-review:{live['id']} sha={live['head_sha']} verdict=<pass|fail>]")
    return live


def check_review_dispatch(s, transport, reviewer, message):
    requests = REVIEW_REQUEST.findall(message)
    if not requests:
        return
    if len(requests) != 1:
        raise Conflict("send one exact Review request at a time")
    review_id, candidate = requests[0]
    review = s.row("SELECT * FROM delivery_reviews WHERE id=? AND reviewer=?",(review_id,reviewer))
    if not review or review["head_sha"] != candidate:
        raise Conflict("Review request does not match this reviewer and candidate")
    todo = review["todo_id"]
    tgt = target(s,todo)
    mr = refresh(s,transport,todo,tgt=tgt)
    if mr.get("state") != "opened":
        raise Conflict("blocked: remote MR is " + str(mr.get("state")))
    live = s.row("SELECT * FROM delivery_reviews WHERE id=? AND state='open'",(review_id,))
    if not live or not _same(live,_binding(s.todo(todo),encode(tgt),mr)):
        raise Conflict("Review request is no longer open for the current candidate")


def collect_verdicts(s):
    """Record pass/fail only from a persisted reviewer message naming the review and candidate SHA."""
    with s.tx():
        return _collect_verdicts(s)


def _collect_verdicts(s,todo=None,binding=None):
    recorded = []
    for r in s.rows("SELECT * FROM delivery_reviews WHERE state='open' AND (? IS NULL OR todo_id=?) ORDER BY created,id", (todo,todo)):
        if binding is not None and not _same(r,binding):
            continue
        t = s.todo(r["todo_id"])
        tgt = s.row("SELECT 1 FROM delivery_targets WHERE todo_id=?", (r["todo_id"],))
        if (not tgt or r["goal_revision"] != t["work_revision"] or contract(t) != r["contract"]
                or _target_ref(s, r["todo_id"]) != r["target"]):
            _invalidate(s, r["todo_id"], None, "contract or delivery target changed")
            continue
        for m in s.rows("SELECT id,body FROM group_native WHERE worker_id=? AND role='worker'"
                        " AND kind IN ('native_reply','worker_post') AND created>=? AND instr(body,?)>0 ORDER BY created,id",
                        (r["reviewer"], r["created"], "[chief-review:" + r["id"])):
            marks = [mark for mark in VERDICT.finditer(m["body"]) if mark[1] == r["id"]]
            lines = [line.strip() for line in m["body"].strip().splitlines()]
            if len(marks) != 1 or len(lines) < 2 or marks[0][0] not in lines:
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


def _read_checks(transport, tgt, mr):
    p = mr.get("head_pipeline")
    p = p if isinstance(p,dict) else {}
    result = {"pipeline":p.get("id"),"confirmed":False,"status":"unconfirmed","checks":{}}
    if not p.get("id") or p.get("sha") != mr["sha"]:
        return {**result,"reason":"blocked: no head pipeline for the candidate SHA; required checks cannot be verified"}
    try:
        jobs = transport.jobs(tgt["host"], tgt["project"], p["id"])
    except Exception as e:
        return {**result,"reason":"blocked: cannot read required checks: " + str(e),"readFailed":True}
    if not isinstance(jobs,list) or any(not isinstance(job,dict) for job in jobs):
        return {**result,"reason":"blocked: invalid required checks response","readFailed":True}
    missing, blocked = None, None
    for name in tgt["required_checks"]:
        js = [j for j in jobs or [] if j.get("name") == name]
        if len(js) != 1:
            missing = missing or f"blocked: required check {name!r} is missing or ambiguous"
            continue
        j = js[0]
        job_pipeline, commit = j.get("pipeline"), j.get("commit")
        if (not isinstance(job_pipeline,dict) or job_pipeline.get("id") != p["id"] or
                not isinstance(commit,dict) or commit.get("id") != mr["sha"] or not j.get("id") or not j.get("status")):
            missing = missing or f"blocked: required check {name!r} is {j.get('status')} for the candidate"
            continue
        result["checks"][name] = {"id":j.get("id"),"status":j.get("status")}
        if j.get("status") != "success":
            blocked = blocked or f"blocked: required check {name!r} is {j.get('status')} for the candidate"
    status = "unconfirmed" if missing else "blocked" if blocked else "passed"
    return {**result,"confirmed":not missing,"status":status,"reason":missing or blocked}


def _verify_checks(transport, tgt, mr):
    if mr.get("detailed_merge_status") != "mergeable":
        raise GateBlocked("blocked: remote merge status is " + str(mr.get("detailed_merge_status")))
    ci = _read_checks(transport,tgt,mr)
    if ci["status"] != "passed":
        raise GateBlocked(ci["reason"],stale=not ci.get("readFailed"))
    return {"pipeline":ci["pipeline"],"jobs":{name:j["id"] for name,j in ci["checks"].items()}}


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
        from .pipeline import guard_merge
        guard_merge(s,todo_id,intent)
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
    used=s.row("SELECT payload FROM inbox WHERE id=? AND todo_id=?",("confirm:"+str(message_id),t["id"]))
    if used and decode(used["payload"])["evidence"]==delivery_evidence:
        return  # The user sent this claim back once. The message still confirms the same delivery; it accepts nothing.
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
        if (r and a["goal_revision"] == t["work_revision"]
                and decode(a["target"])==ref and r["target"]==encode(tgt)
                and r["contract"]==contract(t) and r["head_sha"]==intent.get("sha")
                and receipt.get("sha")==r["head_sha"] and receipt.get("merge_commit_sha")):
            return True
    raise Conflict("completion requires a confirmed exact-SHA merge receipt for the reviewed current contract")
