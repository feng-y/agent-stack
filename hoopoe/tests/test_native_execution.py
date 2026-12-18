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
