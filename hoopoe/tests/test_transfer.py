"""One Todo and its Worker move between Profiles with a single owner at each step."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from chief_time.store import Conflict, Store, encode
from chief_time import lifecycle
from test_lifecycle import FakeHC, binding


class TransferTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.source = Store(base / "source")
        self.target = Store(base / "target")
        self.addCleanup(self.source.close)
        self.addCleanup(self.target.close)
        self.h = FakeHC()
        self.worker_binding = binding("t9", 9)
        self.source_generation = self.source.activate(binding("c1", 1), auto=True)["generation"]
        self.target.activate(binding("c2", 2), auto=True)
        self.source.create_todo("t", "ship the thing", "proof", ["send"], auto=True)
        self.source.bind("t", self.worker_binding, "/work")
        self.worker = self.source.rows("SELECT * FROM workers WHERE todo_id='t'")[0]
        self.h.add(self.worker_binding, "/work", {
            "chief.profile": self.source.profile()["id"], "chief.role": "worker",
            "chief.member": self.worker["worker_id"], "chief.todo": "t"})
        self.source.db.execute(
            "INSERT INTO actions(id,todo_id,generation,revision,kind,target,intent,state,updated,created,sender,worker_id)"
            " VALUES('a1','t',?,1,'send',?,?, 'confirmed',1,1,'chief',?)",
            (self.source_generation, encode(self.worker_binding), encode({"message": "start"}),
             self.worker["worker_id"]))
        self.source.db.execute(
            "INSERT INTO phases(id,todo_id,phase_key,ordinal,title,status,acceptance,evidence,updated_by,created,updated)"
            " VALUES('p1','t','p',1,'phase','pending','','[]','chief',1,1)")
        self.source.db.execute(
            "INSERT INTO group_native(id,member,todo_id,role,address,kind,body,source,created,captured)"
            " VALUES('n1','m','t','worker','t9','native_reply','done','fixture',1,1)")
        self.source.pin_artifact("t", url="https://example.test/report", version="1", title="report",
                                 generation=self.source_generation)
        self.revision = self.source.todo("t")["revision"]

    def transfer(self, request="req-1"):
        return lifecycle.transfer_todo(self.source, self.target, "t", self.revision, request,
                                       "user authorized the ownership move", self.h)

    def test_the_target_alone_owns_the_todo_worker_history_and_dispatch(self):
        result = self.transfer()
        self.assertEqual("transferred", result["state"])
        self.assertEqual([], self.source.rows("SELECT * FROM workers WHERE todo_id='t'"))
        self.assertEqual([("t9", "bound")], [(w["address"], w["route_state"])
                                             for w in self.target.rows("SELECT * FROM workers WHERE todo_id='t'")])
        self.assertEqual("delivered", self.target.row("SELECT state FROM transfers WHERE todo_id='t'")["state"])
        self.assertEqual({"a1", "p1", "n1"},
                         {r["id"] for r in self.target.rows(
                             "SELECT id FROM actions UNION ALL SELECT id FROM phases UNION ALL SELECT id FROM group_native")})
        self.assertEqual(1, self.target.row("SELECT COUNT(*) n FROM artifacts WHERE todo_id='t'")["n"])
        self.assertEqual(self.target.profile()["id"], self.h.terminals["t9"]["labels"]["chief.profile"])
        history = self.source.row("SELECT native_session,reason FROM binding_history WHERE todo_id='t'")
        self.assertEqual((None, "ownership transfer to target"), (history["native_session"], history["reason"]))
        self.assertFalse(self.source.ready(self.source.todo("t")))
        with self.assertRaisesRegex(Conflict, "not automatically managed"):
            self.source.prepare_action(self.source_generation, "t", self.revision, "blocked", "send",
                                       self.worker_binding, {})
        self.target.prepare_action(self.target.profile()["generation"], "t", self.revision, "next",
                                   "send", self.worker_binding, {"instruction": "continue"})
        self.assertEqual("prepared", self.target.row("SELECT state FROM actions WHERE id='next'")["state"])
        from chief_time import cli
        cli.reconcile_once(self.target, self.h)
        self.assertEqual("working", self.target.workers()[0]["observed"]["status"])

    def test_the_source_keeps_the_record_but_not_the_thread_progress(self):
        self.transfer()
        from chief_time import web_api
        self.assertEqual({"done": 0, "total": 0, "blocked": 0, "currentGoal": "", "currentStatus": ""},
                         web_api.progress(self.source))
        self.assertEqual("not_started", web_api.work_state(self.source, [self.source.todo("t")], [])["status"])
        self.assertEqual("t", self.source.todo("t")["id"])
        # The target still owns live work; the source record was not rewritten as completed.
        self.assertNotEqual("completed", self.target.todo("t")["status"])
        self.assertEqual(1, web_api.progress(self.target)["total"])

    def test_the_fenced_source_refuses_new_bindings_and_launch_association(self):
        self.source.db.execute(
            "INSERT INTO actions(id,todo_id,generation,revision,kind,target,intent,state,updated,created,sender)"
            " VALUES('l1','t',?,1,'launch','{}','{}','confirmed',1,1,'chief')", (self.source_generation,))
        self.transfer()
        with self.assertRaisesRegex(Conflict, "transferred to another Profile"):
            self.source.bind("t", binding("t8", 8), "/work")
        self.assertEqual([], self.source.rows("SELECT * FROM workers WHERE todo_id='t'"))
        self.assertFalse(self.source.associate_launch("l1", binding("t8", 8), "/work"))
        self.assertEqual("ignored", self.source.row("SELECT association FROM actions WHERE id='l1'")["association"])
        self.assertEqual([], self.source.rows("SELECT * FROM workers WHERE todo_id='t'"))
        self.source.event("post-after-transfer", "t", "worker.post", {"message": "stale"})
        self.assertIsNone(self.source.prepare_wake(self.source_generation))

    def test_a_finished_worker_moves_with_its_history_and_original_identity(self):
        self.h.terminals["t9"]["state"] = "finished"
        self.h.terminals["t9"]["status"] = None
        result = self.transfer()
        self.assertEqual("transferred", result["state"])
        target_worker = self.target.rows("SELECT * FROM workers WHERE todo_id='t'")[0]
        self.assertEqual(self.worker_binding, json.loads(target_worker["binding"]))
        self.assertEqual(self.target.profile()["id"], self.h.terminals["t9"]["labels"]["chief.profile"])
        self.assertEqual(1, self.target.row("SELECT COUNT(*) n FROM group_native WHERE todo_id='t' AND id='n1'")["n"])

    def test_repeating_the_request_is_idempotent(self):
        self.transfer()
        before = self.target.snapshot() if hasattr(self.target, "snapshot") else None
        again = self.transfer()
        self.assertEqual("unchanged", again["state"])
        self.assertEqual(1, self.target.row("SELECT COUNT(*) n FROM todos WHERE id='t'")["n"])
        self.assertEqual(1, self.target.row("SELECT COUNT(*) n FROM workers WHERE todo_id='t'")["n"])
        if before:
            self.assertEqual(before["workers"], self.target.snapshot()["workers"])

    def test_a_different_request_cannot_move_the_same_todo_twice(self):
        self.transfer()
        with self.assertRaisesRegex(Conflict, "already transferred"):
            self.transfer("req-2")
        self.assertEqual(1, self.target.row("SELECT COUNT(*) n FROM transfers")["n"])

    def test_a_target_collision_leaves_the_source_untouched(self):
        self.target.create_todo("t", "another goal", "other proof", [], auto=True)
        with self.assertRaisesRegex(Conflict, "target already has"):
            self.transfer()
        self.assertEqual(1, self.source.row("SELECT COUNT(*) n FROM workers WHERE todo_id='t'")["n"])
        self.assertFalse(self.source.row("SELECT 1 FROM transfers WHERE todo_id='t'"))
        self.assertEqual(self.source.profile()["id"], self.h.terminals["t9"]["labels"]["chief.profile"])

    def test_a_pending_action_blocks_the_move(self):
        self.source.db.execute(
            "INSERT INTO actions(id,todo_id,generation,revision,kind,target,intent,state,updated,created,sender)"
            " VALUES('pending','t',?,1,'send','{}','{}','prepared',1,1,'chief')", (self.source_generation,))
        with self.assertRaisesRegex(Conflict, "reconcile action pending"):
            self.transfer()
        self.assertEqual(1, self.source.row("SELECT COUNT(*) n FROM workers WHERE todo_id='t'")["n"])
        self.assertFalse(self.source.row("SELECT 1 FROM transfers WHERE todo_id='t'"))

    def test_labels_from_another_owner_refuse_before_the_source_is_fenced(self):
        self.h.terminals["t9"]["labels"]["chief.profile"] = "another-profile"
        with self.assertRaisesRegex(Conflict, "labels changed"):
            self.transfer()
        self.assertEqual(1, self.source.row("SELECT COUNT(*) n FROM workers WHERE todo_id='t'")["n"])
        self.assertFalse(self.source.row("SELECT 1 FROM transfers WHERE todo_id='t'"))

    def test_a_target_failure_is_resumable_from_the_fenced_source_snapshot(self):
        original = lifecycle._copy_to_target
        calls = [Conflict("target storage failed"), original]

        def copy(*args):
            result = calls.pop(0)
            if isinstance(result, Exception):
                raise result
            return result(*args)

        with patch.object(lifecycle, "_copy_to_target", side_effect=copy):
            with self.assertRaisesRegex(Conflict, "target storage failed"):
                self.transfer()
        self.assertEqual("fenced", self.source.row("SELECT state FROM transfers WHERE request='req-1'")["state"])
        self.assertFalse(self.target.row("SELECT 1 FROM todos WHERE id='t'"))
        self.assertEqual("unchanged", self.transfer()["state"])
        self.assertEqual("delivered", self.source.row("SELECT state FROM transfers WHERE request='req-1'")["state"])


if __name__ == "__main__":
    unittest.main()
