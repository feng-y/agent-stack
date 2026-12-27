"""Exercise real local HTTP requests against private temporary Goal Profiles."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import fcntl
import http.client
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from chief_time import delivery, goal as goal_contract, handoff, web_api
from chief_time.store import Conflict, Store, encode
from goal_fixture import accept


class WebApiTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.catalog = self.base / "goals"
        dist = self.base / "dist"
        (dist / ".vite").mkdir(parents=True)
        (dist / "index.html").write_text("<title>Chief</title>")
        (dist / ".vite/manifest.json").write_text('{"index.html":{"file":"index.html"}}')
        for mock in (patch.object(web_api, "DIST", dist),
                     patch.object(web_api.Handler, "log_message", lambda *a: None),
                     patch.dict(os.environ)):
            mock.start()
            self.addCleanup(mock.stop)
        os.environ.pop("HC_TERMINAL_ID", None)
        self.server = web_api.make_server(self.catalog, port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.cookie = None

    def stop_server(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def request(self, path, body=None, *, host=None, origin=None, auth=True):
        host = host or f"127.0.0.1:{self.port}"
        headers = {"Host": host}
        if auth and self.cookie:
            headers["Cookie"] = self.cookie
        if body is not None:
            headers.update({"Origin": origin or "http://" + host, "Content-Type": "application/json"})
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)) as c:
            c.request("GET" if body is None else "POST", "/api/chief/v1/" + path,
                      None if body is None else json.dumps(body), headers)
            r = c.getresponse()
            return r.status, json.loads(r.read()), r.getheader("Set-Cookie")

    def login(self):
        status, _, cookie = self.request("session", {"capability": self.server.capability})
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly; SameSite=Strict; Path=/api/chief/v1/", cookie)
        self.cookie = cookie.split(";", 1)[0]

    def create(self, name="first", text="first goal"):
        """A Thread with one delegated Todo, as a handoff with delegate would leave it."""
        root = handoff.create(self.catalog, name, "Chief Time", name)
        with closing(Store(root)) as s:
            s.create_todo("work", text, "test output", [], auto=True)
        return root

    def test_workflow_receipt_binds_a_confirmed_goal_and_survives_apps_restart(self):
        entry = Path(__file__).resolve().parents[1] / "superagent-host" / "apps.ts"
        if not (entry.parent / "node_modules/@feng-y/workflow/dist/index.js").exists():
            self.skipTest("build the Workflow host dependencies for the real apps test")
        os.environ.update(HOOPOE_APPS_HOST=str(entry), PYTHONPATH=str(entry.parents[1] / "src"))
        self.login()
        root = self.create()
        other = self.create("other")
        for profile in (root, other):
            (profile / "engine.json").write_text('{"engine":"superagent"}')
            with closing(Store(profile)) as s:
                s.engage_superagent()

        def call(path, body=None, expected=200):
            code, response, _ = self.request("apps/workflow/" + path, body)
            self.assertEqual(expected, code, response)
            return response

        def wait_for(read):
            until = time.monotonic() + 12
            while time.monotonic() < until:
                if value := read():
                    return value
                time.sleep(0.05)
            self.fail("Workflow receipt was not delivered")

        definition = {"id": "check", "title": "Check", "description": "Check", "entry": "confirm",
                      "inputs": {}, "outputs": {}, "nodes": [{"id": "confirm", "title": "Confirm", "call": "control.confirm@1"},
                                                               {"id": "done", "title": "Done", "call": "tool.report@1"}],
                      "edges": [{"from": "confirm", "to": "done", "when": "next"}]}
        saved = call("definitions", {"definition": definition, "expect": 0})
        published = call("definitions/check/publish", {"expect": saved["revision"]})
        digest = published["versions"][0]["bundleDigest"]
        with closing(Store(root)) as s:
            s.change_todo("work", s.todo("work")["revision"], acceptance=[
                {"text": "Build produced", "workflow": goal_contract.workflow_check("check@v1", digest, {})},
                "Independent check passed",
            ])
            t = s.todo("work")
            goal = {"profile": "first", "todo": "work", "workRevision": t["work_revision"], "criterion": t["criteria"][0]["id"]}
        start = {"workflow": "check@v1", "bundleDigest": digest, "mode": "real", "key": "goal-receipt", "goalCheck": goal}
        call("runs", {**start, "correlation": {"hoopoeGoal": goal}}, expected=400)
        call("runs", {**start, "goalCheck": {**goal, "criterion": "missing"}}, expected=409)
        call("runs", {**start, "goalCheck": {**goal, "profile": "other"}}, expected=409)
        call("runs", {**start, "workflow": "other@v1"}, expected=409)
        call("runs", {**start, "bundleDigest": "0" * 64}, expected=409)
        call("runs", {**start, "inputs": {"unconfirmed": "input"}}, expected=409)
        run = call("runs", start)
        with closing(Store(root)) as s:
            self.assertEqual([None, None], [r["result"] for r in s.todo("work")["criterion_evidence"]])
        self.server.apps.child.stdin.close()
        self.server.apps.child.wait(8)
        self.assertEqual(run["id"], call("runs", start)["id"])
        call("runs/" + run["id"] + "/decide", {"node": "confirm", "attempt": 1, "decision": "approve"})

        def succeeded_receipts():
            with closing(Store(root)) as s:
                return s.rows("SELECT id FROM inbox WHERE todo_id='work' AND kind='workflow.receipt'"
                              " AND json_extract(payload,'$.status')='succeeded'")

        received = wait_for(succeeded_receipts)
        self.assertEqual(1, len(received))
        stale = call("runs", {**start, "key": "goal-stale-receipt"})
        self.assertEqual(run["id"], call("runs", start)["id"])
        self.assertEqual(received, succeeded_receipts())
        with closing(Store(root)) as s, closing(Store(other)) as unrelated:
            t = s.todo("work")
            self.assertEqual(["passed", None], [r["result"] for r in t["criterion_evidence"]])
            self.assertEqual(received[0]["id"], t["criterion_evidence"][0]["ref"])
            self.assertEqual("running", t["goal_state"])
            self.assertTrue(any(r["id"] == received[0]["id"] for r in s.pending_events()))
            self.assertFalse(unrelated.row("SELECT 1 FROM inbox WHERE kind='workflow.receipt'"))
            s.change_todo("work", s.todo("work")["revision"], acceptance=["New check"])
        call("runs", {**start, "key": "stale-revision"}, expected=409)
        call("runs/" + stale["id"] + "/decide", {"node": "confirm", "attempt": 1, "decision": "approve"})
        wait_for(lambda: call("runs/" + stale["id"])["status"] == "succeeded")
        with closing(Store(root)) as s:
            self.assertEqual([None], [r["result"] for r in s.todo("work")["criterion_evidence"]])
            self.assertEqual(received, succeeded_receipts())

    def test_task_decision_memory_matches_brief_without_leaking_bodies(self):
        root = self.create("main")
        self.create("other")
        with closing(Store(root)) as s:
            s.note("one-owner", "preference", "global", "Prefer one owner", "operator example")
            s.note("limit", "preference", "work", "Stop after tests", "task boundary example")
            s.note("unrelated", "lesson", "different-task", "Not this task", "other task")
            s.note("retired", "lesson", "work", "Outdated", "old example")
            s.retire_note("retired")
        endpoint = "goals/main/todos/work"
        self.assertEqual(self.request(endpoint)[0], 401)
        self.login()
        status, result, _ = self.request(endpoint)
        self.assertEqual(status, 200)
        memory = result["decisionMemory"]
        self.assertEqual(memory["authority"], "none")
        with closing(Store(root)) as s:
            brief_notes = web_api.inspect_todo(s, "work", include_learning=True)["learning"]["notes"]
        self.assertEqual(
            [n["id"] for n in memory["notes"]],
            [n["id"] for n in brief_notes],
        )
        self.assertEqual({n["id"] for n in memory["notes"]}, {"one-owner", "limit"})
        self.assertTrue(all("body" not in n for n in memory["notes"]))
        self.assertEqual(self.request("goals/other/todos/work")[1]["decisionMemory"]["notes"], [])
        self.assertEqual(self.request("goals/main/memory/limit")[1]["body"], "Stop after tests")

    def test_local_open_only_connects_the_default_browser(self):
        route = "session/open"
        with patch.dict(os.environ, DISPLAY="fixture"), patch("webbrowser.open", return_value=True) as browser:
            self.assertEqual(self.request(route, {}, origin="https://other.test")[0], 403)
            self.server.public_origin = "https://example.test"
            self.assertEqual(self.request(route, {}, host="example.test", origin="https://example.test")[0], 403)
            self.assertEqual(self.request(route, {"url":"https://other.test"})[0], 400)
            browser.assert_not_called()
            self.server.login_after = time.monotonic() + 10
            for _ in range(2):
                self.assertEqual(self.request(route, {}), (202, {"opened":True}, None))
            self.assertEqual(browser.call_count, 1)
            self.assertTrue(browser.call_args.args[0] == f"http://127.0.0.1:{self.port}/#cap={self.server.capability}")
            self.assertEqual(self.request("goals")[0], 401)
            self.assertEqual(self.request("session", {"capability":self.server.capability})[0], 200)

    def test_unavailable_desktop_does_not_open_a_session(self):
        with patch.dict(os.environ, DISPLAY="fixture"), patch("webbrowser.open", return_value=False):
            status, _, cookie = self.request("session/open", {})
            self.assertEqual(status, 503)
            self.assertIsNone(cookie)
            self.assertEqual(self.request("goals")[0], 401)

    def test_desktop_login_requires_local_confirmation_and_issues_the_service_cookie(self):
        route, body = "session/local", {"code": "012345"}
        self.server.session_key = b"k"*32
        with patch("chief_time.web_session.desktop_code", create=True, return_value="012345") as prompt:
            self.assertEqual(self.request(route, body, origin="https://other.test")[0], 403)
            self.server.public_origin = "https://example.test"
            self.assertEqual(self.request(route, body, host="example.test", origin="https://example.test")[0], 403)
            self.assertEqual(self.request(route, {"code": "invalid"})[0], 400)
            with self.server.login_lock:
                self.assertEqual(self.request(route, body)[0], 409)
            prompt.assert_not_called()
            status, _, cookie = self.request(route, body)
            self.assertEqual(status, 200)
            self.assertIn("HttpOnly", cookie)
            self.cookie = cookie.split(";", 1)[0]
            self.server.sessions.clear()
            self.assertIn("Max-Age=", cookie)
            self.assertEqual(self.request("goals")[0], 200)
            self.assertEqual(self.request(route, body, auth=False)[0], 409)
            prompt.assert_called_once_with()

    def test_desktop_login_rejects_mismatch_and_cancel(self):
        for entered in ("654321", "", None):
            with patch("chief_time.web_session.desktop_code", create=True, return_value=entered):
                self.server.login_after = 0
                status, _, cookie = self.request("session/local", {"code": "012345"})
                self.assertEqual(status, 503 if entered is None else 403)
                self.assertIsNone(cookie)

    def test_auth_and_origin_guards_leave_catalog_untouched(self):
        self.assertEqual(self.request("goals")[0], 401)
        self.assertEqual(self.request("session", {"capability": "bad"})[0], 401)
        self.login()
        self.assertEqual(self.request("goals", host="example.test")[0], 403)
        self.assertEqual(self.request("goals", {}, origin="http://localhost:9999")[0], 403)
        # A browser can reach the loopback server through an authorized local forward
        # that maps a different port, without weakening the exact Origin match.
        self.assertEqual(self.request("goals", host="127.0.0.1:9999")[0], 200)
        self.assertFalse(self.catalog.exists())
        with self.assertRaises(web_api.StartupError):
            web_api.make_server(self.catalog, host="0.0.0.0")
        for name in ("HC_TERMINAL_ID", "HOOPOE_NATIVE_WORKER"):
            with patch.dict(os.environ, {name: "t-test"}):
                with self.assertRaisesRegex(web_api.StartupError, "an hc terminal or a native Worker"):
                    web_api.make_server(self.catalog, port=0).server_close()

    def test_pipeline_does_not_offer_a_parallel_approval_policy(self):
        self.login()
        route="machines/local/pipeline-approval-policy"
        self.assertEqual(self.request(route)[0],404)
        self.assertEqual(self.request(route,{"mode":"coordinator","expect":"human"})[0],404)

    def test_peer_routes_keep_existing_auth_and_unknown_receipts(self):
        from chief_time import core_bridge
        root = "machines/linux/goals/goal"
        body = {"profile": "pinned", "messageId": "9" * 32, "body": "test message"}
        with patch.object(core_bridge, "run", return_value={"status": 502, "error": "unknown"}) as runner:
            self.assertEqual(self.request("machines")[0], 401)
            self.login()
            self.assertEqual(self.request(root + "/messages", body, origin="https://not-local.test")[0], 403)
            runner.assert_not_called()
            status, payload, _ = self.request(root + "/messages", body)
            self.assertEqual((status, payload["error"]["code"]), (502, "unknown"))
            runner.assert_called_once_with("call", "linux", "message", body={"goal": "goal", **body})
        with patch.object(core_bridge, "run", return_value=[{"key": "linux", "label": "Linux"}]):
            status, payload, _ = self.request("machines")
            self.assertEqual(status, 200)
            self.assertEqual([p["key"] for p in payload], ["local", "linux"])
        # The new peer decision endpoint exists, but must reject unrelated
        # message bodies before contacting the owning Core.
        self.assertEqual(self.request(root + "/decisions", body)[0], 400)
        decision = {"profile": "pinned", "todoId": "todo", "decisionId": "ask",
                    "expectedRevision": 7, "answer": "hold"}
        with patch.object(core_bridge, "run", return_value={"status": 502, "error": "unknown"}) as runner:
            self.assertEqual(self.request(root + "/decisions", decision, origin="https://not-local.test")[0], 403)
            runner.assert_not_called()
            status, payload, _ = self.request(root + "/decisions", decision)
            self.assertEqual((status, payload["error"]["code"]), (502, "unknown"))
            runner.assert_called_once_with("call", "linux", "decision",
                                           body={"goal": "goal", **decision, "expectedRevision": "7"})

    def test_skills_route_uses_the_owning_workspace_and_task_chief(self):
        from chief_time import core_bridge, core_peer

        project = str(self.base / "linked-project")
        root = handoff.create(self.catalog, "first", "Display title", "Task",
                              chief_argv=["/bin/claude"], metadata={"channel": {"repo": project}})
        with closing(Store(root)) as s:
            s.activate({"address": "t-chief", "app": "codex"}, worktree=str(self.base / "chief-cwd"))
        local = "machines/local/goals/first/skills"
        remote = "machines/linux/goals/first/skills"
        self.assertEqual(401, self.request(local)[0])
        self.login()
        self.assertEqual(404, self.request(local, {})[0])
        self.assertEqual(404, self.request("machines/local/goals/missing/skills")[0])
        self.assertEqual(400, self.request(local + "?cwd=/tmp")[0])
        self.assertEqual(400, core_peer.local_call(self.catalog, "skills", {"goal": "first", "cwd": "/tmp"})["status"])
        skills = [{"name": "review", "description": "Review a change"}]
        data = {"skills": skills, "prefix": "$"}
        with patch.object(core_bridge, "run", return_value={"skills": skills}) as runner:
            self.assertEqual(data, self.request(local)[1])
            runner.assert_called_once_with("skill-catalog", "codex", body={
                "cwd": str(self.base / "chief-cwd"), "project": project, "isolatedHome": "",
            }, timeout=5)
        with patch.object(core_bridge, "run", return_value={"status": 200, "data": data}) as runner:
            self.assertEqual(data, self.request(remote)[1])
            runner.assert_called_once_with("call", "linux", "skills", body={"goal": "first"})
        handoff.create(self.catalog, "pi", "Display title", "Pi Task", chief_argv=["/bin/pi"])
        with patch.object(core_bridge, "run", return_value={"skills": []}):
            self.assertEqual({"skills": [], "prefix": "/skill:"}, self.request("machines/local/goals/pi/skills")[1])
        with closing(Store(root)) as s:
            s.db.execute("UPDATE chief SET transfer_id='moved' WHERE slot=1")
        with patch.object(core_bridge, "run") as runner:
            self.assertEqual(409, self.request(local)[0])
            runner.assert_not_called()

    def test_skills_uses_magpie_session_home_without_launching_or_reading_credentials(self):
        from chief_time import core_bridge, core_peer, execution_choices, runtime_catalog
        from chief_time.deployment import atomic_json

        root = self.create()
        node = core_peer.identity(self.catalog, create=True)
        provider = "hoopoe_magpie_" + "a" * 10
        for kind, prefix in (("codex", "$"), ("claude-code", "/")):
            with self.subTest(kind=kind):
                name = "magpie-" + kind
                version = "a" * 16
                ref = name + "@" + version
                record = {"name": name, "kind": kind, "version": version, "ref": ref, "registeredAt": 0,
                          "argv": [sys.executable], "stamp": runtime_catalog._stamp(sys.executable), "machine": node,
                          "source": "magpie", "providerId": provider}
                atomic_json(self.catalog / runtime_catalog.CATALOG_FILE, {ref: record})
                runtime_catalog.pin(root, "chief", ref)
                home = self.catalog / ".magpie-sessions" / provider / kind
                with patch.object(core_bridge, "run", return_value={"skills": []}) as runner, \
                     patch.object(execution_choices, "read_key", side_effect=AssertionError("credential read")), \
                     patch.object(execution_choices, "magpie_models", side_effect=AssertionError("network probe")):
                    self.assertEqual({"status": 200, "data": {"skills": [], "prefix": prefix}},
                                     core_peer.local_call(self.catalog, "skills", {"goal": "first"}))
                    runner.assert_called_once_with("skill-catalog", kind, body={
                        "cwd": str(root / "workspace"), "project": "", "isolatedHome": str(home),
                    }, timeout=5)
                self.assertFalse(home.exists())

    def test_the_user_confirms_discards_and_accepts_a_goal_on_the_web(self):
        from chief_time import acceptance
        root = self.create()
        self.login()
        with closing(Store(root)) as s:
            s.activate({"address": "t-chief", "app": "codex"}, auto=True)
            profile, generation = s.profile()["id"], s.profile()["generation"]
            propose = lambda goal: s.propose_goal("work", s.todo("work")["revision"], generation, goal=goal,
                                                  acceptance=[{"text": "suite", "check": ["make", "test"]}], basis="the user said so")
            route = "machines/local/goals/first/goal"
            act = lambda action, revision, **other: self.request(route, {"profile": profile, "todoId": "work", "action": action,
                                                                         "revision": revision, "seen": "", **other})
            waiting = lambda: self.request("goals")[1][0]["goalsForUser"]
            self.assertEqual(0, waiting())
            propose("second goal")
            todo = self.request("machines/local/goals/first/state")[1]["todos"][0]
            self.assertEqual(("running", 1), (todo["goalState"], waiting()))
            inbox = self.request("goals")[1][0]["inbox"]
            self.assertEqual([("align", "goal-work", "second goal")], [(x["kind"], x["id"], x["title"]) for x in inbox])
            self.assertEqual((2, "second goal", [{"id": "c2", "text": "suite", "check": ["make", "test"]}], "the user said so"),
                             tuple(todo["goalDraft"][k] for k in ("revision", "goal", "criteria", "basis")))
            self.assertEqual(403, self.request(route, {"profile": profile, "todoId": "work", "action": "confirm", "revision": 2, "seen": ""},
                                               origin="https://not-local.test")[0])
            self.assertEqual([409, 400, 409], [act("confirm", 1)[0], act("approve", 2)[0], act("confirm", 2, profile="other")[0]])
            self.assertEqual(1, s.todo("work")["goal_revision"], "none of these changed the Goal")
            self.assertEqual(200, act("discard", 2)[0])
            propose("third goal")
            status, todo, _ = act("confirm", 3)
            self.assertEqual((200, "third goal", None, 0), (status, todo["goal"], todo["goalDraft"], waiting()))
            shown = lambda: self.request("machines/local/goals/first/state")[1]["todos"][0]
            self.assertIsNone(shown()["evidenceSeen"], "nothing is proven yet")
            self.assertEqual([400, 409], [act("accept", s.todo("work")["revision"], seen=seen)[0] for seen in ("", "guessed")])
            t = s.todo("work")
            with s.tx():
                acceptance.by_person(s, t, t["criterion_evidence"], {"by": "user"})
            self.assertEqual((1, "acceptance"), (waiting(), shown()["goalState"]), "a proven Goal waits for the user")
            with patch("chief_time.pipeline.guard_completion", side_effect=Conflict("delivery is open")):
                self.assertEqual((0, "running", None), (waiting(), shown()["goalState"], shown()["evidenceSeen"]),
                                 "a proven Goal whose Pipeline is not through is not offered for acceptance")
            seen = shown()["evidenceSeen"]
            with s.tx():
                acceptance.by_person(s, t, t["criterion_evidence"], {"by": "user", "reason": "later"}, waive=True)
            self.assertEqual(409, act("accept", s.todo("work")["revision"], seen=seen)[0], "the evidence changed after the user read it")
            other = handoff.create(self.catalog, "other", "Chief Time", "other")
            with closing(Store(other)) as o:
                o.activate({"address": "t-foreign", "app": "codex"}, auto=True)
            with patch.dict(os.environ, {"HC_TERMINAL_ID": "t-foreign"}):
                self.assertEqual(409, act("accept", s.todo("work")["revision"], seen=shown()["evidenceSeen"])[0], "an Agent of another Thread")
            status, todo, _ = act("accept", s.todo("work")["revision"], seen=shown()["evidenceSeen"])
            self.assertEqual((200, "completed", "complete", 0), (status, todo["status"], todo["goalState"], waiting()))

    def test_versioned_template_routes_use_owning_core_and_existing_auth(self):
        route="machines/local/pipeline-templates"
        definition={"name":"Fixture","stages":[{"id":"check","title":"Check","acceptance":"Pin proof"}]}
        draft={"action":"draft","slug":"fixture","expect":0,"definition":definition}
        self.assertEqual(self.request(route)[0],401)
        self.login()
        self.assertEqual(self.request(route,draft,origin="https://not-local.test")[0],403)
        self.assertEqual(self.request(route,draft)[0],200)
        self.assertEqual(self.request(route,{"action":"publish","slug":"fixture","expect":1})[0],200)
        status, data, _ = self.request(route)
        self.assertEqual(status,200)
        self.assertEqual(data["templates"][0]["versions"][0]["id"],"workspace-fixture@1")
        bot_route="machines/local/bot-templates"
        self.assertEqual(self.request(bot_route,{**draft,"definition":{"name":"Fixture","job":"Only inspect fixture."}})[0],200)
        self.assertEqual(self.request(bot_route,{"action":"publish","slug":"fixture","expect":1})[0],200)
        self.assertEqual(self.request(bot_route)[1]["templates"][0]["versions"][0]["id"],"workspace-bot-fixture@1")

    def test_push_routes_use_existing_auth_and_server_event_source(self):
        from unittest.mock import Mock
        service = Mock()
        service.enabled = True
        service.call.return_value = {"enabled": True, "subscriptionIds": []}
        service.subscribe.return_value = {"enabled": True}
        self.server.push = service
        self.assertEqual(self.request("push/status")[0], 401)
        service.call.assert_not_called()
        self.login()
        self.assertEqual(self.request("push/status")[0], 200)
        self.assertEqual(self.request("push/subscribe", {"subscription": {}}, origin="https://example.test")[0], 403)
        self.assertEqual(self.request("push/subscribe", {"subscription": {}, "snapshot": {}})[0], 400)
        self.assertEqual(self.request("push/subscribe", {"subscription": {"endpoint": "fixture"}})[0], 200)
        service.subscribe.assert_called_once_with({"endpoint": "fixture"})
        self.assertEqual(self.request("push/sync", {})[0], 404)
        self.assertEqual(self.request("push/unsubscribe", {"endpoint": "fixture"})[0], 200)
        service.call.assert_called_with("unsubscribe", {"endpoint": "fixture"})
        self.assertEqual(self.request("push/test", {"endpoint": "fixture"})[0], 200)

    def test_push_external_https_origin_explicitly_configured(self):
        self.server.public_origin = "https://hoopoe.example.test"
        status, _, cookie = self.request("session", {"capability": self.server.capability},
                                        host="hoopoe.example.test", origin="https://hoopoe.example.test")
        self.assertEqual(status, 200)
        self.assertIn("; Secure", cookie)
        self.cookie = cookie.split(";", 1)[0]
        self.assertEqual(self.request("goals", host="hoopoe.example.test")[0], 200)
        self.assertEqual(self.request("goals", host="other.example.test")[0], 403)
        self.assertEqual(self.request("goals", {}, host="hoopoe.example.test", origin="http://hoopoe.example.test")[0], 403)
        self.assertEqual(self.request("goals", host="127.0.0.1:9999")[0], 200)

    def test_sign_in_outlives_the_browser_and_is_extended_by_use(self):
        self.server.session_key = b"k" * 32
        status, _, cookie = self.request("session", {"capability": self.server.capability})
        self.assertIn("; Max-Age=2592000", cookie)
        self.cookie = cookie.split(";", 1)[0]
        self.assertEqual((self.request("goals")[0], self.request("goals")[2]), (200, None))
        now, day = time.time(), 86400
        with patch("chief_time.web_session.time.time", lambda: now + 29 * day):
            status, _, renewed = self.request("goals")
            self.assertEqual(status, 200)
            self.assertIn("; Max-Age=2592000", renewed)
        with patch("chief_time.web_session.time.time", lambda: now + 31 * day):
            status, _, cookie = self.request("goals")
            self.assertEqual((status, cookie), (401, None))
            self.cookie = renewed.split(";", 1)[0]
            self.assertEqual(self.request("goals")[0], 200)

    def test_inbox_names_the_action_each_wait_takes(self):
        ask = lambda ident, kind: {"id": ident, "kind": kind, "question": ident, "created": 7}
        kinds = lambda **m: [x["kind"] for x in web_api.inbox(None, m, "ok", [], [])]
        self.assertEqual(["answer", "decide", "accept"],
                         [x["kind"] for x in web_api.inbox(None, {}, "ok", [], [ask("a", "product"), ask("b", "merge"), ask("c", "accept")])])
        self.assertEqual(["fix"], kinds(chiefStart={"prompt": "directory_trust"}))
        self.assertEqual([["fix"], ["resume"], []], [[x["kind"] for x in web_api.inbox(None, {}, health, [], [])]
                         for health in ("chief approval pending", "chief runtime rate limited", "running")])

    def test_push_snapshot_uses_open_decisions_and_accepted_todos(self):
        root = self.create()
        self.assertEqual(web_api.push_snapshot(self.catalog), {"complete": True, "events": []})
        # Exercise the projection against committed, real schema rows.
        with closing(Store(root)) as s:
            s.db.execute("UPDATE todos SET decision='private question',decision_id='ask-1' WHERE id='work'")
        self.assertEqual(web_api.push_snapshot(self.catalog), {
            "complete": True, "events": [{"id": "ask-1", "thread": "first", "kind": "decision"}]})
        with closing(Store(root)) as s:
            s.db.execute("UPDATE todos SET status='completed',decision=NULL,decision_id=NULL WHERE id='work'")
        self.assertEqual(web_api.push_snapshot(self.catalog), {
            "complete": True, "events": [{"id": "work", "thread": "first", "kind": "completed"}]})

    def test_global_herdr_viewer_is_authenticated_read_only_and_unmanaged(self):
        with patch.object(web_api, "herdr_read", return_value={"agents": [{"address": "remote/t1", "managed": False}]}) as reader:
            self.assertEqual(self.request("herdr/agents")[0], 401)
            reader.assert_not_called()
            self.login()
            status, data, _ = self.request("herdr/agents")
            self.assertEqual(status, 200)
            self.assertFalse(data["agents"][0]["managed"])
            reader.assert_called_once_with("list")
            self.assertEqual(self.request("herdr/agents", {})[0], 404)
            self.assertEqual(self.request("herdr/agents?x=1")[0], 404)
            self.assertEqual(self.request("herdr/agents/remote%2Ft1")[0], 200)
            reader.assert_called_with("inspect", "remote/t1", "--limit", "80")
            self.assertEqual(self.request("herdr/agents/t1/history?direction=older&limit=20")[0], 200)
            reader.assert_called_with("history", "t1", "--direction=older", "--limit=20")
            self.assertEqual(self.request("herdr/agents/t1/search?query=needle")[0], 200)
            reader.assert_called_with("search", "t1", "--direction=older", "--limit=200", "--query=needle")
            self.assertEqual(self.request("herdr/agents/t1/status")[0], 200)
            reader.assert_called_with("status", "t1")
            self.assertEqual(self.request("herdr/agents/t1/picture?session=s&event_id=x&sha256=" + "a"*64)[0], 200)
            self.assertEqual(self.request("herdr/agents/t1/picture?session=s&event_id=x&sha256=bad")[0], 400)
            self.assertEqual(self.request("herdr/agents/t1/approve")[0], 404)
            self.assertEqual(self.request("herdr/agents/t1/history?limit=0")[0], 400)
            self.assertEqual(self.request("herdr/agents/t1/history?query=unexpected")[0], 400)
            self.assertEqual(self.request("herdr/agents/%2Ftmp%2Fsecret")[0], 404)
            self.assertFalse(self.catalog.exists())

    def test_blank_thread_has_no_todo_and_reports_the_real_chief_start(self):
        self.login()
        def blocked(*a):
            raise Conflict("Chief must be a local native runtime")
        for bad in ({"project": " ", "title": ""}, {"project": "x", "title": "t", "goal": "g"}):
            self.assertEqual(self.request("goals", bad)[0], 400)
        self.assertFalse(self.catalog.exists())
        with patch.object(handoff, "start", blocked):
            status, created, _ = self.request("goals", {"project": "Rook", "title": ""})
        self.assertEqual((201, "blocked", "Rook"), (status, created["start"]["state"], created["project"]))
        threads = self.request("goals")[1]
        self.assertEqual([created["thread"]], [t["thread"] for t in threads])
        self.assertEqual({"active": 0, "pending": 0, "asks": 0, "threadAsks": 0, "retiring": 0}, threads[0]["counts"])
        with closing(web_api.open_store(self.catalog / created["thread"])) as s:
            self.assertEqual((0, None), (s.row("SELECT COUNT(*) n FROM todos")["n"], s.profile()["binding"]))
        with patch.object(handoff, "start", blocked):
            self.assertEqual("blocked", self.request("goals/%s/chief" % created["thread"], {})[1]["state"])

    def test_web_started_chief_gets_the_same_herdr_labels_as_a_handoff(self):
        self.login()
        calls = []

        class Recorder:
            def call(self, *args, **kw):
                calls.append(args)
                return {}
        with patch.object(handoff, "start", lambda *a: {"state": "waiting_for_native_readiness", "address": "t8"}), \
                patch.object(web_api, "HC", Recorder):
            created = self.request("goals", {"project": "Rook", "title": ""})[1]
        name = "chief-" + created["thread"]
        self.assertEqual({"state": "labelled", "space": name, "tab": name, "keep": True}, created["start"]["herdr"])
        self.assertEqual([("read", "t8", "--json"), ("keep", "t8", "--json"),
                          ("label", "t8", "--json", "herdr.space=" + name, "herdr.tab=" + name)], calls[:3])
        # An unfinished start keeps a Driver alive to recheck the same terminal.
        self.assertEqual(("run", "driver"), (calls[3][0], calls[3][-1]))

    def test_pending_counts_distinct_agents_and_drop_only_when_all_their_asks_resolve(self):
        self.login()
        root = self.create("main")
        with closing(Store(root)) as s:
            g = s.activate({"address": "t-chief", "app": "codex"}, auto=True)["generation"]
            s.create_todo("review", "review", "browser proof", [], auto=True)
            for todo, address in (("work", "t-a"), ("review", "t-b")):
                s.bind(todo, {"address": address, "app": "claude-code"})
            s.ask("work", 1, g, "Approve implementation?", "Recommend approve", ["批准实施", "要求修改"])
            s.ask("work", 2, g, "Keep the session after delivery?", "Recommend normal exit")
            s.ask("review", 1, g, "Accept the browser review?", "Recommend accept")
        def counts():
            state = self.request("goals/main/state")[1]
            listed = self.request("goals")[1][0]["counts"]
            self.assertEqual(listed, state["thread"]["counts"])
            return state, (listed["active"], listed["pending"], listed["asks"])
        state, seen = counts()
        self.assertEqual((2, 2, 3), seen)
        asks = state["thread"]["asks"]
        self.assertEqual(["批准实施", "要求修改"], asks[0]["options"])
        self.assertEqual(1, len({a["agentId"] for a in asks if a["todoId"] == "work"}))
        def answer(ask):
            current = {a["id"]: a for a in self.request("goals/main/state")[1]["thread"]["asks"]}[ask["id"]]
            body = {"todoId": ask["todoId"], "decisionId": ask["id"], "expectedRevision": current["revision"], "answer": "ok"}
            self.assertEqual(200, self.request("goals/main/decisions", body)[0])
            self.assertEqual(200, self.request("goals/main/decisions", body)[0])
            self.assertEqual(409, self.request("goals/main/decisions", {**body, "answer": "different"})[0])
        answer(asks[0])
        self.assertEqual((2, 2, 2), counts()[1])
        answer(asks[1])
        self.assertEqual((2, 1, 1), counts()[1])
        answer(asks[2])
        state, seen = counts()
        self.assertEqual((2, 0, 0), seen)
        answers = [m for m in state["messages"] if m["id"].startswith("outbox:answer:")]
        self.assertEqual(3, len(answers))
        agent = state["thread"]["agents"][0]["id"]
        events = self.request("goals/main/agents/" + agent)[1]["events"]
        self.assertTrue(any(e["id"].startswith("outbox:answer:") for e in events))

    def test_an_older_profile_is_listed_as_unavailable_and_refused(self):
        self.login()
        root = self.create("old")
        with closing(sqlite3.connect(root / "chief.db")) as db:
            db.execute("PRAGMA user_version=11")
        self.assertEqual(503, self.request("goals/old/state")[0])
        self.assertEqual([{"thread": "old", "unavailable": True}], self.request("goals")[1])
        with self.assertRaisesRegex(Conflict, "schema 11 and is not migrated"):
            Store(root)

    def test_artifact_is_readable_only_while_its_bytes_match(self):
        self.login()
        plan = self.base / "plan.md"
        plan.write_text("# plan")
        self.create("main")
        self.assertEqual(400, self.request("goals/main/artifacts", {"path": "relative.md", "url": "", "title": ""})[0])
        first = self.request("goals/main/artifacts", {"path": str(plan), "url": "", "title": "方案"})[1]
        again = self.request("goals/main/artifacts", {"path": str(plan), "url": "", "title": "方案"})[1]
        self.assertEqual((first["id"], first["versionId"]), (again["id"], again["versionId"]))
        state = self.request("goals/main/state")[1]
        self.assertEqual([["web"]], [a["requests"] for a in state["thread"]["artifacts"]])
        self.assertEqual(first["id"], state["thread"]["artifacts"][0]["id"])
        self.assertEqual((True, "# plan"), tuple(self.request("goals/main/artifacts/0")[1][k] for k in ("current", "content")))
        self.assertEqual((True, "# plan"), tuple(self.request("goals/main/artifacts/index:0")[1][k] for k in ("current", "content")))
        self.assertEqual((True, "# plan"), tuple(self.request("goals/main/artifacts/" + first["id"])[1][k]
                                                   for k in ("current", "content")))
        # SQLite owns the artifact; losing the handoff cache does not lose the read.
        (self.catalog / "main" / "thread.json").unlink()
        self.assertEqual(first["id"], self.request("goals/main/state")[1]["thread"]["artifacts"][0]["id"])
        self.assertEqual((True, "# plan"), tuple(self.request("goals/main/artifacts/" + first["id"])[1][k]
                                                   for k in ("current", "content")))
        self.assertEqual(404, self.request("goals/main/artifacts/index:9")[0])
        self.assertEqual(404, self.request("goals/main/artifacts/not-an-artifact")[0])
        plan.write_text("# changed")
        self.assertEqual((False, None), tuple(self.request("goals/main/artifacts/0")[1][k] for k in ("current", "content")))

    def test_thread_only_citation_reads_beside_sqlite_artifacts(self):
        self.login()
        root = self.create("main")
        plan = self.base / "plan.md"
        plan.write_text("# sqlite plan")
        with closing(Store(root)) as s:
            s.create_todo("second", "second goal", "ok", [], auto=True)
            s.pin_artifact("work", path=str(plan), title="SQLite 方案", created_by="user", pinned_by="user")
        extra = self.base / "thread.md"
        extra.write_text("# thread evidence")
        posted = self.request("goals/main/artifacts", {"path": str(extra), "url": "", "title": "Thread 级证据"})[1]
        self.assertEqual("Thread 级证据", posted["title"])
        arts = self.request("goals/main/state")[1]["thread"]["artifacts"]
        thread = next(a for a in arts if a["title"] == "Thread 级证据")
        self.assertNotIn("id", thread)
        self.assertTrue(thread["threadRef"].startswith("thread:"))
        self.assertEqual(1, sum("id" in a for a in arts))
        read = self.request("goals/main/artifacts/" + thread["threadRef"])[1]
        self.assertEqual((str(extra.resolve()), "# thread evidence", True),
                         (read["path"], read["content"], read["current"]))
        stable = next(a for a in arts if a.get("id"))
        self.assertEqual("# sqlite plan", self.request("goals/main/artifacts/" + stable["id"])[1]["content"])
        self.assertEqual("# sqlite plan", self.request("goals/main/artifacts/index:0")[1]["content"])

    def test_answered_ask_keeps_its_report_version_in_history(self):
        self.login()
        root = self.create("main")
        report = self.base / "report.md"
        report.write_text("# v1")
        with closing(Store(root)) as s:
            g = s.activate({"address": "t-chief", "app": "codex"}, auto=True)["generation"]
            pinned = s.pin_artifact("work", path=str(report), title="报告", created_by="user", pinned_by="user")
            ask = s.ask("work", s.todo("work")["revision"], g, "Approve?", "basis", ["yes"],
                        report_ref=pinned["id"])
        self.assertEqual(200, self.request("goals/main/decisions", {
            "todoId": "work", "decisionId": ask["decision_id"], "expectedRevision": ask["revision"],
            "answer": "yes"})[0])
        thread = self.request("goals/main/state")[1]["thread"]
        self.assertEqual([], thread["asks"])
        hist = next(a for a in thread["historyAsks"] if a["id"] == ask["decision_id"])
        self.assertEqual(("answered", pinned["id"], pinned["versionId"]),
                         (hist["state"], hist["reportRef"], hist["reportVersionId"]))
        self.assertEqual("# v1", self.request(
            "goals/main/artifacts/%s?version=%s" % (pinned["id"], pinned["versionId"]))[1]["content"])

    def test_a_review_verifies_only_its_own_todo_version(self):
        self.login()
        root = self.create("main")
        plan = self.base / "plan.md"
        plan.write_text("# v1")
        with closing(Store(root)) as s:
            s.create_todo("other", "other goal", "ok", ["send"], auto=True)
            g = s.activate({"address": "t-chief", "app": "codex"}, auto=True)["generation"]
            s.bind("work", {"address": "t-a", "app": "claude-code"})
            a = s.row("SELECT worker_id FROM workers WHERE address='t-a'")["worker_id"]
            first = s.pin_artifact("work", path=str(plan), title="报告", created_by="user", pinned_by="user")
            s.db.execute("INSERT INTO delivery_reviews(id,todo_id,target,head_sha,target_branch,base_sha,contract,"
                         "reviewer,state,created,updated) VALUES('r-work','work','{}',?,'main',?,'v',?,'passed',1000,1000)",
                         ("a" * 40, "b" * 40, a))
            s.pin_artifact("work", path=str(plan), title="报告", created_by="chief", pinned_by="chief",
                           source_kind="review_report", source_id="r-work", link_kind="review", generation=g)
            plan.write_text("# v2")
            second = s.pin_artifact("work", path=str(plan), title="报告", created_by="user", pinned_by="user")
            # A historical cross-Todo link stays readable but never turns the version green.
            s.db.execute("INSERT INTO delivery_reviews(id,todo_id,target,head_sha,target_branch,base_sha,contract,"
                         "reviewer,state,created,updated) VALUES('r-other','other','{}',?,'main',?,'v',?,'passed',1000,1000)",
                         ("c" * 40, "d" * 40, a))
            s.db.execute("INSERT INTO artifact_links(artifact_id,version_id,link_kind,link_id,created)"
                         " VALUES(?,?,'review','r-other',1000)", (first["id"], second["versionId"]))
            plan.write_text("# v1")  # v1 bytes are back, so the verified old version stays readable
        state = self.request("goals/main/state")[1]["thread"]
        read = self.request("goals/main/artifacts/%s?version=%s" % (first["id"], first["versionId"]))[1]
        self.assertEqual(("verified", "# v1"), (read["state"], read["content"]))
        new = self.request("goals/main/artifacts/%s?version=%s" % (first["id"], second["versionId"]))[1]
        self.assertEqual("pending", new["state"])
        self.assertNotEqual(read["versionId"], new["versionId"])

    def test_state_exposes_real_phases_work_items_and_management_facts(self):
        self.login()
        root = self.create("main")
        with closing(Store(root)) as s:
            g = s.activate({"address": "t-chief", "app": "codex"}, auto=True)["generation"]
            s.bind("work", {"address": "t-a", "app": "claude-code"})
            s.bind("work", {"address": "t-b", "app": "claude-code"})
            a = s.row("SELECT worker_id FROM workers WHERE address='t-a'")["worker_id"]
            b = s.row("SELECT worker_id FROM workers WHERE address='t-b'")["worker_id"]
            s.upsert_phase("work", "delivery", "交付", 0, "active", "验收通过", ["phase evidence"], generation=g)
            s.upsert_work_item("work", a, "one", "A one", 0, "active", "next A", generation=g)
            s.upsert_work_item("work", b, "one", "B one", 0, "active", "next B", generation=g)
            s.db.execute("INSERT INTO actions(id,todo_id,worker_id,generation,revision,kind,target,state,sender,intent,created,updated)"
                         " VALUES('only-a','work',?,?,1,'send',?,'confirmed','chief',?,1,1)",
                         (a, g, encode({"address": "t-a"}), encode({"message": "evidence for A only"})))
            report = root / "report.md"
            report.write_text("# report v1")
            pinned = s.pin_artifact("work", path=str(report), title="复核报告",
                                    created_by="user", pinned_by="user")
            fact = s.record_management_fact("work", "review:a:passed", "milestone", "A 完成",
                                            "真实复核通过", "记录", "已发送", "worker", a, agent_id=a,
                                            next_step="B 继续",
                                            refs=[{"kind": "worker", "id": a},
                                                  {"kind": "artifact", "id": pinned["id"]}],
                                            generation=g)
            s.ask("work", s.todo("work")["revision"], g, "Approve report?", "Impact", ["yes"],
                  report_ref=pinned["id"])
        state = self.request("goals/main/state")[1]
        self.assertEqual([("交付", "active")],
                         [(x["title"], x["status"]) for x in state["thread"]["phases"]])
        self.assertEqual("recorded", state["thread"]["planState"])
        agents = {x["id"]: x for x in state["thread"]["agents"]}
        self.assertEqual("A one", agents[a]["currentWorkItem"]["title"])
        self.assertEqual("next A", agents[a]["nextStep"])
        self.assertEqual([("A one", "active")], [(x["title"], x["status"]) for x in agents[a]["checklist"]])
        self.assertEqual("B one", agents[b]["currentWorkItem"]["title"])
        self.assertEqual("only-a", agents[a]["lastReceipt"]["id"])
        self.assertIsNone(agents[b]["lastReceipt"])
        self.assertEqual([fact["id"]], [x["id"] for x in state["thread"]["managementFacts"]])
        self.assertEqual([{"kind": "worker", "id": a, "label": a, "versionId": None},
                          {"kind": "artifact", "id": pinned["id"], "label": pinned["id"],
                           "versionId": pinned["versionId"]}],
                         state["thread"]["managementFacts"][0]["refs"])
        ask = next(x for x in state["thread"]["asks"] if x["question"] == "Approve report?")
        self.assertEqual((pinned["id"], pinned["versionId"]), (ask["reportRef"], ask["reportVersionId"]))
        read = self.request("goals/main/artifacts/%s?version=%s" % (pinned["id"], pinned["versionId"]))[1]
        self.assertEqual("# report v1", read["content"])
        detail = self.request("goals/main/agents/" + a)[1]
        self.assertEqual("A one", detail["agent"]["currentWorkItem"]["title"])
        self.login()
        for name in ("first", "other"):
            self.create(name)
        root = self.catalog / "first"
        with closing(Store(root)) as s:
            generation = s.activate({"address": "t-fixture", "app": "pi"}, auto=True)["generation"]
            t = s.ask("work", 1, generation, "Which format?", "Recommend JSON")
        route = "goals/first/messages"
        message = {"recipient": "@chief", "body": "unique", "messageId": "0" * 32}
        for _ in range(2):
            self.assertEqual(self.request(route, message)[0], 200)
        self.assertEqual(self.request(route, {**message, "body": "different"})[0], 409)
        self.assertEqual(self.request(route, {**message, "recipient": "t-worker"})[0], 400)
        rows = self.request("goals/first/state")[1]["messages"]
        self.assertEqual([r["body"] for r in rows if r["kind"] == "human_input"], ["unique"])
        self.assertEqual(self.request("goals/other/state")[1]["messages"], [])
        decision = {"todoId": "work", "decisionId": t["decision_id"], "expectedRevision": t["revision"], "answer": "JSON"}
        self.assertEqual(self.request("goals/other/decisions", decision)[0], 409)
        self.assertEqual(self.request("goals/first/decisions", {**decision, "expectedRevision": 1})[0], 409)
        self.assertEqual(self.request("goals/first/decisions", decision)[0], 200)
        self.assertEqual(self.request("goals/first/decisions", decision)[0], 200)
        self.assertEqual(self.request("goals/first/decisions", {**decision, "answer": "csv"})[0], 409)
        with closing(web_api.open_store(root)) as s:
            self.assertEqual(s.todo("work")["decision_answer"]["answer"], "JSON")
            self.assertEqual(s.row("SELECT count(*) n FROM inbox WHERE kind='decision.answered'")["n"], 1)
        with closing(web_api.open_store(root, write=True)) as s:
            s.db.execute("UPDATE chief SET transfer_id='export' WHERE slot=1")
        self.assertTrue(self.request("goals/first/state")[1]["profile"]["frozen"])
        self.assertEqual(self.request(route, {**message, "messageId": "1" * 32})[0], 409)

    def test_unknown_incompatible_and_linked_paths_never_create_or_migrate(self):
        self.login()
        self.assertEqual(self.request("goals/missing/state")[0], 404)
        self.assertFalse(self.catalog.exists())
        root = self.create()
        (self.catalog / "linked").symlink_to(root, target_is_directory=True)
        self.assertEqual(self.request("goals/linked/state")[0], 403)
        self.assertEqual(self.request("goals/%2e%2e/state")[0], 400)
        with closing(sqlite3.connect(root / "chief.db")) as db:
            db.execute("PRAGMA user_version=1")
        self.assertEqual(self.request("goals/first/state")[0], 503)
        self.assertEqual(self.request("goals")[1][0], {"thread": "first", "unavailable": True})
        with closing(sqlite3.connect(root / "chief.db")) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_finished_worker_leaves_active_count_and_keeps_binding_and_receipt(self):
        self.login()
        root = self.create()
        b = {"address": "t-done", "app": "claude-code", "core": "c-done",
             "created_ms": 1, "pid": 2, "foreground_pid": 2, "session": None}
        with closing(Store(root)) as s:
            s.bind("work", b)
            worker = s.row("SELECT worker_id FROM workers WHERE address='t-done'")["worker_id"]
            s.observe("work", "t-done", {"status": "finished", "exit_code": 0})
            s.db.execute("INSERT INTO actions(id,todo_id,worker_id,generation,revision,kind,target,state,sender,intent,receipt,created,updated)"
                         " VALUES('a1','work',?,1,1,'send',?,'confirmed','chief',?,?,1,1)",
                         (worker, encode(b), encode({"message": "deliver"}), encode({"state": "delivered"})))
        state = self.request("goals/first/state")[1]["thread"]
        listed = self.request("goals")[1][0]["counts"]
        self.assertEqual(0, state["counts"]["active"])
        self.assertEqual(state["counts"], listed)
        agent = next(a for a in state["agents"] if a["id"] == worker)
        self.assertEqual(("finished", "ended"), (agent["nativeStatus"], agent["group"]))
        self.assertEqual("a1", agent["lastReceipt"]["id"])

    def test_finished_worker_with_an_open_ask_is_ended_and_keeps_the_ask(self):
        self.login()
        root = self.create()
        b = {"address": "t-done", "app": "claude-code", "core": "c-done",
             "created_ms": 1, "pid": 2, "foreground_pid": 2, "session": None}
        with closing(Store(root)) as s:
            g = s.activate({"address": "t-chief", "app": "codex"}, auto=True)["generation"]
            s.bind("work", b)
            worker = s.row("SELECT worker_id FROM workers WHERE address='t-done'")["worker_id"]
            s.ask("work", 1, g, "Approve the delivery?", "Recommend approve", agent_id=worker)
            decision_id = s.row("SELECT id FROM decisions WHERE todo_id='work' AND state='open'")["id"]
            s.observe("work", "t-done", {"status": "finished", "exit_code": 0})
        state = self.request("goals/first/state")[1]["thread"]
        self.assertEqual(0, state["counts"]["active"])
        self.assertEqual(1, state["counts"]["asks"])
        agent = next(a for a in state["agents"] if a["id"] == worker)
        self.assertEqual(("finished", "ended"), (agent["nativeStatus"], agent["group"]))
        self.assertEqual([decision_id], agent["asks"])
        ask = next(a for a in state["asks"] if a["id"] == decision_id)
        self.assertEqual(worker, ask["agentId"])
        # The ended Agent's pending decision remains answerable.
        body = {"todoId": "work", "decisionId": decision_id,
                "expectedRevision": ask["revision"], "answer": "approved"}
        self.assertEqual(200, self.request("goals/first/decisions", body)[0])

    def test_completed_todo_with_a_prepared_retire_action_stays_retiring_until_the_exit_receipt(self):
        self.login()
        root = self.create()
        b = {"address": "t-pi", "app": "pi", "core": "c-pi",
             "created_ms": 1, "pid": 2, "foreground_pid": 2, "session": None}
        with closing(Store(root)) as s:
            s.bind("work", b)
            worker = s.row("SELECT worker_id FROM workers WHERE address='t-pi'")["worker_id"]
            s.observe("work", "t-pi", {"status": "idle"})
            s.db.execute("INSERT INTO actions(id,todo_id,worker_id,generation,revision,kind,target,state,sender,intent,receipt,created,updated)"
                         " VALUES('retire-1','work',?,1,1,'retire',?,'prepared','chief',?,NULL,1,1)",
                         (worker, encode(b), encode({"message": "retire the worker"})))
        state = self.request("goals/first/state")[1]["thread"]
        agent = next(a for a in state["agents"] if a["id"] == worker)
        # A live Pi with a prepared retire action is visibly retiring, and still active work.
        self.assertEqual(("retiring", 1), (agent["group"], state["counts"]["retiring"]))
        with closing(Store(root)) as s:
            with s.tx():
                s.db.execute("UPDATE todos SET status='completed' WHERE id='work'")
        state = self.request("goals/first/state")[1]["thread"]
        agent = next(a for a in state["agents"] if a["id"] == worker)
        # Closing the Todo does not end an online Pi with a prepared retire action; it stays retiring.
        self.assertEqual(("retiring", 1, 0), (agent["group"], state["counts"]["retiring"], state["counts"]["active"]))
        with closing(Store(root)) as s:
            with s.tx():
                s.db.execute("UPDATE actions SET state='confirmed' WHERE id='retire-1'")
        state = self.request("goals/first/state")[1]["thread"]
        agent = next(a for a in state["agents"] if a["id"] == worker)
        # The actual exit receipt ends it and leaves the active count.
        self.assertEqual(("ended", 0, 0), (agent["group"], state["counts"]["retiring"], state["counts"]["active"]))
        # The counterexample: native finished still leaves active/pending, keeps the Ask, history and unknown receipt.
        with closing(Store(root)) as s:
            g = s.activate({"address": "t-chief", "app": "codex"}, auto=True)["generation"]
            s.create_todo("late", "late work", "ok", [], auto=True)
            late = {"address": "t-late", "app": "pi", "core": "c-late",
                    "created_ms": 1, "pid": 3, "foreground_pid": 3, "session": None}
            s.bind("late", late)
            wid = s.row("SELECT worker_id FROM workers WHERE address='t-late'")["worker_id"]
            s.ask("late", 1, g, "Approve the late delivery?", "Recommend approve", agent_id=wid)
            did = s.row("SELECT id FROM decisions WHERE todo_id='late' AND state='open'")["id"]
            s.observe("late", "t-late", {"status": "finished", "exit_code": 0})
            s.db.execute("INSERT INTO actions(id,todo_id,worker_id,generation,revision,kind,target,state,sender,intent,receipt,created,updated)"
                         " VALUES('unknown-1','late',?,1,1,'send',?,'unknown','chief',?,NULL,1,1)",
                         (wid, encode(late), encode({"message": "deliver"})))
            s.db.execute("INSERT INTO decisions(id,todo_id,question,basis,options,created,state,updated,kind)"
                         " VALUES('old-ask','late','Earlier question','basis','[]',1,'answered',2,'product')")
        state = self.request("goals/first/state")[1]["thread"]
        agent = next(a for a in state["agents"] if a["id"] == wid)
        self.assertEqual(("finished", "ended"), (agent["nativeStatus"], agent["group"]))
        self.assertEqual(0, state["counts"]["active"])
        self.assertEqual(0, state["counts"]["pending"])
        self.assertEqual("unknown", agent["lastReceipt"]["state"])
        self.assertEqual([did], agent["asks"])
        self.assertIn("old-ask", [a["id"] for a in state["historyAsks"]])
        ask = next(a for a in state["asks"] if a["id"] == did)
        body = {"todoId": "late", "decisionId": did,
                "expectedRevision": ask["revision"], "answer": "approved"}
        self.assertEqual(200, self.request("goals/first/decisions", body)[0])

    def test_progress_excludes_paused_deferred_work_and_keeps_completed_records(self):
        self.login()
        root = self.create()
        with closing(Store(root)) as s:
            s.create_todo("done", "accepted milestone", "ok", [], auto=True)
            s.create_todo("deferred", "deferred delivery", "ok", [], auto=True)
            s.create_todo("dropped", "cancelled work", "ok", [], auto=True)
            with s.tx():
                s.db.execute("UPDATE todos SET status='completed' WHERE id='done'")
                s.db.execute("UPDATE todos SET mode='paused' WHERE id='deferred'")
                s.db.execute("UPDATE todos SET status='cancelled' WHERE id='dropped'")
        progress = self.request("goals/first/state")[1]["thread"]["progress"]
        # "work" (active) plus the accepted completion stay; the paused and cancelled Todos leave.
        self.assertEqual(1, progress["done"])
        self.assertEqual(2, progress["total"])

    def test_one_progress_projection_is_shared_by_state_and_overview(self):
        self.login()
        root = self.create()
        with closing(Store(root)) as s:
            s.create_todo("done", "finished work", "ok", [], auto=True)
            s.create_todo("drop", "cancelled work", "ok", [], auto=True)
            with s.tx():
                s.db.execute("UPDATE todos SET status='completed' WHERE id='done'")
                s.db.execute("UPDATE todos SET status='cancelled' WHERE id='drop'")
        state = self.request("goals/first/state")[1]
        listed = self.request("goals")[1][0]
        expected = {"done": 1, "total": 2, "blocked": 0,
                    "currentGoal": state["thread"]["progress"]["currentGoal"],
                    "currentStatus": state["thread"]["progress"]["currentStatus"]}
        self.assertEqual(expected, state["thread"]["progress"])
        self.assertEqual(state["thread"]["progress"], listed["progress"])
        self.assertEqual("", listed["goal"])
        self.assertEqual({"firstId": "", "firstQuestion": "", "threadAsks": 0}, listed["decision"])

    def test_thread_work_state_and_stalled_hint_use_only_recorded_facts(self):
        self.login()
        root = self.create()
        listed = lambda: self.request("goals")[1][0]
        self.assertEqual("waiting", listed()["workStatus"])
        self.assertEqual([], listed()["stalled"])
        with closing(Store(root)) as s:
            generation = s.activate({"address": "t-chief", "app": "codex"}, auto=True)["generation"]
            with s.tx():
                s.db.execute("UPDATE todos SET updated=? WHERE id='work'", (time.time() - web_api.STALL_SECONDS - 5,))
        self.assertEqual(["work"], [x["todoId"] for x in listed()["stalled"]])
        # A generic reconciliation timer is not a scheduled wait and does not hide a stall.
        with closing(Store(root)) as s:
            s.timer("watch:fixture", "work", time.time() + 60, {"reason": "periodic reconciliation"})
        self.assertEqual(["work"], [x["todoId"] for x in listed()["stalled"]])
        # An explicit scheduled wait uses its real due time, so it is not yet stale.
        with closing(Store(root)) as s:
            s.timer("wait-1", "work", time.time() + 60, {"reason": "scheduled readback"})
        self.assertEqual([], listed()["stalled"])
        # Progress after an overdue wait supersedes that wait; it is not stale.
        with closing(Store(root)) as s:
            with s.tx():
                s.db.execute("UPDATE timers SET due=? WHERE id='wait-1'", (time.time() - 60,))
                s.db.execute("UPDATE todos SET updated=? WHERE id='work'", (time.time(),))
        self.assertEqual([], listed()["stalled"])
        # Paused work is outside current delivery and never gains the hint.
        with closing(Store(root)) as s:
            s.change_todo("work", 1, mode="paused")
            with s.tx():
                s.db.execute("UPDATE timers SET cancelled=1 WHERE id='wait-1'")
        self.assertEqual("paused", listed()["workStatus"])
        self.assertEqual([], listed()["stalled"])
        # A recorded action and Worker post are the only contribution attribution.
        with closing(Store(root)) as s:
            s.change_todo("work", 2, mode="auto", status="active")
            with s.tx():
                s.db.execute("INSERT INTO actions(id,todo_id,generation,revision,kind,target,intent,state,updated,sender,created)"
                             " VALUES('a-merge','work',?,3,'merge','work','{}','confirmed',?,'chief',?)",
                             (generation, time.time(), time.time()))
                s.db.execute("INSERT INTO group_native(id,member,todo_id,role,address,kind,body,source,created,captured)"
                             " VALUES('n-post','w-1','work','worker','t-worker','worker_post','delivered','test',?,?)",
                             (time.time(), time.time()))
        self.assertEqual("active", listed()["workStatus"])
        todo = next(t for t in self.request("goals/first/state")[1]["todos"] if t["id"] == "work")
        self.assertEqual([], todo["contributions"], "an active Todo has no closure attribution")
        with closing(Store(root)) as s:
            with s.tx():
                for review_id, state in (("rev-failed", "failed"), ("rev-passed", "passed")):
                    s.db.execute("INSERT INTO delivery_reviews(id,todo_id,target,head_sha,target_branch,base_sha,"
                                 "contract,reviewer,state,created,updated)"
                                 " VALUES(?, 'work','{}','a','main','b','c','w-review',?,?,?)",
                                 (review_id, state, time.time(), time.time()))
            accept(s, "work")
        todo = next(t for t in self.request("goals/first/state")[1]["todos"] if t["id"] == "work")
        self.assertEqual({("Chief", "合入", "已确认"), ("t-worker", "Worker 回报", "已记录"),
                          ("w-review", "独立评审", "failed"), ("w-review", "独立评审", "passed")},
                         {(c["actor"], c["action"], c["state"]) for c in todo["contributions"]})
        self.assertEqual("completed", listed()["workStatus"])
        with closing(Store(root)) as s:
            with s.tx():
                s.db.execute("UPDATE todos SET status='cancelled' WHERE id='work'")
        self.assertEqual("not_started", listed()["workStatus"])

    def test_open_decision_and_unmet_dependency_are_waits_not_stalls(self):
        self.login()
        root = self.create()
        with closing(Store(root)) as s:
            generation = s.activate({"address": "t-chief", "app": "codex"}, auto=True)["generation"]
            s.ask("work", 1, generation, "Approve the merge?", "Recommend approve")
            s.create_todo("later", "later work", "ok", [], auto=True, depends_on=["work"])
            with s.tx():
                s.db.execute("UPDATE todos SET updated=?", (time.time() - web_api.STALL_SECONDS - 5,))
        listed = self.request("goals")[1][0]
        self.assertEqual("waiting", listed["workStatus"])
        self.assertEqual([], listed["stalled"])

    def test_completed_todo_without_records_says_nothing_about_attribution(self):
        self.login()
        root = self.create()
        with closing(Store(root)) as s:
            accept(s, "work")
        todo = next(t for t in self.request("goals/first/state")[1]["todos"] if t["id"] == "work")
        self.assertEqual([], todo["contributions"])

    def test_latest_review_exposes_message_reviewer_target_and_current_flag(self):
        self.login()
        root = self.create()
        reviewer_binding = {"address": "t-review", "app": "claude-code", "core": "c-review",
                            "created_ms": 1, "pid": 2, "foreground_pid": 2, "session": None}
        with closing(Store(root)) as s:
            s.create_todo("review", "independent review", "browser proof", [], auto=True)
            s.bind("review", reviewer_binding)
            reviewer = s.row("SELECT worker_id FROM workers WHERE address='t-review'")["worker_id"]
            delivery.register_target(s, "work", "gitlab.example", "group/project", 7, ["verify"])
            target_ref = encode(delivery.target(s, "work"))
            contract_ref = delivery.contract(s.todo("work"))
            with s.tx():
                s.db.execute("INSERT INTO group_native(id,member,todo_id,role,address,session_id,kind,body,source,relation,created,captured,worker_id)"
                             " VALUES('m1','review','review','worker','t-review',NULL,'worker_post',?,'test',NULL,1,1,?)",
                             ("Method: browser.\nResult: pass.\nOmissions: none.\nRisks: none.\nRecommendation: merge.\n"
                              "[chief-review:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa sha=" + "a" * 40 + " verdict=pass]", reviewer))
                s.db.execute("INSERT INTO delivery_reviews(id,todo_id,target,head_sha,target_branch,base_sha,contract,reviewer,state,message_id,reason,created,updated)"
                             " VALUES('r1','work',? ,?,'main',? ,? ,?,'passed','m1',NULL,1,1)",
                             (target_ref, "a" * 40, "b" * 40, contract_ref, reviewer))
        status, state, _ = self.request("goals/first/state")
        self.assertEqual(200, status, state)
        todo = next(t for t in state["todos"] if t["id"] == "work")
        review = todo["latestReview"]
        self.assertEqual(("passed", "review", True), (review["state"], review["reviewerHandle"], review["current"]))
        self.assertEqual("group/project", review["target"]["project"])
        self.assertIn("Omissions: none", review["messageExcerpt"])
        self.assertFalse(review["messageTruncated"])
        self.assertEqual(("browser.", "pass.", "none.", "none.", "merge."),
                         (review["method"], review["result"], review["omissions"],
                          review["risks"], review["recommendation"]))

    def test_delivery_link_survives_completion_and_a_chief_ask_is_not_a_conclusion(self):
        self.login()
        root = self.create()
        with closing(Store(root)) as s:
            g = s.activate({"address": "t-chief", "app": "codex"}, auto=True)["generation"]
            s.create_todo("next", "follow-up", "ok", [], auto=True, depends_on=["work"])
            s.event("review:" + "a" * 32, "work", "review.verdict", {"review": "a" * 32})
            wake = s.prepare_wake(g)
            s.delivery(wake, "awaiting", {})
            s.claim(wake, g)
            s.settle(wake, g, "work passed independent review.")
            accept(s, "work")
            s.ask("next", s.todo("next")["revision"], g, "Ship the follow-up?", "Recommend ship")
        state = self.request("goals/first/state")[1]
        wake_message = next(m for m in state["messages"] if m["id"] == "outbox:wake:" + wake)
        self.assertEqual(["work"], wake_message["deliveryTodoIds"])
        follow = next(t for t in state["todos"] if t["id"] == "next")
        self.assertEqual(["work"], follow["dependsOn"])
        self.assertEqual([], follow["unmetDependencies"])
        self.assertEqual("work passed independent review.", state["thread"]["chiefConclusion"])
        self.assertEqual("Ship the follow-up?", state["thread"]["conclusion"])

    def test_review_fields_are_absent_not_inferred(self):
        self.assertEqual({k: None for k in web_api.REVIEW_KEYS}, web_api.review_fields(""))
        self.assertEqual({k: None for k in web_api.REVIEW_KEYS}, web_api.review_fields("LGTM\n\n[chief-review:x sha=y verdict=pass]"))
        self.assertIsNone(web_api.review_fields("Method: read the diff")["risks"])

    def test_management_projection_uses_handles_and_keeps_unknown_kinds_out(self):
        self.login()
        root = self.create()
        binding = {"address": "t-worker", "app": "claude-code", "core": "c-worker",
                   "created_ms": 1, "pid": 2, "foreground_pid": 2, "session": None}
        with closing(Store(root)) as s:
            s.bind("work", binding)
            worker = s.row("SELECT worker_id FROM workers WHERE address='t-worker'")["worker_id"]
            s.db.execute("INSERT INTO actions(id,todo_id,worker_id,generation,revision,kind,target,state,sender,intent,receipt,created,updated)"
                         " VALUES('a1','work',?,1,1,'send',?,'confirmed','chief',?,?,1,1)",
                         (worker, encode(binding), encode({"message": "跟进"}), encode({"state": "delivered"})))
            s.db.execute("INSERT INTO actions(id,todo_id,generation,revision,kind,target,state,sender,intent,created,updated)"
                         " VALUES('a2','work',1,1,'legacy-unknown',?,'prepared','chief',?,2,2)", (encode(binding), encode({"message": "?"})))
            # The legacy delivery table spelling used by an earlier local build must stay in raw evidence.
            s.db.execute("INSERT INTO actions(id,todo_id,generation,revision,kind,target,state,sender,intent,created,updated)"
                         " VALUES('a3','work',1,1,'send-raw',?,'prepared','chief',?,3,3)", (encode(binding), encode({"message": "raw"})))
            s.db.execute("INSERT INTO delivery_reviews(id,todo_id,target,head_sha,target_branch,base_sha,contract,reviewer,state,message_id,reason,created,updated)"
                         " VALUES('r1','work',? ,'a','main','b','c',?,'failed',NULL,'check failed',4,4)",
                         (encode({"host": "gitlab.example", "project": "group/x", "mr": 1, "required_checks": ["verify"]}), worker))
        status, state, _ = self.request("goals/first/state")
        self.assertEqual(200, status)
        dispatch = next(a for a in state["management"] if a["kind"] == "dispatch")
        self.assertEqual(("work", "delivered"), (dispatch["target"], dispatch["effect"]))
        review = next(a for a in state["management"] if a["kind"] == "review")
        self.assertEqual(("work", "failed"), (review["target"], review["state"]))
        self.assertFalse(any(a["id"] in ("action:a2", "action:a3") for a in state["management"]))

    def test_native_snapshot_is_read_only_scoped_and_identity_checked(self):
        self.login()
        root = self.create()
        binding = {"address": "t-worker", "app": "claude-code", "core": "c-worker",
                   "created_ms": 1, "pid": 2, "foreground_pid": 2, "session": None}
        with closing(Store(root)) as s:
            s.bind("work", binding)
            worker = s.row("SELECT worker_id FROM workers WHERE address='t-worker'")["worker_id"]
        class FakeHC:
            def read(self, address):
                return {"state": "live"}
            def identify(self, address, terminal=None):
                return {**binding}
            def screen(self, address):
                return {"text": "$ tests passed", "complete": True, "truncated": False}
        path = "goals/first/agents/%s/native" % worker
        with patch.object(web_api, "HC", FakeHC):
            status, body, _ = self.request(path)
        self.assertEqual(200, status)
        self.assertEqual(("$ tests passed", True), (body["text"], body["complete"]))
        self.assertEqual(worker, body["memberId"])
        self.assertEqual(404, self.request("goals/first/agents/%s/native" % worker, {})[0])
        self.assertEqual(400, self.request(path + "?address=other")[0])

    def _native_worker(self, binding):
        self.login()
        root = self.create()
        with closing(Store(root)) as s:
            s.bind("work", binding)
            worker = s.row("SELECT worker_id FROM workers WHERE address='t-worker'")["worker_id"]
        return root, worker, "goals/first/agents/%s/native" % worker

    def test_native_snapshot_discards_a_screen_when_identity_changes_before_return(self):
        binding = {"address": "t-worker", "app": "claude-code", "core": "c-worker",
                   "created_ms": 1, "pid": 2, "foreground_pid": 2, "session": None}
        _, worker, path = self._native_worker(binding)
        seen = {"identify": 0}
        class ChangingHC:
            def read(self, address):
                return {"state": "live"}
            def identify(self, address, terminal=None):
                seen["identify"] += 1
                return {**binding, "pid": 2 if seen["identify"] == 1 else 99}
            def screen(self, address):
                return {"text": "stale screen", "complete": True, "truncated": False}
        with patch.object(web_api, "HC", ChangingHC):
            status, body, _ = self.request(path)
        self.assertEqual((409, "identity_changed"), (status, body["error"]["code"]))
        self.assertNotIn("text", body)

    def test_native_snapshot_discards_a_screen_when_the_binding_detaches(self):
        binding = {"address": "t-worker", "app": "claude-code", "core": "c-worker",
                   "created_ms": 1, "pid": 2, "foreground_pid": 2, "session": None}
        root, worker, path = self._native_worker(binding)
        class DetachingHC:
            def read(self, address):
                return {"state": "live"}
            def identify(self, address, terminal=None):
                return {**binding}
            def screen(self, address):
                with closing(Store(root)) as s:
                    s.db.execute("UPDATE workers SET route_state='detached' WHERE worker_id=?", (worker,))
                return {"text": "stale screen", "complete": True, "truncated": False}
        with patch.object(web_api, "HC", DetachingHC):
            status, body, _ = self.request(path)
        self.assertEqual((409, "unavailable"), (status, body["error"]["code"]))
        self.assertNotIn("text", body)

    def test_native_snapshot_discards_a_screen_when_the_binding_moves(self):
        binding = {"address": "t-worker", "app": "claude-code", "core": "c-worker",
                   "created_ms": 1, "pid": 2, "foreground_pid": 2, "session": None}
        root, worker, path = self._native_worker(binding)
        class RebindingHC:
            def read(self, address):
                return {"state": "live"}
            def identify(self, address, terminal=None):
                return {**binding}
            def screen(self, address):
                with closing(Store(root)) as s:
                    s.rebind_worker(worker, s.workers()[0]["binding"], {**binding, "address": "t-next"}, None, "test rebind")
                return {"text": "stale screen", "complete": True, "truncated": False}
        with patch.object(web_api, "HC", RebindingHC):
            status, body, _ = self.request(path)
        self.assertEqual((409, "identity_changed"), (status, body["error"]["code"]))
        self.assertNotIn("text", body)
