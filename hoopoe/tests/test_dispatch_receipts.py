from contextlib import closing, ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import os
import subprocess
from unittest.mock import patch, Mock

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
                s.prepare_action(gen,"work",rev,"launch", "launch", target,{"argv":["claude"],"dispatch_receipts":1,"worker_check":True},wake)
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
                w=m["binding"]
                aid="a"*40
                rev=s.todo("work")["revision"]
                from chief_time.launch_readiness import check_worker
                with self.assertRaisesRegex(Conflict,"Worker not ready"):
                    s.prepare_action(gen,"work",rev,aid,"send",w,{"message":"Implement fixture"},wake)
                h=Mock()
                h.checked.return_value={"cwd":path,"labels":{"chief.profile":s.profile()["id"],
                    "chief.role":"worker","chief.member":m["member_id"],"chief.todo":"work"}}
                with patch.dict(os.environ,{"HC_TERMINAL_ID":"other"}),self.assertRaises(Conflict):
                    check_worker(s,h)
                with patch.dict(os.environ,{"HC_TERMINAL_ID":"t-dev"}):
                    self.assertFalse(check_worker(s,h)["ok"])
                    old_cwd=os.getcwd()
                    try:
                        os.chdir(path)
                        with patch.dict(os.environ,{"PATH":"/nonexistent"}):
                            self.assertFalse(check_worker(s,h)["ok"])
                        with self.assertRaisesRegex(Conflict,"git or worktree unavailable"):
                            s.prepare_action(gen,"work",rev,aid,"send",w,{"message":"Implement fixture"},wake)
                        self.assertEqual(check_worker(s,h)["head"],sha)
                    finally:
                        os.chdir(old_cwd)
                s.prepare_action(gen,"work",rev,aid,"send",w,{"message":"Implement fixture"},wake)
                with patch("chief_time.lifecycle.checkout_facts",return_value=None):
                    with self.assertRaisesRegex(Conflict,"checkout changed"):
                        s.begin_action(aid,gen)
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
                rev=s.todo("work")["revision"]
                with self.assertRaisesRegex(Conflict,"reopen Development"):
                    s.prepare_action(gen,"work",rev,"sealed","send",w,
                        {"message":"must not change reviewed candidate","repair_of":"launch"},wake)
                self.assertEqual(dispatch_receipts.require_candidate(s,"work",path,sha),"launch")

    def test_agent_shows_bound_launch_not_preset_or_replaced_process(self):
        from chief_time import launch_config, web_api
        with TemporaryDirectory() as d, closing(Store(Path(d)/"task")) as s:
            g=s.activate(binding("t-chief",1),auto=True)["generation"]
            s.create_todo("work","fixture","fixture",["launch","send"],auto=True)
            argv,receipt=launch_config.resolve(["claude","--settings","private","--permission-mode","bypassPermissions"],
                d,source="runtime:fixture",model="applied",model_source="user")
            s.prepare_action(g,"work",s.todo("work")["revision"],"launch","launch",{"cwd":d,"machine":None},
                {"argv":argv,"dispatch_receipts":1,"runtime":{"kind":"codex","role":"development","model":"preset"}})
            s.begin_action("launch",g)
            s.action_result("launch","confirmed",{"address":"t-dev",**receipt,"argv":argv,"token":"private"})
            s.associate_launch("launch",binding("t-dev",3),d,native_status="idle")
            worker=s.workers()[0]
            s.prepare_action(g,"work",s.todo("work")["revision"],"send","send",worker["binding"],{"message":"work"})
            s.begin_action("send",g)
            s.action_result("send","confirmed",{"started":True})
            self.assertEqual(dispatch_receipts.development_observation(s,"work")["runtime"],"claude-code")
            agent=web_api.get_state(s,"")["thread"]["agents"][0]
            self.assertEqual(agent["launch"],{"entryPoint":"claude","cwd":str(Path(d).resolve()),"model":"applied",
                "modelSource":"user","configurationSource":"runtime:fixture","sandbox":"--settings",
                "sandboxProvenance":"argv","approval":"bypassPermissions","approvalProvenance":"argv"})
            self.assertEqual(web_api.get_agent(s,worker["worker_id"])["agent"],agent)
            s.bind("work",binding("t-dev",4),d)
            self.assertIsNone(web_api.projection(s)["agents"][0].get("launch"))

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
                    member=next(m for m in group.members(s) if m["address"]==wid)
                    aid=str(attempt)*40
                    s.prepare_action(g,"work",s.todo("work")["revision"],aid,"send",member["binding"],{"message":"work"})
                    s.begin_action(aid,g);s.action_result(aid,"confirmed",{"started":True})
                    return member,aid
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

    def test_same_session_explicit_repair_preserves_old_candidate_and_fences_other_inputs(self):
        with TemporaryDirectory() as d:
            root=handoff.create(Path(d)/"goals","repair-test","Rook","Repair",
                pipeline_id=pipeline.ROOK,owner_todo_id="work",
                initial_todo={"goal":"Revise fixture","acceptance":"same candidate",
                              "authority":["worktree","launch","send"]})
            spec=handoff.meta(root)["pipeline"]
            with closing(Store(root)) as s:
                g=s.activate(binding("t-chief",1),auto=True)["generation"]
                p,first=fixtures.DeliveryPipelineTests()._worktree(s,d,"work")
                s.change_todo("work",s.todo("work")["revision"],status="active")
                rev=s.todo("work")["revision"]
                w=binding("t2",2,"claude:id:11111111-1111-4111-8111-111111111111")
                s.prepare_action(g,"work",rev,"launch","launch",{"cwd":p},
                                 {"argv":["claude"],"dispatch_receipts":1})
                s.begin_action("launch",g)
                s.action_result("launch","confirmed",{"address":"t2"})
                s.associate_launch("launch",w,p,native_status="idle")
                m=next(v for v in group.members(s) if v["address"]=="t2")
                w=m["binding"]
                def send(aid, intent, confirmed=True):
                    s.prepare_action(g,"work",rev,aid,"send",w,intent)
                    s.begin_action(aid,g)
                    if confirmed:
                        s.action_result(aid,"confirmed",{"started":True})
                initial,note,repair,repair2=("1"*40,"2"*40,"3"*40,"4"*40)
                subprocess.run(["git","commit","--allow-empty","-m","exact revision"],cwd=p,
                               check=True,stdout=subprocess.DEVNULL)
                second=subprocess.check_output(["git","rev-parse","HEAD"],cwd=p,text=True).strip()
                send(initial,{"message":"implement"})
                s.post_worker(m,"v1","tests", "complete",initial,first)
                send(note,{"message":"ordinary review note"})
                with self.assertRaisesRegex(Conflict,"already reported"):
                    s.post_worker(m,"bad-note","wrong instruction","complete",note,second)
                bad={"message":"wrong predecessor","repair_of":"other-task"}
                with self.assertRaisesRegex(Conflict,"current reported Dispatch"):
                    send("wrong",bad)
                s.timer("prior-wait","work",0,{"awaitDispatch":"launch"})
                send(repair,{"message":"revise","repair_of":"launch"},confirmed=False)
                view=pipeline.project(s,spec)
                self.assertEqual(view["stages"][0]["status"],"active")
                self.assertEqual(view["workerObservation"]["state"],"unconfirmed")
                self.assertEqual(view["candidateIdentity"], {"todoId":"work","attemptId":repair,"candidate":None,"sealed":False})
                # An exact report for the predecessor already exists. Waiting
                # for the repair's own input cannot resurrect the old timer.
                self.assertEqual(s.fire_timers(stamp=1),0)
                self.assertEqual(s.row("SELECT cancelled FROM timers WHERE id='prior-wait'")["cancelled"],1)
                with self.assertRaisesRegex(Conflict,"input is unconfirmed"):
                    s.post_worker(m,"early","too early","complete",repair,second)
                with self.assertRaisesRegex(Conflict,"candidate report"):
                    dispatch_receipts.require_candidate(s,"work",p,first)
                with s.tx():
                    self.assertIsNone(dispatch_receipts.input_receipt(s,m,repair,"wrong-session","native"))
                s.post_worker(m,"ack","exact instruction","progress",repair)
                self.assertEqual(dispatch_receipts.development_observation(s,"work")["state"],"received")
                with self.assertRaisesRegex(Conflict,"new candidate"):
                    s.post_worker(m,"old","stale SHA","complete",repair,first)
                s.post_worker(m,"v2","new tests","complete",repair,second)
                s.post_worker(m,"v2","new tests","complete",repair,second)
                self.assertEqual(pipeline.project(s,spec)["workerObservation"]["state"],"candidate_reported")
                self.assertEqual([v["status"] for v in pipeline.project(s,spec)["stages"][:2]],["active","pending"])
                self.assertEqual(dispatch_receipts.require_candidate(s,"work",p,second),repair)
                self.assertEqual(pipeline.project(s,spec)["candidateIdentity"],
                                 {"todoId":"work","attemptId":repair,"candidate":second,"sealed":False})
                send("6"*40,{"message":"routine note after repair report"})
                observed=pipeline.project(s,spec)["workerObservation"]
                self.assertEqual((observed["dispatch"],observed["state"]),(repair,"candidate_reported"))
                with self.assertRaisesRegex(Conflict,"current reported Dispatch"):
                    send("superseded",{"message":"ignore new attempt","repair_of":"launch"})
                batch={"sha":second,"comments":[{"path":"a.py","line":5,"body":"handle null"},
                                               {"path":"b.py","line":9,"body":"test null"}]}
                with self.assertRaisesRegex(Conflict,"reported candidate"):
                    send("stale",{"message":"stale","repair_of":repair,"review":{**batch,"sha":first}})
                intent={"message":dispatch_receipts.review_message(batch),"repair_of":repair,"review":batch}
                send(repair2,intent)
                with self.assertRaises(Conflict):
                    send("duplicate",intent)
                subprocess.run(["git","commit","--allow-empty","-m","next revision"],cwd=p,
                               check=True,stdout=subprocess.DEVNULL)
                third=subprocess.check_output(["git","rev-parse","HEAD"],cwd=p,text=True).strip()
                s.post_worker(m,"v3","third tests","complete",repair2,third)
                views=dispatch_receipts.project(s,"work")
                self.assertEqual([(v["id"],v.get("retryOf"),v["report"]["candidate"]) for v in views],
                    [(repair2,repair,third),(repair,"launch",second),("launch",None,first)])
                for stale in (first,second):
                    with self.assertRaisesRegex(Conflict,"candidate report"):
                        dispatch_receipts.require_candidate(s,"work",p,stale)
                self.assertEqual(s.row("SELECT count(*) AS n FROM workers")["n"],1)
                self.assertEqual(s.row("SELECT count(*) AS n FROM actions WHERE kind='launch'")["n"],1)
                self.assertEqual(s.row("SELECT count(*) AS n FROM inbox WHERE kind='worker.candidate_reported'")["n"],3)
                ev=root/"repair-test-evidence.txt"; ev.write_text("Passed on "+third)
                artifact=s.pin_artifact("work",path=str(ev),category="code",generation=g)["versionId"]
                wake=s.prepare_wake(g); s.claim(wake,g)
                proof={"candidate":third,"artifact":artifact,"check_id":"repair-test",
                       "environment":"worktree","worktree":p}
                receipt=pipeline_proofs.attest(s,spec,"work","development",proof,coordinator=(g,wake))
                self.assertEqual(pipeline_proofs.read(s,"work",spec,"development",[receipt["ref"]])["dispatch"],repair2)
                gl=FakeGitLab();gl.set(third)
                gl.mr_state["diff_refs"]["base_sha"]=s.row("SELECT base FROM worktrees WHERE path=?",(p,))["base"]
                delivery.register_target(s,"work",HOST,PROJECT,IID,["test","lint"])
                projected=pipeline.enter_rook_review(s,spec,"work",receipt["ref"],rev,gl,coordinator=(g,wake))["pipeline"]
                self.assertEqual([v["status"] for v in projected["stages"][:2]],["completed","active"])
                self.assertEqual(projected["stages"][0]["receipt"]["candidate"],third)
                self.assertEqual(projected["candidateIdentity"],
                                 {"todoId":"work","attemptId":repair2,"candidate":third,"sealed":True})
                self.assertNotIn("workerObservation",projected)
