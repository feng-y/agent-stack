from contextlib import closing, ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from chief_time import deployment, dispatch_receipts, group, handoff, pipeline, pipeline_proofs, delivery
from chief_time.store import Store, Conflict, now
from test_delivery import FakeGitLab, HOST, PROJECT, IID, binding
import test_pipeline as fixtures


class DispatchReceiptTests(unittest.TestCase):
    def test_only_a_live_codex_choice_matches_the_startup_dialog(self):
        from chief_time.launch_readiness import classify
        self.assertEqual(classify("Folder access /tmp/fixture  Trust this folder? "
                                  "1. Trust and continue  2. Back to Agent Command Center"),"directory_trust")
        self.assertIsNone(classify("Logs: Codex folder access stopped at Trust this folder?"))

    def test_takeover_to_review_with_exact_input_and_worker_candidate(self):
        with TemporaryDirectory() as d:
            root = handoff.create(Path(d)/"goals", "trace", "Rook", "Trace",
                pipeline_id=pipeline.ROOK, owner_todo_id="work",
                initial_todo={"goal":"Fix a trace regression","acceptance":"tests pass on same candidate",
                              "authority":["worktree","launch","send"]})
            spec = handoff.meta(root)["pipeline"]
            with ExitStack() as stack:
                s=stack.enter_context(closing(Store(root)))
                path, sha = fixtures.DeliveryPipelineTests()._worktree(s,d,"work")
                s.change_todo("work",s.todo("work")["revision"],status="active")
                old = s.activate(binding("t-old",1), auto=True)["generation"]
                s.event("restore","work","human.message",{"body":"continue the original task"})
                orphan = s.prepare_wake(old); s.claim(orphan,old)
                deployment.takeover(s,old,"preflight no longer progressing")
                gen = s.activate(binding("t-chief",2),auto=True)["generation"]
                wake = s.prepare_wake(gen)
                self.assertIn("restore",[e["id"] for e in s.claim(wake,gen)])
                rev=s.todo("work")["revision"]
                target={"cwd":path,"machine":None}
                s.prepare_action(gen,"work",rev,"launch", "launch", target,{"argv":["claude"],"dispatch_receipts":1},wake)
                s.begin_action("launch",gen)
                status=lambda: dispatch_receipts.project(s,"work")[0]["state"]
                self.assertEqual(status(),"start_unconfirmed")
                s.action_result("launch","confirmed",{"address":"t-dev"})
                self.assertEqual(status(),"awaiting_binding")
                sid="11111111-1111-4111-8111-111111111111"
                w=binding("t-dev",3,"claude:id:"+sid)
                s.associate_launch("launch",w,path,native_status="idle")
                self.assertEqual(status(),"awaiting_input")
                self.assertEqual(pipeline.project(s,spec)["stages"][0]["status"],"pending")
                self.assertNotIn("workerObservation",pipeline.project(s,spec))
                m=next(v for v in group.members(s) if v["address"]=="t-dev")
                aid="a"*40
                rev=s.todo("work")["revision"]
                s.prepare_action(gen,"work",rev,aid,"send",w,{"message":"Implement fixture"},wake)
                s.begin_action(aid,gen)
                def input_(session,body):
                    records=[{"kind":"input","body":group.marked(body,"chief-msg",aid),
                              "created":now(),"native_id":"turn","session_id":session}]
                    return group.capture_records(s,m,"claude",session,records,stream={
                        "format":"claude","session_id":session,"path":"/fixture","cursor":1,"inode":"1"})
                input_("22222222-2222-4222-8222-222222222222","Implement fixture")
                input_(sid,"Same directory, wrong instruction")
                self.assertEqual(status(),"awaiting_input")
                self.assertEqual(s.row("SELECT state FROM actions WHERE id=?",(aid,))["state"],"unknown")
                s.close()
                s=stack.enter_context(closing(Store(root)))
                records=[{"kind":"input","body":group.marked("Implement fixture","chief-msg",aid),
                          "created":now(),"native_id":"turn","session_id":sid},
                         {"kind":"native_reply","body":"not yet released","created":now(),"native_id":"reply"}]
                with patch.object(group,"locate",return_value=("claude",sid,"/fixture")), patch.object(
                    group,"worker_source_request",return_value={"path":"/fixture","inode":"1","cursor":9,"records":records,"reset":False}
                ):
                    group.sync_native(s,None,m,{},input_only=True)
                self.assertEqual(s.row("SELECT cursor FROM group_streams WHERE member=?",(m["key"],))["cursor"],1)
                self.assertIsNone(s.row("SELECT id FROM group_native WHERE kind='native_reply'"))
                input_(sid,"Implement fixture")
                self.assertEqual(status(),"input_received")
                self.assertEqual(len(s.rows("SELECT id FROM inbox WHERE kind='worker.input_received'")),1)
                self.assertEqual(s.row("SELECT state FROM actions WHERE id=?",(aid,))["state"],"confirmed")
                self.assertEqual(pipeline.project(s,spec)["stages"][0]["status"],"active")
                hc=pipeline.project(s,spec)["workerObservation"]
                self.assertEqual((hc["source"],hc["stage"],hc["state"],hc["dispatch"]),("hc","development","received",aid))
                self.assertIsNone(dispatch_receipts.development_observation(s,"wrong-task"))

                proof_file=root/"test-result.txt"; proof_file.write_text("Fixture test passed on "+sha)
                code=s.pin_artifact("work",path=str(proof_file),category="code",generation=gen)["versionId"]
                proof={"candidate":sha,"artifact":code,"check_id":"fixture-tests-1","environment":"worktree","worktree":path}
                with self.assertRaisesRegex(Conflict,"candidate report"):
                    pipeline_proofs.attest(s,spec,"work","development",proof,coordinator=(gen,wake))
                m=next(v for v in group.members(s) if v["address"]=="t-dev")
                s.post_worker(m,"report","Fixture tests passed","complete",aid,sha)
                s.post_worker(m,"report","Fixture tests passed","complete",aid,sha)
                with self.assertRaisesRegex(Conflict,"already reported"):
                    s.post_worker(m,"different","Not the reviewed candidate","complete",aid,"a"*40)
                self.assertEqual(status(),"candidate_reported")
                self.assertEqual(len(s.rows("SELECT id FROM inbox WHERE kind='worker.candidate_reported'")),1)
                attestation=pipeline_proofs.attest(s,spec,"work","development",proof,coordinator=(gen,wake))
                gl=FakeGitLab();gl.set(sha)
                gl.mr_state["diff_refs"]["base_sha"]=s.row("SELECT base FROM worktrees WHERE path=?",(path,))["base"]
                delivery.register_target(s,"work",HOST,PROJECT,IID,["test","lint"])
                p=pipeline.enter_rook_review(s,spec,"work",attestation["ref"],s.todo("work")["revision"],gl,coordinator=(gen,wake))["pipeline"]
                self.assertEqual([v["status"] for v in p["stages"]],["completed","active","pending","pending","pending"])
                self.assertEqual(gl.merges(),[])
                self.assertEqual(p["dispatches"][0]["report"]["candidate"],sha)
                self.assertNotIn("workerObservation",p)  # Development does not light up Review.

    def test_old_worker_report_is_retained_but_cannot_certify_replacement(self):
        with TemporaryDirectory() as d:
            with closing(Store(Path(d)/"task")) as s:
                g=s.activate(binding("t-chief",1),auto=True)["generation"]
                s.create_todo("work","fixture","fixture",["launch","send"],auto=True)
                def launch(name,wid,attempt):
                    worker=binding(wid,attempt)
                    target={"cwd":"/same","machine":None}
                    s.prepare_action(g,"work",s.todo("work")["revision"],name,"launch",target,
                        {"argv":["claude"],"dispatch_receipts":1,"intent_ref":name})
                    s.begin_action(name,g); s.action_result(name,"confirmed",{"address":wid})
                    s.associate_launch(name,worker,"/same",native_status="idle")
                    aid=str(attempt)*40
                    s.prepare_action(g,"work",s.todo("work")["revision"],aid,"send",worker,{"message":"work"})
                    s.begin_action(aid,g);s.action_result(aid,"confirmed",{"started":True})
                    return next(m for m in group.members(s) if m["address"]==wid),aid
                old,old_send=launch("old","t2",2)
                current,current_send=launch("fresh","t3",3)
                s.post_worker(old,"old-report","Late, exact old attempt","complete",old_send,"a"*40)
                statuses={r["id"]:r["state"] for r in dispatch_receipts.project(s,"work")}
                self.assertEqual(statuses,{"old":"candidate_reported","fresh":"awaiting_input"})
                with self.assertRaises(Conflict):
                    dispatch_receipts.require_candidate(s,"work","/same","a"*40)
                s.post_worker(current,"new-report","Exact current attempt","complete",current_send,"b"*40)
                self.assertEqual(dispatch_receipts.require_candidate(s,"work","/same","b"*40),"fresh")
                self.assertEqual(dispatch_receipts.development_observation(s,"work")["state"],"candidate_reported")
                # Same logical Worker receives a new instruction. Its earlier
                # completion proof must not be mistaken for the new instruction.
                aid="4"*40
                rev=s.todo("work")["revision"]
                w=current["binding"]
                s.prepare_action(g,"work",rev,aid,"send",w,{"message":"revise this candidate"})
                s.begin_action(aid,g);s.action_result(aid,"confirmed",{"started":True})
                view=dispatch_receipts.development_observation(s,"work")
                self.assertEqual((view["dispatch"],view["state"]),(aid,"dispatched"))
                with s.tx():
                    self.assertIsNotNone(dispatch_receipts.input_receipt(s,current,aid,current["native_session"],"worker_ack"))
                view=dispatch_receipts.development_observation(s,"work")
                self.assertEqual((view["dispatch"],view["state"]),(aid,"received"))
