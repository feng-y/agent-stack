from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from chief_time import delivery, followup, handoff, native_execution, native_pipeline, pipeline
from chief_time.store import Conflict
from test_delivery import A, B, DeliveryCase, FakeGitLab, HOST, IID, PROJECT
import test_delivery_reconcile
import test_dispatch_effect


def new_goal(s, todo="work", goal="A different goal"):
    s.change_todo(todo, s.todo(todo)["revision"], goal=goal, acceptance="Acceptance of " + goal)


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
            s.db.execute("INSERT INTO rook_tasks(todo_id,task_id,revision,status,task,spec_sha,spec_rev,observed,linked)"
                         " VALUES('work',7,2,'in_progress','{}','bbbbbbbb',2,1,1)")
            got = self.check(s, self.settled())
            self.assertEqual(([], "native Pipeline is already pinned to another contract or plan"),
                             (got["advanced"], got["reason"]))
            self.assertEqual(["active", "pending", "pending"], self.stages(s))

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
        self.assertIsNone(delivery.completion_ready(self.s, self.s.todo("impl")))
        new_goal(self.s, "impl")
        self.s.change_todo("impl", self.s.todo("impl")["revision"], goal=first["goal"], acceptance=first["acceptance"])
        with self.assertRaisesRegex(Conflict, "confirmed exact-SHA merge receipt"):
            delivery.completion_ready(self.s, self.s.todo("impl"))


if __name__ == "__main__":
    unittest.main()
