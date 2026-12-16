import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from chief_time import group, worker_inbox
from chief_time.store import Conflict, Store


class WorkerInboxTest(unittest.TestCase):
    def setUp(self):
        directory=TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.s=Store(Path(directory.name)/"goal")
        self.addCleanup(self.s.close)
        (self.s.root/"engine.json").write_text(json.dumps({"engine":"superagent"}))
        self.s.create_todo("test","Improve application","Independent verification",[],auto=True)
        self.s.create_todo("other","Another task","Not the same",[],auto=True)
        self.binding={"address":"t1","core":"c","created_ms":1,"pid":1,"foreground_pid":1,"app":"claude-code","session":None}
        self.s.bind("test",self.binding)
        self.card={"state":"ready","binding":"a"*64,"request_id":"b"*64,
                   "prompt":{"kind":"approval","tool":"Bash","command":"npm test","native_call_id":"call-test"}}

    def test_verified_native_signal_has_single_persistent_receipt_and_never_grants_auth(self):
        hc=Mock()
        hc.herdr_read.return_value=self.card
        got=worker_inbox.checked_signal(self.s,hc,"test","t1")
        self.assertEqual(got["state"],"received")
        self.assertEqual(hc.checked.call_count,2)
        event=got["id"]
        self.assertEqual(worker_inbox.checked_signal(self.s,hc,"test","t1")["id"],event)
        self.assertEqual(len(self.s.rows("SELECT id FROM inbox WHERE kind='worker.native_waiting'")),1)
        self.assertEqual(self.s.todo("test")["authority"],[])
        self.assertEqual(self.s.todo("test")["status"],"pending")
        timeline=group.timeline(self.s,todo="test")
        self.assertEqual([r["worker_receipt"]["state"] for r in timeline if r["id"]==event],["received"])
        # Pending supervisor evidence is not a completion verdict.
        self.assertNotIn("npm test",str(timeline))
        with self.assertRaisesRegex(Conflict,"not bound"):
            worker_inbox.checked_signal(self.s,hc,"other","t1")
        hc.herdr_read.return_value={**self.card,"prompt":{**self.card["prompt"],"native_call_id":"changed-call"}}
        with self.assertRaisesRegex(Conflict,"reused"):
            worker_inbox.checked_signal(self.s,hc,"test","t1")

    def test_inbox_state_checks_committed_delivery_and_actual_processing(self):
        hc=Mock(); hc.herdr_read.return_value=self.card
        event=worker_inbox.checked_signal(self.s,hc,"test","t1")["id"]
        raw={"id":event,"todo":"test","state":"done"}
        with self.assertRaisesRegex(Conflict,"submitted Worker"):
            worker_inbox.reconcile(self.s,[raw])
        self.s.hand_to_superagent([event])
        self.assertEqual(worker_inbox.receipt(self.s,event)["state"],"submitted")
        self.assertEqual(worker_inbox.pending_receipts(self.s),[{"id":event,"todo":"test"}])
        with self.assertRaisesRegex(Conflict,"submitted Worker"):
            worker_inbox.reconcile(self.s,[{**raw,"todo":"other"}])
        for native,wanted in [("claimed","processing"),("deferred","waiting"),("done","processed"),("retry","processed")]:
            worker_inbox.reconcile(self.s,[{**raw,"state":native}])
            self.assertEqual(worker_inbox.receipt(self.s,event)["state"],wanted)
        self.assertEqual(worker_inbox.pending_receipts(self.s),[])
        self.assertEqual(self.s.todo("test")["status"],"pending")

    def test_runtime_idle_done_blocked_are_observations_only(self):
        for phase in ("idle","done","blocked","working"):
            self.s.observe("test","t1",{"status":phase},expected_binding=self.binding)
        self.assertEqual(self.s.workers()[0]["observed"]["status"],"working")
        self.assertFalse(self.s.rows("SELECT id FROM inbox WHERE kind IN ('worker.done','worker.blocked','worker.resumed')"))
        self.s.observe("test","t1",{"status":"unavailable"},expected_binding=self.binding)
        self.assertTrue(self.s.rows("SELECT id FROM inbox WHERE kind='worker.inspect'"))
        hc=Mock(); hc.herdr_read.return_value={"state":"unsupported"}
        self.assertIsNone(worker_inbox.checked_signal(self.s,hc,"test","t1"))
        self.assertFalse(self.s.rows("SELECT id FROM inbox WHERE kind='worker.native_waiting'"))

if __name__ == "__main__":
    unittest.main()
