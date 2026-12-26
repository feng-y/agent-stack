"""The Chief's `hoopoe.open_mr` through the bridge, against real Git with a bare remote and a GitLab that remembers.

superagent-host/native-dispatch.test.ts runs the same path under the real Host.
"""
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

from chief_time import chief_mr, delivery, lifecycle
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

    def refuse(self, words="you may not push to this branch"):
        hook = self.bare/"hooks"/"pre-receive"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\necho '%s' >&2\nexit 1\n" % words)
        hook.chmod(0o700)
        return hook

    def decide(self):
        self.count += 1
        operation = "hoopoe:work:%d:0:open_mr" % self.count
        code, pinned = self.bridge("open_mr_basis", todo=TODO, operationId=operation)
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
            "facts": {"candidate": head, "answered": "", "grant": {"host": GRANT[0], "project": GRANT[1], "required_checks": ["build"]}}})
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

        cases = (("用户还没有授权开 MR", lambda: chief_mr.revoke(self.s, TODO)),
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
        self.assertEqual((self.authorize(effect), self.open(effect)), ("defer", (0, {"status": "deferred"})))
        self.rook("done")
        self.assertEqual(self.authorize(effect), "allow")
        self.assertNotPushed(effect, "Rook Task 已经完成")

    def test_a_push_url_of_another_project_is_refused(self):
        run(self.repo, "remote", "set-url", "--push", "origin", "https://gitlab.example.test/team/other.git")
        self.assertNotPushed(self.decide(), "origin push URL does not match")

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
        self.assertIn("tried twice", reply["error"])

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
        self.mode("create", "403")
        code, reply = self.open(self.decide())
        self.assertEqual(code, 2, reply)
        self.assertIn("HTTP 403", reply["message"])
        self.assertIn("you may not open merge requests", reply["message"])
        self.assertEqual((self.log("push"), self.log("create"), self.rows()[0]["state"]), (1, 1, "absent"))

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
            return self.bridge("human_settle", todo=TODO, turn=effect["operationId"], outcome="absent", evidence="no MR in GitLab")
        with self.assertRaisesRegex(Conflict, "reconcile the authorized MR creation"):
            delivery.register_target(self.s, TODO, "gitlab.example.test", "team/repo", 9, ["build"])
        for _ in range(2):
            self.assertEqual((settle()[0], settle()[1]["state"]), (0, "absent"))
        self.assertEqual(json.loads(self.rows()[0]["receipt"])["evidence"], "no MR in GitLab")
        delivery.register_target(self.s, TODO, "gitlab.example.test", "team/repo", 9, ["build"])
        self.assertEqual(self.bridge("human_settle", todo=TODO, turn="none", outcome="absent", evidence="x")[1]["state"], "missing")

    def test_a_request_after_a_settled_one_does_not_end_on_the_same_closed_mr(self):
        self.mode("no-refs")
        effect = self.decide()
        self.assertEqual(self.open(effect)[0], 3)
        self.close()
        self.assertEqual(self.bridge("human_settle", todo=TODO, turn=effect["operationId"], outcome="absent", evidence="closed it")[0], 0)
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
