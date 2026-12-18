from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from chief_time.store import Store, Conflict
from chief_time.deployment import start, takeover
from test_identity import FakeHC, SID, SID2, binding


class OperatorTakeoverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.s = Store(Path(self.tmp.name))
        self.addCleanup(self.s.close)
        self.old = binding("t1", 10)
        self.new = binding("t2", 11)
        self.generation = self.s.activate(self.old, auto=True, worktree="/same")["generation"]
        self.s.create_todo("work", "Fix trace", "Test before Review", ["launch", "send"], auto=True)
        self.message = self.s.group_input("Continue the original task")
        self.wake = self.s.prepare_wake(self.generation)
        self.s.claim(self.wake, self.generation)

    def pending(self):
        return self.s.row("SELECT state FROM actions WHERE id='dispatch'")["state"]

    def prepare(self):
        self.s.prepare_action(self.generation, "work", self.s.todo("work")["revision"],
                              "dispatch", "launch", {"cwd": "/same", "machine": None},
                              {"argv": ["claude"]}, self.wake)

    def test_takeover_preserves_work_and_requires_distinct_controller(self):
        self.prepare()
        original = self.s.todo("work")
        outcome = takeover(self.s, self.generation, "provider decision did not return")
        self.assertEqual(outcome, takeover(self.s, self.generation, "provider decision did not return"))
        self.assertEqual(outcome["chief"]["mode"], "stopped")
        self.assertIsNone(outcome["chief"]["binding"])
        self.assertEqual(self.s.todo("work"), original)
        self.assertEqual(self.pending(), "cancelled")
        self.assertEqual(self.s.row("SELECT state FROM wakes WHERE id=?", (self.wake,))["state"], "abandoned")
        with self.assertRaises(Conflict):
            self.s.begin_action("dispatch", self.generation)
        with self.assertRaises(Conflict):
            self.s.settle(self.wake, self.generation, "late success")
        with self.assertRaises(Conflict):
            self.s.activate(self.old, auto=True, worktree="/same")
        self.assertTrue(self.s.takeover_retired(self.old))
        self.assertTrue(self.s.takeover_retired({**self.old, "foreground_pid": 999}))
        self.assertFalse(self.s.takeover_retired({**self.old, "created_ms": 999}))
        self.assertFalse(self.s.takeover_retired(self.new))
        new = self.s.activate(self.new, auto=True, worktree="/same")
        events = self.s.claim(self.s.prepare_wake(new["generation"]), new["generation"])
        self.assertEqual(sum(e["id"] == "group:" + self.message for e in events), 1)
        self.assertEqual(sum(e["id"] == outcome["receipt"] for e in events), 1)
        self.assertEqual(self.s.workers(), [])

    def test_inflight_dispatch_remains_original_and_needs_readback(self):
        self.prepare()
        self.s.begin_action("dispatch", self.generation)
        outcome = takeover(self.s, self.generation, "uncertain launch")
        self.assertEqual(outcome["unresolved"], [{"id": "dispatch", "kind": "launch", "todo_id": "work"}])
        self.assertEqual(self.pending(), "unknown")
        with self.assertRaises(Conflict):
            self.s.activate(self.new, auto=True)
        self.s.action_result("dispatch", "absent", {"reason": "exact launch readback proved absent"})
        self.assertGreater(self.s.activate(self.new, auto=True)["generation"], self.generation)

    def test_late_launch_receipt_is_not_a_reason_to_launch_again(self):
        self.prepare()
        self.s.begin_action("dispatch", self.generation)
        takeover(self.s, self.generation, "launch readback pending")
        self.s.action_result("dispatch", "confirmed", {"address": "t8"})
        g = self.s.activate(self.new, auto=True)["generation"]
        wake = self.s.prepare_wake(g)
        self.s.claim(wake, g)
        with self.assertRaisesRegex(Conflict, "associate"):
            self.s.prepare_action(g, "work", self.s.todo("work")["revision"],
                                  "replacement", "launch", {"cwd": "/same", "machine": None},
                                  {"argv": ["codex"]}, wake)
        self.assertEqual(self.pending(), "confirmed")
        self.assertEqual(self.s.workers(), [])

    def test_start_ignores_old_label_even_in_the_same_worktree(self):
        h = FakeHC()
        label = self.s.profile()["id"]
        marking = {"chief.profile": label, "chief.member": label, "chief.role": "controller"}
        h.add(self.old, cwd="/same", labels=marking.copy(), sid=SID)
        self.s.remember_native(label, self.old, SID)
        takeover(self.s, self.generation, "controller no longer progressing")
        h.add(self.new, cwd="/same", labels=marking.copy(), sid=SID2)
        with patch("chief_time.deployment.start_driver", return_value={"state": "fixture"}):
            result = start(self.s, h, None, None, None, True, False)
        self.assertEqual(result["chief"]["binding"]["address"], self.new["address"])
        self.assertNotEqual(result["chief"]["native_session"], SID)

    def test_stale_operator_request_has_no_effect(self):
        with self.assertRaises(Conflict):
            takeover(self.s, self.generation - 1, "stale page")
        self.assertEqual(self.s.profile()["binding"], self.old)
        self.assertEqual(self.s.open_wake()["state"], "running")


if __name__ == "__main__":
    unittest.main()
