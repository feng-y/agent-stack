"""`hoopoe-core status | start | stop | discover` against real processes and a private data directory."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import goal_fixture
from chief_time import core_bridge, service, web_api


@unittest.skipUnless(web_api.DIST.joinpath(".vite/manifest.json").is_file(), "build the Web assets first")
class ServiceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.catalog = self.base / "goals"
        self.env = {k: v for k, v in os.environ.items() if k not in ("HC_TERMINAL_ID", "SUPERVISOR_ENABLED", "HOOPOE_MANAGER")}
        self.env.update(PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"), CHIEF_TIME_CATALOG=str(self.catalog),
                        HOOPOE_START_FILE=str(self.base / "run/start.url"), HOOPOE_CORE_HELPER="/usr/bin/false", CHIEF_HC="/usr/bin/false",
                        HOOPOE_NATIVE_RUNTIME_SOCKET=str(self.base / "none.sock"))
        self.addCleanup(lambda: self.run_core("stop"))

    def run_core(self, *args, **env):
        return subprocess.run([sys.executable, "-m", "chief_time", "service", *args], env={**self.env, **env}, text=True, capture_output=True, timeout=40)

    def status(self):
        done = self.run_core("status", "--json")
        return done.returncode, json.loads(done.stdout)

    def test_start_status_and_stop_follow_the_real_process(self):
        self.assertEqual((self.status()[0], self.status()[1]["service"]), (3, None))
        started = self.run_core("start", "--port", "0")
        self.assertEqual(started.returncode, 0, started.stderr)
        code, seen = self.status()
        self.assertEqual((code, seen["running"], seen["answering"], seen["service"]["manager"]), (0, True, True, "hoopoe-core"))
        self.assertEqual(seen["tasks"], {"open": 0, "total": 0, "unreadable": 0})
        self.assertIsNone(seen["workspaces"])  # the helper is unavailable here: unknown, not "none"
        self.assertNotIn("cap=", json.dumps(seen) + self.run_core("status").stdout + started.stdout)
        self.assertIn("已经在运行", self.run_core("start", "--port", "0").stdout)
        self.assertEqual(self.status()[1]["service"]["pid"], seen["service"]["pid"])

        # A crash leaves the record behind, but never a claim that the service still runs.
        os.kill(seen["service"]["pid"], signal.SIGKILL)
        deadline = time.monotonic() + 5
        while service.running(self.catalog) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.status()[0], 3)
        self.assertTrue((self.catalog / service.RECORD).is_file())
        self.assertEqual(self.run_core("restart", "--port", "0").returncode, 0)
        self.assertEqual((self.run_core("stop").returncode, self.status()[0]), (0, 3))

    def test_a_cancelled_task_is_not_unfinished(self):
        from contextlib import closing
        from chief_time import handoff
        from chief_time.store import Store
        for name, status in (("over", "cancelled"), ("open", "pending")):
            root = handoff.create(self.catalog, name, "sample", name, owner_todo_id="work",
                                  initial_todo={"goal": "x", "acceptance": "y", "authority": []})
            with closing(Store(root)) as s:
                s.db.execute("UPDATE todos SET status=?", (status,))
        self.assertEqual({"open": 1, "total": 2, "unreadable": 0}, service._tasks(self.catalog))

    def test_a_service_that_something_else_manages_is_not_stopped(self):
        child = subprocess.Popen([sys.executable, "-m", "chief_time", "serve", "--port", "0", "--start-file", self.env["HOOPOE_START_FILE"]],
                                 env={**self.env, "SUPERVISOR_ENABLED": "1"}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (child.terminate(), child.wait(10)))
        deadline = time.monotonic() + 15
        while not service.running(self.catalog) and time.monotonic() < deadline:
            time.sleep(0.05)
        refused = self.run_core("stop")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("supervisord", refused.stderr)
        self.assertEqual(self.status()[0], 0)
        # Another data directory must not take over the login link of a live service.
        other = self.run_core("start", "--port", "0", CHIEF_TIME_CATALOG=str(self.base / "other"))
        self.assertEqual(other.returncode, 1)
        self.assertIn("另一个 Hoopoe", other.stderr)
        self.assertIsNone(child.poll())

    def test_starting_never_waits_for_a_host_name_lookup(self):
        with patch.dict(os.environ), patch("socket.getfqdn", side_effect=AssertionError("looked up a host name")):
            os.environ.pop("HC_TERMINAL_ID", None)
            server = web_api.make_server(self.catalog, port=0)
        server.server_close()

    def test_a_failed_start_says_why(self):
        failed = self.run_core("start", "--port", "0", HC_TERMINAL_ID="t1")
        self.assertEqual(failed.returncode, 1)
        self.assertIn("start Web from a user shell, not from an hc terminal or a native Worker", failed.stderr)
        self.assertEqual(self.status()[0], 3)

    def test_a_service_from_an_older_release_is_seen(self):
        server = web_api.make_server(self.catalog, port=0) if "HC_TERMINAL_ID" not in os.environ else None
        if server is None:
            self.skipTest("inside hc")
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), thread.join(), server.server_close()))
        self.catalog.mkdir(exist_ok=True)
        (self.catalog / ".web.json").write_text(json.dumps({"url": "http://127.0.0.1:%d" % server.server_address[1]}))
        code, seen = self.status()
        self.assertEqual((code, seen["answering"], seen["service"]["pid"]), (0, True, None))
        self.assertIn("较早的版本", self.run_core("status").stdout)
        self.assertEqual(self.run_core("stop").returncode, 1)


class WorkspaceViewTests(unittest.TestCase):
    def test_workspaces_and_discovery_report_each_host_on_its_own(self):
        peers = [{"key": "a", "label": "A", "ssh": "a", "node": "a" * 32}, {"key": "b", "label": "B", "ssh": "b", "node": "b" * 32}]
        calls = []
        def run(*argv, body=None):
            calls.append(argv)
            return {"list": peers, "ssh-hosts": [{"ssh": "a", "host": "a"}, {"ssh": "c", "host": "c"}],
                    "call": {"status": 200, "data": {"version": "1"}} if argv[1:2] == ("a",) else {"status": 503, "error": "peer unavailable"},
                    "probe": {"state": "found", "node": "a" * 32, "cli": "/x/hoopoe-core"} if argv[1:2] == ("a",) else {"state": "auth"}}[argv[0]]
        with TemporaryDirectory() as catalog, patch.object(core_bridge, "run", run):
            self.assertEqual([(w["key"], w["connected"], w["error"]) for w in service._workspaces()], [("a", True, None), ("b", False, "peer unavailable")])
            self.assertEqual([(r["ssh"], r["state"]) for r in service.discover(catalog)], [("a", "registered"), ("c", "auth")])
            self.assertFalse([c for c in calls if c[0] == "add" or "init" in c])  # looking changes nothing
            self.assertEqual(service.discover(catalog, "-oProxyCommand=x")[0]["state"], "failed")


if __name__ == "__main__":
    unittest.main()
