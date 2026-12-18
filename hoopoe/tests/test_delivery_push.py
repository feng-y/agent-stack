import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_delivery import DeliveryCase, FakeGitLab, HOST, PROJECT, IID, A, B
from chief_time.store import Conflict, encode
from chief_time import delivery as d
from chief_time import cli
from chief_time import lifecycle
from chief_time import group as g

GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "HC_TERMINAL_ID": "",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.test"}


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(cwd, name):
    Path(cwd, name).write_text(name)
    git(cwd, "add", name)
    git(cwd, "commit", "-qm", name)
    return git(cwd, "rev-parse", "HEAD")


class FakeForge(FakeGitLab):
    """GitLab MR semantics over a real bare repository: an MR's head and base are what the bare repo holds."""

    def __init__(self, bare):
        super().__init__()
        self.bare, self.opened = bare, []
        self.create_error = self.list_error = None

    def create_mr(self, host, project, branch, target_branch, title):
        self.calls.append(("create", host, project, branch, target_branch, title))
        sha = git(self.bare, "rev-parse", "refs/heads/" + branch)
        self.set(sha)
        self.mr_state.update(source_branch=branch, target_branch=target_branch,
                             diff_refs={"base_sha": git(self.bare, "merge-base", sha, "refs/heads/" + target_branch)})
        self.opened.append(self.mr_state)
        if self.create_error:
            raise self.create_error
        return copy.deepcopy(self.mr_state)

    def mrs(self, host, project, branch):
        self.calls.append(("mrs", host, project, branch))
        if self.list_error:
            raise self.list_error
        return [copy.deepcopy(m) for m in self.opened if m["source_branch"] == branch]

    def creates(self):
        return [c for c in self.calls if c[0] == "create"]


class PushOpenTests(DeliveryCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, GIT_ENV)
        env.start()
        self.addCleanup(env.stop)
        super().setUp()
        root = Path(self.tmp.name)
        self.bare, self.repo = root / "remote.git", root / "repo"
        git(root, "init", "-q", "--bare", "-b", "main", str(self.bare))
        git(root, "init", "-q", "-b", "main", str(self.repo))
        self.base = commit(self.repo, "base")
        git(self.repo, "push", "-q", str(self.bare), "main")
        self.wt = Path(lifecycle.create_worktree(self.s, "impl", str(self.repo), self.base, "feat", authorization="test")["path"])
        self.x = commit(self.wt, "feature")
        self.forge = FakeForge(self.bare)
        self.branch = (HOST, PROJECT, str(self.bare), "main")

    def remote_head(self):
        return git(self.repo, "ls-remote", str(self.bare), "refs/heads/chief/feat").split("\t")[0] or None

    def branch_passed(self):
        r = d.open_review(self.s, self.forge, "impl", self.reviewer, self.branch)
        mid = self.post("t3", f"checked it\n[chief-review:{r['id']} sha={self.x} verdict=pass]\nRemarks: none")
        self.assertEqual([{"review": r["id"], "state": "passed", "message_id": mid}], d.collect_verdicts(self.s))
        return r

    def push(self):
        return d.push_open(self.s, self.forge, "impl", ["test", "lint"], "explicit test operator")

    def test_reviewed_head_is_pushed_opened_registered_and_mergeable(self):
        r = self.branch_passed()
        self.assertEqual((self.x, "main", self.base), (r["head_sha"], r["target_branch"], r["base_sha"]))
        self.assertIn(f"Branch: chief/feat in {self.repo}\nCandidate SHA: {self.x} -> main (base {self.base})", r["request"])
        out = self.push()
        self.assertEqual(self.x, self.remote_head())
        tgt = {"host": HOST, "project": PROJECT, "mr": IID, "required_checks": ["test", "lint"]}
        self.assertEqual(("confirmed", tgt), (out["state"], out["target"]))
        self.assertEqual({"remote_head": self.x, "mr": IID, "mrs": [{"iid": IID, "sha": self.x, "target_branch": "main",
                          "web_url": f"https://{HOST}/{PROJECT}/-/merge_requests/{IID}"}]}, out["receipt"])
        self.assertEqual([("create", HOST, PROJECT, "chief/feat", "main", "ship feature")], self.forge.creates())
        row = self.s.row("SELECT state,target FROM delivery_reviews WHERE id=?", (r["id"],))
        self.assertEqual({"state": "passed", "target": encode(tgt)}, row)
        self.assertEqual("push", self.action(out["action"])["kind"])
        self.assertEqual("confirmed", d.merge(self.s, self.forge, self.g, "impl")["state"])
        self.assertEqual([("merge", HOST, PROJECT, IID, self.x)], self.forge.merges())
        with self.assertRaisesRegex(Conflict, "already has a delivery target"):
            self.push()
        self.assertEqual(1, len(self.forge.creates()))

    def test_unreviewed_or_moved_head_is_never_pushed(self):
        with self.assertRaisesRegex(Conflict, "no passed independent review"):
            self.push()
        with self.assertRaisesRegex(Conflict, "implementation member"):
            d.open_review(self.s, self.forge, "impl", self.impl, self.branch)
        r = self.branch_passed()
        y = commit(self.wt, "after-review")
        with self.assertRaisesRegex(Conflict, f"branch head {y} is not the reviewed candidate {self.x}"):
            self.push()
        self.assertEqual("invalidated", self.s.row("SELECT state FROM delivery_reviews WHERE id=?", (r["id"],))["state"])
        self.assertIsNone(self.remote_head())
        self.assertEqual([], self.forge.creates())
        self.assertIsNone(self.s.row("SELECT id FROM actions WHERE kind='push'"))

    def test_open_branch_review_voids_on_a_new_commit_and_keeps_old_sha_out(self):
        r = d.open_review(self.s, self.forge, "impl", self.reviewer, self.branch)
        y = commit(self.wt, "fix")
        r2 = d.open_review(self.s, self.forge, "impl", self.reviewer, self.branch)
        self.assertEqual((y, "invalidated"), (r2["head_sha"],
                         self.s.row("SELECT state FROM delivery_reviews WHERE id=?", (r["id"],))["state"]))
        self.post("t3", f"ok\n[chief-review:{r2['id']} sha={self.x} verdict=pass]")
        self.assertEqual([], d.collect_verdicts(self.s))

    def test_lost_outcome_is_reconciled_from_the_remote_without_a_second_mr(self):
        self.branch_passed()
        self.forge.create_error = TimeoutError("timed out")
        self.forge.list_error = d.TransportError("HTTP 503")
        with self.assertRaisesRegex(Conflict, "cannot read the MRs of the source branch"):
            self.push()
        a = self.s.row("SELECT * FROM actions WHERE kind='push'")
        self.assertEqual(("unknown", self.x), (a["state"], self.remote_head()))
        self.assertEqual({"error": "cannot read the MRs of the source branch: HTTP 503"},
                         self.run_cli("push-reconcile", a["id"], code=2))
        self.assertEqual("unknown", self.action(a["id"])["state"])
        self.forge.create_error = self.forge.list_error = None
        out = self.push()
        self.assertEqual((a["id"], "confirmed", IID), (out["action"], out["state"], out["target"]["mr"]))
        self.assertEqual(1, len(self.forge.creates()))

    def test_no_mr_after_a_lost_outcome_is_absent_and_the_retry_opens_one(self):
        self.branch_passed()
        self.forge.list_error = d.TransportError("HTTP 503")
        with mock.patch.object(self.forge, "create_mr", side_effect=TimeoutError("never reached the forge")), \
             self.assertRaisesRegex(Conflict, "cannot read the MRs"):
            self.push()
        self.forge.list_error = None
        out = self.push()
        self.assertEqual(("confirmed", self.x), (out["state"], self.remote_head()))
        self.assertEqual(1, len(self.forge.creates()))

    def test_diverged_remote_branch_is_rejected_not_forced(self):
        other = commit(self.repo, "someone-else")
        git(self.repo, "push", "-q", str(self.bare), f"{other}:refs/heads/chief/feat")
        self.branch_passed()
        with self.assertRaisesRegex(Conflict, "push rejected"):
            self.push()
        self.assertEqual(other, self.remote_head())
        self.assertEqual("absent", self.s.row("SELECT state FROM actions WHERE kind='push'")["state"])
        self.assertEqual([], self.forge.creates())

    def test_register_voids_a_branch_review_the_mr_read_back_does_not_match(self):
        r = self.branch_passed()
        self.forge.set(self.x)
        mr = dict(self.forge.mr_state, diff_refs={"base_sha": "c" * 40})
        d.register_target(self.s, "impl", HOST, PROJECT, IID, ["test"], read_back=mr)
        self.assertEqual("invalidated", self.s.row("SELECT state FROM delivery_reviews WHERE id=?", (r["id"],))["state"])

    def run_cli(self, *args, code=0):
        buf = io.StringIO()
        with mock.patch.object(d, "Transport", lambda: self.forge), \
             mock.patch.object(sys, "argv", ["chief-time", "--root", self.tmp.name, *args]), \
             contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(code, cli.main(), err.getvalue())
        text = buf.getvalue() if code == 0 else err.getvalue()
        return json.loads(text[:text.rindex("}") + 1])

    def test_chief_cli_opens_a_branch_review_for_a_verified_reviewer(self):
        wake = self.s.prepare_wake(self.g)
        self.s.claim(wake, self.g)
        pid = self.s.profile()["id"]
        members = {m["address"]: m for m in g.members(self.s)}

        class FakeHC:
            def checked(self, b):
                if b["address"] == "t1":
                    return {"turn": 1, "labels": {"chief.profile": pid, "chief.role": "controller", "chief.member": pid}}
                m = members[b["address"]]
                return {"turn": 1, "labels": {"chief.profile": pid, "chief.role": m["role"],
                                              "chief.member": m["member_id"], "chief.todo": m["todo_id"]}}

        with mock.patch.object(cli, "HC", FakeHC), mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t1"}):
            r = self.run_cli("review-open-branch", "impl", "t3", HOST, PROJECT, str(self.bare), "main",
                             "--generation", str(self.g), "--wake", wake)
            self.assertEqual((self.reviewer, self.x, "open"), (r["reviewer"], r["head_sha"], r["state"]))
            self.assertEqual({"error": "reviewer is an implementation member of this Todo"},
                             self.run_cli("review-open-branch", "impl", "t2", HOST, PROJECT, str(self.bare), "main",
                                          "--generation", str(self.g), "--wake", wake, code=2))

    def test_operator_cli_pushes_opens_and_reads_ci(self):
        self.branch_passed()
        out = self.run_cli("push-open", "impl", "--check", "test", "--check", "lint")
        self.assertEqual(("confirmed", IID), (out["state"], out["target"]["mr"]))
        self.forge.job_list[1]["status"] = "running"
        self.assertEqual({"test": "passed", "lint": "running"}, self.run_cli("ci-status", "impl", self.x)["checks"])


class CiStatusTests(DeliveryCase):
    def setUp(self):
        super().setUp()
        self.gl = FakeGitLab()
        d.register_target(self.s, "impl", HOST, PROJECT, IID, ["test", "lint", "deploy"])

    def checks(self, sha=A):
        return d.ci_status(self.s, self.gl, "impl", sha)["checks"]

    def test_each_required_check_reads_as_a_fact(self):
        self.gl.job_list[0]["status"] = "failed"
        self.gl.job_list[1]["status"] = "pending"
        self.assertEqual({"test": "failed", "lint": "running", "deploy": "missing"}, self.checks())
        self.gl.set(A)
        self.gl.job_list.append(dict(self.gl.job_list[0], id=999))
        self.gl.job_list[1]["status"] = "manual"
        self.assertEqual({"test": "unreadable", "lint": "unreadable", "deploy": "missing"}, self.checks())
        self.gl.set(A)
        self.gl.job_list[1]["commit"] = {"id": B}
        self.assertEqual({"test": "passed", "lint": "missing", "deploy": "missing"}, self.checks())
        self.gl.mr_state.update(head_pipeline=None)
        self.assertEqual({"test": "missing", "lint": "missing", "deploy": "missing"}, self.checks())

    def test_a_read_failure_or_other_head_is_unreadable_never_failed_or_passed(self):
        all_unreadable = {"test": "unreadable", "lint": "unreadable", "deploy": "unreadable"}
        self.gl.jobs = mock.Mock(side_effect=d.TransportError("HTTP 502"))
        out = d.ci_status(self.s, self.gl, "impl", A)
        self.assertEqual((all_unreadable, "cannot read required checks: HTTP 502"), (out["checks"], out["error"]))
        del self.gl.jobs
        self.gl.mr = mock.Mock(side_effect=d.TransportError("HTTP 503"))
        self.assertEqual(all_unreadable, self.checks())
        del self.gl.mr
        out = d.ci_status(self.s, self.gl, "impl", B)
        self.assertEqual((all_unreadable, A), (out["checks"], out["head_sha"]))
        self.assertEqual([], self.gl.merges())


if __name__ == "__main__":
    unittest.main()
