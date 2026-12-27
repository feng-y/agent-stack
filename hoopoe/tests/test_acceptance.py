"""A Goal completes only on evidence for each criterion, and only its user, or a Pipeline the user wrote, accepts it."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from chief_time import acceptance, check_jobs, core_peer, delivery, handoff, lifecycle, pipeline, rook, superagent_bridge, workspace_pipelines
from chief_time.store import Conflict, Store
from goal_fixture import accept, confirm
import test_dispatch_effect
from test_superagent_bridge import call
from test_goal_revision_delivery import rook_spec

CHECK = ["python3", "-m", "unittest", "probe"]


def publish(catalog, slug, **extra):
    definition = {"name": slug, "stages": [{"id": "build", "title": "Build", "acceptance": "a candidate"},
                                           {"id": "review", "title": "Review", "acceptance": "a verdict"}], **extra}
    workspace_pipelines.update(catalog, {"action": "draft", "slug": slug, "expect": 0, "definition": definition})
    return workspace_pipelines.update(catalog, {"action": "publish", "slug": slug, "expect": 1})["versions"][0]["id"]


def ran_by(run):
    """The bridge's `check`, with `run` in place of the command's own process."""
    return mock.patch.object(check_jobs, "criterion", side_effect=lambda s, todo, argv, cwd, source: acceptance.run_check(s, todo, argv, cwd, source, run))


class Case(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.commit("one")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, text):
        (self.repo / "file").write_text(text)
        self.git("add", "file")
        self.git("commit", "-qm", text)
        return self.git("rev-parse", "HEAD")

    def start(self, criteria, authority=("send",), pipeline_id=None):
        """One Todo whose Worker sits in the repository, under a SuperAgent Chief."""
        self.root = self.base / "goals" / "task"
        if pipeline_id:
            handoff.create(self.base / "goals", "task", "sample", "Task", pipeline_id=pipeline_id, owner_todo_id="work",
                           initial_todo={"goal": "Ship it", "acceptance": criteria, "authority": list(authority)})
        self.s = Store(self.root)
        self.addCleanup(lambda: self.s.close())
        if not pipeline_id:
            self.s.create_todo("work", "Ship it", criteria, list(authority), auto=True)
        self.s.bind("work", {"address": "t1", "core": "c", "created_ms": 1, "pid": 1, "foreground_pid": 1, "app": "w", "session": None})
        (self.root / "engine.json").write_text(json.dumps({"engine": "superagent"}))
        self.s.engage_superagent()

    def todo(self):
        return self.s.todo("work")

    def check(self, exit=0, op="op-check", argv=CHECK, touch=None):
        def run(_, cwd):
            if touch:
                (Path(cwd) / touch).write_text("x")
            return {"exit": exit, "tail": "ran"}
        with mock.patch.object(superagent_bridge, "cwd_of", return_value=str(self.repo)), \
                ran_by(run):
            return call({"op": "check", "root": str(self.root), "todo": "work", "target": "t1", "argv": argv, "operationId": op})[1]["receipt"]

    def complete(self, op="op-complete", revision=None):
        return call({"op": "update", "root": str(self.root), "todo": "work", "revision": revision or self.todo()["revision"],
                     "status": "completed", "evidence": ["the Worker says done"], "operationId": op})[1]

    def reviewed(self, ident, head, state="passed"):
        t = self.todo()
        self.s.db.execute("INSERT INTO delivery_reviews(id,todo_id,goal_revision,target,head_sha,target_branch,base_sha,contract,"
                          "reviewer,state,created,updated) VALUES(?,'work',?,'{}',?,'main','b',?,'r',?,?,?)",
                          (ident, t["work_revision"], head, delivery.contract(t), state, time.time(), time.time()))

    def results(self):
        return {r["id"]: r["result"] for r in self.todo()["criterion_evidence"]}


class IndependentEvidenceTests(Case):
    def test_overall_pass_does_not_prove_two_text_criteria_even_with_a_grant(self):
        granting = publish(self.base / "goals", "granting", chiefAccepts=True)
        self.start(["file exists", "missing.txt exists"], pipeline_id=granting)
        self.s.db.execute("UPDATE todos SET project=?", (str(self.repo),))
        self.assertFalse((self.repo / "missing.txt").exists())
        self.reviewed("r", self.git("rev-parse", "HEAD"))
        self.assertEqual({"c1": None, "c2": None}, self.results())
        self.assertFalse(acceptance.chief_may_accept(self.s, self.todo()))
        artifact = self.s.pin_artifact("work", url="https://example.org/build", version=self.git("rev-parse", "HEAD"),
                                       created_by="user", pinned_by="user")["versionId"]
        with self.s.tx():
            for stage in ("build", "review"):
                pipeline.write_stage(self.s, handoff.meta(self.root)["pipeline"], "work", stage, "completed", ["artifact:" + artifact])
        self.assertEqual("asked", self.complete()["receipt"]["acceptance"])
        decision = self.s.row("SELECT checklist FROM decisions WHERE state='open'")
        self.assertIn("missing.txt exists", decision["checklist"])

    def test_green_discovery_cannot_replace_the_pinned_test(self):
        probe = self.repo / "test_probe.py"
        probe.write_text("import unittest\nclass Test(unittest.TestCase):\n    def test_file(self): self.assertTrue(False)\n")
        smoke = self.repo / "test_smoke.py"
        smoke.write_text("import unittest\nclass Smoke(unittest.TestCase):\n    def test_ok(self): pass\n")
        self.git("add", probe.name, smoke.name)
        baseline = self.commit("pin test")
        check = ["git", "diff", "--exit-code", baseline, "HEAD", "--", probe.name]
        granting = publish(self.base / "goals", "granting", chiefAccepts=True)
        self.start([{"text": "keep the regression test intact", "check": check}], pipeline_id=granting)
        self.s.db.execute("UPDATE todos SET project=?", (str(self.repo),))

        def run(argv, cwd):
            return {"exit": subprocess.run(argv, cwd=cwd, capture_output=True).returncode}

        for change in ("weaken", "delete"):
            with self.subTest(change=change):
                if change == "weaken":
                    probe.write_text(probe.read_text().replace("False", "True"))
                else:
                    probe.unlink()
                self.git("add", "-u")
                self.s.db.execute("UPDATE delivery_reviews SET state='invalidated'")
                self.reviewed(change, self.commit(change))
                self.assertEqual(0, run([sys.executable, "-B", "-m", "unittest", "discover"], self.repo)["exit"])
                acceptance.run_check(self.s, "work", check, str(self.repo), change, run)
                self.assertEqual({"c1": "failed"}, self.results())
                self.assertFalse(acceptance.chief_may_accept(self.s, self.todo()))


class CriterionEvidenceTests(Case):
    def setUp(self):
        super().setUp()
        self.start([{"text": "tests pass", "check": CHECK}, "docs updated"])

    def test_a_missing_check_is_named_and_the_worker_s_word_is_not_evidence(self):
        got = self.complete()
        self.assertEqual("failed", got["status"])
        self.assertIn("c1「tests pass」", got["error"])
        self.assertEqual("running", self.todo()["goal_state"])

    def failure(self):
        return acceptance.describe(acceptance.current(self.s, self.todo())[0])

    def test_a_program_that_does_not_exist_is_a_failed_check(self):
        missing = ["no-such-program-for-this-test"]
        self.s.change_todo("work", self.todo()["revision"], acceptance=[{"text": "tests pass", "check": missing}])
        with mock.patch.object(superagent_bridge, "cwd_of", return_value=str(self.repo)):
            got = call({"op": "check", "root": str(self.root), "todo": "work", "target": "t1", "argv": missing, "operationId": "op"})
        self.assertEqual((0, "confirmed"), (got[0], got[1]["status"]))
        self.assertEqual("failed", self.results()["c1"])

    def test_only_a_passing_run_on_a_clean_commit_counts(self):
        self.assertEqual("recorded", self.check(exit=1, op="failed")["evidence"])
        self.assertEqual({"c1": "failed", "c2": None}, self.results())
        self.check(op="passes")
        self.assertEqual("passed", self.results()["c1"])
        self.check(exit=None, op="timeout")
        self.assertRegex(self.failure(), "未通过 .*命令没有得出结果")
        self.check(op="writes", touch="left-behind")
        self.assertRegex(self.failure(), "未通过 .*命令改动了工作区")
        (self.repo / "left-behind").unlink()
        self.check(op="passes-again")
        (self.repo / "left-behind").write_text("x")
        self.check(op="dirty")
        self.assertRegex(self.failure(), "未通过 .*工作区有未提交的改动")
        self.assertEqual({"c1": "failed", "c2": None}, self.results())
        (self.repo / "left-behind").unlink()
        self.assertEqual("asked", self.complete()["receipt"]["acceptance"], "a failed check is the user's to judge")
        self.assertIn("有 1 条未通过", self.todo()["decision"])
        self.s.answer("work", self.todo()["revision"], self.todo()["decision_id"], acceptance.REJECT)
        self.assertNotIn("evidence", self.check(op="other", argv=["git", "status"]))
        self.check(op="passed")
        self.assertEqual({"c1": "passed", "c2": None}, self.results())

    def test_a_goal_changed_during_the_check_takes_no_evidence(self):
        def runner(argv, cwd):
            self.s.change_todo("work", self.todo()["revision"], goal="Another goal")
            return {"exit": 0, "tail": ""}
        self.assertIn("Goal changed", acceptance.run_check(self.s, "work", CHECK, str(self.repo), "op", runner)["evidence"])
        self.assertEqual({"c1": None, "c2": None}, self.results())

    def test_chief_assesses_the_current_worktree_not_an_earlier_pass(self):
        self.check()
        self.reviewed("review", self.git("rev-parse", "HEAD"))

        def brief():
            with mock.patch.object(superagent_bridge, "cwd_of", return_value=str(self.repo)):
                return call({"op": "brief", "root": str(self.root), "todo": "work"})[1]["inspect"]["todo"]

        self.assertEqual(brief()["goal_state"], "acceptance")
        (self.repo / "file").write_text("changed after check")
        changed = brief()
        self.assertEqual(changed["goal_state"], "running")
        self.assertEqual(changed["criterion_evidence"][0]["why"], acceptance.DIRTY)
        self.commit("next")
        self.assertIsNone(brief()["criterion_evidence"][0]["result"])

    def test_a_passed_check_does_not_cover_later_uncommitted_changes(self):
        self.check()
        (self.repo / "file").write_text("uncommitted")
        self.assertRegex(self.failure(), "未通过 .*工作区有未提交的改动")
        self.assertEqual("asked", self.complete()["receipt"]["acceptance"], "the user can still judge it")

    def test_unittest_count_survives_skips_and_buffered_output(self):
        argv = ["python3", "-m", "unittest", "discover"]
        tail = "-" * 70 + "\nRan 0 tests in 0.000s\n\nOK (skipped=1)\nbuffered output\n"
        self.assertTrue(acceptance.empty_unittest(argv, tail))
        self.assertFalse(acceptance.empty_unittest(argv, tail + "-" * 70 + "\nRan 1 test in 0.001s\n\nOK\n"))
        self.assertFalse(acceptance.empty_unittest(["echo", tail], tail))

    def test_empty_unittest_discovery_does_not_prove_a_criterion_or_pass_a_job(self):
        argv = ["python3", "-B", "-m", "unittest", "discover"]
        self.s.change_todo("work", self.todo()["revision"], acceptance=[{"text": "tests pass", "check": argv}])
        receipt = acceptance.run_check(self.s, "work", argv, str(self.repo), "empty", superagent_bridge.run)
        job = check_jobs._run(self.base, {"cwd": self.repo, "commands": [argv]})
        expected = subprocess.run(argv, cwd=self.repo, capture_output=True).returncode
        self.assertEqual((expected, expected), (receipt["exit"], job["results"][0]["exit"]))
        self.assertEqual(("failed", False), (self.results()["c1"], job["passed"]))
        if expected == 0:  # Newer unittest versions already exit with a failure for empty discovery.
            self.assertEqual(receipt["why"], job["results"][0]["why"])
        (self.repo / "test_one.py").write_text("import unittest\nclass One(unittest.TestCase):\n    def test_one(self): pass\n")
        self.git("add", "test_one.py")
        self.commit("one test")
        self.assertTrue(check_jobs._run(self.base, {"cwd": self.repo, "commands": [argv]})["passed"])

    def test_hidden_untracked_files_do_not_prove_the_commit(self):
        self.git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(self.repo), "sub")
        self.commit("add submodule")
        self.git("config", "status.showUntrackedFiles", "no")
        self.git("config", "submodule.sub.ignore", "all")
        self.git("-C", "sub", "config", "status.showUntrackedFiles", "no")
        for name in ("new_file", "sub/new_file"):
            with self.subTest(name=name):
                argv = ["test", "-f", name]
                self.s.change_todo("work", self.todo()["revision"], acceptance=[{"text": "file exists", "check": argv}])
                (self.repo / name).write_text("not committed")
                self.assertEqual("", self.git("status", "--porcelain"))
                receipt = acceptance.run_check(self.s, "work", argv, str(self.repo), name, superagent_bridge.run)
                (self.repo / name).unlink()
                self.assertEqual((0, "recorded"), (receipt["exit"], receipt["evidence"]))
                self.assertEqual(["failed"], list(self.results().values()))

    def test_a_clean_or_ignored_only_worktree_still_proves_the_commit(self):
        self.git("config", "status.showUntrackedFiles", "no")
        self.check(op="clean")
        self.assertEqual("passed", self.results()["c1"])
        (self.repo / ".git" / "info" / "exclude").write_text("ignored\n")
        (self.repo / "ignored").write_text("x")
        self.check(exit=1, op="failed")
        self.check(op="ignored-only")
        self.assertEqual("passed", self.results()["c1"])
        self.assertEqual("no", self.git("config", "status.showUntrackedFiles"))

    def test_a_commit_made_during_the_check_leaves_both_commits_without_a_result(self):
        def runner(argv, cwd):
            self.commit("made during " + argv[0])
            return {"exit": 0, "tail": ""}
        for argv in (CHECK, ["git", "status"]):
            before = self.git("rev-parse", "HEAD")
            receipt = acceptance.run_check(self.s, "work", argv, str(self.repo), "op", runner)
            after = self.git("rev-parse", "HEAD")
            self.assertEqual({"exit": 0, "tail": "", "evidence": "not recorded: the commit changed during the check, from %s to %s" % (before[:12], after[:12])}, receipt)
        self.assertEqual(0, self.s.row("SELECT count(*) AS n FROM criterion_evidence")["n"])

    def test_output_that_is_not_text_does_not_lose_the_result(self):
        self.assertEqual({"exit": 0, "tail": "\ufffd"}, superagent_bridge.run(["printf", "\\377"], str(self.repo)))

    def test_a_command_that_cannot_fail_is_no_check(self):
        g = self.s.profile()["generation"]
        for argv in (["true"], ["/bin/true"], [":"], ["echo", "ok"], ["git", "status"]):
            wanted = [{"text": "docs updated", "check": argv}]
            with self.assertRaisesRegex(Conflict, "proves nothing"):
                self.s.propose_goal("work", self.todo()["revision"], g, acceptance=wanted, basis="b")
            with self.assertRaisesRegex(Conflict, "proves nothing"):
                self.s.change_todo("work", self.todo()["revision"], acceptance=wanted)
        self.s.change_todo("work", self.todo()["revision"], acceptance=[{"text": "docs updated", "check": ["git", "diff", "--check"]}])

    def test_every_run_counts_and_the_last_one_decides(self):
        for op, code, result in (("one", 0, "passed"), ("two", 1, "failed"), ("three", 0, "passed")):
            self.check(exit=code, op=op)
            self.assertEqual(result, self.results()["c1"])

    def test_a_repeated_check_is_recorded_once(self):
        self.check()
        self.check()
        self.assertEqual(1, self.s.row("SELECT COUNT(*) n FROM criterion_evidence")["n"])

    def test_evidence_of_an_earlier_goal_or_candidate_does_not_count(self):
        self.check()
        self.s.change_todo("work", self.todo()["revision"], acceptance=["tests pass", "docs and changelog updated"])
        self.assertEqual([CHECK, None], [c.get("check") for c in self.todo()["criteria"]], "the unchanged criterion keeps its check")
        self.assertEqual({"c1": None, "c3": None}, self.results())
        self.check(op="again")
        self.assertEqual("passed", self.results()["c1"])
        self.commit("two")
        self.assertIn("c1「tests pass」", self.complete()["error"], "the workspace moved on without a new run")
        self.check(exit=1, op="new-candidate")
        self.assertEqual("failed", self.results()["c1"])

    def test_the_user_s_word_does_not_follow_a_new_candidate(self):
        self.check()
        confirm(self.s, "work")
        self.assertEqual("acceptance", self.todo()["goal_state"])
        self.commit("two")
        self.check(op="again")
        self.assertEqual({"c1": "passed", "c2": None}, self.results())

    def test_the_user_accepts_by_naming_what_lacks_evidence(self):
        revision = self.todo()["revision"]
        with self.assertRaisesRegex(Conflict, "c1「tests pass」.*c2「docs updated」"):
            self.s.accept_goal("work", revision)
        with self.assertRaisesRegex(Conflict, "c1「tests pass」"):
            self.s.accept_goal("work", revision, ["c2"])
        with self.assertRaisesRegex(Conflict, "reason"):
            self.s.accept_goal("work", revision, ["c2"], ["c1"])
        with self.assertRaisesRegex(Conflict, "c9"):
            self.s.accept_goal("work", revision, ["c9"])
        self.assertEqual({"c1": None, "c2": None}, self.results(), "a refused acceptance leaves nothing behind")
        t = self.s.accept_goal("work", revision, ["c2"], ["c1"], "the runner is broken")
        self.assertEqual(("completed", {"c1": "waived", "c2": "passed"}), (t["status"], self.results()))
        self.assertIn("用户接受未满足", t["evidence"][0])
        self.assertEqual("the runner is broken", json.loads(self.s.row(
            "SELECT proof FROM criterion_evidence WHERE result='waived'")["proof"])["reason"])

    def test_a_command_on_another_commit_than_the_reviewed_mr_head_does_not_count(self):
        self.check()
        first = self.git("rev-parse", "HEAD")
        self.reviewed("r1", self.commit("two"))
        self.assertEqual({"c1": None, "c2": "passed"}, self.results())
        self.check(op="again")
        self.assertEqual({"c1": "passed", "c2": "passed"}, self.results())
        self.git("reset", "-q", "--hard", first)
        self.check(op="back")
        self.assertEqual({"c1": "passed", "c2": None}, self.results(), "the newest fact names the commit")
        self.s.db.execute("DELETE FROM delivery_reviews")
        self.reviewed("r2", "a" * 40)
        self.assertEqual({"c1": "passed", "c2": "passed"}, self.results(), "an MR of another repository leaves this one alone")

    def test_the_missing_review_is_noted_after_the_merge_too(self):
        self.reviewed("r", self.git("rev-parse", "HEAD"))
        self.commit("two")
        self.check()
        note = "注意：当前提交没有通过独立 Review"
        self.assertIn(note, acceptance.checklist(self.todo()["criterion_evidence"]))
        self.s.db.execute("UPDATE delivery_reviews SET state='invalidated'")
        self.assertIn(note, acceptance.checklist(self.todo()["criterion_evidence"]))

    def test_evidence_moves_with_a_transferred_todo(self):
        self.check()
        target = Store(self.base / "target")
        self.addCleanup(target.close)
        with target.tx():
            lifecycle._insert_rows(target, lifecycle._transfer_snapshot(self.s, "work", self.todo()["revision"]))
        self.assertEqual(["passed", None], [r["result"] for r in target.todo("work")["criterion_evidence"]])

    def test_a_goal_cannot_change_and_complete_in_one_write(self):
        self.check()
        confirm(self.s, "work")
        with self.assertRaisesRegex(Conflict, "change the Goal first"):
            self.s.change_todo("work", self.todo()["revision"], goal="Something else", status="completed")

    def test_restart_derives_the_same_evidence_and_state(self):
        self.check()
        confirm(self.s, "work")
        before = self.todo()
        self.s.close()
        self.s = Store(self.root)
        self.assertEqual(("acceptance", before), (before["goal_state"], self.todo()))

    def test_a_chief_s_check_needs_the_user_and_a_discarded_one_is_forgotten(self):
        g = self.s.profile()["generation"]
        t = self.s.propose_goal("work", self.todo()["revision"], g, acceptance=[{"text": "docs updated", "check": ["test", "-f", "docs"]}], basis="simpler")
        self.assertIn("docs updated：test -f docs", self.s.row("SELECT body FROM outbox WHERE id LIKE 'goal:%'")["body"])
        self.assertEqual([CHECK, None], [c.get("check") for c in t["criteria"]])
        self.s.discard_goal("work", 2)
        t = self.s.change_todo("work", self.todo()["revision"], acceptance=["docs updated"])
        self.assertEqual([{"id": "c2", "text": "docs updated"}], t["criteria"])


class CliTests(Case):
    def cli(self, *args, terminal=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("HC_")}
        env.update(PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"), **({"HC_TERMINAL_ID": terminal} if terminal else {}))
        got = subprocess.run([sys.executable, "-m", "chief_time.cli", "--root", str(self.root), *args], env=env, capture_output=True, text=True)
        return got.returncode, json.loads(got.stdout or got.stderr)

    def test_the_user_sets_a_check_and_accepts_but_a_worker_cannot(self):
        self.start(["tests pass", "docs updated"])
        code, t = self.cli("update", "work", "--revision", "1", "--check", "1=python3 -m unittest 'a b'")
        self.assertEqual((0, [["python3", "-m", "unittest", "a b"], None]), (code, [c.get("check") for c in t["criteria"]]))
        self.assertEqual(2, self.cli("update", "work", "--revision", "2", "--check", "3=true")[0])
        accepting = ("goal-accept", "work", "--revision", "2", "--confirm", "c1", "--confirm", "c2")
        code, refused = self.cli(*accepting, terminal="t1")
        self.assertEqual((2, "human group input must come from a separate user terminal, not a managed agent"), (code, refused["error"]))
        code, refused = self.cli(*accepting[:-2])
        self.assertEqual((2, True), (code, "c2「docs updated」" in refused["error"]))
        self.assertEqual("completed", self.cli(*accepting)[1]["status"])


    def test_only_the_user_binds_a_pipeline(self):
        self.start(["docs updated"])
        code, refused = self.cli("pipeline-bind", "work", pipeline.DEFAULT, terminal="t1")
        self.assertEqual((2, "human group input must come from a separate user terminal, not a managed agent"), (code, refused["error"]))
        self.assertNotIn("pipeline", handoff.meta(self.root))
        self.assertEqual(pipeline.DEFAULT, self.cli("pipeline-bind", "work", pipeline.DEFAULT)[1]["id"])


class WhoAcceptsTests(Case):
    def test_the_chief_asks_and_only_the_user_s_acceptance_completes(self):
        self.start([{"text": "tests pass", "check": CHECK}, "docs updated"], ("send", "accept", "merge"))
        with mock.patch("chief_time.delivery.completion_ready", return_value=None):
            self.check()
            revision = self.todo()["revision"]
            got = self.complete(revision=revision)
            self.assertEqual(("confirmed", "asked"), (got["status"], got["receipt"]["acceptance"]))
            self.assertEqual("earlier", self.complete(revision=revision)["receipt"]["applied"], "a lost reply does not ask twice")
        t = self.todo()
        self.assertEqual(("blocked", "acceptance", "accept"), (t["status"], t["goal_state"], t["decision_kind"]))
        asked, = self.s.open_decisions("work")
        self.assertRegex("\n".join(asked["checklist"]), "tests pass」：命令 .* 通过 @(.|\n)*docs updated」：独立 Review 没有结果")
        t = self.s.answer("work", t["revision"], asked["id"], "先放着")
        self.assertEqual("active", t["status"], "free text is an answer for the Chief, not an acceptance")
        self.complete("op-second")
        self.assertEqual("completed", accept(self.s, "work")["status"])
        self.assertEqual({"c1": "passed", "c2": "passed"}, self.results())

    def test_an_acceptance_is_for_the_candidate_that_was_asked(self):
        self.start([{"text": "tests pass", "check": CHECK}])
        self.check()
        self.complete()
        self.commit("two")
        for op in (None, "again"):
            if op:
                self.check(op=op)
            with self.assertRaisesRegex(Conflict, "candidate or its evidence changed.*暂不通过"):
                accept(self.s, "work")
        self.assertEqual("blocked", self.todo()["status"])
        self.s.answer("work", self.todo()["revision"], self.todo()["decision_id"], acceptance.REJECT)
        self.complete("op-again")
        self.assertEqual("completed", accept(self.s, "work")["status"])

    def test_the_fix_after_a_rejection_can_be_accepted(self):
        self.start([{"text": "tests pass", "check": CHECK}, "docs updated"])
        self.reviewed("r", self.git("rev-parse", "HEAD"))
        self.check()
        self.complete()
        self.s.answer("work", self.todo()["revision"], self.todo()["decision_id"], acceptance.REJECT)
        self.commit("the fix")
        self.check(op="fixed")
        self.assertEqual("asked", self.complete("op-fixed")["receipt"]["acceptance"])
        self.assertEqual("completed", accept(self.s, "work")["status"])

    def test_the_user_can_accept_what_did_not_pass(self):
        self.start([{"text": "tests pass", "check": CHECK}, "docs updated"])
        self.reviewed("r", self.git("rev-parse", "HEAD"), "failed")
        self.check(exit=1)
        self.complete()
        self.assertIn("有 2 条未通过", self.todo()["decision"])
        self.assertEqual("completed", accept(self.s, "work")["status"])
        self.assertEqual({"c1": "waived", "c2": "waived"}, self.results())

    def test_reopening_starts_the_evidence_anew(self):
        self.start([{"text": "tests pass", "check": CHECK}, "docs updated"])
        self.check()
        accept(self.s, "work")
        t = self.s.change_todo("work", self.todo()["revision"], status="active")
        self.assertEqual(("running", {"c1": None, "c2": None}), (t["goal_state"], self.results()))
        self.check(op="after")
        self.s.accept_goal("work", self.todo()["revision"], ["c2"])
        self.assertEqual({"c1": "passed", "c2": "passed"}, self.results())

    def test_criteria_proven_in_two_repositories(self):
        self.start([{"text": "server", "check": CHECK}, {"text": "client", "check": [*CHECK, "client"]}])
        self.check()
        first, self.repo = self.repo, self.base / "second"
        self.repo.mkdir()
        self.git("init", "-q")
        self.commit("other")
        self.check(op="client", argv=[*CHECK, "client"])
        self.assertEqual({"c1": "passed", "c2": "passed"}, self.results())
        self.repo = first
        self.commit("two")
        self.assertIn("c1「server」", self.complete()["error"])

    def test_a_worker_that_can_no_longer_retire_does_not_hold_the_acceptance(self):
        self.start(["docs updated"], ("send", "retire"))
        with mock.patch("chief_time.retirement.accepted"):
            t = self.s.change_todo("work", 1, generation=self.s.profile()["generation"], status="completed",
                                   evidence=["done"], delivery="reply")
        self.assertEqual("accept", t["decision_kind"])
        self.assertEqual("completed", accept(self.s, "work")["status"])
        self.assertIn("accepted reply ID", self.s.row("SELECT body FROM outbox WHERE id LIKE 'retire-attention:%'")["body"])

    def test_an_agent_cannot_publish_or_choose_the_pipeline_that_grants(self):
        catalog = self.base / "goals"
        granting = publish(catalog, "granting", chiefAccepts=True)
        self.start(["docs updated"])
        writes = (("pipeline-template-write", {"payload": json.dumps({"action": "draft", "slug": "own", "expect": 0, "definition": {}})}),
                  ("pipeline-default", {"template": granting, "expect": pipeline.DEFAULT}))
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t1"}):
            for op, args in writes:
                self.assertIn("belongs to the user", json.dumps(core_peer.local_call(catalog, op, args)))
            with self.assertRaisesRegex(Conflict, "belongs to the user"):
                handoff.create(catalog, "mine", "sample", "Task", pipeline_id=granting, owner_todo_id="work")
        with mock.patch.dict(os.environ, {"HOOPOE_NATIVE_WORKER": "1"}):
            self.assertIn("not a native Worker", json.dumps(core_peer.local_call(catalog, *writes[1])))
        default = Store(self.base / "default")
        self.addCleanup(default.close)
        default.activate({"address": "t-default", "core": "c", "created_ms": 1, "pid": 1, "foreground_pid": 1, "app": "w", "session": None})
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t-default"}):
            self.assertIn("belongs to the user", json.dumps(core_peer.local_call(catalog, *writes[1])), "the default Profile is not in the catalog")
        self.assertEqual(pipeline.DEFAULT, pipeline.default_for(catalog))
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t-user"}):
            self.assertEqual(200, core_peer.local_call(catalog, *writes[1])["status"])

    def test_a_grant_added_after_the_goal_was_confirmed_does_not_apply(self):
        catalog = self.base / "goals"
        plain, granting = publish(catalog, "plain"), publish(catalog, "granting", chiefAccepts=True)
        self.start([{"text": "tests pass", "check": CHECK}], pipeline_id=plain)
        self.s.db.execute("UPDATE todos SET project=?", (str(self.repo),))
        self.check()
        self.reviewed("r0", self.git("rev-parse", "HEAD"))
        self.assertEqual("acceptance", self.todo()["goal_state"], "everything but the grant is there")
        self.assertIsNone(self.todo()["acceptance_pipeline"])
        for binding in ({**handoff.meta(self.root)["pipeline"], "chiefAccepts": True}, pipeline.bind(granting, "work", catalog=catalog)):
            handoff.atomic_json(self.root / handoff.META, {**handoff.meta(self.root), "pipeline": binding})
            self.assertFalse(acceptance.chief_may_accept(self.s, self.todo()))
        # So does confirming a draft while the granting Pipeline is bound.
        self.s.propose_goal("work", self.todo()["revision"], self.s.profile()["generation"], goal="Ship it soon", basis="b")
        self.assertEqual(granting, self.s.confirm_goal("work", 2)["acceptance_pipeline"])
        # The user confirms a Goal while the granting Pipeline is bound: that is the grant.
        t = self.s.change_todo("work", self.todo()["revision"], goal="Ship it well")
        self.assertEqual((granting, False), (t["acceptance_pipeline"], acceptance.chief_may_accept(self.s, t)))
        self.check(op="again")
        self.assertFalse(acceptance.chief_may_accept(self.s, self.todo()), "no independent Review")
        self.s.db.execute("UPDATE delivery_reviews SET state='invalidated'")
        self.reviewed("r", self.git("rev-parse", "HEAD"))
        self.assertTrue(acceptance.chief_may_accept(self.s, self.todo()))
        handoff.atomic_json(self.root / handoff.META, {**handoff.meta(self.root), "pipeline": pipeline.bind(plain, "work", catalog=catalog)})
        self.assertFalse(acceptance.chief_may_accept(self.s, self.todo()))

    def test_no_built_in_pipeline_grants_acceptance(self):
        for ident in pipeline.TEMPLATES:
            self.assertNotIn("chiefAccepts", pipeline.bind(ident, "work"))


class GrantedPipelineTests(unittest.TestCase):
    goal, step, check, turn, settled, stages = (getattr(test_dispatch_effect.DispatchEffectTest, name) for name in
                                                ("goal", "step", "check", "turn", "settled", "stages"))

    def run_native(self, d, criteria=None, **extra):
        create = handoff.create
        with mock.patch.object(handoff, "create", lambda *a, initial_todo, **k: create(
                *a, initial_todo={**initial_todo, "acceptance": criteria or initial_todo["acceptance"]}, **k)):
            s, _, _ = self.goal(d, publish(Path(d) / "goals", "native", **extra))
        self.check(s, self.settled())
        self.assertEqual("running", s.todo("work")["goal_state"], "Development alone proves nothing")
        self.agent.dispatch_effects(s, self.wire)
        self.check(s, self.settled())
        self.assertEqual(["completed", "completed"], self.stages(s))
        (s.root / "engine.json").write_text(json.dumps({"engine": "superagent"}))
        s.engage_superagent()
        if criteria:
            return s, None
        self.assertEqual("acceptance", s.todo("work")["goal_state"], "Core's independent Review is the evidence")
        return s, s.change_todo("work", s.todo("work")["revision"], generation=s.profile()["generation"],
                                status="completed", evidence=["reviewed"])

    def test_the_user_s_pipeline_lets_the_chief_accept_a_reviewed_goal(self):
        with TemporaryDirectory() as d:
            self.assertEqual("completed", self.run_native(d, chiefAccepts=True)[1]["status"])

    def test_the_same_goal_without_the_grant_goes_to_the_user(self):
        with TemporaryDirectory() as d:
            s, t = self.run_native(d)
            self.assertEqual(("blocked", "acceptance"), (t["status"], t["goal_state"]))
            self.assertEqual("completed", accept(s, "work")["status"])

    def test_a_review_proves_only_its_own_candidate_and_goal(self):
        with TemporaryDirectory() as d:
            s, _ = self.run_native(d)
            result = lambda: [r["result"] for r in s.todo("work")["criterion_evidence"]]
            self.assertEqual(["passed"], result())
            development = json.loads(s.row("SELECT payload FROM inbox WHERE kind='pipeline.native_verified' ORDER BY rowid")["payload"])
            with s.tx():
                s._event("newer", "work", "pipeline.native_verified", {**development, "candidate": "b" * 40})
            self.assertEqual([None], result(), "a newer candidate has no Review yet")
            s.db.execute("DELETE FROM inbox WHERE id='newer'")
            self.assertEqual(["passed"], result())
            s.change_todo("work", s.todo("work")["revision"], goal="Another goal")
            self.assertEqual([None], result(), "the Review read the earlier Goal")

    def test_a_grant_does_not_replace_evidence(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d, publish(Path(d) / "goals", "native", chiefAccepts=True))
            (s.root / "engine.json").write_text(json.dumps({"engine": "superagent"}))
            s.engage_superagent()
            with mock.patch.object(pipeline, "guard_completion"):
                t = s.change_todo("work", s.todo("work")["revision"], generation=s.profile()["generation"],
                                  status="completed", evidence=["trust me"])
            self.assertEqual(("blocked", "accept"), (t["status"], t["decision_kind"]), "without a Review the user judges")

    def test_a_rook_spec_the_chief_confirms_carries_the_users_grant_but_does_not_renew_it(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d, publish(Path(d) / "goals", "native", chiefAccepts=True))
            (s.root / "engine.json").write_text(json.dumps({"engine": "superagent"}))
            s.engage_superagent()
            granted = lambda: s.todo("work")["acceptance_pipeline"]
            first = granted()
            self.assertIsNotNone(first)
            rook_spec(s, 2, "CSV", confirm=True)
            rook.confirm_spec(s, None, "work", rook_spec(s, 3, "Excel"))
            self.assertEqual((3, first), (s.todo("work")["goal_revision"], granted()), "the link and the new Spec each start one")
            with mock.patch.object(pipeline, "guard_completion"), mock.patch.object(rook, "completion_ready"):
                t = s.change_todo("work", s.todo("work")["revision"], generation=s.profile()["generation"],
                                  status="completed", evidence=["trust me"])
            s.answer("work", t["revision"], t["decision_id"], acceptance.REJECT)
            for revision, criterion in ((4, "PDF"), (5, "HTML")):
                rook.confirm_spec(s, None, "work", rook_spec(s, revision, criterion))
                self.assertIsNone(granted(), "the user sent it back; the Chief cannot take the acceptance again")
            s.change_todo("work", s.todo("work")["revision"], goal="The user states it again")
            self.assertEqual(first, granted())

    def test_a_commit_after_the_review_goes_to_the_user_and_cannot_borrow_a_check(self):
        with TemporaryDirectory() as d:
            s, _ = self.run_native(d)
            root = s.row("SELECT path FROM worktrees")["path"]
            s.answer("work", s.todo("work")["revision"], s.todo("work")["decision_id"], acceptance.REJECT)
            for args in (("commit", "--allow-empty", "-qm", "unreviewed"),):
                subprocess.run(["git", "-C", root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], check=True)
            t = s.change_todo("work", s.todo("work")["revision"], generation=s.profile()["generation"],
                              status="completed", evidence=["reviewed"])
            self.assertEqual("accept", t["decision_kind"])
            self.assertEqual(["c1「test」：独立 Review 没有结果"], s.open_decisions("work")[0]["checklist"])
            self.assertEqual("completed", accept(s, "work")["status"], "the user saw it and accepts")

    def test_commands_count_only_on_the_reviewed_commit_in_the_todo_s_worktree(self):
        with TemporaryDirectory() as d:
            s, _ = self.run_native(d, chiefAccepts=True, criteria=["test", {"text": "suite", "check": CHECK}])
            root = Path(s.row("SELECT path FROM worktrees")["path"])
            passing = lambda argv, cwd: {"exit": 0, "tail": ""}
            claim = lambda: s.change_todo("work", s.todo("work")["revision"], generation=s.profile()["generation"],
                                          status="completed", evidence=["reviewed"])
            other = Path(d) / "other"
            subprocess.run(["git", "init", "-q", str(other)], check=True)
            self.assertIn("must run in " + str(root), acceptance.run_check(s, "work", CHECK, str(other), "elsewhere", passing)["evidence"])
            commit = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "--allow-empty", "-qm", "x"]
            subprocess.run(commit, check=True)
            acceptance.run_check(s, "work", CHECK, str(root), "unreviewed", passing)
            self.assertEqual([None, "passed"], [r["result"] for r in s.todo("work")["criterion_evidence"]])
            t = claim()
            self.assertEqual(("accept", "注意：当前提交没有通过独立 Review"),
                             (t["decision_kind"], s.open_decisions("work")[0]["checklist"][-1]), "a grant does not cover it")
            s.answer("work", t["revision"], t["decision_id"], acceptance.REJECT)
            subprocess.run(["git", "-C", str(root), "reset", "-q", "--hard", "HEAD~1"], check=True)
            with ran_by(passing):
                got = call({"op": "check", "root": str(s.root), "todo": "work", "target": str(root), "argv": CHECK, "operationId": "op"})[1]
            self.assertEqual("recorded", got["receipt"]["evidence"], "Core's own Pipeline has no Worker to name")
            second = Path(d) / "second"
            subprocess.run(["git", "-C", str(root), "worktree", "add", "-q", "-b", "second", str(second)], check=True)
            subprocess.run([*commit[:2], str(second), *commit[3:]], check=True)
            s.db.execute("INSERT INTO worktrees SELECT ?,todo_id,repo,'second',base,state,action_id,evidence,updated FROM worktrees", (str(second),))
            self.assertEqual("recorded", acceptance.run_check(s, "work", CHECK, str(second), "second", passing)["evidence"])
            self.assertFalse(acceptance.chief_may_accept(s, s.todo("work")), "nor a commit in another worktree")
            acceptance.run_check(s, "work", CHECK, str(root), "back", passing)
            self.assertFalse(acceptance.chief_may_accept(s, s.todo("work")), "the user sent it back; the evidence alone is not enough")
            s.change_todo("work", s.todo("work")["revision"], authority=[*s.todo("work")["authority"], "accept"])
            self.assertTrue(acceptance.chief_may_accept(s, s.todo("work")), "the user confirmed the Goal again")
            acceptance.run_check(s, "work", CHECK, str(root), "failing", lambda argv, cwd: {"exit": 1, "tail": ""})
            t = claim()
            self.assertEqual("accept", t["decision_kind"], "a failed check on the reviewed commit is the user's to judge")
            s.answer("work", t["revision"], t["decision_id"], acceptance.REJECT)
            acceptance.run_check(s, "work", CHECK, str(root), "passing", passing)
            self.assertEqual("accept", claim()["decision_kind"])
            self.assertEqual("completed", accept(s, "work")["status"])

    def test_the_grant_covers_a_reviewed_commit_with_its_checks(self):
        with TemporaryDirectory() as d:
            s, _ = self.run_native(d, chiefAccepts=True, criteria=["test", {"text": "suite", "check": CHECK}])
            acceptance.run_check(s, "work", CHECK, s.row("SELECT path FROM worktrees")["path"], "op", lambda argv, cwd: {"exit": 0, "tail": ""})
            claim = lambda: s.change_todo("work", s.todo("work")["revision"], generation=s.profile()["generation"],
                                          status="completed", evidence=["reviewed"])
            self.assertEqual("completed", claim()["status"])


if __name__ == "__main__":
    unittest.main()
