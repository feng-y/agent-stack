import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from chief_time import group, superagent_bridge, worker_inbox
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
        self.binding=self.s.bind("test",self.binding)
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


    def test_host_poll_recovers_pending_status_and_card_without_a_producer(self):
        self.s.set_mode("auto")
        keys=["t1","native-01","a"*64,"blocked",2,12]
        sample={"schema":worker_inbox.STATUS_SCHEMA,
                "eventId":hashlib.sha256(json.dumps(keys,separators=(",",":")).encode()).hexdigest(),
                **dict(zip(("worker","session","binding","state","turn","statusMs"),keys))}
        self.s.observe("test","t1",{"status":"blocked"},expected_binding=self.binding)
        hc=Mock()
        hc.herdr_read.side_effect=lambda op,addr: sample if op=="status-event" else self.card
        with patch.object(superagent_bridge, "managed_store", return_value=self.s), \
             patch.object(superagent_bridge, "HC", return_value=hc), \
             patch("chief_time.identity.reconcile"), patch("chief_time.group.sync"), \
             patch("chief_time.cli.observe_workers"), patch("chief_time.retirement.advance"):
            superagent_bridge.poll({"root":str(self.s.root)})
            superagent_bridge.poll({"root":str(self.s.root)})
        events=self.s.rows("SELECT id,kind FROM inbox WHERE kind LIKE 'worker.native_%' OR kind='worker.status_report'")
        self.assertCountEqual([e["kind"] for e in events],["worker.native_waiting","worker.status_report"])
        pushed=worker_inbox.ingest_status(self.s,hc,"test",sample)
        self.assertEqual(pushed["receipt"]["id"],next(e["id"] for e in events if e["kind"]=="worker.status_report"))
        self.assertEqual(self.s.todo("test")["authority"],[])
        self.assertEqual(self.s.todo("test")["status"],"pending")
        hc.send.assert_not_called()

    def test_poll_keeps_card_fallback_on_older_helper(self):
        self.s.observe("test","t1",{"status":"blocked"},expected_binding=self.binding)
        hc=Mock()
        hc.herdr_read.side_effect=lambda op,addr: None if op=="status-event" else self.card
        worker_inbox.collect_waits(self.s,hc)
        self.assertEqual([e["kind"] for e in self.s.rows(
            "SELECT kind FROM inbox WHERE kind LIKE 'worker.native_%' OR kind='worker.status_report'")],
            ["worker.native_waiting"])

    def test_source_status_is_durable_deduplicated_and_never_claims_done(self):
        import hashlib
        def sample(state,status_ms):
            keys=["t1","native-01","a"*64,state,2,status_ms]
            return {"schema":worker_inbox.STATUS_SCHEMA,
                    "eventId":hashlib.sha256(json.dumps(keys,separators=(",",":")).encode()).hexdigest(),
                    **dict(zip(("worker","session","binding","state","turn","statusMs"),keys))}
        hc=Mock(); hc.herdr_read.return_value=sample("working",10)
        body=hc.herdr_read.return_value
        one=worker_inbox.ingest_status(self.s,hc,"test",body)
        self.assertEqual(one["receipt"]["state"],"recorded")
        self.assertEqual(worker_inbox.ingest_status(self.s,hc,"test",body),one)
        self.assertEqual(hc.herdr_read.call_count,1,"a lost ACK retries existing durable data, not live observation")
        self.assertFalse(any(e["kind"]=="worker.status_report" for e in self.s.pending_events()))
        with self.assertRaisesRegex(Conflict,"not bound"):
            worker_inbox.ingest_status(self.s,hc,"other",body)
        with self.assertRaisesRegex(Conflict,"does not match"):
            worker_inbox.ingest_status(self.s,hc,"test",{**body,"state":"done"})
        hc.herdr_read.return_value=sample("blocked",12)
        past=worker_inbox.ingest_status(self.s,hc,"test",sample("idle",11))
        self.assertEqual(past["receipt"]["reason"],"stale observation")
        waiting=worker_inbox.ingest_status(self.s,hc,"test",hc.herdr_read.return_value)
        self.assertEqual(waiting["receipt"]["state"],"received")
        self.assertEqual(self.s.todo("test")["status"],"pending")
        self.assertEqual(len([e for e in self.s.pending_events() if e["kind"]=="worker.status_report"]),1)

if __name__ == "__main__":
    unittest.main()
