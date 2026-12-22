from contextlib import closing
from tempfile import TemporaryDirectory
import unittest

from chief_time import native_pipeline
from chief_time.store import Conflict
from test_dispatch_effect import DispatchEffectTest


class GoalRevisionDeliveryTests(DispatchEffectTest):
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
            result = self.step(s, plan)
            self.assertNotEqual("native Pipeline is already pinned to another contract or plan",
                                result.get("reason"))

    def test_followup_retires_settled_old_plan_after_goal_change(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            s.change_todo("work", s.todo("work")["revision"], goal="A different goal",
                          acceptance="A different acceptance")
            self.agent.dispatching = False
            self.check(s, "timer:hoopoe.followup:revision")
            plan = native_pipeline.decode(s.row("SELECT payload FROM inbox WHERE id='native-pipeline:work'")["payload"])
            self.assertEqual(2, plan["goal_revision"])

    def test_same_receipt_is_one_ledger_row_across_goal_change(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            first = s.record_receipt("work", "native-turn", "turn-1", {"status": "succeeded"}, 1)
            s.change_todo("work", s.todo("work")["revision"], goal="A different goal",
                          acceptance="A different acceptance")
            duplicate = s.record_receipt("work", "native-turn", "turn-1", {"status": "succeeded"}, 1)
            self.assertFalse(first["duplicate"])
            self.assertTrue(duplicate["duplicate"])
            self.assertFalse(duplicate["current"])
            self.assertEqual(1, s.row("SELECT COUNT(*) AS n FROM receipt_ledger")["n"])
            self.assertEqual(["pending", "pending", "pending"], self.stages(s))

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


if __name__ == "__main__":
    unittest.main()
