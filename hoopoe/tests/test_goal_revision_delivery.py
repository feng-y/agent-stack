import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from chief_time import acceptance, delivery, followup, handoff, lifecycle, native_execution, native_pipeline, pipeline, pipeline_observed, rook, task_feedback
from chief_time.store import Conflict
from test_delivery import A, B, DeliveryCase, FakeGitLab, HOST, IID, PROJECT
import test_delivery_reconcile
import test_dispatch_effect
from test_lifecycle import FakeHC


def new_goal(s, todo="work", goal="A different goal"):
    s.change_todo(todo, s.todo(todo)["revision"], goal=goal, acceptance="Acceptance of " + goal)


def rook_spec(s, revision, *criteria, confirm=False, status="in_progress", todo="work"):
    """What a poll of Rook RK-7 (or, with `confirm`, the readback of one's own edit) records."""
    task = {"id": 7, "title": "Export", "description": "Export the report", "status": status}
    with s.tx():
        if not rook.link(s, todo):
            rook._link_row(s, todo, task)
        rook._observe(s, todo, {"revision": revision, "task": task,
                                  "details": {"criteria": list(criteria), "relatedUrl": ""}}, confirm=confirm)
    return rook.show(s, todo)["spec_version"]


def pin(s, name="evidence"):
    path = Path(s.root)/(name + ".txt")
    path.write_text(name)
    return "artifact:" + s.pin_artifact("work", path=str(path), category="code", title=name, created_by="user",
                                        pinned_by="user", source_kind="user_attach")["versionId"]


class GoalRevisionDeliveryTests(unittest.TestCase):
    # The fixture's helpers without inheriting, and so running again, its tests.
    goal, step, check, turn, settled, stages = (getattr(test_dispatch_effect.DispatchEffectTest, name) for name in
                                                ("goal", "step", "check", "turn", "settled", "stages"))

    def test_old_stage_evidence_cannot_complete_new_goal(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            self.check(s, self.settled())
            self.agent.dispatch_effects(s, self.wire)
            self.check(s, self.settled())
            before = s.todo("work")["revision"]
            old_goal_revision = s.todo("work")["goal_revision"]
            self.assertEqual(["completed", "completed", "pending"], self.stages(s))

            s.change_todo("work", before, goal="A different goal", acceptance="A different acceptance")

            self.assertEqual(old_goal_revision, 1)
            self.assertEqual(2, s.todo("work")["goal_revision"])
            self.assertEqual(["pending", "pending", "pending"], self.stages(s))
            self.assertEqual(2, s.row("SELECT COUNT(*) AS n FROM phases")["n"])
            with self.assertRaisesRegex(Conflict, "formal Pipeline acceptance: implementation"):
                s.change_todo("work", s.todo("work")["revision"], status="completed", evidence=["old evidence"])

    def test_old_dispatch_is_denied_after_goal_confirmation(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            effect = self.agent.records[0]
            current = s.todo("work")
            s.change_todo("work", current["revision"], goal="A different goal", acceptance="A different acceptance")
            self.assertEqual("deny", native_pipeline.authorize_dispatch(s, effect))

    def test_settled_old_plan_does_not_wedge_new_goal(self):
        with TemporaryDirectory() as d:
            s, _, plan = self.goal(d)
            s.change_todo("work", s.todo("work")["revision"], goal="A different goal",
                          acceptance="A different acceptance")
            self.agent.records[0]["state"] = "denied"
            self.agent.dispatching = False
            self.step(s, plan)
            result = self.step(s, plan)
            self.assertEqual("dispatch_pending", result["state"])
            self.assertEqual(2, result["intent"]["authorization"]["goal_revision"])

    def test_pending_old_dispatch_is_not_waited_on(self):
        with TemporaryDirectory() as d:
            s, _, plan = self.goal(d)
            self.agent.records[0]["state"] = "pending"
            s.change_todo("work", s.todo("work")["revision"], goal="A different goal",
                          acceptance="A different acceptance")
            self.agent.dispatching = False
            self.step(s, plan)
            result = self.step(s, plan)
            self.assertEqual("dispatch_pending", result["state"])

    def test_running_old_verification_turn_blocks_new_dispatch_and_keeps_native_task(self):
        with TemporaryDirectory() as d:
            s, _, plan = self.goal(d)
            self.agent.dispatching = False
            self.step(s, plan)
            self.agent.record(s, self.step(s, plan))
            verification = self.agent.records[-1]
            task = verification["input"]["task"]
            turn = verification["input"]["turn"]
            self.agent.dispatch_effects(s, self.wire)
            self.wire.sessions[task]["turns"][-1].update(state="received", outcome=None)
            s.change_todo("work", s.todo("work")["revision"], goal="A different goal",
                          acceptance="A different acceptance")
            result = self.step(s, plan)
            self.assertEqual("waiting_native_receipt", result["state"])
            self.assertEqual(turn, result["turn"])
            stored = native_pipeline.decode(s.row("SELECT payload FROM inbox WHERE id='native-pipeline:work'")["payload"])
            self.assertEqual(task, stored["checkpoint"]["nativeTask"])

    def test_followup_retires_settled_old_plan_after_goal_change(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            s.change_todo("work", s.todo("work")["revision"], goal="A different goal",
                          acceptance="A different acceptance")
            self.agent.dispatching = False
            self.check(s, "timer:hoopoe.followup:revision")
            plan = native_pipeline.decode(s.row("SELECT payload FROM inbox WHERE id='native-pipeline:work'")["payload"])
            self.assertEqual(2, plan["goal_revision"])

    def test_old_receipt_cannot_advance_a_settled_current_turn(self):
        with TemporaryDirectory() as d:
            s, _, plan = self.goal(d)
            old_receipt = self.settled()
            s.change_todo("work", s.todo("work")["revision"], goal="A different goal",
                          acceptance="A different acceptance")
            self.agent.dispatching = False
            pending = self.step(s, plan)
            self.agent.record(s, pending)
            self.agent.dispatch_effects(s, self.wire)
            before = self.stages(s)
            result = self.check(s, old_receipt)
            self.assertEqual([], result["advanced"])
            self.assertEqual(before, self.stages(s))

    def test_new_goal_waits_while_any_old_dispatch_may_still_run(self):
        for state, checkpoint in (("claimed", "dispatch_pending"), ("unknown", "dispatch_pending"),
                                  ("confirmed", "waiting")):
            for reverse in (False, True):
                with self.subTest(state=state, reverse=reverse), TemporaryDirectory() as d:
                    s, _, _ = self.goal(d)
                    self.check(s, self.settled())
                    old = self.agent.records[-1]
                    if state == "confirmed":
                        self.agent.dispatch_effects(s, self.wire)
                        self.turn()[1].update(state="received", outcome=None)
                        with patch.object(native_execution, "local_request", side_effect=Conflict("host unavailable")):
                            self.check(s, "timer:hoopoe.followup:down")
                    old["state"] = state
                    plan = native_pipeline.decode(s.row("SELECT payload FROM inbox WHERE id='native-pipeline:work'")["payload"])
                    self.assertEqual(checkpoint, plan["checkpoint"]["state"])
                    new_goal(s)
                    if reverse:  # SuperAgent's records come back in no particular order.
                        self.agent.records.reverse()
                    for tick in range(2):
                        got = self.check(s, "timer:hoopoe.followup:%d" % tick)
                        self.assertEqual("the previous goal revision still has a native turn in flight", got["reason"])
                        self.assertNotIn("intent", got)
                    self.assertEqual([{"todo": "work", "task": old["input"]["task"], "socket": self.socket}], followup.waits(s))

    def test_the_old_turns_receipt_starts_the_new_goal_without_a_timer(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            task, turn = self.turn()
            turn.update(state="received", outcome=None)
            self.check(s, "timer:hoopoe.followup:0")
            new_goal(s)
            self.assertNotIn("intent", self.check(s, "timer:hoopoe.followup:1"))
            turn.update(state="settled", outcome="succeeded")
            got = self.check(s, followup.receipt_id(task, turn["id"]))
            self.assertEqual([], got["advanced"])
            self.assertEqual("implementation", got["intent"]["input"]["stage"])
            self.assertIn("Goal: A different goal", got["intent"]["input"]["text"])

    def test_the_reviewer_of_a_later_goal_is_reachable(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            new_goal(s)
            self.check(s, "timer:hoopoe.followup:0")
            self.agent.dispatch_effects(s, self.wire)
            self.check(s, self.settled())
            self.agent.dispatch_effects(s, self.wire)
            self.check(s, self.settled())
            self.assertEqual(["completed", "completed", "pending"], self.stages(s))
            self.assertEqual(self.wire.sends[-1], native_execution.active_pipeline_lane(s, "work")["task"])

    def test_cleanup_refuses_while_the_turn_of_a_later_goal_runs(self):
        with TemporaryDirectory() as d:
            s, _, plan = self.goal(d)
            new_goal(s)
            self.check(s, "timer:hoopoe.followup:0")
            self.agent.dispatch_effects(s, self.wire)
            task = self.turn()[0]
            self.assertEqual(s.profile()["id"] + ":work:2", task)
            def cleanup():
                return lifecycle.cleanup_worktree(s, FakeHC(), plan["worktree"], "chief/isolated", authorization="ok")["state"]
            self.wire.sessions[task]["pending"] = [{"id": "turn"}]
            with self.assertRaisesRegex(Conflict, "still running"):
                cleanup()
            self.assertTrue(Path(plan["worktree"]).is_dir())
            self.wire.sessions[task]["pending"] = []
            self.assertEqual("removed", cleanup())

    def routed(self, s, op):
        """The native task the user's command reaches."""
        seen = []
        def request(req):
            seen.append(req["task"])
            return {**self.wire(req), "instance": None} if req["op"] == "state" else {}
        native_execution.command(s, "work", op, {"epoch": 1}, request)
        return seen[-1]

    def test_the_user_reaches_the_running_turn_across_a_goal_change(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            self.check(s, self.settled())
            self.agent.dispatch_effects(s, self.wire)
            old, turn = self.turn()
            turn.update(state="received", outcome=None)
            self.check(s, "timer:hoopoe.followup:0")
            new_goal(s)
            for tick in ("before the next check", "while the new Goal waits"):
                with self.subTest(tick):
                    self.assertEqual([old] * 3, [self.routed(s, op) for op in ("state", "answer", "interrupt")])
                self.check(s, "timer:hoopoe.followup:" + tick)
            turn.update(state="settled", outcome="succeeded")
            self.check(s, followup.receipt_id(old, turn["id"]))
            self.agent.dispatch_effects(s, self.wire)
            new = self.turn()[0]
            self.assertNotEqual(old, new)
            self.assertEqual([new] * 3, [self.routed(s, op) for op in ("state", "answer", "interrupt")])

    def test_a_new_goals_claude_development_keeps_its_permission_mode(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d, development={"runtime": "claude"})
            self.assertEqual("auto", self.agent.records[0]["input"]["permissionMode"])
            new_goal(s)
            self.assertEqual("auto", self.check(s, "timer:hoopoe.followup:0")["intent"]["input"]["permissionMode"])

    def test_a_turn_of_an_earlier_rook_spec_completes_nothing(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            rook_spec(s, 2, "CSV")
            got = self.check(s, self.settled())
            self.assertEqual([], got["advanced"])
            self.assertIn("the Rook Spec changed", got["reason"])
            self.assertEqual(["active", "pending", "pending"], self.stages(s))

    def spec_goal(self, d, stop_after=2):
        """A Goal linked to RK-7 whose first Spec was developed and reviewed."""
        case = test_dispatch_effect.native.NativePipelineTest
        fixture = case.fixture

        def linked(*args):
            made = fixture(*args)
            rook_spec(made[0], 2, "CSV", confirm=True)
            return made
        with patch.object(case, "fixture", linked):
            s, _, _ = self.goal(d)
        if stop_after == 1:
            return s
        self.check(s, self.settled())
        self.agent.dispatch_effects(s, self.wire)
        self.check(s, self.settled())
        self.assertEqual(["completed", "completed", "pending"], self.stages(s))
        return s

    def test_a_confirmed_rook_spec_change_develops_again_on_the_new_spec(self):
        with TemporaryDirectory() as d:
            s = self.spec_goal(d)
            self.assertEqual((1, 60000), (s.todo("work")["work_revision"], followup.targets(s)[0]["intervalMs"]))
            version = rook_spec(s, 5, "CSV", "Excel too")
            self.assertEqual(1, s.todo("work")["work_revision"], "nobody has read the new Spec yet")
            self.assertNotIn("intent", self.check(s, "timer:hoopoe.followup:unread"))

            rook.confirm_spec(s, None, "work", version)

            self.assertEqual((2, ["pending"] * 3), (s.todo("work")["work_revision"], self.stages(s)))
            self.assertEqual([None], [c["result"] for c in s.todo("work")["criterion_evidence"]])
            self.assertEqual(3000, followup.targets(s)[0]["intervalMs"], "the new Spec does not wait for the fallback check")
            sent = self.check(s, "timer:hoopoe.followup:read")["intent"]["input"]
            self.assertEqual("implementation", sent["stage"])
            self.assertIn("Excel too", sent["text"])

    def test_a_new_goal_does_not_start_on_a_rook_spec_nobody_read(self):
        with TemporaryDirectory() as d:
            s = self.spec_goal(d)
            rook_spec(s, 5, "Excel")
            new_goal(s)
            got = self.check(s, "timer:hoopoe.followup:0")
            self.assertNotIn("intent", got)
            self.assertIn("the Rook Spec changed", got["reason"])

    def test_the_reviewer_gets_the_rook_spec(self):
        with TemporaryDirectory() as d:
            self.spec_goal(d)
            self.assertIn('"criteria": ["CSV"]', self.agent.records[-1]["input"]["text"])

    def test_a_returning_rook_spec_is_a_change_and_a_repeated_confirmation_is_not(self):
        with TemporaryDirectory() as d:
            s = self.spec_goal(d)
            rook_spec(s, 5, "Excel")
            back = rook_spec(s, 6, "CSV")  # A, then B that nobody confirmed, then A again
            for _ in range(2):
                rook.confirm_spec(s, None, "work", back)
                self.assertEqual(2, s.todo("work")["goal_revision"])
            rook.confirm_spec(s, None, "work", rook_spec(s, 7, "PDF"))
            self.assertEqual((3, 1), (s.todo("work")["work_revision"], s.todo("work")["spec_ref"].count("#spec=")))

    def test_a_chiefs_own_write_does_not_confirm_a_spec_it_did_not_read(self):
        with TemporaryDirectory() as d:
            s = self.spec_goal(d)
            rook_spec(s, 5, "Excel", confirm=True)  # the readback after `rook-update` of the plan
            self.assertFalse(s.todo("work")["rook"]["spec_confirmed"])
            self.assertEqual(1, s.row("SELECT COUNT(*) n FROM inbox WHERE kind='rook.spec_changed'")["n"])
            self.assertNotIn("intent", self.check(s, "timer:hoopoe.followup:0"))

    def rook_says(self, status="in_progress", error=None):
        """A live read of RK-7 by Core itself, as when no Chief runs to poll."""
        task = {"id": 7, "title": "Export", "description": "Export the report", "status": status}
        reads = []

        def tr(action, **fields):
            reads.append(action)
            if error == "incomplete":
                return {"task": task}
            return {"error": error} if error else {"task": task, "revision": 3, "details": {"criteria": ["CSV"], "relatedUrl": ""}}
        patcher = patch.object(rook, "transport", lambda s: tr)
        patcher.start()
        self.addCleanup(patcher.stop)
        return reads

    def test_no_turn_is_proposed_while_rook_holds_the_task(self):
        for status, error, why in (("done", None, "is done"), ("planning", None, "plan is not confirmed"),
                                   ("in_progress", "multica_dns_unavailable", "is unavailable"),
                                   ("in_progress", "incomplete", "incomplete answer")):
            with self.subTest(why), TemporaryDirectory() as d:
                s = self.spec_goal(d, stop_after=1)
                s.db.execute("UPDATE rook_tasks SET observed=0")
                self.rook_says(status, error)
                got = self.check(s, self.settled())
                self.assertEqual(["implementation"], got["advanced"], "the finished turn still counts")
                self.assertNotIn("intent", got)
                self.assertIn(why, got["reason"])
                shown = pipeline.project(s, handoff.meta(s.root)["pipeline"])
                self.assertEqual(got["reason"], shown["observed"]["blockedReason"], "the Web shows why it waits")
                with patch.object(followup.task_feedback, "has_repair", lambda *_: True):
                    self.assertEqual(60000, followup.target(s, "work")["intervalMs"], "a queued repair waits too")
                self.assertEqual(60000, followup.targets(s)[0]["intervalMs"])
                self.rook_says()  # Rook allows it again: the next check sees that, however fresh the refusal is
                self.assertEqual("verification", self.check(s, "timer:hoopoe.followup:back")["intent"]["input"]["stage"])

    def test_a_recorded_dispatch_waits_while_rook_holds_the_task(self):
        with TemporaryDirectory() as d:
            s = self.spec_goal(d, stop_after=1)
            self.check(s, self.settled())
            effect = self.agent.records[-1]
            self.assertEqual("allow", native_pipeline.authorize_dispatch(s, effect))
            for change in ("status='done'", "status='planning'", "error='down'", "observed=0"):
                with self.subTest(change):
                    s.db.execute("SAVEPOINT held")
                    s.db.execute("UPDATE rook_tasks SET " + change)
                    self.assertEqual("defer", native_pipeline.authorize_dispatch(s, effect))
                    s.db.execute("ROLLBACK TO held")
                    s.db.execute("RELEASE held")
            s.db.execute("UPDATE rook_tasks SET observed=0")
            effect["state"] = "pending"
            self.rook_says("done")
            self.assertIn("is done", self.check(s, "timer:hoopoe.followup:1")["reason"])
            with patch.object(followup.task_feedback, "has_repair", lambda *_: True):
                self.assertEqual(60000, followup.target(s, "work")["intervalMs"], "a held dispatch is not polled for a repair")
            self.rook_says()
            self.assertIsNone(self.check(s, "timer:hoopoe.followup:2")["reason"])
            self.assertEqual("allow", native_pipeline.authorize_dispatch(s, effect))

    def test_a_fresh_observation_is_not_read_again(self):
        with TemporaryDirectory() as d:
            s = self.spec_goal(d, stop_after=1)
            reads = self.rook_says()
            self.assertIn("intent", self.check(s, self.settled()))
            self.assertEqual([], reads)

    def test_linking_a_rook_task_restarts_a_running_plan_on_its_spec(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            rook_spec(s, 2, "CSV", confirm=True)
            self.assertEqual(2, s.todo("work")["work_revision"])
            self.assertIn('"criteria": ["CSV"]', self.check(s, "timer:hoopoe.followup:linked")["intent"]["input"]["text"])

    def returned(self, d):
        """Reviewed, its last stage recorded and put before the user, who answered 暂不通过."""
        s, sha, _ = self.goal(d)
        for _ in range(2):
            self.check(s, self.settled())
            self.agent.dispatch_effects(s, self.wire)
        (s.root / "engine.json").write_text('{"engine": "superagent"}')
        s.engage_superagent()
        binding, g = handoff.meta(s.root)["pipeline"], s.profile()["generation"]
        shown = pipeline.project(s, binding)["stages"]
        pipeline.record(s, binding, "work", shown[2]["id"], "completed", shown[1]["evidence"], g, s.todo("work")["revision"])
        t = s.change_todo("work", s.todo("work")["revision"], generation=g, status="completed", evidence=["both stages"])
        self.assertEqual("accept", t["decision_kind"])
        return s, sha, t, g

    def reviewed_with(self, s, text, sha):
        self.agent.dispatch_effects(s, self.wire)
        self.turn()[1]["response"] = text.format(sha)
        return self.check(s, self.settled())

    def test_only_an_unambiguous_last_line_is_a_verdict(self):
        sha = "a" * 40
        for said, text in (("REVIEW-PASS", "Findings\nREVIEW-PASS {0}\n"), ("REVIEW-PASS", "Findings\n**REVIEW-PASS {0}**"),
                           ("REVIEW-FAIL", "Findings\nREVIEW-FAIL {0}"),
                           (None, "Findings\nREVIEW-PASS {0}\nSkipped the broader checks."), (None, "REVIEW-PASS {0}"),
                           (None, "Findings\nREVIEW-PASS {0}\nREVIEW-FAIL {0}."), (None, "**REVIEW-FAIL** {0}\nREVIEW-PASS {0}"),
                           (None, "- REVIEW-FAIL {0}\nThe format asks for:\nREVIEW-PASS {0}"), (None, "Findings\nREVIEW-PASS " + "0" * 40)):
            with self.subTest(text):
                self.assertEqual(said, native_pipeline.verdict(text.format(sha), sha))

    def test_a_review_without_a_verdict_is_given_to_a_new_reviewer_and_then_to_the_chief(self):
        with TemporaryDirectory() as d:
            s, sha, _ = self.goal(d)
            self.check(s, self.settled())
            vague = "Findings\nREVIEW-PASS {0}\nSkipped the broader checks."
            tasks = []
            for n in range(3):
                got = self.reviewed_with(s, vague, sha)
                tasks.append(self.turn()[0])
                self.assertEqual(n < 2, "intent" in got)
            self.assertEqual(3, len(set(tasks)), "each one is a new Reviewer")
            self.check(s, "timer:hoopoe.followup:1")
            told = [json.loads(e["payload"]) for e in s.pending_events() if e["kind"] == "pipeline.native_blocked"]
            self.assertEqual([("verification", sha)], [(e["stage"], e["candidate"]) for e in told], "a plan that stopped wakes its Chief once")

    def test_a_second_reviewer_can_pass_the_candidate(self):
        with TemporaryDirectory() as d:
            s, sha, _ = self.goal(d)
            self.check(s, self.settled())
            self.reviewed_with(s, "I could not tell.\nNothing more.", sha)
            self.assertEqual(["verification"], self.reviewed_with(s, "Findings\nREVIEW-PASS {0}", sha)["advanced"])

    def test_a_check_that_needs_files_outside_the_commit_says_so_after_the_review(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d, checks=[["./deps/check"]])
            root = Path(s.row("SELECT path FROM worktrees")["path"])
            exclude = Path(subprocess.run(["git", "-C", root, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude"],
                                          capture_output=True, text=True, check=True).stdout.strip())
            exclude.parent.mkdir(exist_ok=True)
            exclude.write_text("deps\n")
            (root / "deps").mkdir()
            (root / "deps/check").write_text("#!/bin/sh\n")
            (root / "deps/check").chmod(0o755)
            self.assertEqual(["implementation"], self.check(s, self.settled())["advanced"])
            self.agent.dispatch_effects(s, self.wire)
            reason = self.check(s, self.settled())["reason"]
            self.assertIn("`./deps/check` cannot run: No such file", reason)
            self.assertIn("clean checkout", reason)

    def request_repair(self, s, sha, body="Reject text arguments", n="3", turn=0):
        task_feedback.accept(s, "work", body, n * 32, kind="repair", action=self.agent.records[turn]["input"]["turn"], candidate=sha)

    def refused(self, s):
        """The reasons the user was told, whatever question is open."""
        told = [r["body"] for r in s.rows("SELECT body FROM outbox WHERE kind='attention' AND seen=0 AND id LIKE 'repair-refused:%'")]
        reasons = [json.loads(r["payload"])["reason"] for r in s.rows("SELECT payload FROM inbox WHERE kind='task.repair_refused'")]
        self.assertTrue(len(told) == len(reasons) and all(r in t for r, t in zip(reasons, told)), told)
        return reasons

    def test_a_repair_after_the_user_sent_the_goal_back_is_carried_out(self):
        for asked_first in (True, False):
            with self.subTest(asked_first=asked_first), TemporaryDirectory() as d:
                s, sha, t, g = self.returned(d)
                s.answer("work", t["revision"], t["decision_id"], acceptance.REJECT)
                ask = lambda: s.ask("work", s.todo("work")["revision"], g, "What must change?", "the user gave no reason", kind="repair")
                if asked_first:
                    ask()
                self.request_repair(s, sha)
                if not asked_first:
                    ask()
                sent = self.check(s, "timer:hoopoe.followup:repair")["intent"]["input"]
                self.assertEqual(("repair", True), (sent["role"], "Reject text arguments" in sent["text"]))
                self.assertEqual((["active", "pending", "pending"], []), (self.stages(s), s.open_decisions("work")))

    def test_a_repair_answers_the_acceptance_question_and_leaves_any_other_open(self):
        with TemporaryDirectory() as d:
            s, sha, t, g = self.returned(d)
            s.ask("work", t["revision"], g, "Which region stores the data?", "legal needs it")
            self.request_repair(s, sha)
            self.assertNotIn("intent", self.check(s, "timer:hoopoe.followup:1"), "Core waits for that answer")
            left = s.open_decisions("work")
            self.assertEqual(["Which region stores the data?"], [q["question"] for q in left])
            with self.assertRaisesRegex(Conflict, "requested a repair"):
                s.change_todo("work", s.todo("work")["revision"], generation=g, status="completed", evidence=["again"],
                              supersede_decision=True)
            s.answer("work", s.todo("work")["revision"], left[0]["id"], "eu")
            self.assertEqual("repair", self.check(s, "timer:hoopoe.followup:2")["intent"]["input"]["role"])

    def test_a_repair_of_a_stopped_plan_runs_past_the_chiefs_question(self):
        with TemporaryDirectory() as d:
            s, sha, _ = self.goal(d)
            self.check(s, self.settled())
            self.reviewed_with(s, "Broken\nREVIEW-FAIL {0}", sha)
            (s.root / "engine.json").write_text('{"engine": "superagent"}')
            s.engage_superagent()
            s.ask("work", s.todo("work")["revision"], s.profile()["generation"], "The Review failed. What now?", "Broken", kind="repair")
            self.request_repair(s, sha)
            self.assertEqual("repair", self.check(s, "timer:hoopoe.followup:1")["intent"]["input"]["role"])

    def test_a_repair_core_cannot_carry_out_is_told_and_keeps_the_question(self):
        merged = "INSERT INTO actions(id,generation,todo_id,revision,goal_revision,kind,target,intent,state,created,updated,sender)" \
                 " VALUES('m',0,'work',1,1,'merge','{}','{}','confirmed',0,0,'chief')"
        own = "UPDATE phases SET evidence='[\"artifact:release-record\"]' WHERE phase_key LIKE '%/delivery'"
        for happened in (merged, own):
            with self.subTest(happened), TemporaryDirectory() as d:
                s, sha, _, _ = self.returned(d)
                s.db.execute(happened)
                self.request_repair(s, sha)
                self.assertNotIn("intent", self.check(s, "timer:hoopoe.followup:1"))
                self.assertEqual((["候选已合入，或后面的阶段已有自己的记录"], ["completed"] * 2), (self.refused(s), self.stages(s)[:2]))
                self.assertEqual(["accept"], [q["kind"] for q in s.open_decisions("work")])

    def test_a_repair_on_a_closed_mr_is_told_and_one_on_an_unreadable_mr_waits(self):
        for merge, told in (({"confirmed": True, "status": "closed"}, ["绑定的 MR 已不再打开"]), ({"confirmed": False, "status": "opened"}, [])):
            with self.subTest(merge), TemporaryDirectory() as d:
                s, sha, _, _ = self.returned(d)
                self.request_repair(s, sha)
                task_feedback.route(s, s.profile()["id"], "work")
                with patch.object(pipeline_observed, "current", lambda *_: {"merge": merge}):
                    native_pipeline.settle_repairs(s, "work")
                self.assertEqual((told, ["accept"]), (self.refused(s), [q["kind"] for q in s.open_decisions("work")]))

    def test_a_failed_development_check_offers_no_repair(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d, checks=[["false"]])
            self.check(s, self.settled())
            stopped = json.loads(s.row("SELECT payload FROM inbox WHERE kind='pipeline.native_blocked'")["payload"])
            self.assertEqual(("implementation", 1), (stopped["stage"], stopped["checks"][0]["exit"]))
            self.assertNotIn("candidate", stopped, "Core has sealed none")

    def test_a_second_repair_request_never_waits_for_good(self):
        with TemporaryDirectory() as d:
            s, sha, t, _ = self.returned(d)
            self.request_repair(s, sha)
            self.request_repair(s, sha, "And rename it", "5")
            self.check(s, "timer:hoopoe.followup:1")
            self.agent.dispatch_effects(s, self.wire)
            self.turn()[1].update(outcome="failed")
            for n in range(2, 5):
                self.check(s, "timer:hoopoe.followup:%d" % n)
            self.assertEqual(["没有 Core 开发并核验过的候选可以返修"], self.refused(s))
            self.assertFalse(task_feedback.repair_requested(s, "work"))

    def test_a_goal_that_cannot_start_yet_is_not_checked_every_few_seconds(self):
        with TemporaryDirectory() as d:
            s = self.spec_goal(d)
            new_goal(s)
            with patch.object(native_execution, "configured_socket", lambda: None):
                self.assertEqual(3000, followup.targets(s)[0]["intervalMs"])
                self.assertIn("socket is unavailable", self.check(s, "timer:hoopoe.followup:0")["reason"])
                self.assertEqual(60000, followup.targets(s)[0]["intervalMs"])

    def test_a_spec_change_does_not_reopen_a_finished_todo(self):
        with TemporaryDirectory() as d:
            s = self.spec_goal(d)
            s.db.execute("UPDATE todos SET status='completed' WHERE id='work'")
            rook_spec(s, 5, "CSV", status="done")
            version = rook_spec(s, 6, "Excel", status="done")
            with self.assertRaisesRegex(Conflict, "this Todo is over"):
                rook.confirm_spec(s, None, "work", version)
            self.assertEqual(("completed", 1), (s.todo("work")["status"], s.todo("work")["goal_revision"]))
            rook_spec(s, 7, "Excel")
            rook.confirm_spec(s, None, "work", version)
            self.assertEqual(("active", 2), (s.todo("work")["status"], s.todo("work")["goal_revision"]))

    def test_a_changed_goal_is_checked_soon_but_its_old_turn_is_not_polled(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            self.check(s, self.settled())
            self.agent.dispatch_effects(s, self.wire)
            old, turn = self.turn()
            turn.update(state="received", outcome=None)
            self.check(s, "timer:hoopoe.followup:0")
            new_goal(s)
            self.assertEqual(3000, followup.targets(s)[0]["intervalMs"])
            self.check(s, "timer:hoopoe.followup:1")
            self.assertEqual(60000, followup.targets(s)[0]["intervalMs"])

    def test_a_plan_that_adopted_development_develops_the_new_goal(self):
        with TemporaryDirectory() as d:
            s, sha, plan = self.goal(d, pipeline.ROOK)
            proof = self.step(s, plan)["pipeline"]["stages"][0]["receipt"]
            s.db.execute("DELETE FROM inbox WHERE id IN ('native-pipeline:work','direct-runtime:work')")
            delivery.register_target(s, "work", HOST, PROJECT, IID, ["test"])
            forge = FakeGitLab()
            forge.set(sha)
            forge.mr_state["diff_refs"]["base_sha"] = proof["base"]
            self.step(s, {**plan, "adopt_development": proof["ref"]}, transport=forge)
            new_goal(s)
            with patch.object(delivery, "Transport", lambda: forge):
                got = self.check(s, "timer:hoopoe.followup:0")
            self.assertEqual("development", got["intent"]["input"]["stage"])

    def test_an_authority_change_keeps_the_work_but_a_returning_goal_does_not(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            self.check(s, self.settled())
            self.agent.dispatch_effects(s, self.wire)
            self.check(s, self.settled())
            first = s.todo("work")
            s.change_todo("work", first["revision"], authority=["launch", "send", "worktree", "merge"])
            t = s.todo("work")
            self.assertEqual((2, 1), (t["goal_revision"], t["work_revision"]))
            self.assertEqual(["completed", "completed", "pending"], self.stages(s))
            self.assertNotIn("intent", self.check(s, "timer:hoopoe.followup:0"))
            new_goal(s)
            s.change_todo("work", s.todo("work")["revision"], goal=first["goal"], acceptance=first["acceptance"])
            self.assertEqual(4, s.todo("work")["work_revision"])
            self.assertEqual(["pending", "pending", "pending"], self.stages(s))

    def test_a_withdrawn_authority_holds_the_recorded_dispatch(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            self.check(s, self.settled())
            effect = self.agent.records[-1]
            self.assertEqual("allow", native_pipeline.authorize_dispatch(s, effect))
            s.change_todo("work", s.todo("work")["revision"], authority=["send"])
            self.assertEqual("defer", native_pipeline.authorize_dispatch(s, effect))

    def test_an_artifact_of_the_old_goal_completes_no_stage_until_pinned_again(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            binding, old = handoff.meta(s.root)["pipeline"], pin(s)
            new_goal(s)
            with self.assertRaises(Conflict), s.tx():
                pipeline.write_stage(s, binding, "work", "implementation", "completed", [old])
            again = pin(s)
            with s.tx():
                pipeline.write_stage(s, binding, "work", "implementation", "completed", [again])
            self.assertEqual(["completed", "pending", "pending"], self.stages(s))

    def test_an_artifact_can_be_attached_before_the_goal_is_confirmed(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            s.create_todo("draft", "draft goal", "acceptance", ["send"], auto=True, draft="basis")
            self.assertIsNone(s.todo("draft")["goal_revision"])
            path = Path(d)/"note.txt"
            path.write_text("note")
            self.assertTrue(s.pin_artifact("draft", path=str(path), created_by="user", pinned_by="user",
                                           source_kind="user_attach")["versionId"])


class GoalRevisionForgeTests(unittest.TestCase):
    setUp, reconcile = (getattr(test_delivery_reconcile.DeliveryReconcileTests, name) for name in ("setUp", "reconcile"))

    def stages(self):
        return [stage["status"] for stage in pipeline.project(self.store, handoff.meta(self.store.root)["pipeline"])["stages"]]

    def test_an_unchanged_mr_waits_for_a_new_commit(self):
        for ci in ("success", "running"):
            with self.subTest(ci=ci):
                self.setUp()
                self.reconcile()
                self.assertEqual(["completed", "completed", "active"], self.stages())
                new_goal(self.store)
                self.forge.set(A, status=ci)
                for _ in range(2):
                    got = self.reconcile()
                    self.assertEqual([], got["advanced"])
                    self.assertEqual("the MR head belongs to an earlier Goal; awaiting a new commit",
                                     got["pipeline"]["observed"]["blockedReason"])
                self.assertEqual(["pending", "pending", "pending"], self.stages())
                self.forge.set(B)
                self.assertEqual(["implementation", "verification", "delivery"], self.reconcile()["advanced"])

    def test_an_mr_reset_to_any_earlier_goals_head_is_no_progress(self):
        self.reconcile()
        self.forge.set(B)
        self.reconcile()
        new_goal(self.store)
        self.forge.set("e" * 40)
        self.reconcile()
        new_goal(self.store, goal="A third goal")
        for head in (A, B, "e" * 40):
            self.forge.set(head)
            self.assertEqual([], self.reconcile()["advanced"])
        self.assertEqual(["pending", "pending", "pending"], self.stages())


    def test_a_commit_made_before_the_goal_is_no_progress_although_core_never_saw_it(self):
        self.reconcile()
        self.forge.dates[B] = time.time() - 60
        new_goal(self.store)
        self.forge.set(B)
        got = self.reconcile()
        self.assertEqual(([], ["pending", "pending", "pending"]), (got["advanced"], self.stages()))
        self.assertIn("earlier Goal", got["pipeline"]["observed"]["blockedReason"])
        self.forge.set("e" * 40)
        self.assertEqual(["implementation", "verification", "delivery"], self.reconcile()["advanced"])

    def test_the_mr_the_user_binds_under_the_current_goal_counts(self):
        self.reconcile()
        self.forge.dates[B] = time.time() - 60
        new_goal(self.store)
        self.forge.set(B)
        self.assertEqual([], self.reconcile()["advanced"])
        target = delivery.target(self.store, "work")
        delivery.register_target(self.store, "work", *(target[k] for k in ("host", "project", "mr", "required_checks")))
        self.assertEqual(["implementation", "verification", "delivery"], self.reconcile()["advanced"])

    def test_an_mr_bound_before_the_first_goal_was_confirmed_is_not_from_an_earlier_one(self):
        self.store.create_todo("draft", "goal", "proof", ["send"], auto=True, draft=True)
        delivery.register_target(self.store, "draft", HOST, PROJECT, 99, ["test"])
        self.store.confirm_goal("draft", 1)
        self.assertFalse(pipeline_observed.earlier_goal(self.store, "draft", A, None))
        new_goal(self.store, "draft")
        self.assertTrue(pipeline_observed.earlier_goal(self.store, "draft", A, time.time() - 60))

    def test_only_a_settled_mr_of_an_earlier_goal_is_spent(self):
        self.reconcile()
        self.forge.mr_state.update(state="merged", merge_commit_sha="d" * 40)
        self.reconcile()
        bound = lambda: self.store.row("SELECT 1 FROM delivery_targets WHERE todo_id='work'")
        self.assertTrue(bound(), "the MR of the current Goal stays bound after its merge")
        t = self.store.todo("work")
        self.store.db.execute("INSERT INTO actions(id,todo_id,generation,revision,kind,target,intent,state,updated) "
                              "VALUES('m','work',?,?,'merge','{}','{}','unknown',0)", (self.store.profile()["generation"], t["revision"]))
        new_goal(self.store)
        self.reconcile()
        self.assertTrue(bound(), "an unresolved merge still needs its MR")
        for kind, state, revision in (("push", "prepared", None), ("merge", "confirmed", 2)):
            self.store.db.execute("UPDATE actions SET kind=?,state=?,goal_revision=? WHERE id='m'", (kind, state, revision))
            self.reconcile()
            self.assertTrue(bound(), "not while its push is open, nor when the merge was made for the current Goal")
        self.store.db.execute("UPDATE actions SET goal_revision=1 WHERE id='m'")
        self.reconcile()
        self.assertFalse(bound())

    def test_a_head_recorded_before_core_read_its_time_keeps_its_stages(self):
        self.reconcile()
        new_goal(self.store)
        self.forge.set(B)
        self.reconcile()
        done = ["completed", "completed", "active"]
        self.assertEqual(done, self.stages())
        self.store.db.execute("UPDATE delivery_observations SET fact=json_remove(fact,'$.committed')")
        self.assertEqual(done, self.stages())

    def test_an_undated_head_waits_and_the_first_goal_never_asks(self):
        with patch.object(self.forge, "committed", side_effect=delivery.TransportError("HTTP 502")) as asked:
            self.reconcile()
            asked.assert_not_called()
            new_goal(self.store)
            self.forge.set(B)
            got = self.reconcile()
            self.assertEqual([], got["advanced"])
            self.assertIn("cannot read when the MR head was committed", got["forge"]["reason"])
        self.assertEqual(["implementation", "verification", "delivery"], self.reconcile()["advanced"])
        with patch.object(self.forge, "committed", side_effect=AssertionError("read once per head")):
            self.reconcile()


class SpentMergeRequestTests(unittest.TestCase):
    """The MR of an earlier Goal is merged; the next Goal develops from the branch it went into."""
    goal, step, check, turn, settled, stages = (getattr(test_dispatch_effect.DispatchEffectTest, name) for name in
                                                ("goal", "step", "check", "turn", "settled", "stages"))

    def git(self, path, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=path, check=True,
                              capture_output=True, text=True).stdout.strip()

    def delivered(self, d, squash=False):
        """The first Goal is verified natively and its MR is merged on origin."""
        s, sha, _ = self.goal(d)
        self.check(s, self.settled())
        self.agent.dispatch_effects(s, self.wire)
        self.check(s, self.settled())
        self.assertEqual(["completed", "completed", "pending"], self.stages(s))
        self.tree = s.row("SELECT * FROM worktrees")
        self.root, origin, other = self.tree["path"], Path(d)/"origin.git", Path(d)/"other"
        self.git(d, "init", "-q", "--bare", "-b", "main", str(origin))
        self.git(self.root, "remote", "add", "origin", str(origin))
        self.git(self.root, "push", "-q", "origin", self.tree["base"] + ":refs/heads/main", "HEAD:refs/heads/work")
        self.git(d, "clone", "-q", str(origin), str(other))
        if squash:
            self.git(other, "merge", "-q", "--squash", "origin/work")
            self.git(other, "commit", "--allow-empty", "-qm", "squashed")
        else:
            self.git(other, "merge", "-q", "--no-ff", "-m", "merged", "origin/work")
        self.git(other, "push", "-q", "origin", "HEAD:main")
        self.main = self.git(other, "rev-parse", "HEAD")
        self.forge = FakeGitLab()
        self.forge.set(sha)
        self.forge.mr_state.update(state="merged", merge_commit_sha=self.main)
        delivery.register_target(s, "work", HOST, PROJECT, IID, ["test"])
        patcher = patch.object(delivery, "Transport", return_value=self.forge)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.forge.dates[sha] = time.time() - 60
        new_goal(s)
        return s, sha

    def test_development_starts_again_from_the_merged_branch(self):
        for squash in (False, True):
            with self.subTest(squash=squash), TemporaryDirectory() as d:
                s, sha = self.delivered(d, squash)
                got = self.check(s, "timer:hoopoe.followup:1")
                self.assertEqual(2, got["intent"]["authorization"]["goal_revision"])
                self.assertEqual("development", got["intent"]["input"]["role"])
                tree = s.row("SELECT * FROM worktrees")
                self.assertEqual((self.tree["branch"] + "-g2", self.main), (tree["branch"], tree["base"]))
                self.assertEqual((tree["branch"], self.main), (self.git(self.root, "symbolic-ref", "--short", "HEAD"),
                                                              self.git(self.root, "rev-parse", "HEAD")))
                self.assertEqual(sha, self.git(self.root, "rev-parse", self.tree["branch"]), "the old branch stays")
                with self.assertRaisesRegex(Conflict, "no user-registered delivery target"):
                    delivery.target(s, "work")
                self.assertIn("needs its own MR", s.row("SELECT body FROM outbox WHERE id LIKE 'mr-spent:%'")["body"])
                self.assertNotIn("intent", self.check(s, "timer:hoopoe.followup:2"))
                self.assertEqual(1, len(s.rows("SELECT id FROM outbox WHERE id LIKE 'mr-spent:%'")))

    def test_work_outside_the_merged_mr_stays_where_it_is(self):
        for change in ("dirty", "commit"):
            with self.subTest(change=change), TemporaryDirectory() as d:
                s, _ = self.delivered(d)
                (Path(self.root)/"more").write_text("not merged")
                if change == "commit":
                    self.git(self.root, "add", "more")
                    self.git(self.root, "commit", "-qm", "more")
                head = self.git(self.root, "rev-parse", "HEAD")
                self.assertIn("intent", self.check(s, "timer:hoopoe.followup:1"))
                self.assertEqual((self.tree["branch"], head), (self.git(self.root, "symbolic-ref", "--short", "HEAD"),
                                                              self.git(self.root, "rev-parse", "HEAD")))
                self.assertTrue((Path(self.root)/"more").exists())

    def test_an_origin_that_cannot_be_read_is_retried(self):
        with TemporaryDirectory() as d:
            s, _ = self.delivered(d)
            (Path(d)/"origin.git").rename(Path(d)/"away")
            got = self.check(s, "timer:hoopoe.followup:1")
            self.assertNotIn("intent", got)
            self.assertIn("cannot start the new Goal from the merged MR", got["reason"])
            hang = subprocess.TimeoutExpired("git fetch", 60)
            real = native_pipeline.lifecycle.git
            with patch.object(native_pipeline.lifecycle, "git", lambda path, *a: (_ for _ in ()).throw(hang) if a[0] == "fetch" else real(path, *a)):
                self.assertIn("git timed out", self.check(s, "timer:hoopoe.followup:hang")["reason"])
            asked = []
            with patch.object(native_pipeline.lifecycle, "git", lambda path, *a: asked.append(a) or (_ for _ in ()).throw(hang)
                              if a[0] == "fetch" else real(path, *a)):
                self.check(s, "timer:hoopoe.followup:hang2")
            self.assertEqual(1, len(asked))
            (Path(d)/"away").rename(Path(d)/"origin.git")
            self.assertIn("intent", self.check(s, "timer:hoopoe.followup:2"))

    def test_an_origin_without_the_merge_is_not_a_start(self):
        with TemporaryDirectory() as d:
            s, _ = self.delivered(d)
            self.git(Path(d)/"origin.git", "update-ref", "refs/heads/main", self.tree["base"])
            got = self.check(s, "timer:hoopoe.followup:1")
            self.assertNotIn("intent", got)
            self.assertIn("origin does not contain it", got["reason"])
            self.assertEqual(self.tree["branch"], self.git(self.root, "symbolic-ref", "--short", "HEAD"))
            self.git(Path(d)/"other", "push", "-qf", "origin", "HEAD:main")
            self.assertIn("intent", self.check(s, "timer:hoopoe.followup:2"))

    def test_a_deleted_target_branch_falls_back_to_the_default_branch(self):
        with TemporaryDirectory() as d:
            s, _ = self.delivered(d)
            self.forge.mr_state["target_branch"] = "stacked"
            self.assertIn("intent", self.check(s, "timer:hoopoe.followup:1"))
            self.assertEqual(self.main, s.row("SELECT base FROM worktrees")["base"])

    def test_a_taken_branch_name_is_left_alone(self):
        with TemporaryDirectory() as d:
            s, sha = self.delivered(d)
            taken = self.tree["branch"] + "-g2"
            self.git(self.root, "branch", taken, self.tree["base"])
            self.assertIn("intent", self.check(s, "timer:hoopoe.followup:1"))
            self.assertEqual({"branch": taken + "-2", "base": self.main}, s.row("SELECT branch,base FROM worktrees"))
            self.assertEqual(self.tree["base"], self.git(self.root, "rev-parse", taken))
            # The Goal after that one is numbered from the original name again.
            new_goal(s, goal="A third goal")
            s._event("mr-spent:next", "work", "delivery.target_spent", {"candidate": self.main, "branch": "main", "mergeCommit": None})
            self.agent.records.pop()
            self.assertIn("intent", self.check(s, "timer:hoopoe.followup:2"))
            self.assertEqual(self.tree["branch"] + "-g3", s.row("SELECT branch FROM worktrees")["branch"])

    def test_a_conflicting_branch_name_leaves_the_worktree_clean(self):
        with TemporaryDirectory() as d:
            s, _ = self.delivered(d)
            (Path(d)/"other"/"new.txt").write_text("from main")
            self.git(Path(d)/"other", "add", "new.txt")
            self.git(Path(d)/"other", "commit", "-qm", "more on main")
            self.git(Path(d)/"other", "push", "-q", "origin", "HEAD:main")
            self.git(self.root, "branch", self.tree["branch"] + "-g2/topic")
            self.assertIn("intent", self.check(s, "timer:hoopoe.followup:1"))
            self.assertEqual(self.tree["branch"] + "-g2-2", s.row("SELECT branch FROM worktrees")["branch"])
            self.assertEqual("", self.git(self.root, "status", "--porcelain"))
            self.assertTrue((Path(self.root)/"new.txt").exists())

    def test_a_branch_the_user_named_like_a_goal_is_switched_too(self):
        for name in ("work-g2", "work-g2-3"):
            with self.subTest(name=name), TemporaryDirectory() as d:
                s, _ = self.delivered(d)
                self.git(self.root, "branch", "-m", name)
                s.db.execute("UPDATE worktrees SET branch=?", (name,))
                self.assertIn("intent", self.check(s, "timer:hoopoe.followup:1"))
                self.assertEqual({"branch": name + "-g2", "base": self.main}, s.row("SELECT branch,base FROM worktrees"))

    def test_a_fast_forward_merge_starts_once(self):
        with TemporaryDirectory() as d:
            s, sha = self.delivered(d)
            self.git(Path(d)/"origin.git", "update-ref", "refs/heads/main", sha)
            self.forge.mr_state.update(merge_commit_sha=None, squash_commit_sha=None)
            self.assertIn("intent", self.check(s, "timer:hoopoe.followup:1"))
            self.assertEqual({"branch": self.tree["branch"] + "-g2", "base": sha}, s.row("SELECT branch,base FROM worktrees"))
            (Path(self.root)/"begun").write_text("work on the new Goal")
            native_pipeline._start_fresh_branch(s, "work", self.root)
            self.assertEqual(self.tree["branch"] + "-g2", s.row("SELECT branch FROM worktrees")["branch"])

    def test_a_goal_changed_again_before_the_switch_starts_from_the_newest_main(self):
        with TemporaryDirectory() as d:
            s, _ = self.delivered(d)
            real = native_pipeline.lifecycle.git
            with patch.object(native_pipeline.lifecycle, "git", lambda path, *a: subprocess.CompletedProcess(a, 1, "", "refused")
                              if a[0] == "switch" else real(path, *a)):
                self.assertIn("refused", self.check(s, "timer:hoopoe.followup:1")["reason"])
            other = Path(d)/"other"
            self.git(other, "commit", "--allow-empty", "-qm", "newer")
            self.git(other, "push", "-q", "origin", "HEAD:main")
            new_goal(s, goal="A third goal")
            self.assertIn("intent", self.check(s, "timer:hoopoe.followup:2"))
            self.assertEqual({"branch": self.tree["branch"] + "-g3", "base": self.git(other, "rev-parse", "HEAD")},
                             s.row("SELECT branch,base FROM worktrees"))

    def test_a_git_that_hangs_is_not_asked_for_twenty_names(self):
        with TemporaryDirectory() as d:
            s, _ = self.delivered(d)
            real, asked = native_pipeline.lifecycle.git, []

            def hang(path, *args):
                if args[:2] != ("branch", "--no-track"):
                    return real(path, *args)
                asked.append(args)
                raise subprocess.TimeoutExpired("git branch", 60)
            with patch.object(native_pipeline.lifecycle, "git", hang):
                self.assertIn("git timed out", self.check(s, "timer:hoopoe.followup:1")["reason"])
            self.assertEqual(1, len(asked))

    def test_a_half_switched_worktree_is_never_developed_on(self):
        with TemporaryDirectory() as d:
            s, _ = self.delivered(d)
            tracked = self.git(self.root, "ls-files").splitlines()[0]
            real = native_pipeline.lifecycle.git

            def killed(path, *args):
                if args[0] != "switch":
                    return real(path, *args)
                (Path(path)/"half").write_text("from main")
                (Path(path)/tracked).write_text("half written")
                raise subprocess.TimeoutExpired("git switch", 60)
            with patch.object(native_pipeline.lifecycle, "git", killed):
                self.assertIn("git timed out", self.check(s, "timer:hoopoe.followup:1")["reason"])
            for n in (2, 3):
                got = self.check(s, "timer:hoopoe.followup:%d" % n)
                self.assertNotIn("intent", got)
                self.assertRegex(got["reason"], "switch of this worktree to " + self.tree["branch"] + "-g2 was interrupted.*index.lock")
            (Path(self.root)/"mine").write_text("a commit beside the leftovers")
            self.git(self.root, "add", "mine")
            self.git(self.root, "commit", "-qm", "mine")
            self.assertIn("was interrupted", self.check(s, "timer:hoopoe.followup:committed")["reason"])
            self.git(self.root, "reset", "-q", "HEAD~1")
            (Path(self.root)/"mine").unlink()
            # Exactly what the reason says.
            (Path(self.root)/"half").unlink()
            self.assertIn("run git restore . ;", got["reason"])
            self.git(self.root, "restore", ".")
            self.assertIn("intent", self.check(s, "timer:hoopoe.followup:4"))
            self.assertEqual(self.main, s.row("SELECT base FROM worktrees")["base"])

    def test_a_candidate_of_the_old_goal_never_reaches_the_new_goals_review(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            got = self.check(s, self.settled())
            self.assertEqual("review", got["intent"]["input"]["role"], "Development of the old Goal is done, its Review is due")
            self.assertEqual(["completed", "active", "pending"], self.stages(s))
            self.agent.records[-1]["state"] = "denied"
            new_goal(s)
            self.assertEqual(["pending", "pending", "pending"], self.stages(s))
            got = self.check(s, "timer:hoopoe.followup:1")
            self.assertEqual(("development", 2), (got["intent"]["input"]["role"], got["intent"]["authorization"]["goal_revision"]))

    def test_an_ignored_file_is_not_overwritten(self):
        with TemporaryDirectory() as d:
            s, _ = self.delivered(d)
            other = Path(d)/"other"
            (other/"local.cfg").write_text("from main")
            self.git(other, "add", "local.cfg")
            self.git(other, "commit", "-qm", "track")
            self.git(other, "push", "-q", "origin", "HEAD:main")
            exclude = Path(self.git(self.root, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude"))
            exclude.parent.mkdir(exist_ok=True)
            exclude.write_text("local.cfg\n")
            (Path(self.root)/"local.cfg").write_text("mine")
            self.assertRegex(self.check(s, "timer:hoopoe.followup:1")["reason"], "cannot start the new Goal.*local.cfg")
            self.assertEqual("mine", (Path(self.root)/"local.cfg").read_text())

    def test_a_worktree_in_use_is_not_switched(self):
        with TemporaryDirectory() as d:
            s, _ = self.delivered(d)
            with patch.object(native_execution, "reserve_lane", side_effect=Conflict("reconcile the existing Worker")):
                self.assertIn("reconcile the existing Worker", self.check(s, "timer:hoopoe.followup:1")["reason"])
            self.assertEqual(self.tree["branch"], self.git(self.root, "symbolic-ref", "--short", "HEAD"))

    def test_a_developed_goal_still_reports_its_merged_mr(self):
        with TemporaryDirectory() as d, patch(__name__ + ".new_goal"):
            s, _ = self.delivered(d)
            self.assertEqual("bound MR is merged", self.check(s, "timer:hoopoe.followup:1")["reason"])

    def test_development_does_not_wait_for_an_open_mr(self):
        for state in ("merged", "closed"):
            with self.subTest(state=state), TemporaryDirectory() as d:
                s, sha = self.delivered(d)
                self.forge.mr_state.update(state=state)
                self.forge.set("e" * 40)  # the forge rebased the old work after the Goal changed
                self.forge.mr_state.update(state=state, merge_commit_sha=self.main if state == "merged" else None)
                self.assertIn("intent", self.check(s, "timer:hoopoe.followup:1"))
                self.agent.dispatch_effects(s, self.wire)
                self.check(s, self.settled())
                self.agent.dispatch_effects(s, self.wire)
                self.check(s, self.settled())
                self.assertEqual(["completed", "completed", "pending"], self.stages(s), "its Review is read too")
                self.assertEqual("bound MR is " + state, self.check(s, "timer:hoopoe.followup:2")["reason"])

    def test_development_waits_until_the_old_merge_is_settled(self):
        with TemporaryDirectory() as d:
            s, _ = self.delivered(d)
            s.db.execute("INSERT INTO actions(id,todo_id,generation,revision,kind,target,intent,state,updated) "
                         "VALUES('m','work',0,1,'merge','{}','{}','unknown',0)")
            got = self.check(s, "timer:hoopoe.followup:1")
            self.assertEqual(("bound MR is merged", False), (got["reason"], "intent" in got))
            s.db.execute("UPDATE actions SET state='confirmed',goal_revision=1 WHERE id='m'")
            self.assertIn("intent", self.check(s, "timer:hoopoe.followup:2"))
            self.assertEqual(self.main, s.row("SELECT base FROM worktrees")["base"])

    def test_a_crash_after_the_switch_is_completed(self):
        with TemporaryDirectory() as d:
            s, _ = self.delivered(d)
            finish, calls = native_pipeline._finish_fresh_branch, []

            def stop(*args):
                calls.append(args)
                if self.git(self.root, "symbolic-ref", "--short", "HEAD").endswith("-g2") and len(calls) < 9:
                    calls.extend([None] * 9)
                    raise Conflict("Core stopped")
                return finish(*args)
            with patch.object(native_pipeline, "_finish_fresh_branch", stop):
                self.assertNotIn("intent", self.check(s, "timer:hoopoe.followup:1"))
            self.assertEqual(self.tree["branch"], s.row("SELECT branch FROM worktrees")["branch"])
            self.assertIn("intent", self.check(s, "timer:hoopoe.followup:2"))
            self.assertEqual(self.main, s.row("SELECT base FROM worktrees")["base"])

    def test_a_running_old_turn_keeps_its_branch(self):
        with TemporaryDirectory() as d:
            s, _ = self.delivered(d)
            self.turn()[1].update(state="received", outcome=None)
            got = self.check(s, "timer:hoopoe.followup:1")
            self.assertEqual("the previous goal revision still has a native turn in flight", got["reason"])
            self.assertEqual(self.tree["branch"], self.git(self.root, "symbolic-ref", "--short", "HEAD"))


class GoalRevisionMergeTests(DeliveryCase):
    def setUp(self):
        super().setUp()
        self.gl = FakeGitLab()
        delivery.register_target(self.s, "impl", HOST, PROJECT, IID, ["test", "lint"])

    def test_granting_merge_keeps_the_review_and_a_returning_goal_drops_the_merge(self):
        self.grant_merge(("send", "launch"))
        self.passed()
        first = self.s.todo("impl")
        self.s.change_todo("impl", first["revision"], authority=["send", "launch", "merge"])
        self.assertEqual("confirmed", delivery.merge(self.s, self.gl, self.g, "impl")["state"])
        self.assertTrue(delivery.completion_ready(self.s, self.s.todo("impl")))
        new_goal(self.s, "impl")
        self.s.change_todo("impl", self.s.todo("impl")["revision"], goal=first["goal"], acceptance=first["acceptance"])
        with self.assertRaisesRegex(Conflict, "confirmed exact-SHA merge receipt"):
            delivery.completion_ready(self.s, self.s.todo("impl"))


if __name__ == "__main__":
    unittest.main()
