"""A Goal completes only on evidence for each criterion, and only its user, or a Pipeline the user wrote, accepts it."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from chief_time import acceptance, handoff, pipeline, superagent_bridge, workspace_pipelines
from chief_time.store import Conflict, Store
from goal_fixture import accept, confirm
import test_dispatch_effect
from test_superagent_bridge import call

CHECK = ["python3", "-m", "unittest", "probe"]


def publish(catalog, slug, **extra):
    definition = {"name": slug, "stages": [{"id": "build", "title": "Build", "acceptance": "a candidate"},
                                           {"id": "review", "title": "Review", "acceptance": "a verdict"}], **extra}
    workspace_pipelines.update(catalog, {"action": "draft", "slug": slug, "expect": 0, "definition": definition})
    return workspace_pipelines.update(catalog, {"action": "publish", "slug": slug, "expect": 1})["versions"][0]["id"]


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
                mock.patch.object(superagent_bridge, "run", side_effect=run):
            return call({"op": "check", "root": str(self.root), "todo": "work", "target": "t1", "argv": argv, "operationId": op})[1]["receipt"]

    def complete(self, op="op-complete", revision=None):
        return call({"op": "update", "root": str(self.root), "todo": "work", "revision": revision or self.todo()["revision"],
                     "status": "completed", "evidence": ["the Worker says done"], "operationId": op})[1]

    def results(self):
        return {r["id"]: r["result"] for r in self.todo()["criterion_evidence"]}


class CriterionEvidenceTests(Case):
    def setUp(self):
        super().setUp()
        self.start([{"text": "tests pass", "check": CHECK}, "docs updated"])

    def test_a_missing_check_is_named_and_the_worker_s_word_is_not_evidence(self):
        got = self.complete()
        self.assertEqual("failed", got["status"])
        self.assertIn("c1「tests pass」", got["error"])
        self.assertEqual("running", self.todo()["goal_state"])

    def test_only_a_passing_run_on_a_clean_commit_counts(self):
        self.assertEqual("recorded", self.check(exit=1, op="failed")["evidence"])
        self.assertEqual({"c1": "failed", "c2": None}, self.results())
        self.assertIn("未通过", self.complete()["error"])
        self.assertIn("no result", self.check(exit=None, op="timeout")["evidence"])
        self.assertIn("clean committed", self.check(op="writes", touch="left-behind")["evidence"])
        self.assertIn("clean committed", self.check(op="dirty")["evidence"])
        self.assertEqual({"c1": "failed", "c2": None}, self.results())
        (self.repo / "left-behind").unlink()
        self.assertNotIn("evidence", self.check(op="other", argv=["git", "status"]))
        self.check(op="passed")
        self.assertEqual({"c1": "passed", "c2": None}, self.results())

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
        t = self.s.propose_goal("work", self.todo()["revision"], g, acceptance=[{"text": "docs updated", "check": ["true"]}], basis="simpler")
        self.assertIn("docs updated：true", self.s.row("SELECT body FROM outbox WHERE id LIKE 'goal:%'")["body"])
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
        with self.assertRaisesRegex(Conflict, "tests pass"):
            accept(self.s, "work")
        self.check(op="again")
        with self.assertRaisesRegex(Conflict, "candidate changed"):
            accept(self.s, "work")
        self.assertEqual("blocked", self.todo()["status"])

    def test_a_grant_added_after_the_goal_was_confirmed_does_not_apply(self):
        catalog = self.base / "goals"
        plain, granting = publish(catalog, "plain"), publish(catalog, "granting", chiefAccepts=True)
        self.start([{"text": "tests pass", "check": CHECK}], pipeline_id=plain)
        self.check()
        self.assertIsNone(self.todo()["acceptance_pipeline"])
        for binding in ({**handoff.meta(self.root)["pipeline"], "chiefAccepts": True}, pipeline.bind(granting, "work", catalog=catalog)):
            handoff.atomic_json(self.root / handoff.META, {**handoff.meta(self.root), "pipeline": binding})
            self.assertFalse(acceptance.chief_may_accept(self.s, self.todo()))
        # The user confirms a Goal while the granting Pipeline is bound: that is the grant.
        t = self.s.change_todo("work", self.todo()["revision"], goal="Ship it well")
        self.assertEqual((granting, True), (t["acceptance_pipeline"], acceptance.chief_may_accept(self.s, t)))
        handoff.atomic_json(self.root / handoff.META, {**handoff.meta(self.root), "pipeline": pipeline.bind(plain, "work", catalog=catalog)})
        self.assertFalse(acceptance.chief_may_accept(self.s, self.todo()))

    def test_no_built_in_pipeline_grants_acceptance(self):
        for ident in pipeline.TEMPLATES:
            self.assertNotIn("chiefAccepts", pipeline.bind(ident, "work"))


class GrantedPipelineTests(unittest.TestCase):
    goal, step, check, turn, settled, stages = (getattr(test_dispatch_effect.DispatchEffectTest, name) for name in
                                                ("goal", "step", "check", "turn", "settled", "stages"))

    def run_native(self, d, **extra):
        s, _, _ = self.goal(d, publish(Path(d) / "goals", "native", **extra))
        self.check(s, self.settled())
        self.assertEqual("running", s.todo("work")["goal_state"], "Development alone proves nothing")
        self.agent.dispatch_effects(s, self.wire)
        self.check(s, self.settled())
        self.assertEqual(["completed", "completed"], self.stages(s))
        (s.root / "engine.json").write_text(json.dumps({"engine": "superagent"}))
        s.engage_superagent()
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
            with mock.patch.object(pipeline, "guard_completion"), self.assertRaisesRegex(Conflict, "c1「test」：独立 Review 没有结果"):
                s.change_todo("work", s.todo("work")["revision"], generation=s.profile()["generation"],
                              status="completed", evidence=["trust me"])


if __name__ == "__main__":
    unittest.main()
