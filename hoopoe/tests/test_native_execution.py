from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from chief_time import handoff, native_execution, pipeline, superagent_effects
from chief_time.store import Conflict, Store
from test_delivery import binding
import test_pipeline as fixtures


class NativeExecutionRoutingTests(unittest.TestCase):
    def test_matching_request_id_does_not_prove_task_identity(self):
        from test_delivery_continuation import native_socket
        with TemporaryDirectory() as d:
            path = Path(d)/"host.sock"
            with native_socket(path, lambda req: {"task": {"id": "other:work"}}):
                with self.assertRaisesRegex(Conflict, "Task"):
                    native_execution.local_request(path, {"op": "state", "task": "mine:work"})

    def test_explicit_direct_binding_fences_legacy_launch_and_keeps_task_identity(self):
        with TemporaryDirectory() as d:
            root=handoff.create(Path(d)/"goals","task","Rook","Runtime",
                pipeline_id=pipeline.ROOK,owner_todo_id="work",
                initial_todo={"goal":"repair","acceptance":"test","authority":["launch","send","worktree"]})
            with closing(Store(root)) as s:
                path,_=fixtures.DeliveryPipelineTests()._worktree(s,d,"work")
                gen=s.activate(binding("t-chief",1),auto=True)["generation"]
                received=[]
                def stub(req):
                    received.append(req)
                    if req["op"]=="state":return {"task":{"cwd":path}}
                    return {"ok":True}
                with self.assertRaises(Conflict):
                    native_execution.command(s,"work","register",{"worktree":d,"runtime":"codex"},stub)
                native_execution.command(s,"work","register",{"worktree":path,"runtime":"codex"},stub)
                native_execution.command(s,"work","select",{"runtime":"claude","model":"same configured model","epoch":1},stub)
                key=s.profile()["id"]+":work"
                self.assertEqual([r["task"] for r in received],[key,key,key])
                with self.assertRaisesRegex(Conflict,"direct Runtime"):
                    s.prepare_action(gen,"work",s.todo("work")["revision"],"legacy","launch",
                        {"cwd":path,"machine":None},{"argv":["claude"]})

    def test_workbench_switch_and_message_use_only_native_socket(self):
        from chief_time import core_peer
        from unittest.mock import patch
        with TemporaryDirectory() as d:
            catalog=Path(d)/"goals"
            root=handoff.create(catalog,"task","Rook","Fixture",pipeline_id=pipeline.ROOK,owner_todo_id="work",
                initial_todo={"goal":"repair","acceptance":"test","authority":["launch","send","worktree"]})
            with closing(Store(root)) as s:
                path,_=fixtures.DeliveryPipelineTests()._worktree(s,d,"work")
                native_execution.reserve_lane(s,"work",path)
                profile=s.profile()["id"]
            called=[]
            def wire(_,req):
                called.append(req)
                task={"id":profile+":work","cwd":path,"runtime":req.get("runtime","codex"),
                      "model":req.get("model"),"epoch":2,"readOnly":0,"permissionMode":None}
                if req["op"]=="state":
                    return {"instance":"fixture","task":task,"events":[],"pending":[],"turns":[]}
                if req["op"]=="select":return task
                if req["op"]=="submit":return {"replayed":False}
                raise AssertionError(req)
            with patch.object(native_execution,"configured_socket",return_value="/fixture.sock"),patch.object(native_execution,"local_request",side_effect=wire):
                state=core_peer.local_call(catalog,"native-runtime-state",{"goal":"task"})["data"]
                self.assertEqual(state["cwd"],path)
                self.assertIs(state["readOnly"],False)
                self.assertIsNone(state["permissionMode"])
                selected=core_peer.local_call(catalog,"native-runtime-select",
                    {"goal":"task","profile":profile,"runtime":"claude","model":"selected-model","epoch":"1","expectModel":""})
                self.assertEqual(selected["status"],200,selected)
                self.assertEqual(selected["data"]["runtime"],"claude")
                submitted=core_peer.local_call(catalog,"native-runtime-submit",
                    {"goal":"task","profile":profile,"epoch":"2","turn":"a"*32,"text":"Run the tests"})
                self.assertEqual(submitted["status"],200,submitted)
                wrong=core_peer.local_call(catalog,"native-runtime-submit",
                    {"goal":"task","profile":"stale","epoch":"2","turn":"b"*32,"text":"Do not send"})
                self.assertEqual(wrong["status"],409)
            self.assertEqual([r["op"] for r in called],["state","state","select","state","submit"])
            self.assertEqual(called[-1]["task"],profile+":work")

    def test_governed_review_exposes_matching_interactions_not_arbitrary_turns(self):
        with TemporaryDirectory() as d:
            root=handoff.create(Path(d)/"goals","task","Rook","Runtime",
                pipeline_id=pipeline.DEFAULT,owner_todo_id="work",
                initial_todo={"goal":"repair","acceptance":"test","authority":["launch","send","worktree"]})
            with closing(Store(root)) as s:
                path,_=fixtures.DeliveryPipelineTests()._worktree(s,d,"work")
                native_execution.reserve_lane(s,"work",path)
                binding=handoff.meta(root)["pipeline"]
                ident="a"*64
                stage=binding["stages"][1]
                key=s.profile()["id"]+":work:review:"+ident[:16]
                review_path=str(root/("native-review-"+ident[:16]))
                evidence=root/"dev-proof.txt"; evidence.write_text("verified")
                artifact=s.pin_artifact("work",path=str(evidence),category="code",title="Development",
                                        created_by="user",pinned_by="user",source_kind="user_attach")
                first=binding["stages"][0]
                with s.tx():
                    s._upsert_phase_row("work",pipeline.key(binding,first["id"]),first["title"],0,
                                        "completed",first["acceptance"],["artifact:"+artifact["versionId"]],s.todo("work")["revision"])
                    s._event("native-pipeline:work","work","pipeline.native_plan",{"goal_revision":1,"identity":ident})
                    s._upsert_phase_row("work",pipeline.key(binding,"verification"),stage["title"],2,"active",stage["acceptance"],[],s.todo("work")["revision"])
                sent=patch.object(superagent_effects,"dispatches",lambda *_:[{
                    "operationId":"hoopoe.dispatch:pipeline-"+ident+"-verification","state":"confirmed",
                    "input":{"instance":"host","task":key,"epoch":1,"cwd":review_path}}])
                sent.start(); self.addCleanup(sent.stop)
                calls=[]
                def wire(req):
                    calls.append(req)
                    if req["op"]=="state":
                        return {"instance":"host","task":{"id":key,"cwd":review_path,"epoch":1}}
                    return True
                snap=native_execution.command(s,"work","state",{},wire)
                self.assertEqual(snap["pipelineStage"],"verification")
                for op,args in (("answer",{"request":"id"}),("interrupt",{"turn":"exact","epoch":1})):
                    native_execution.command(s,"work",op,args,wire)
                    self.assertEqual(calls[-1]["task"],key)
                for op in ("submit","enqueue","queue_resume","select"):
                    with self.assertRaisesRegex(Conflict,"Pipeline owns"):
                        native_execution.command(s,"work",op,{},wire)
                with self.assertRaisesRegex(Conflict,"original Pipeline dispatch"):
                    native_execution.command(s,"work","answer",{},lambda req:{
                        "instance":"wrong","task":{"id":key,"cwd":review_path,"epoch":1}})
