"""The Chief's `hoopoe.open_mr` through the bridge, against real Git with a bare remote and a GitLab that remembers.

superagent-host/native-dispatch.test.ts runs the same path under the real Host.
"""
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from chief_time import chief_mr, delivery, lifecycle, web_api
from chief_time.store import Conflict
import test_chief_dispatch
from test_lifecycle import run

TODO, CHECK = test_chief_dispatch.TODO, test_chief_dispatch.CHECK
SRC, HERE = Path(chief_mr.__file__).parents[1], Path(__file__).parent
GRANT = ("gitlab.example.test", "team/repo", ["build"])


def until(found):
    end = time.monotonic() + 60
    while time.monotonic() < end:
        value = found()
        if value:
            return value
        time.sleep(.02)
    raise AssertionError("never happened")


class ChiefMrTests(unittest.TestCase):
    defaults, bridge, todo, rook = (getattr(test_chief_dispatch.ChiefDispatchTests, name) for name in ("defaults", "bridge", "todo", "rook"))

    def setUp(self):
        test_chief_dispatch.ChiefDispatchTests.setUp(self)
        self.bare, self.forge = self.dir/"bare.git", self.dir/"forge"
        real = shutil.which("git")
        run(self.dir, "clone", "-q", "--bare", str(self.origin), str(self.bare))
        url = "https://gitlab.example.test/team/repo.git"
        run(self.repo, "remote", "set-url", "origin", str(self.bare))
        run(self.repo, "remote", "set-url", "--push", "origin", url)
        run(self.repo, "config", "user.email", "t@example.invalid")
        run(self.repo, "config", "user.name", "t")
        self.forge.mkdir()
        (self.forge/"forge.json").write_text(json.dumps({"real_git": real, "bare": str(self.bare), "url": url}))
        for name in ("glab", "git"):
            (self.forge/name).write_text("#!" + sys.executable + "\n" + (HERE/"fixtures/gitlab_forge.py").read_text())
            (self.forge/name).chmod(0o700)
        path = patch.dict(os.environ, {"PATH": str(self.forge) + os.pathsep + os.environ["PATH"]})
        path.start()
        self.addCleanup(path.stop)
        self.tree = Path(lifecycle.ensure_worktree(self.s, TODO, str(self.repo), Path(self.path).name,
                                                   generation=self.s.profile()["generation"], revision=self.todo()["revision"])["path"])
        self.commit("hello.txt")
        chief_mr.grant(self.s, TODO, *GRANT)

    # ---- the world

    def commit(self, name):
        (self.tree/name).write_text(name)
        run(self.tree, "add", name)
        run(self.tree, "commit", "-qm", name)
        return run(self.tree, "rev-parse", "HEAD")

    def mode(self, name, value=""):
        (self.forge/name).write_text(value)

    def log(self, what):
        path = self.forge/"forge.log"
        return path.read_text().split().count(what) if path.exists() else 0

    def mrs(self):
        path = self.forge/"mrs.json"
        return json.loads(path.read_text()) if path.exists() else []

    def close(self, state="closed"):
        (self.forge/"mrs.json").write_text(json.dumps([{**m, "state": state} for m in self.mrs()]))

    def merge(self):
        """Pin the base before moving main to the MR commit."""
        [mr] = [m for m in self.mrs() if m["state"] == "opened"]
        base = run(self.bare, "merge-base", "main", mr["sha"])
        run(self.bare, "update-ref", "refs/heads/main", mr["sha"], base)
        (self.forge/"mrs.json").write_text(json.dumps([{**m, "state": "merged", "base": base} if m == mr else m for m in self.mrs()]))

    def refuse(self, words="you may not push to this branch"):
        hook = self.bare/"hooks"/"pre-receive"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\necho '%s' >&2\nexit 1\n" % words)
        hook.chmod(0o700)
        return hook

    def decide(self):
        self.count += 1
        operation = "hoopoe:work:%d:0:open_mr" % self.count
        code, pinned = self.bridge("open_mr_basis", todo=TODO, goal_revision=self.todo()["goal_revision"], operationId=operation)
        self.assertEqual(code, 0, pinned)
        return {"kind": "hoopoe.open_mr", "todo": TODO, "target": TODO, "operationId": operation,
                "authorization": {"todo": TODO, "revision": 1, "run": "run-1"}, "input": pinned}

    def authorize(self, effect):
        return self.bridge("authorize", **effect)[1]["decision"]

    def open(self, effect):
        return self.bridge("open_mr", **effect)

    def status(self, effect):
        code, reply = self.bridge("open_mr_status", **effect)
        self.assertEqual(code, 0, reply)
        return reply

    def process(self, op, effect, launcher="from chief_time import superagent_bridge as b"):
        """A real bridge process. `launcher` runs before it."""
        child = subprocess.Popen([sys.executable, "-c", launcher + "\nimport sys\nsys.exit(b.main())"], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": str(SRC)})
        self.addCleanup(lambda: (child.poll() is None and child.kill(), child.communicate()))
        child.stdin.write(json.dumps({"op": op, "root": str(self.root), **effect}))
        child.stdin.close()
        child.stdin = None
        return child

    def lost(self, how="lost"):
        """A request whose creation got no answer."""
        effect = self.decide()
        self.mode("create", how)
        code, reply = self.open(effect)
        self.assertEqual(code, 3, reply)
        self.online()
        return effect

    def online(self):
        (self.forge/"offline").unlink()

    def between(self, change, call=2):
        """Change the world right after the check before a push, its `call`-th, and before the transaction that starts the push."""
        gate, calls = chief_mr.rook.gate, []

        def changing(*args):
            gate(*args)
            calls.append(args)
            if len(calls) == call:
                change()
        return patch.object(chief_mr.rook, "gate", changing)

    def merge_under_a_new_goal(self):
        """The registered MR is merged after the Goal changed, and Core reads it back."""
        self.merge()
        delivery.refresh(self.s, delivery.GlabTransport(), TODO)
        self.assertEqual(self.s.rows("SELECT * FROM delivery_targets"), [], "the MR of the earlier Goal is released")

    def slow_git(self, command):
        """Git that never answers `command`."""
        def git(cwd, *args):
            if args[0] == command:
                raise subprocess.TimeoutExpired("git " + command, 60)
            return real(cwd, *args)
        real = lifecycle.git
        return patch.object(lifecycle, "git", git)

    def rows(self):
        return self.s.rows("SELECT state,receipt FROM actions WHERE kind='push' ORDER BY created,rowid")

    def later(self, seconds=151):
        self.s.db.execute("UPDATE actions SET updated=updated-? WHERE kind='push' AND state='unknown'", (seconds,))

    def assertRegistered(self, iid=7, checks=("build",), requests=1):
        self.assertEqual(delivery.target(self.s, TODO), {"host": GRANT[0], "project": GRANT[1], "mr": iid, "required_checks": list(checks)})
        self.assertEqual([r["state"] for r in self.rows()].count("confirmed"), 1)
        self.assertEqual(len(self.mrs()), requests)

    def assertNotPushed(self, effect, reason):
        code, reply = self.open(effect)
        self.assertEqual(code, 2, reply)
        self.assertIn(reason, reply["message"])
        self.assertEqual((self.log("push"), self.mrs()), (0, []))

    # ---- one request

    def test_the_commit_is_pushed_its_mr_opened_and_registered_with_the_granted_checks(self):
        effect = self.decide()
        head = run(self.tree, "rev-parse", "HEAD")
        base = run(self.repo, "rev-parse", "origin/main")
        self.assertEqual({k: effect["input"][k] for k in ("candidate", "base", "turn", "worktree", "facts")}, {
            "candidate": head, "base": base, "turn": effect["operationId"], "worktree": str(self.tree),
            "facts": {"candidate": head, "base": base, "answered": "", "message": "",
                      "granted": self.s.row("SELECT created FROM mr_grants")["created"]}})
        self.assertEqual(self.authorize(effect), "allow")
        self.assertEqual(self.open(effect), (0, {"status": "confirmed", "receipt": {
            "host": GRANT[0], "project": GRANT[1], "mr": 7, "project_id": 5, "head": head, "base": base, "target_branch": "main"}}))
        self.assertRegistered()
        self.assertEqual(self.mrs()[0]["title"], "Say hello")
        self.assertIn("已经登记了 MR", self.decide()["input"]["refused"])

    def test_a_base_after_the_start_of_the_worktree_is_pinned_and_registered(self):
        (self.origin/"later").write_text("later")
        run(self.origin, "add", "later")
        run(self.origin, "commit", "-qm", "later")
        run(self.origin, "push", "-q", str(self.bare), "main")
        run(self.tree, "fetch", "-q", "origin")
        run(self.tree, "merge", "-q", "--no-edit", "origin/main")
        effect = self.decide()
        self.assertEqual(effect["input"]["base"], run(self.origin, "rev-parse", "main"))
        self.assertEqual(self.open(effect)[0], 0)
        self.assertRegistered()

    def test_every_missing_condition_is_a_refusal_with_its_reason(self):
        def turn():
            self.s._event("direct-runtime:" + TODO, TODO, "worker.direct_runtime_selected", {"worktree": str(self.tree)})
            self.host({"op": "register", "task": self.task, "worktree": str(self.tree), "runtime": "claude"})
            self.host.lane(self.task)["pending"] = [{"id": "turn"}]

        def authority(*names):
            self.s.db.execute("DROP TRIGGER IF EXISTS goal_revision_is_immutable")
            self.s.db.execute("UPDATE goal_revisions SET authority=?", (json.dumps(names),))

        def checked():
            self.s.change_todo(TODO, self.todo()["revision"], acceptance=[{"text": "It greets", "check": CHECK}])

        def moved():
            self.s.db.execute("INSERT INTO transfers(request,todo_id,direction,peer_profile,peer_root,state,revision,authorization,created,updated)"
                              " VALUES('r',?,'out','p','/p','fenced',1,'{}',1,1)", (TODO,))

        cases = (("用户还没有授权开 MR", lambda: chief_mr.revoke(self.s, TODO)), ("已经转移", moved),
                 ("已经转移", lambda: self.s.db.execute("UPDATE chief SET transfer_id='x'")),
                 ("没有授权: worktree", lambda: authority("launch", "send")), ("没有授权: launch", lambda: authority("worktree", "send")),
                 ("未提交的改动", lambda: (self.tree/"loose").write_text("x")),
                 ("不在自己的分支上", lambda: run(self.tree, "checkout", "-q", "--detach")),
                 ("a native Worker turn is still running", turn), ("命令还没有在这个提交上通过", checked))
        for reason, change in cases:
            with self.subTest(reason):
                self.doCleanups()
                self.setUp()
                before = self.decide()
                change()
                self.assertIn(reason, self.decide()["input"]["refused"])
                self.assertEqual(self.authorize(before), "allow", "the request itself reports the reason")
                self.assertNotPushed(before, reason)
                self.assertEqual(self.rows(), [])

    def test_a_criterion_with_a_command_must_have_passed_on_the_pinned_commit(self):
        self.s.change_todo(TODO, self.todo()["revision"], acceptance=[{"text": "It greets", "check": CHECK}])
        self.assertIn("命令还没有在这个提交上通过", self.decide()["input"]["refused"])

        def check():
            return self.bridge("check", todo=TODO, target=str(self.tree), argv=CHECK, operationId="c%d" % self.count)
        code, reply = check()
        self.assertEqual((code, reply["receipt"]["evidence"]), (0, "recorded"), reply)
        self.assertNotIn("refused", self.decide()["input"])
        self.commit("more.txt")
        self.assertIn("命令还没有在这个提交上通过", self.decide()["input"]["refused"])

    def test_a_paused_profile_and_an_unconfirmed_rook_plan_defer_the_request(self):
        effect = self.decide()
        self.s.set_mode("manual")
        self.assertEqual((self.authorize(effect), self.open(effect)), ("defer", (0, {"status": "deferred"})))
        self.s.set_mode("auto")
        self.rook("planning")
        effect = self.decide()
        self.assertEqual((self.authorize(effect), self.open(effect)), ("defer", (0, {"status": "deferred"})))
        self.rook("done")
        self.assertEqual(self.authorize(effect), "allow")
        self.assertNotPushed(effect, "Rook Task 已经完成")

    def test_a_push_url_of_another_project_is_refused(self):
        run(self.repo, "remote", "set-url", "--push", "origin", "https://gitlab.example.test/team/other.git")
        self.assertNotPushed(self.decide(), "origin push URL does not match")

    def test_git_configuration_that_sends_the_push_elsewhere_is_refused(self):
        def alias():
            run(self.tree, "remote", "set-url", "--push", "origin", "here:repo.git")
            run(self.tree, "config", "url.https://gitlab.example.test/team/.insteadOf", "here:")
        for key, change in (("pushInsteadOf", lambda: None), ("insteadOf", alias)):
            with self.subTest(key):
                self.doCleanups()
                self.setUp()
                effect = self.decide()
                change()
                run(self.tree, "config", "url.https://gitlab.example.test/other/." + key, "https://gitlab.example.test/team/")
                self.assertNotPushed(effect, "Git would push to another address")

    def test_a_base_that_moved_after_the_decision_stops_the_push(self):
        self.commit("more.txt")
        effect = self.decide()
        run(self.repo, "update-ref", "refs/remotes/origin/main", run(self.tree, "rev-parse", "HEAD~1"))
        self.assertNotPushed(effect, "共同起点")

    def test_no_grant_needs_no_fetch(self):
        chief_mr.revoke(self.s, TODO)
        with patch.object(lifecycle, "fetch_origin") as fetch:
            self.assertIn("用户还没有授权", self.decide()["input"]["refused"])
            fetch.assert_not_called()

    def test_fetch_redacts_credentials_before_truncating_the_error(self):
        error = "fatal: https://user:" + "secret" * 80 + "@example.test/repo"
        with patch.object(lifecycle, "git", return_value=subprocess.CompletedProcess([], 1, "", error)):
            with self.assertRaises(Conflict) as refused:
                lifecycle.fetch_origin(self.repo, "main")
        self.assertEqual(str(refused.exception), "git fetch origin main failed: fatal: https://example.test/repo")

    def test_a_main_that_cannot_be_fetched_is_a_refusal_with_its_reason(self):
        run(self.repo, "remote", "set-url", "origin", str(self.dir/"gone.git"))
        refused = self.decide()["input"]
        self.assertIn("git fetch origin main failed", refused["refused"])
        self.assertIsNone(refused["facts"]["base"])
        with self.slow_git("fetch"):
            self.assertIn("开 MR 前的检查没有完成", self.decide()["input"]["refused"])

    def test_a_goal_changed_after_the_decision_stops_the_push(self):
        effect = self.decide()
        self.s.change_todo(TODO, self.todo()["revision"], goal="Say goodbye")
        self.assertNotPushed(effect, "Goal 在决定开 MR 之后改了")
        self.assertEqual(self.open(self.decide())[0], 0)

    def test_another_unsettled_action_of_the_todo_stops_the_push(self):
        effect = self.decide()
        self.s.db.execute("INSERT INTO actions(id,todo_id,generation,revision,kind,target,intent,state,updated) VALUES('a',?,1,1,'send','w','{}','unknown',1)", (TODO,))
        self.assertNotPushed(effect, "reconcile unresolved Todo actions")

    def test_a_git_that_does_not_answer_is_a_refusal_with_its_reason(self):
        effect = self.decide()
        with self.slow_git("merge-base"):
            refused = self.decide()["input"]
            self.assertIn("开 MR 前的检查没有完成", refused["refused"])
            self.assertEqual(refused["facts"]["candidate"], effect["input"]["candidate"])
            self.assertEqual(self.authorize(effect), "allow")
            self.assertNotPushed(effect, "开 MR 前的检查没有完成")

    def test_a_worktree_without_a_commit_of_its_own_is_refused(self):
        run(self.tree, "reset", "-q", "--hard", "origin/main")
        self.assertNotPushed(self.decide(), "没有 origin/main 之外的提交")

    # 17
    def test_a_commit_or_a_revocation_after_the_decision_stops_the_push(self):
        effect = self.decide()
        self.commit("later.txt")
        self.assertNotPushed(effect, "新提交")
        effect = self.decide()
        chief_mr.revoke(self.s, TODO)
        self.assertNotPushed(effect, "撤回了授权")
        chief_mr.grant(self.s, TODO, GRANT[0], GRANT[1], ["other"])
        self.assertNotPushed(effect, "改了")

    def test_a_revocation_while_gitlab_is_read_stops_the_push(self):
        effect, read = self.decide(), delivery.GlabTransport.project

        def slow(*args):
            chief_mr.revoke(self.s, TODO)
            return read(*args)
        with patch.object(delivery.GlabTransport, "project", slow):
            self.assertNotPushed(effect, "撤回了授权")

    def test_what_a_person_changes_after_the_last_check_still_stops_the_push(self):
        for reason, change in (("撤回了授权", lambda: chief_mr.revoke(self.s, TODO)),
                               ("已经结束", lambda: self.s.change_todo(TODO, self.todo()["revision"], status="cancelled")),
                               ("Goal 在决定", lambda: self.s.change_todo(TODO, self.todo()["revision"], goal="Changed")),
                               ("改了", lambda: chief_mr.grant(self.s, TODO, GRANT[0], GRANT[1], ["other"])),
                               ("已经登记了 MR", lambda: delivery.register_target(self.s, TODO, *GRANT[:2], 9, ["build"]))):
            with self.subTest(reason):
                self.doCleanups()
                self.setUp()
                effect = self.decide()
                with self.between(change):
                    self.assertNotPushed(effect, reason)
                self.assertEqual(self.rows(), [])

    def test_a_profile_paused_after_the_last_check_defers_the_request(self):
        effect = self.decide()
        with self.between(lambda: self.s.set_mode("manual")):
            self.assertEqual(self.open(effect), (0, {"status": "deferred"}))
        self.assertEqual((self.log("push"), self.rows()), (0, []))

    def test_an_identical_new_grant_does_not_revive_a_revoked_push(self):
        effect = self.decide()

        def renew():
            chief_mr.revoke(self.s, TODO)
            chief_mr.grant(self.s, TODO, *GRANT)
        with self.between(renew):
            self.assertNotPushed(effect, "撤回了授权")
        self.assertEqual(self.open(self.decide())[0], 0)
        self.assertRegistered()

    def test_a_revocation_says_when_a_push_may_already_be_out(self):
        self.assertEqual(chief_mr.revoke(self.s, TODO), {"revoked": TODO})
        chief_mr.grant(self.s, TODO, *GRANT)
        self.lost()
        self.assertEqual(chief_mr.revoke(self.s, TODO), {"revoked": TODO, "notice": "这个 Task 有一次推送还没有结果，它可能已经发出"})

    # ---- one grant, one MR

    # 17b
    def test_the_grant_is_used_up_when_its_mr_is_registered(self):
        self.assertEqual(self.open(self.decide())[0], 0)
        self.assertIsNone(chief_mr.granted(self.s, TODO))
        self.s.change_todo(TODO, self.todo()["revision"], goal="Say goodbye")
        self.merge_under_a_new_goal()
        self.commit("goodbye.txt")
        effect = self.decide()
        self.assertIn("用户还没有授权开 MR", effect["input"]["refused"])
        self.assertEqual(self.open(effect)[0], 2)
        self.assertEqual((self.log("push"), self.log("create")), (1, 1))

    def test_after_a_merge_and_a_new_grant_one_request_registers_the_next_mr(self):
        self.assertEqual(self.open(self.decide())[0], 0)
        merged = run(self.tree, "rev-parse", "HEAD")
        self.s.change_todo(TODO, self.todo()["revision"], goal="Say goodbye")
        self.merge_under_a_new_goal()
        self.commit("goodbye.txt")
        chief_mr.grant(self.s, TODO, *GRANT)
        effect = self.decide()
        self.assertEqual((effect["input"]["base"], effect["input"]["facts"]["base"]), (merged, merged))
        code, reply = self.open(effect)
        self.assertEqual(code, 0, reply)
        self.assertEqual((delivery.target(self.s, TODO)["mr"], self.log("push"), self.log("create")), (8, 2, 2))

    def test_the_native_pipeline_registers_its_mr_in_a_profile_without_the_grant_table(self):
        self.s.db.execute("DROP TABLE mr_grants")
        pinned = {"candidate": run(self.tree, "rev-parse", "HEAD"), "base": run(self.repo, "rev-parse", "origin/main"),
                  "contract": delivery.contract(self.todo()), "turn": "review-1"}
        branch = run(self.tree, "branch", "--show-current")
        run(self.tree, "push", "-q", str(self.bare), "HEAD:refs/heads/" + branch)
        transport = delivery.GlabTransport()
        self.assertEqual(transport.request_mr(*GRANT[:2], branch, "Say hello")[0], 201)
        with closing(web_api.open_store(self.root, write=True)) as s:
            grant = {"host": GRANT[0], "project": GRANT[1], "required_checks": GRANT[2]}
            self.assertIsNone(delivery.open_candidate_mr(s, TODO, str(self.tree), grant, pinned, transport))
        self.assertRegistered()

    # 17c
    def test_an_mr_registered_after_the_goal_changed_belongs_to_the_goal_that_asked_for_it(self):
        effect = self.lost()
        self.s.change_todo(TODO, self.todo()["revision"], goal="Say goodbye")
        self.assertEqual(self.status(effect)["status"], "confirmed")
        self.assertRegistered()
        self.merge_under_a_new_goal()
        self.mode("create")
        self.commit("goodbye.txt")
        chief_mr.grant(self.s, TODO, *GRANT)
        self.assertEqual(self.open(self.decide())[0], 0)
        self.assertEqual((delivery.target(self.s, TODO)["mr"], self.log("push")), (8, 2))

    def test_a_refused_creation_leaves_the_grant_for_a_later_commit(self):
        self.mode("create", "422")
        self.assertEqual(self.open(self.decide())[0], 2)
        self.mode("create")
        self.commit("fixed.txt")
        self.assertEqual(self.open(self.decide())[0], 0)
        self.assertRegistered()

    # 17d
    def test_a_criterion_command_cannot_grant(self):
        chief_mr.revoke(self.s, TODO)
        argv = ["env", "PYTHONPATH=" + str(SRC), "HOME=" + str(self.dir), sys.executable, "-m", "chief_time.cli", "--root", str(self.root),
                "grant-mr", TODO, *GRANT[:2], "--check", "build"]
        self.s.change_todo(TODO, self.todo()["revision"], acceptance=[{"text": "It greets", "check": argv}])
        code, reply = self.bridge("check", todo=TODO, target=str(self.tree), argv=argv, operationId="c")
        self.assertEqual(code, 0, reply)
        self.assertIn("this command belongs to a person", reply["receipt"]["tail"])
        self.assertNotEqual(reply["receipt"]["exit"], 0)
        self.assertIsNone(chief_mr.granted(self.s, TODO))

    def test_a_message_and_a_repeated_grant_are_new_facts(self):
        def facts():
            return self.decide()["input"]["facts"]
        first = facts()
        self.assertEqual(facts(), first)
        self.s._event("m1", TODO, "human.message", {"text": "The hook is fixed"})
        self.assertEqual(facts(), {**first, "message": "m1"})
        chief_mr.grant(self.s, TODO, *GRANT)
        self.assertGreater(facts()["granted"], first["granted"])

    # ---- lost answers

    # 16
    def test_a_lost_creation_response_is_read_back_and_nothing_is_created_twice(self):
        effect = self.lost()
        self.assertEqual(self.status(effect)["status"], "confirmed")
        self.assertRegistered()
        self.assertEqual((self.log("push"), self.log("create")), (1, 1))

    def test_an_mr_whose_diff_refs_are_not_ready_is_waited_for_however_long_it_takes(self):
        self.mode("no-refs")
        effect = self.decide()
        self.assertEqual(self.open(effect)[0], 3)
        for late in ("", "a" * 40):
            self.mode("no-refs", late)
            self.later()
            self.assertEqual(self.status(effect), {"status": "unknown"})
        (self.forge/"no-refs").unlink()
        self.assertEqual(self.status(effect)["status"], "confirmed")
        self.assertEqual((self.log("push"), self.log("create")), (1, 1))

    def test_a_push_or_a_creation_that_did_not_say_no_is_not_a_refusal(self):
        effect = self.decide()
        self.mode("hold-push")
        child = self.process("open_mr", effect)
        os.kill(int(until(lambda: (self.forge/"holding").exists() and (self.forge/"holding").read_text())), signal.SIGTERM)
        self.assertEqual(child.wait(timeout=60), 3)
        (self.forge/"hold-push").unlink()
        self.mode("create", "502")
        self.later()
        self.assertEqual(self.status(effect), {"status": "unknown"})
        self.assertEqual((self.log("push"), self.log("create")), (2, 1))

    def test_an_unreadable_gitlab_keeps_the_request_unknown(self):
        effect = self.lost()
        self.mode("offline")
        self.later()
        self.assertEqual(self.status(effect), {"status": "unknown"})
        self.assertEqual((self.rows()[0]["state"], self.log("push")), ("unknown", 1))

    # 16a
    def killed_before_the_push(self):
        effect = self.decide()
        self.mode("hold-push")
        child = self.process("open_mr", effect)
        git = int(until(lambda: (self.forge/"holding").exists() and (self.forge/"holding").read_text()))
        self.assertEqual([r["state"] for r in self.rows()], ["unknown"])
        child.send_signal(signal.SIGKILL)
        child.wait()
        os.kill(git, signal.SIGKILL)
        (self.forge/"hold-push").unlink()
        self.assertEqual(run(self.bare, "for-each-ref", "--format=%(refname)"), "refs/heads/main")
        return effect

    def test_a_bridge_killed_before_the_push_is_made_up_for_once_after_150_seconds(self):
        effect = self.killed_before_the_push()
        self.later(140)
        self.assertEqual(self.status(effect), {"status": "unknown"})
        self.assertEqual(self.log("push"), 1, "an earlier bridge may still run")
        self.later(11)
        self.assertEqual(self.status(effect)["status"], "confirmed")
        self.assertRegistered()
        self.assertEqual((self.log("push"), self.log("create")), (2, 1))

    def test_a_grant_revoked_after_that_kill_ends_the_request_without_a_push(self):
        effect = self.killed_before_the_push()
        chief_mr.revoke(self.s, TODO)
        self.later()
        reply = self.status(effect)
        self.assertEqual(reply["status"], "absent")
        self.assertIn("撤回了授权", reply["error"])
        self.assertEqual((self.rows()[0]["state"], self.log("push"), self.mrs()), ("absent", 1, []))

    def test_a_paused_profile_is_not_pushed_for_after_that_kill(self):
        effect = self.killed_before_the_push()
        self.s.set_mode("manual")
        self.later()
        self.assertIn("Profile 已暂停", self.status(effect)["error"])
        self.assertEqual(self.log("push"), 1)

    def test_a_creation_that_never_lands_is_tried_twice_and_then_given_up(self):
        effect = self.lost("silent")
        self.assertEqual(self.status(effect), {"status": "unknown"})
        self.later()
        self.assertEqual(self.status(effect), {"status": "unknown"})
        self.assertEqual(self.log("create"), 2)
        self.online()
        self.later(140)
        self.assertEqual(self.status(effect), {"status": "unknown"}, "the second try gets the same time")
        self.later(11)
        reply = self.status(effect)
        self.assertEqual((reply["status"], self.log("create")), ("absent", 2))
        self.assertIn("tried twice; the last answer: GitLab did not confirm the MR (no HTTP status)", reply["error"])
        self.assertIn("Post https://gitlab.example.test/api: connection reset", reply["error"])

    def test_an_answer_that_says_try_again_is_no_refusal_and_ends_up_in_the_reason(self):
        for status in ("408", "429", "502"):
            with self.subTest(status):
                self.doCleanups()
                self.setUp()
                effect = self.decide()
                self.mode("create", status)
                self.assertEqual(self.open(effect)[0], 3)
                for expected in ("unknown", "absent"):
                    self.later()
                    reply = self.status(effect)
                    self.assertEqual(reply["status"], expected)
                self.assertIn("HTTP " + status, reply["error"])
                self.assertIn("you may not open merge requests now", reply["error"])
                self.assertEqual((self.log("push"), self.log("create")), (2, 2))

    def test_two_readbacks_at_once_make_up_for_a_lost_push_once(self):
        effect = self.killed_before_the_push()
        self.mode("create", "silent")
        self.later()
        with self.between(lambda: self.assertEqual(self.status(effect), {"status": "unknown"}), call=1):
            self.assertEqual(self.status(effect), {"status": "unknown"})
        self.assertEqual((self.log("push"), self.log("create")), (2, 1), "one of them by the bridge that was killed")

    def test_a_stale_readback_cannot_end_a_retry_that_has_started(self):
        effect = self.lost("silent")
        self.later()
        self.mode("create")
        self.mode("hold-push")
        read = delivery._closed_mr

        def race(*args):
            nonlocal child
            result = read(*args)
            child = self.process("open_mr_status", effect)
            until(lambda: (self.forge/"holding").exists())
            self.assertIn("notice", chief_mr.revoke(self.s, TODO))
            return result

        child = None
        try:
            with patch.object(delivery, "_closed_mr", race):
                self.assertEqual(self.status(effect), {"status": "unknown"})
        finally:
            (self.forge/"hold-push").unlink()
        self.assertEqual(child.wait(timeout=60), 0)
        self.assertEqual(self.status(effect)["status"], "confirmed")
        self.assertRegistered()

    def test_what_a_person_changes_after_the_last_check_also_stops_the_second_push(self):
        for reason, change in (("撤回了授权", lambda: chief_mr.revoke(self.s, TODO)), ("Profile 已暂停", lambda: self.s.set_mode("manual"))):
            with self.subTest(reason):
                self.doCleanups()
                self.setUp()
                effect = self.killed_before_the_push()
                self.later()
                with self.between(change, call=1):
                    reply = self.status(effect)
                self.assertEqual((reply["status"], self.log("push"), self.mrs()), ("absent", 1, []))
                self.assertIn(reason, reply["error"])

    def closed_by_a_person(self, effect):
        (self.forge/"mrs.json").write_text(json.dumps([{"iid": 7, "state": "closed", "sha": effect["input"]["candidate"], "title": "Older",
                                                        "source_branch": effect["input"]["branch"], "target_branch": "main"}]))

    def test_a_closed_mr_does_not_end_a_request_whose_push_still_runs(self):
        for name, begin in (("first", lambda: ("open_mr", self.decide())), ("second", lambda: ("open_mr_status", self.lost("silent")))):
            with self.subTest(name):
                self.doCleanups()
                self.setUp()
                op, effect = begin()
                self.mode("create")
                self.later()
                self.mode("hold-push")
                child = self.process(op, effect)
                until(lambda: (self.forge/"holding").exists())
                self.closed_by_a_person(effect)
                self.assertEqual(self.status(effect), {"status": "unknown"})
                (self.forge/"hold-push").unlink()
                self.assertEqual(child.wait(timeout=60), 0)
                self.assertEqual(json.loads(child.stdout.read())["status"], "confirmed")
                self.assertRegistered(iid=8, requests=2)

    def test_the_first_answer_is_the_last_one_when_the_second_try_was_killed(self):
        effect = self.lost("silent")
        self.later()
        self.mode("hold-push")
        child = self.process("open_mr_status", effect)
        git = int(until(lambda: (self.forge/"holding").exists() and (self.forge/"holding").read_text()))
        child.kill()
        child.wait()
        os.kill(git, signal.SIGKILL)
        self.later()
        self.assertIn("connection reset", self.status(effect)["error"])

    # 16b
    def test_a_bridge_killed_after_the_registration_is_confirmed_from_the_ledger(self):
        effect = self.decide()
        child = self.process("open_mr", effect, "import os\nfrom chief_time import chief_mr, superagent_bridge as b\n"
                                                "chief_mr._confirmed = lambda *a: os.kill(os.getpid(), 9)")
        self.assertEqual((child.wait(timeout=60), child.stdout.read()), (-signal.SIGKILL, ""))
        self.mode("offline")
        self.assertEqual(self.status(effect)["status"], "confirmed")
        self.assertRegistered()
        self.assertEqual((self.log("push"), self.log("create")), (1, 1))

    def test_a_bridge_that_outlives_its_effect_cannot_push(self):
        effect, project = self.decide(), delivery.GlabTransport.project

        def slow(*args):
            self.assertEqual(self.status(effect), {"status": "absent"})
            return project(*args)
        with patch.object(delivery.GlabTransport, "project", slow), self.assertRaises(Exception):
            self.open(effect)
        self.assertEqual((self.log("push"), [r["state"] for r in self.rows()]), (0, ["absent"]))
        self.assertEqual(self.open(self.decide())[0], 0, "the next request goes on")

    # 16c
    def test_the_mr_is_registered_whatever_happened_to_the_todo_since(self):
        def goal():
            self.s.change_todo(TODO, self.todo()["revision"], goal="Say goodbye")

        def ask():
            code, reply = self.bridge("ask", todo=TODO, revision=self.todo()["revision"], question="Which?", basis="It matters", operationId="a")
            self.assertEqual(code, 0, reply)
        for name, change in (("commit", lambda: self.commit("later.txt")), ("dirty", lambda: (self.tree/"loose").write_text("x")),
                             ("question", ask), ("goal", goal), ("paused", lambda: self.s.set_mode("manual")),
                             ("revoked", lambda: chief_mr.revoke(self.s, TODO))):
            with self.subTest(name):
                self.doCleanups()
                self.setUp()
                effect = self.lost()
                change()
                self.assertEqual(self.status(effect)["status"], "confirmed")
                self.assertRegistered()

    # 16d
    def test_checks_changed_meanwhile_do_not_open_a_second_request(self):
        effect = self.lost()
        chief_mr.grant(self.s, TODO, GRANT[0], GRANT[1], ["other"])
        self.assertEqual(self.status(effect)["status"], "confirmed")
        self.assertRegistered(checks=("build",))
        self.assertEqual(len(self.rows()), 1)
        self.assertIsNone(chief_mr.granted(self.s, TODO), "the changed grant is used up too")

    # 16e
    def test_an_mr_closed_before_the_readback_ends_the_request_and_the_next_one_opens_another(self):
        effect = self.lost()
        self.close()
        self.assertEqual(self.status(effect), {"status": "absent", "error": "GitLab MR !7 is closed"})
        self.assertEqual(self.status(effect), {"status": "absent", "error": "GitLab MR !7 is closed"})
        self.assertEqual(self.log("create"), 1)
        self.mode("create")
        self.assertEqual(self.open(self.decide())[0], 0)
        self.assertRegistered(iid=8, requests=2)

    def test_an_mr_that_is_not_what_was_pinned_is_named_and_not_registered(self):
        for refspec, reason in (("HEAD~1:refs/heads/%s", "is at another commit"), ("HEAD:refs/heads/main", "has another base")):
            with self.subTest(reason):
                self.doCleanups()
                self.setUp()
                effect = self.lost()
                run(self.tree, "push", "-qf", str(self.bare), refspec.replace("%s", effect["input"]["branch"]))
                self.assertIn("GitLab MR !7 " + reason, self.status(effect)["error"])
                self.assertEqual(self.s.rows("SELECT * FROM delivery_targets"), [])

    # ---- refusals

    # 16h
    def test_a_refused_push_fails_with_the_words_of_the_remote_and_is_not_repeated(self):
        self.refuse("no pushes: see https://user:secret@gitlab.example.test/rules")
        effect = self.decide()
        code, reply = self.open(effect)
        self.assertEqual(code, 2, reply)
        self.assertIn("no pushes: see https://gitlab.example.test/rules", reply["message"])
        self.assertIn("pre-receive hook declined", reply["message"])
        self.later()
        self.assertEqual(self.status(effect), {"status": "absent", "error": reply["message"]})
        self.assertEqual((self.log("push"), self.log("create")), (1, 0))
        self.assertNotIn("secret", json.dumps([dict(r) for r in self.s.rows("SELECT * FROM actions")]))

    def test_a_refused_creation_fails_with_the_words_of_gitlab(self):
        for status in ("400", "403"):
            with self.subTest(status):
                self.doCleanups()
                self.setUp()
                self.mode("create", status)
                code, reply = self.open(self.decide())
                self.assertEqual(code, 2, reply)
                self.assertIn("HTTP " + status, reply["message"])
                self.assertIn("you may not open merge requests now", reply["message"])
                self.assertEqual((self.log("push"), self.log("create"), self.rows()[0]["state"]), (1, 1, "absent"))

    def test_a_refusal_is_not_hidden_by_an_older_closed_mr_of_the_same_commit(self):
        effect = self.decide()
        self.closed_by_a_person(effect)
        self.mode("create", "403")
        self.assertIn("HTTP 403", self.open(effect)[1]["message"])

    def test_a_credential_cut_in_half_by_the_length_limit_is_not_reported(self):
        # The last 300 characters begin inside the password.
        said = "Post https://user:hidden-secret@gitlab.example.test/" + "x" * 275
        self.assertTrue(said[-300:].startswith("cret@"), said[-300:][:20])
        transport = delivery.GlabTransport()
        with patch.object(transport, "_run", return_value=subprocess.CompletedProcess([], 1, "", said)):
            with self.assertRaises(delivery.TransportError) as read:
                transport.project(*GRANT[:2])
            status, body = transport.request_mr(*GRANT[:2], "branch", "title")
        self.assertIsNone(status)
        for told in (str(read.exception), body["error"]):
            self.assertIn("gitlab.example.test/xxx", told)
            self.assertNotIn("cret", told)

    def test_the_credentials_of_a_header_or_a_parameter_are_not_reported(self):
        said = "PRIVATE-TOKEN: glpat-hidden\nauthorization: Bearer hidden\nGET /user?private_token=hidden&page=2\n403 Forbidden"
        told = "PRIVATE-TOKEN: \nauthorization:\nGET /user?private_token=&page=2\n403 Forbidden"
        transport = delivery.GlabTransport()
        with patch.object(transport, "_run", return_value=subprocess.CompletedProcess([], 1, "", said)):
            with self.assertRaises(delivery.TransportError) as read:
                transport.project(*GRANT[:2])
        self.assertEqual(str(read.exception), told)
        with patch.object(transport, "_run", return_value=subprocess.CompletedProcess([], 1, "HTTP/2.0 403 Forbidden\n\n" + json.dumps({"message": said}), "")), \
                patch.object(delivery, "_push", return_value=subprocess.CompletedProcess([], 0, "", "")):
            refused = delivery._push_and_create("", "", self.decide()["input"], "title", transport)["refused"]
        self.assertNotIn("hidden", refused)
        self.assertIn("403 Forbidden", refused)

    def test_a_refusal_whose_readback_failed_is_not_pushed_again(self):
        self.mode("create", "403")
        effect, mrs = self.decide(), delivery.GlabTransport.mrs

        def second_fails(transport, *args):
            if self.log("create"):
                raise delivery.TransportError("Get https://user:secret@gitlab.example.test: timeout")
            return mrs(transport, *args)
        with patch.object(delivery.GlabTransport, "mrs", second_fails):
            code, reply = self.open(effect)
        self.assertEqual((code, "secret" in reply["message"]), (3, False), reply)
        self.later()
        self.assertIn("HTTP 403", self.status(effect)["error"])
        self.assertEqual(self.log("push"), 1)

    # ---- the person

    # 16f
    def test_a_person_settles_the_ledger_row_too_and_the_todo_goes_on(self):
        effect = self.lost()
        self.close()

        def settle():
            return self.bridge("human_settle", todo=TODO, turn=effect["operationId"], input=effect["input"], outcome="absent", evidence="no MR in GitLab")
        with self.assertRaisesRegex(Conflict, "reconcile the authorized MR creation"):
            delivery.register_target(self.s, TODO, "gitlab.example.test", "team/repo", 9, ["build"])
        for _ in range(2):
            self.assertEqual((settle()[0], settle()[1]["state"]), (0, "absent"))
        self.assertEqual(json.loads(self.rows()[0]["receipt"])["evidence"], "no MR in GitLab")
        delivery.register_target(self.s, TODO, "gitlab.example.test", "team/repo", 9, ["build"])
        self.assertIsNone(chief_mr.granted(self.s, TODO), "the MR a person registered uses the grant up")

    def settle(self, effect, outcome):
        return self.bridge("human_settle", todo=TODO, turn=effect["operationId"], input=effect["input"], outcome=outcome, evidence="I looked")

    def test_a_request_a_person_settled_before_its_row_was_written_cannot_push_any_more(self):
        effect, project = self.decide(), delivery.GlabTransport.project

        def slow(*args):
            code, reply = self.settle(effect, "absent")
            self.assertEqual((code, reply["state"]), (0, "absent"))
            return project(*args)
        with patch.object(delivery.GlabTransport, "project", slow), self.assertRaises(Exception):
            self.open(effect)
        self.assertEqual((self.log("push"), [r["state"] for r in self.rows()]), (0, ["absent"]))
        self.assertEqual(self.settle(effect, "absent")[1]["state"], "absent", "a replay")

    def test_a_person_who_settles_a_refused_request_writes_no_row(self):
        chief_mr.revoke(self.s, TODO)
        self.assertEqual(self.settle(self.decide(), "absent"), (0, {"action": None, "state": "missing"}))
        self.assertEqual(self.rows(), [])

    def test_a_person_who_confirms_the_mr_uses_the_grant_up(self):
        for name, begin in (("row", self.lost), ("no row", self.decide)):
            with self.subTest(name):
                self.doCleanups()
                self.setUp()
                effect = begin()
                self.assertEqual(self.settle(effect, "confirmed")[0], 0)
                self.assertIsNone(chief_mr.granted(self.s, TODO))
                renewed = chief_mr.grant(self.s, TODO, *GRANT)
                self.assertEqual(self.settle(effect, "confirmed")[1]["state"], "confirmed")
                self.assertEqual(chief_mr.granted(self.s, TODO)["project"], renewed["project"])
                self.assertEqual(self.status(effect)["status"], "confirmed")
                self.assertEqual(self.log("push"), int(name == "row"))

    def test_a_request_after_a_settled_one_does_not_end_on_the_same_closed_mr(self):
        self.mode("no-refs")
        effect = self.decide()
        self.assertEqual(self.open(effect)[0], 3)
        self.close()
        self.assertEqual(self.bridge("human_settle", todo=TODO, turn=effect["operationId"], input=effect["input"], outcome="absent", evidence="closed it")[0], 0)
        (self.forge/"no-refs").unlink()
        self.mode("create", "silent")
        again = self.decide()
        self.assertEqual(self.open(again)[0], 3)
        self.online()
        self.assertEqual(self.status(again), {"status": "unknown"}, "!7 ended the settled request")

    def cli(self, *args, **env):
        return subprocess.run([sys.executable, "-m", "chief_time.cli", "--root", str(self.root), *args], capture_output=True, text=True,
                              env={**os.environ, "PYTHONPATH": str(SRC), "HOME": str(self.dir), **env})

    def test_only_a_person_grants_and_revokes_and_only_for_gitlab(self):
        chief_mr.revoke(self.s, TODO)
        for command in (("grant-mr", TODO, *GRANT[:2], "--check", "build"), ("revoke-mr", TODO)):
            refused = self.cli(*command, HOOPOE_NATIVE_WORKER="1")
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn("this command belongs to a person", refused.stdout + refused.stderr)
        self.assertIsNone(chief_mr.granted(self.s, TODO))
        done = self.cli("grant-mr", TODO, *GRANT[:2], "--check", "build", "--check", "lint")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(chief_mr.granted(self.s, TODO), {"host": GRANT[0], "project": GRANT[1], "required_checks": ["build", "lint"]})
        self.assertIn("requires GitLab", self.cli("grant-mr", TODO, "github.com", "a/b", "--check", "x").stderr)
        self.assertEqual(self.cli("revoke-mr", TODO).returncode, 0)
        self.assertIsNone(chief_mr.granted(self.s, TODO))
        self.assertNotEqual(self.cli("revoke-mr", TODO).returncode, 0)

    def test_a_person_who_confirms_the_effect_is_told_to_register_the_mr(self):
        for outcome, told in (("confirmed", True), ("absent", False)):
            done = self.cli("resolve-effect", "--todo", TODO, "--operation", "hoopoe:work:1:0:open_mr", "--outcome", outcome, "--evidence", "seen")
            self.assertEqual((done.returncode, "delivery-target" in done.stdout), (0, told), done.stderr)


if __name__ == "__main__":
    unittest.main()
