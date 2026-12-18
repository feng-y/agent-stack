from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from chief_time import handoff, native_execution, pipeline
from chief_time.store import Conflict, Store
from test_delivery import binding
import test_pipeline as fixtures


class NativeExecutionRoutingTests(unittest.TestCase):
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
                      "model":req.get("model"),"epoch":2}
                if req["op"]=="state":
                    return {"instance":"fixture","task":task,"events":[],"pending":[],"turns":[]}
                if req["op"]=="select":return task
                if req["op"]=="submit":return {"replayed":False}
                raise AssertionError(req)
            with patch.object(native_execution,"configured_socket",return_value="/fixture.sock"),patch.object(native_execution,"local_request",side_effect=wire):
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
            self.assertEqual([r["op"] for r in called],["state","select","state","submit"])
            self.assertEqual(called[-1]["task"],profile+":work")
