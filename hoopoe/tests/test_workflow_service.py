import json
import os
from pathlib import Path
import shutil
import time
import unittest

import test_web_api

ENTRY = Path(__file__).resolve().parents[2] / "workflow/dist/cli.js"
FLOW = {"id": "demo", "title": "演示", "description": "确认后结束", "entry": "ok", "inputs": {}, "outputs": {},
        "nodes": [{"id": "ok", "call": "control.confirm@1", "title": "确认", "config": {"timeout": "1h"}}, {"id": "end", "call": "tool.report@1", "title": "结束"}],
        "edges": [{"from": "ok", "to": "end", "when": "next"}]}


@unittest.skipUnless(ENTRY.is_file() and shutil.which("node"), "build workflow/ first")
class WorkflowServiceTest(test_web_api.WebApiTest):
    def setUp(self):
        super().setUp()
        os.environ["HOOPOE_WORKFLOW_SERVICE"] = str(ENTRY)

    def api(self, path, body=None):
        return self.request("workflow/api/" + path, body)[:2]

    def until(self, run, status):
        for _ in range(100):
            value = self.api("runs/" + run)[1]
            if value["status"] == status:
                return value
            time.sleep(0.05)
        self.fail(json.dumps(value, ensure_ascii=False))

    def test_a_signed_in_person_publishes_runs_and_approves_and_a_new_core_goes_on(self):
        self.assertEqual(self.api("catalog")[0], 401)
        self.login()
        self.assertEqual(self.api("definitions", {"definition": FLOW, "expect": 0})[1]["revision"], 1)
        self.assertEqual(self.api("definitions", {"definition": {**FLOW, "title": "x"}, "expect": 0})[0], 409)
        self.assertEqual(self.api("definitions/demo/publish", {"expect": 1})[1]["versions"][0]["by"], "Hoopoe 用户")
        run = self.api("runs", {"workflow": "demo@v1", "mode": "real", "key": "browser-key-1", "by": "someone else"})[1]
        self.assertEqual((run["by"], run["nodes"]["ok"]["waits"]), ("Hoopoe 用户", "approval"))
        first = self.server.workflow.child
        first.kill()  # the component dies; the next request brings it back with the run
        first.wait()
        self.assertEqual(self.api("runs/" + run["id"])[1]["nodes"]["ok"]["waits"], "approval")
        self.api("runs/%s/decide" % run["id"], {"node": "ok", "attempt": 1, "decision": "approve"})
        self.assertEqual(self.until(run["id"], "succeeded")["trail"][-1]["text"], "全部节点完成")
        child = self.server.workflow.child
        self.server.workflow.close()
        self.assertEqual(child.returncode, 0)

    def test_other_paths_do_not_reach_the_component(self):
        self.login()
        for path, body in (("runs/../catalog", None), ("nope", None), ("catalog", {}), ("runs/" + "a" * 32, {})):
            self.assertEqual(self.api(path, body)[0], 404, path)
        self.assertIsNone(self.server.workflow.child)
        os.environ["HOOPOE_WORKFLOW_SERVICE"] = ""
        self.assertEqual(self.api("catalog")[0], 503)


for name in [n for n in dir(test_web_api.WebApiTest) if n.startswith("test_")]:
    setattr(WorkflowServiceTest, name, None)  # only the fixture is shared
del test_web_api

if __name__ == "__main__":
    unittest.main()
