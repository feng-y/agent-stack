from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import unittest
from unittest.mock import patch

from chief_time import handoff, pipeline, web_api
from chief_time.store import Conflict, Store


class DeliveryPipelineTests(unittest.TestCase):
    def test_binding_default_applies_to_new_tasks_only_and_no_legacy_guess(self):
        with TemporaryDirectory() as d:
            catalog = Path(d)
            with patch.dict(os.environ, {"HOOPOE_DEFAULT_PIPELINE": pipeline.ROOK}):
                root = handoff.create(catalog, "task-a", "independent", "Task A")
            with patch.dict(os.environ, {"HOOPOE_DEFAULT_PIPELINE": pipeline.DEFAULT}):
                second = handoff.create(catalog, "task-b", "Rook", "Task B")
            self.assertEqual(web_api.thread_summary(root)["pipeline"]["id"], pipeline.ROOK)
            self.assertEqual(web_api.thread_summary(second)["pipeline"]["id"], pipeline.DEFAULT)
            legacy = catalog / "legacy"
            with closing(Store(legacy)) as s:
                s.create_todo("work","legacy","evidence",[],auto=True)
                generation = s.activate({"address":"t-chief","app":"codex"},auto=True)["generation"]
                s.upsert_phase("work","ci","重跑 CI",0,"active",generation=generation)
                state=web_api.get_state(s,"")
            self.assertIsNone(state["thread"]["pipeline"])
            self.assertEqual(state["thread"]["phases"][0]["title"],"重跑 CI")

    def test_exact_stages_pinned_proof_and_merge_not_production(self):
        with TemporaryDirectory() as d:
            catalog=Path(d)
            root=handoff.create(catalog,"oncall","Rook","Oncall",pipeline_id=pipeline.ROOK,owner_todo_id="work")
            binding=handoff.meta(root)["pipeline"]
            with closing(Store(root)) as s:
                for key in ("work","other"):
                    s.create_todo(key,key,"proof",[],auto=True)
                g=s.activate({"address":"t-chief","app":"codex"},auto=True)["generation"]
                rev=s.todo("work")["revision"]
                self.assertEqual([x["title"] for x in pipeline.project(s,binding)["stages"]],
                                 ["开发","Review","Multica 上传评估","合入","主流量上线"])
                s.upsert_phase("other","ci","重跑 CI",0,"completed",generation=g)
                self.assertIsNone(pipeline.project(s,binding)["currentId"])
                with self.assertRaises(Conflict): pipeline.record(s,binding,"work","merge","active",[],g,rev)
                with self.assertRaises(Conflict): pipeline.record(s,binding,"work","development","completed",[],g,rev)
                with self.assertRaises(Conflict): pipeline.record(s,binding,"other","development","active",[],g,s.todo("other")["revision"])
                result=s.pin_artifact("work", url="https://example.org/report", version="candidate A",
                                      title="receipt", created_by="user", pinned_by="user")
                ref="artifact:"+result["versionId"]
                for stage in ("development","review","multica","merge"):
                    revision=s.todo("work")["revision"]
                    pipeline.record(s,binding,"work",stage,"active",[],g,revision)
                    self.assertEqual(pipeline.project(s,binding)["currentId"],stage)
                    pipeline.record(s,binding,"work",stage,"completed",[ref],g,s.todo("work")["revision"])
                state=web_api.get_state(s,"")
                self.assertEqual([x["status"] for x in state["thread"]["pipeline"]["stages"]],
                                 ["completed","completed","completed","completed","pending"])
                self.assertIsNone(state["thread"]["deliveredAt"])
                with self.assertRaisesRegex(Conflict,"distinct main-traffic receipt"):
                    pipeline.record(s,binding,"work","production","completed",[ref],g,s.todo("work")["revision"])
                prod=s.pin_artifact("work",url="https://example.org/production",version="release A",
                                    title="main-traffic receipt",created_by="user",pinned_by="user")
                pipeline.record(s,binding,"work","production","completed",["artifact:"+prod["versionId"]],g,s.todo("work")["revision"])
                self.assertEqual(pipeline.project(s,binding)["stages"][-1]["status"],"completed")

    def test_stale_unverified_and_unknown_pipeline_never_get_green(self):
        with TemporaryDirectory() as d:
            root=handoff.create(Path(d),"task","Rook","task",pipeline_id=pipeline.ROOK)
            with closing(Store(root)) as s:
                s.create_todo("work","work","proof",[],auto=True)
                g=s.activate({"address":"t-chief","app":"codex"},auto=True)["generation"]
                binding=handoff.meta(root)["pipeline"]
                s.upsert_phase("work",pipeline.key(binding,"production"),"fake",400,"completed",
                               evidence=["unverified string"],generation=g)
                self.assertEqual(pipeline.project(s,binding)["stages"][-1]["status"],"unverified")
            with self.assertRaises(Conflict):
                pipeline.bind("rook-delivery@99")
