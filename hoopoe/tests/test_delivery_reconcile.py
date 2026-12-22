from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import sys
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from chief_time import delivery, followup, handoff, native_execution, native_pipeline, pipeline, superagent_bridge, web_api
from chief_time.store import Conflict, Store, encode
from test_delivery import A, B, FakeGitLab, HOST, IID, PROJECT
import test_native_pipeline


class DeliveryReconcileTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        tmp = directory.name
        self.root = handoff.create(Path(tmp)/"goals", "task", "sample", "Delivery",
            pipeline_id=pipeline.DEFAULT, owner_todo_id="work",
            initial_todo={"goal":"ship", "acceptance":"CI", "authority":["launch","send"]})
        self.store = Store(self.root)
        self.addCleanup(self.store.close)
        self.store.engage_superagent()
        delivery.register_target(self.store,"work",HOST,PROJECT,IID,["test","lint"])
        self.forge = FakeGitLab()

    def reconcile(self):
        return delivery.reconcile(self.store,self.forge,"work")

    def revision(self):
        return self.store.todo("work")["revision"]

    def test_same_head_and_ci_advance_once(self):
        self.forge.set(A,status="running")
        started = self.reconcile()
        self.assertEqual(started["pipeline"]["currentId"],"verification")
        self.assertEqual(started["ci"]["checks"]["test"]["status"],"running")
        self.forge.set(A)
        passed = self.reconcile()
        self.assertEqual(passed["advanced"],["verification","delivery"])
        self.assertEqual(passed["pipeline"]["currentId"],"delivery")
        self.assertEqual(passed["ci"]["candidate"],A)
        revision = self.revision()
        replay = self.reconcile()
        self.assertEqual(replay["advanced"],[])
        self.assertEqual(replay["pipeline"],passed["pipeline"])
        self.assertEqual(self.revision(),revision)
        self.assertEqual(self.store.rows("SELECT id FROM actions"),[])
        self.assertEqual(self.forge.merges(),[])
        with closing(web_api.open_store(self.root)) as reader:
            self.assertEqual(web_api.get_state(reader,"")["thread"]["pipeline"],replay["pipeline"])

    def test_unreadable_mr_stays_unconfirmed_until_recovered(self):
        green = self.reconcile()
        revision = self.revision()
        read = self.forge.mr
        self.forge.mr = Mock(side_effect=delivery.TransportError("HTTP 502"))
        for _ in range(2):
            out = self.reconcile()
            self.assertFalse(out["forge"]["confirmed"])
            self.assertFalse(out["ci"]["confirmed"])
            self.assertEqual(out["forge"]["candidate"],A)
            self.assertIn("HTTP 502",out["pipeline"]["observed"]["blockedReason"])
            self.assertEqual(out["advanced"],[])
        self.assertEqual(self.forge.mr.call_count,2)
        self.forge.mr = read
        result = self.reconcile()
        self.assertTrue(result["forge"]["confirmed"])
        self.assertEqual(result["ci"]["checks"],green["ci"]["checks"])
        self.assertEqual(result["advanced"],[])
        self.assertEqual(self.revision(),revision)
        self.assertEqual(self.store.rows("SELECT id FROM actions"),[])
        self.assertEqual(self.forge.merges(),[])

    def test_ci_read_error_for_same_candidate_retains_historical_checks(self):
        passed = self.reconcile()
        revision = self.revision()
        self.forge.jobs = Mock(side_effect=delivery.TransportError("HTTP 502"))
        out = self.reconcile()
        self.assertTrue(out["forge"]["confirmed"])
        self.assertFalse(out["ci"]["confirmed"])
        self.assertTrue(out["ci"]["lastConfirmed"])
        self.assertEqual(out["ci"]["checks"],passed["ci"]["checks"])
        self.assertEqual(out["pipeline"]["currentId"],"verification")
        self.assertEqual(self.revision(),revision)

    def test_followup_reads_the_original_unknown_merge_without_executing_it(self):
        target = encode(delivery.target(self.store,"work"))
        self.store.db.execute("INSERT INTO actions(id,todo_id,generation,revision,kind,target,intent,state,created,updated)"
                              " VALUES('merge-original','work',0,1,'merge',?,?,'unknown',0,0)",
                              (target,encode({"sha":A})))
        profile = self.store.profile()["id"]
        with patch("chief_time.followup.delivery.Transport",return_value=self.forge):
            waiting = followup.reconcile(self.store,profile,"work","timer:hoopoe.followup:1",2)
            self.assertEqual(waiting["readbacks"]["merge"],{"action":"merge-original","state":"unknown"})
            self.forge.mr_state.update(state="merged",merge_commit_sha="d"*40)
            self.assertEqual(followup.reconcile(self.store,profile,"work","timer:hoopoe.followup:1",2),waiting)
            reported = followup.reconcile(self.store,profile,"work","timer:hoopoe.followup:2",3)
        self.assertEqual(reported["readbacks"]["merge"],{"action":"merge-original","state":"confirmed"})
        self.assertEqual(self.store.rows("SELECT id,state FROM actions"),[{"id":"merge-original","state":"confirmed"}])
        self.assertEqual(self.forge.merges(),[])

    def test_old_green_jobs_never_confirm_new_head(self):
        self.reconcile()
        jobs = self.forge.job_list
        self.forge.set(B)
        self.forge.job_list = jobs
        out = self.reconcile()
        self.assertEqual(out["ci"]["candidate"],B)
        self.assertEqual(out["ci"]["status"],"unconfirmed")
        self.assertEqual(out["ci"]["checks"],{})
        self.assertEqual(out["pipeline"]["currentId"],"verification")
        self.assertNotIn("verification",out["advanced"])
        self.assertEqual(self.reconcile()["ci"],out["ci"])

    def test_newer_readback_wins_over_a_slow_read(self):
        self.reconcile()
        first_forge = FakeGitLab()
        jobs = first_forge.jobs
        self.forge.set(B)
        def read_jobs(*args):
            self.reconcile()
            return jobs(*args)
        first_forge.jobs = read_jobs
        result = delivery.reconcile(self.store,first_forge,"work")
        self.assertEqual(result["forge"]["candidate"],B)
        self.assertEqual(result["ci"]["candidate"],B)
        self.assertEqual(result["advanced"],[])

    def test_rook_green_ci_does_not_seal_independent_review(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        tmp = directory.name
        store, candidate, plan = test_native_pipeline.NativePipelineTest().fixture(tmp,pipeline.ROOK)
        self.addCleanup(store.close)
        handoff.atomic_json(store.root/"engine.json", {"engine":"superagent"})
        store.engage_superagent()
        forge = FakeGitLab()
        wire = test_native_pipeline.Wire(candidate)
        socket_path = str(Path(tmp)/"native.sock")
        test_native_pipeline.SuperAgent(self)
        native_pipeline.step(store,"work",plan,wire,socket_path=socket_path)
        dev = native_pipeline.step(store,"work",plan,wire,socket_path=socket_path)["pipeline"]["stages"][0]["receipt"]
        delivery.register_target(store,"work",HOST,PROJECT,IID,["test"])
        forge.set(candidate)
        forge.mr_state["diff_refs"]["base_sha"] = dev["base"]
        for _ in range(2):
            before = delivery.reconcile(store,forge,"work")
            self.assertEqual(before["pipeline"]["currentId"],"review")
            self.assertEqual(before["ci"]["status"],"passed")
            self.assertEqual(before["pipeline"]["stages"][1]["status"],"pending")
        self.assertEqual(store.rows("SELECT id FROM delivery_reviews"),[])
        with self.assertRaisesRegex(Conflict,"no passed independent review"):
            delivery.merge(store,forge,store.profile()["generation"],"work")
        self.assertEqual(forge.merges(),[])
        self.assertEqual(len(wire.sends),1)
        req = {"root":str(store.root),"todo":"work"}
        wire.settle = "unknown"
        with patch.object(delivery,"Transport",return_value=forge), \
             patch.object(native_execution,"configured_socket",return_value=socket_path), \
             patch.object(native_execution,"local_request",side_effect=lambda _, body: wire(body)):
            for _ in range(2):
                active = superagent_bridge.delivery_reconcile(req)
                self.assertEqual(active["advanced"],[])
                self.assertIsNone(active["latestReview"])
            self.assertEqual(len(wire.sends),2)
            reviewer = wire.sessions[wire.sends[1]]
            self.assertEqual(reviewer["task"]["readOnly"],1)
            self.assertIn("original turn will not be replayed",active["pipeline"]["observed"]["blockedReason"])
            reviewer["turns"][0].update(state="settled",outcome="succeeded")
            passed = superagent_bridge.delivery_reconcile(req)
            self.assertEqual(passed["advanced"],["review"])
            self.assertEqual(passed["latestReview"]["headSha"],candidate)
            self.assertTrue(passed["latestReview"]["current"])
            self.assertEqual(superagent_bridge.delivery_reconcile(req)["advanced"],[])
        self.assertEqual(len(wire.sends),2)
        with closing(web_api.open_store(store.root)) as reader:
            review = web_api.get_state(reader,"")["todos"][0]["latestReview"]
            self.assertEqual(review["headSha"],candidate)
            self.assertTrue(review["current"])
        forge.set(B)
        changed = delivery.reconcile(store,forge,"work")
        self.assertEqual(changed["pipeline"]["stages"][1]["status"],"unverified")
        with closing(web_api.open_store(store.root)) as reader:
            self.assertFalse(web_api.get_state(reader,"")["todos"][0]["latestReview"]["current"])
