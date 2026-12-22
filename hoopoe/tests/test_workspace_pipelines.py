from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from chief_time import core_peer, deployment, handoff, pipeline, workspace_pipelines
from chief_time.store import Conflict, Store
from test_delivery import binding


class WorkspacePipelineTest(unittest.TestCase):
    def test_published_history_scope_exact_evidence_and_retirement(self):
        with TemporaryDirectory() as d:
            catalog = Path(d)
            definition = {"name": "Proof of rollout", "stages": [
                {"id": "precheck", "title": "Precheck", "acceptance": "Inspect fixture"},
                {"id": "proof", "title": "Proof", "acceptance": "Capture actual result"},
            ]}
            def peer(op, args=None):
                return core_peer.local_call(catalog,op,args or {})
            def write(action, expectation, **extra):
                return peer("pipeline-template-write",{"payload":json.dumps({
                    "action":action,"slug":"rollout","expect":expectation,**extra})})
            def task(seq, version):
                return peer("task-create",{"requestId":f"{seq:032x}","title":"Test task","project":"Fixture",
                    "goal":"Check fixture","acceptance":"Capture proof","pipeline":version,"scope":"develop"})
            v1, v2 = "workspace-rollout@1", "workspace-rollout@2"
            self.assertEqual(write("draft",0,definition=definition)["status"],200)
            self.assertEqual(write("draft",0,definition=definition)["status"],409)
            self.assertEqual(task(1,v1)["status"],409)
            self.assertEqual(write("publish",1)["data"]["versions"][0]["id"],v1)
            self.assertEqual(peer("pipeline-default",{"template":v1,"expect":pipeline.DEFAULT})["status"],200)
            first=task(1,v1)
            self.assertEqual(first["status"],200)
            root=catalog/first["data"]["thread"]
            original=handoff.meta(root)["pipeline"]
            self.assertEqual(deployment._export_task(root)["pipeline"],original)
            self.assertEqual(original["stages"],definition["stages"])

            second_definition = {**definition, "name":"New version", "stages":definition["stages"][:1]}
            self.assertEqual(write("draft",2,definition=second_definition)["status"],200)
            self.assertEqual(write("publish",3)["status"],200)
            second=task(2,v2)
            self.assertEqual(second["status"],200)
            self.assertEqual(handoff.meta(catalog/second["data"]["thread"])["pipeline"]["stages"],
                             second_definition["stages"])
            self.assertEqual(write("retire",4,version=1)["status"],409)
            self.assertEqual(peer("pipeline-default",{"template":v2,"expect":v1})["status"],200)
            self.assertEqual(write("retire",4,version=1)["status"],200)
            self.assertEqual(task(3,v1)["status"],409)
            self.assertEqual(task(1,v1),first)
            self.assertEqual(handoff.meta(root)["pipeline"],original)
            opts = peer("task-options")["data"]
            self.assertEqual({item["id"] for item in opts["pipelines"]},{pipeline.DEFAULT,pipeline.ROOK,v2})
            self.assertEqual(opts["defaultPipeline"],v2)
            self.assertEqual([v["state"] for v in peer("pipeline-templates")["data"]["templates"][0]["versions"]],
                             ["retired","published"])

            with closing(Store(root)) as s:
                generation=s.activate(binding("t-chief",1),auto=True)["generation"]
                def record(stage, evidence):
                    return pipeline.record(s,original,"work",stage,"completed",evidence,generation,
                                           s.todo("work")["revision"])
                self.assertEqual(pipeline.advance_readback(s,original,"work",{"confirmed":True,"status":"merged"},{}),[])
                with self.assertRaisesRegex(Conflict,"requires at least one"):
                    record("precheck",[])
                with self.assertRaisesRegex(Conflict,"unowned artifact"):
                    record("precheck",["artifact:does-not-exist"])
                pin=s.pin_artifact("work",url="https://example.org/result",version="a"*40,title="actual",
                                   category="code",created_by="user",pinned_by="user")["versionId"]
                with self.assertRaisesRegex(Conflict,"earlier Pipeline stage"):
                    record("proof",["artifact:"+pin])
                for stage in ("precheck","proof"):
                    record(stage,["artifact:"+pin])
                self.assertEqual([step["status"] for step in pipeline.project(s,original)["stages"]],
                                 ["completed","completed"])

    def test_reject_extra_mechanism_fields_and_bad_shapes(self):
        with TemporaryDirectory() as d:
            catalog=Path(d)
            valid={"id":"check","title":"Check","acceptance":"Has receipt"}
            for bad in ({"name":"a","stages":[]}, {"name":"a","stages":[valid,valid]},
                        {"name":"a","stages":[{**valid,"command":"unapproved"}]},
                        {"name":"a","stages":[valid],"authority":["merge"]},
                        {"name":"a","stages":[valid],"chiefAccepts":"yes"}):
                with self.assertRaises(ValueError):
                    workspace_pipelines.update(catalog,{"action":"draft","slug":"x","expect":0,"definition":bad})
            self.assertFalse((catalog/workspace_pipelines.FILE).exists())
