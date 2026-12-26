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

    def reported_worker(self):
        from chief_time import group
        from test_delivery import binding
        handoff.atomic_json(self.root/"engine.json", {"engine":"superagent"})
        s = self.store
        gen = s.profile()["generation"]
        s.prepare_action(gen,"work",self.revision(),"dispatch","launch",{"cwd":"/work","machine":None},
                         {"argv":["claude"],"dispatch_receipts":1,"intent_ref":"dispatch"})
        s.begin_action("dispatch",gen)
        s.action_result("dispatch","confirmed",{"address":"t-dev"})
        worker = binding("t-dev",3,"claude:id:11111111-1111-4111-8111-111111111111")
        s.associate_launch("dispatch",worker,"/work",native_status="idle")
        member = next(m for m in group.members(s) if m["address"]=="t-dev")
        aid = "2"*40
        s.prepare_action(gen,"work",self.revision(),aid,"send",member["binding"],{"message":"work"})
        s.begin_action(aid,gen)
        s.action_result(aid,"confirmed",{"started":True})
        s.post_worker(member,"report","Candidate ready","complete",aid,A)
        self.member = member
        self.forge.set(A,status="failed")
        self.reconcile()

    def feedback(self):
        from chief_time.dispatch_receipts import ci_feedback
        return ci_feedback(self.store,"work")

    def test_feedback_requires_current_report_and_confirmed_ci(self):
        self.forge.set(A,status="failed")
        self.reconcile()
        self.assertIsNone(self.feedback())
        self.reported_worker()
        fact = self.feedback()
        self.assertNotIn("canRepair", fact)
        self.assertEqual((fact["dispatch"],fact["candidate"],fact["address"]),("dispatch",A,"t-dev"))
        self.forge.jobs = Mock(side_effect=delivery.TransportError("HTTP 502"))
        self.reconcile()
        self.assertIsNone(self.feedback())
        self.forge = FakeGitLab()
        self.forge.set(B,status="failed")
        self.reconcile()
        self.assertIsNone(self.feedback())

    def test_poll_drops_feedback_on_rebound_route(self):
        self.reported_worker()
        with patch("chief_time.identity.reconcile"), patch("chief_time.group.sync"), \
                patch("chief_time.cli.observe_workers"), patch("chief_time.retirement.advance"), \
                patch("chief_time.worker_inbox.collect_waits"):
            req = {"root": str(self.root)}
            self.assertEqual(superagent_bridge.poll(req)["ciFeedback"], [self.feedback()])
            self.store.db.execute("UPDATE workers SET binding=json_set(binding,'$.route_epoch','replacement')")
            self.assertEqual(superagent_bridge.poll(req)["ciFeedback"], [])

    def test_queued_feedback_waits_for_readback_and_recovers_after_502(self):
        self.reported_worker()
        fact = self.feedback()
        req = dict(root=str(self.root),todo="work",target=fact["address"],worker_id=fact["workerId"],
                   route_epoch=fact["routeEpoch"],ciFeedback=fact,text="CI failure",operationId="deferred-ci")
        with patch.object(superagent_bridge,"HC") as hc:
            send = hc.return_value.send
            send.side_effect = [superagent_bridge.HCError("busy","not_ready_before_call"), {"started":True}]
            self.assertEqual(superagent_bridge.send(req),superagent_bridge.DEFERRED)
            for method in ("jobs","mr"):
                with patch.object(self.forge,method,side_effect=delivery.TransportError("HTTP 502")):
                    self.reconcile()
                    self.assertEqual(superagent_bridge.send(req),superagent_bridge.DEFERRED)
                    self.assertEqual(send.call_count,1)
            self.reconcile()
            self.assertEqual(superagent_bridge.send(req)["status"],"confirmed")
            self.assertEqual(send.call_count,2)

    def test_changed_candidate_invalidates_feedback_even_if_checks_unavailable(self):
        self.reported_worker()
        fact = self.feedback()
        self.forge.set(B)
        with patch.object(self.forge,"jobs",side_effect=delivery.TransportError("HTTP 502")):
            self.reconcile()
        with patch.object(superagent_bridge,"HC") as hc:
            result = superagent_bridge.send(dict(root=str(self.root),todo="work",target=fact["address"],
                worker_id=fact["workerId"],route_epoch=fact["routeEpoch"],
                ciFeedback=fact,text="CI failure",operationId="old-ci"))
            self.assertEqual(result["status"],"failed")
            hc.return_value.send.assert_not_called()

    def test_other_check_finishing_does_not_cancel_queued_failure(self):
        self.reported_worker()
        self.forge.job_list[1]["status"] = "running"
        self.reconcile()
        fact = self.feedback()
        fact["checks"].pop("lint")
        self.forge.job_list[1]["status"] = "success"
        self.reconcile()
        with patch.object(superagent_bridge,"HC") as hc:
            hc.return_value.send.return_value = {"started":True}
            result = superagent_bridge.send(dict(root=str(self.root),todo="work",target=fact["address"],
                worker_id=fact["workerId"],route_epoch=fact["routeEpoch"],
                ciFeedback=fact,text="CI failure",operationId="queued-ci"))
            self.assertEqual(result["status"],"confirmed")
            hc.return_value.send.assert_called_once()

    def repair_request(self):
        self.store.change_todo("work", self.revision(), authority=["launch","send","worktree"])
        self.reported_worker()
        fact = self.feedback()
        self.assertTrue(fact.pop("canRepair"))
        return dict(root=str(self.root),todo="work",target=fact["address"],worker_id=fact["workerId"],
                    route_epoch=fact["routeEpoch"],ciFeedback=fact,repair_of=fact["dispatch"],
                    text="CI repair",operationId="ci-repair")

    def test_ci_repair_preserves_the_original_report_and_requires_a_new_commit(self):
        from chief_time import dispatch_receipts
        req = self.repair_request()
        with patch.object(superagent_bridge,"HC") as hc:
            hc.return_value.send.side_effect = [superagent_bridge.HCError("busy","not_ready_before_call"), {"started":True}]
            self.assertEqual(superagent_bridge.send(req),superagent_bridge.DEFERRED)
            with patch.object(self.forge,"jobs",side_effect=delivery.TransportError("HTTP 502")):
                self.reconcile()
                self.assertEqual(superagent_bridge.send(req),superagent_bridge.DEFERRED)
            self.reconcile()
            sent = superagent_bridge.send(req)
            self.assertEqual(sent["status"],"confirmed",sent)
            self.assertEqual(hc.return_value.send.call_count,2)
        aid = sent["receipt"]["action"]
        self.assertIsNone(self.feedback())
        with self.assertRaisesRegex(Conflict,"new candidate"):
            self.store.post_worker(self.member,"same","tests","complete",aid,A)
        self.store.post_worker(self.member,"fixed","tests","complete",aid,B)
        with closing(Store(self.root)) as reopened:
            repair, original = dispatch_receipts.project(reopened,"work")
            self.assertEqual((repair["retryOf"],repair["report"]["candidate"],original["report"]["candidate"]),
                             (original["id"],B,A))
            self.assertEqual(dispatch_receipts.development_observation(reopened,"work")["dispatch"],aid)
        self.forge.set(B,status="failed")
        self.reconcile()
        self.assertEqual(self.feedback()["dispatch"],aid)

    def test_queued_ci_repair_loses_development_authority(self):
        req = self.repair_request()
        self.store.change_todo("work", self.revision(), authority=["launch","send"])
        with patch.object(superagent_bridge,"HC") as hc:
            self.assertEqual(superagent_bridge.send(req)["status"],"failed")
            hc.return_value.send.assert_not_called()

    def test_native_pipeline_owns_repairs_even_if_a_terminal_worker_previously_reported(self):
        req = self.repair_request()
        self.store.event("native-pipeline:work", "work", "pipeline.native_plan", {})
        self.assertNotIn("canRepair", self.feedback())
        with patch.object(superagent_bridge,"HC") as hc:
            self.assertEqual(superagent_bridge.send(req)["status"],"failed")
            hc.return_value.send.assert_not_called()

    def test_pre_upgrade_ci_feedback_remains_analysis_with_development_authority(self):
        from chief_time import dispatch_receipts
        req = self.repair_request()
        del req["repair_of"]
        with patch.object(superagent_bridge,"HC") as hc:
            hc.return_value.send.return_value = {"started":True}
            self.assertEqual(superagent_bridge.send(req)["status"],"confirmed")
        self.assertEqual(len(dispatch_receipts.project(self.store,"work")),1)

    def test_feedback_rechecks_before_send_and_preserves_dispatch(self):
        from chief_time import dispatch_receipts
        self.reported_worker()
        fact = self.feedback()
        req = dict(root=str(self.root),todo="work",target=fact["address"],worker_id=fact["workerId"],
                   route_epoch=fact["routeEpoch"],ciFeedback=fact,
                   text="CI failure",operationId="ci-feedback")
        with patch.object(superagent_bridge,"HC") as hc:
            before = self.store.rows("SELECT id FROM dispatches ORDER BY id")
            visible = web_api.dispatch_list(self.store)
            hc.return_value.send.return_value={"started":True}
            self.assertEqual(superagent_bridge.send(req)["status"],"confirmed")
            self.assertEqual(dispatch_receipts.development_observation(self.store,"work")["state"],"candidate_reported")
            self.assertEqual(len(dispatch_receipts.project(self.store,"work")),1)
            self.assertEqual(self.store.rows("SELECT id FROM dispatches ORDER BY id"),before)
            self.assertEqual(web_api.dispatch_list(self.store), visible)
            self.assertEqual(web_api.management(self.store)[0]["kind"], "ci_feedback")
            self.forge.set(A)
            self.reconcile()
            self.assertEqual(superagent_bridge.send(dict(req,operationId="stale"))["status"],"failed")
            hc.return_value.send.assert_called_once()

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
