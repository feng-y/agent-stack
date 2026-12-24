import json
import os
from pathlib import Path
import shutil
import time
import unittest
from unittest.mock import patch

from chief_time import execution_choices
import test_web_api

ENTRY = Path(__file__).resolve().parents[1] / "superagent-host/apps.ts"
FLOW = {"id": "demo", "title": "演示", "description": "确认后结束", "entry": "ok", "inputs": {}, "outputs": {},
        "nodes": [{"id": "ok", "call": "control.confirm@1", "title": "确认", "config": {"timeout": "1h"}}, {"id": "end", "call": "tool.report@1", "title": "结束"}],
        "edges": [{"from": "ok", "to": "end", "when": "next"}]}


@unittest.skipUnless((ENTRY.parent / "node_modules/@feng-y/workflow/dist/index.js").is_file() and shutil.which("node"), "build bot/ and workflow/, then npm ci in superagent-host/")
class AppsTest(test_web_api.WebApiTest):
    def setUp(self):
        super().setUp()
        os.environ["HOOPOE_APPS_HOST"] = str(ENTRY)
        for mock in (patch.object(execution_choices, "_host_inventory", lambda: None),
                     patch.object(execution_choices, "executable", lambda kind, inventory=None: "/bin/false" if kind == "codex" else None)):
            mock.start()
            self.addCleanup(mock.stop)

    def api(self, path, body=None):
        return self.request("apps/" + path, body)[:2]

    def test_a_signed_in_person_publishes_runs_and_approves_and_a_new_process_goes_on(self):
        self.assertEqual(self.api("workflow/catalog")[0], 401)
        self.login()
        self.assertEqual(self.api("workflow/definitions", {"definition": FLOW, "expect": 0})[1]["revision"], 1)
        self.assertEqual(self.api("workflow/definitions", {"definition": {**FLOW, "title": "x"}, "expect": 0})[0], 409)
        self.assertEqual(self.api("workflow/definitions/demo/publish", {"expect": 1})[1]["versions"][0]["by"], "Hoopoe 用户")
        run = self.api("workflow/runs", {"workflow": "demo@v1", "mode": "real", "key": "browser-key-1", "by": "someone else"})[1]
        self.assertEqual((run["by"], run["nodes"]["ok"]["waits"]), ("Hoopoe 用户", "approval"))
        first = self.server.apps.child
        first.kill()  # the process dies; the next request brings it back with the run
        first.wait()
        self.assertEqual(self.api("workflow/runs/" + run["id"])[1]["nodes"]["ok"]["waits"], "approval")
        self.api("workflow/runs/%s/decide" % run["id"], {"node": "ok", "attempt": 1, "decision": "approve"})
        for _ in range(100):
            value = self.api("workflow/runs/" + run["id"])[1]
            if value["status"] == "succeeded":
                break
            time.sleep(0.05)
        self.assertEqual(value["note"], "全部节点完成", json.dumps(value, ensure_ascii=False))
        child = self.server.apps.child
        self.server.apps.close()
        self.assertEqual(child.returncode, 0)

    def test_bots_see_only_the_runtimes_of_this_machine(self):
        self.login()
        ask = {"name": "写作", "job": "改稿", "duty": "帮我改稿", "choice": "native:codex", "zone": "Asia/Shanghai"}
        made = self.api("bots", ask)
        self.assertEqual((made[0], made[1]["agent"]), (200, "codex"))
        self.assertEqual([b["name"] for b in self.api("bots")[1] if not b.get("dormant")], ["总管", "写作", "Workflow Bot"])
        self.assertEqual(self.api("bots", {**ask, "choice": "native:claude-code", "runtimes": [{"id": "native:claude-code", "agent": "claude", "program": "/bin/true", "models": []}]})[0], 503)
        talk = "bots/%s/talk" % made[1]["id"]
        self.assertEqual(self.api("bots/%s/say" % made[1]["id"], {"request": "request-1", "text": "你好"})[1]["entries"][-1]["text"], "你好")
        for _ in range(100):
            if not self.api(talk)[1]["busy"]:
                break
            time.sleep(0.05)
        self.assertEqual([e["from"] for e in self.api(talk)[1]["entries"]], ["bot", "me", "error"])  # /bin/false is no Codex
        first = self.server.apps.child
        first.kill()
        first.wait()
        self.assertEqual(len(self.api(talk)[1]["entries"]), 3)  # the conversation is on disk
        self.assertEqual(self.api("bots/none")[0], 404)
        self.assertEqual(self.request("goals")[1], [])

    def test_a_long_data_path_still_has_a_socket(self):
        from chief_time.apps import Apps
        catalog = self.base / ("long-" * 30) / "goals"
        catalog.mkdir(parents=True)
        apps = Apps(catalog)
        self.addCleanup(apps.close)
        self.assertEqual(apps.call("GET", "bots")[0], 200)
        Path(apps.socket).unlink()  # a cleaner of temporary files took it
        self.assertEqual(apps.call("GET", "bots")[0], 200)

    def test_another_workspace_asks_the_running_core_and_never_starts_one(self):
        from chief_time.core_peer import local_call
        ask = lambda path, body=None, method=None: local_call(self.catalog, "app", {
            "method": method or ("GET" if body is None else "POST"), "path": path, "body": "" if body is None else json.dumps(body)})
        self.assertEqual((ask("bots")["status"], self.server.apps.child), (503, None))
        self.login()
        self.assertEqual(self.api("workflow/definitions")[0], 200)
        self.assertEqual(ask("workflow/definitions", {"definition": FLOW, "expect": 0})["data"]["revision"], 1)
        self.assertEqual(ask("workflow/definitions", {"definition": {**FLOW, "title": "x"}, "expect": 0})["status"], 409)
        self.assertEqual([d["id"] for d in self.api("workflow/definitions")[1]], ["demo"])
        self.assertEqual([ask("workflow/../bots")["status"], ask("nope")["status"], ask("bots", method="DELETE")["status"]], [404, 404, 404])
        self.assertEqual(local_call(self.catalog, "app", {"method": "POST", "path": "bots", "body": "{"})["status"], 400)
        self.server.apps.close()
        self.assertEqual(ask("bots")["status"], 503)

    def test_other_paths_do_not_start_anything(self):
        self.login()
        for path in ("nope", "workflow/../bots", "bots/a%20b"):
            self.assertEqual(self.api(path)[0], 404, path)
        self.assertIsNone(self.server.apps.child)
        os.environ["HOOPOE_APPS_HOST"] = str(self.base / "apps.ts")
        self.assertEqual(self.api("bots")[0], 503)


for name in [n for n in dir(test_web_api.WebApiTest) if n.startswith("test_")]:
    setattr(AppsTest, name, None)  # only the fixture is shared
del test_web_api

if __name__ == "__main__":
    unittest.main()
