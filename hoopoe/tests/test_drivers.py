"""The Core runs the Driver of every SuperAgent Profile: real processes and signals; only the Chief runtime and `hc` are fakes."""
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))
from chief_time import check_jobs, cli, deployment, drivers, handoff, service, web_api
from chief_time.deployment import lock_held
from chief_time.store import Store, encode, engine
from test_superagent_bridge import alive

HOST = Path(__file__).resolve().parents[1] / "superagent-host/host.ts"
# Ends as host.ts does: on SIGTERM, or with the Core's pipe.
FAKE_HOST = """import json, os, signal, sys, time
from pathlib import Path
root = Path(sys.argv[sys.argv.index("--root") + 1])
def end(*_):
    time.sleep(float(os.environ.get("FAKE_HOST_SLOW", 0)))
    os._exit(0)
signal.signal(signal.SIGTERM, end)
with (root / "hosts").open("a") as f:
    f.write(json.dumps([os.getppid(), os.getpid()]) + "\\n")
if "--with-core" in sys.argv:
    sys.stdin.buffer.read()
    end()
signal.pause()
"""
# Answers the Todo's first event with the action in CHIEF_ACTION, and any other with nothing.
FAKE_CODEX = """#!/usr/bin/env python3
import json, os, sys
first = '"kind": "todo.changed"' in sys.stdin.read()
empty = dict.fromkeys(("target", "text", "argv", "status", "nextAction", "evidence", "delivery", "question", "basis", "options", "seconds", "operation", "phaseKey"))
print(json.dumps({"type": "thread.started", "thread_id": "thread-1"}))
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(
    {"summary": "ok", "actions": [{**empty, **json.loads(os.environ["CHIEF_ACTION"])}] if first else []})}}))
"""
# Runs until the test lets it end, and counts its runs.
SLOW_CHECK = """import os, time, unittest
class Slow(unittest.TestCase):
    def test_slow(self):
        with open(%r, "a") as f: f.write("x")
        while not os.path.exists(%r): time.sleep(0.05)
"""
FAKE_BRIDGE = """#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
req = json.load(sys.stdin)
state = Path(req["root"])
if req["op"] == "send":
    (state / "started").touch()
    time.sleep(8)
    (state / "finished").touch()
print(json.dumps({
    "poll": {"profile": "p", "mode": "auto", "todos": ["t"], "events": [{"id": "e1", "todo": "t", "kind": "todo.changed", "created": 1, "payload": {}}]},
    "ack": {"acked": 1}, "brief": {"inspect": {"todo": {"revision": 1}}}, "authorize": {"decision": "allow"},
    "worker_binding": {"workerId": "w", "routeEpoch": "e"}, "send": {"status": "confirmed", "receipt": {}}}[req["op"]]))
"""


def wait(condition, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("did not happen within %s seconds" % seconds)


def kill(pid):
    try:
        if alive(pid):
            os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:  # it ended in between
        pass


class Case(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.catalog = self.base / "goals"
        self.default = self.base / "default"
        hc = self.program("hc", '#!/bin/sh\necho "$@" >> "%s"\nexit 1\n' % (self.base / "hc.log"))
        env = patch.dict(os.environ, {
            "PYTHONPATH": str(SRC), "CHIEF_TIME_CATALOG": str(self.catalog), "CHIEF_HOME": str(self.default), "CHIEF_HC": str(hc),
            "CHIEF_SUPERAGENT_NODE": sys.executable, "CHIEF_SUPERAGENT_HOST": str(self.program("host.py", FAKE_HOST)),
            "HOOPOE_START_FILE": str(self.base / "run/start.url"), "HOOPOE_CORE_HELPER": "/usr/bin/false",
            "HOOPOE_NATIVE_RUNTIME_SOCKET": str(self.base / "none.sock")})
        env.start()
        self.addCleanup(env.stop)
        for name in ("HC_TERMINAL_ID", "HC_SCOPE", "CHIEF_SUPERAGENT_RUNTIME", "SUPERVISOR_ENABLED", "HOOPOE_MANAGER"):
            os.environ.pop(name, None)
        root = patch.object(cli, "ROOT", self.default)
        root.start()
        self.addCleanup(root.stop)
        self.addCleanup(self.kill_hosts)

    def program(self, name, body):
        path = self.base / name
        path.write_text(body)
        path.chmod(0o700)
        return path

    def profile(self, name, mode="auto", engine="superagent"):
        root = handoff.create(self.catalog, name, "sample", name, owner_todo_id="work",
                              initial_todo={"goal": "x", "acceptance": "y", "authority": ["send"]})
        return self.engage(root, mode, engine)

    def engage(self, root, mode="auto", engine="superagent"):
        with closing(Store(root)) as s:
            if engine == "superagent":
                (root / "engine.json").write_text(json.dumps({"engine": engine}))
                s.engage_superagent()
                s.set_mode(mode)
            else:
                s.activate({"address": "t0", "app": "codex", "session": None}, auto=True)
        return root

    def hosts(self, root):
        """Every (Driver pid, Host pid) that ever ran for this Profile."""
        path = root / "hosts"
        return [tuple(json.loads(line)) for line in path.read_text().splitlines()] if path.is_file() else []

    def kill_hosts(self):
        for path in self.base.glob("**/hosts"):
            for pid in (pid for pair in self.hosts(path.parent) for pid in pair):
                kill(pid)

    def running(self, root, count=1):
        """Wait for the count-th Host of this Profile, and say who runs."""
        return wait(lambda: len(self.hosts(root)) >= count and self.hosts(root))[-1]

    def gone(self, *pids, seconds=20):
        wait(lambda: not any(map(alive, pids)), seconds)

    def drivers(self):
        d = drivers.Drivers(self.catalog)
        self.addCleanup(d.close)
        return d


class DriversTests(Case):
    def test_a_driver_runs_for_each_superagent_profile_that_is_not_stopped(self):
        wanted = [self.profile("goal"), self.profile("paused", "manual"), self.engage(self.default)]
        others = [self.profile("native", engine="native"), self.profile("stopped", "stopped")]
        (self.profile("broken") / "engine.json").write_text("{")
        d = self.drivers()
        d.tick()
        for root in wanted:
            self.running(root)
        d.tick()
        self.assertEqual(set(wanted), set(d.children))
        self.assertEqual([0, 0], [len(self.hosts(root)) for root in others])
        with closing(Store(wanted[0])) as s:
            s.set_mode("stopped")
        self.assertFalse(drivers._wanted(wanted[0]))
        d.close()
        self.gone(*(pid for root in wanted for pid in self.running(root)))

    def test_a_switch_that_died_before_the_store_accepted_it_gets_no_driver(self):
        root, d = self.profile("goal", engine="native"), self.drivers()
        with closing(Store(root)) as s:
            with patch.object(Store, "engage_superagent", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                deployment.start_superagent(s, None)
            self.assertEqual(("superagent", "auto"), (engine(root), s.profile()["mode"]))
            d.tick()
            self.assertEqual({}, d.children)
            s.set_mode("stopped")
            deployment.start_superagent(s, None)
        d.tick()
        self.assertEqual({root}, set(d.children))
        self.running(root)

    def test_a_dead_driver_leaves_its_host_and_the_core_starts_no_second_one(self):
        root, d = self.profile("goal"), self.drivers()
        d.tick()
        driver, host = self.running(root)
        os.kill(driver, signal.SIGKILL)
        d.children[root][0].wait()
        d.children[root] = (d.children[root][0], 0, 0)  # no backoff: only driver.lock holds it back
        d.tick()
        self.assertTrue(alive(host))
        self.assertEqual(driver, d.children[root][0].pid)
        self.assertEqual([(driver, host)], self.hosts(root))
        d.close()
        self.gone(host)
        self.assertFalse(lock_held(root / "driver.lock"))

    def test_a_driver_that_someone_else_runs_is_left_alone_until_it_ends(self):
        root, d = self.profile("goal"), self.drivers()
        own = subprocess.Popen([sys.executable, "-m", "chief_time", "--root", str(root), "driver"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (own.kill(), own.wait()))
        driver, host = self.running(root)
        d.tick()
        self.assertEqual({}, d.children)
        own.kill()
        own.wait()
        os.kill(host, signal.SIGKILL)
        self.gone(host)
        d.tick()
        self.assertEqual(d.children[root][0].pid, self.running(root, 2)[0])

    def test_no_driver_starts_during_a_lifecycle_change(self):
        root, d = self.profile("goal"), self.drivers()
        with (root / "lifecycle.lock").open("a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            d.tick()
            self.assertEqual({}, d.children)
        d.tick()
        self.running(root)

    def test_a_driver_that_fails_to_start_is_tried_again_later_and_later(self):
        root, d, clock, starts = self.profile("goal"), self.drivers(), [1000], []
        with patch.object(drivers, "driver_command", return_value=[sys.executable, "-c", "raise SystemExit(1)"]), \
                patch.object(drivers, "time", SimpleNamespace(monotonic=lambda: clock[0])):
            for clock[0] in range(1000, 1100):
                before = d.children.get(root)
                d.tick()
                if d.children[root] != before:
                    starts.append(clock[0] - 1000)
                    d.children[root][0].wait()
        self.assertEqual([0, 1, 3, 7, 15, 31, 61, 91], starts)

    def test_stopping_the_core_ends_all_drivers_at_once(self):
        roots, d = [self.profile("goal-%d" % n) for n in range(4)], self.drivers()
        with patch.dict(os.environ, FAKE_HOST_SLOW="2"):
            d.tick()
        pids = [pid for root in roots for pid in self.running(root)]
        began = time.monotonic()
        d.close()
        self.assertLess(time.monotonic() - began, 6)  # one after another takes 8
        self.gone(*pids, seconds=1)
        d.tick()
        self.assertEqual([1] * 4, [len(self.hosts(root)) for root in roots])


@unittest.skipUnless(web_api.DIST.joinpath(".vite/manifest.json").is_file(), "build the Web assets first")
class CoreTests(Case):
    def core(self):
        child = subprocess.Popen([sys.executable, "-m", "chief_time", "serve", "--port", "0", "--start-file", os.environ["HOOPOE_START_FILE"]],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (child.kill(), child.wait()))
        wait(lambda: (service.running(self.catalog) or {}).get("pid") == child.pid)
        return child

    def test_drivers_live_and_die_with_the_core(self):
        roots = [self.profile("goal"), self.engage(self.default)]
        core = self.core()
        old = [pid for root in roots for pid in self.running(root)]
        core.kill()
        core.wait()
        self.gone(*old)
        core = self.core()
        new = [pid for root in roots for pid in self.running(root, 2)]
        core.terminate()
        self.assertEqual(0, core.wait(20))
        self.assertEqual([], [pid for pid in new if alive(pid)])  # the Core waited for them
        self.assertEqual([2, 2], [len(self.hosts(root)) for root in roots])

    def test_start_hands_the_chief_to_the_core_without_hc(self):
        self.core()
        started = subprocess.run([sys.executable, "-m", "chief_time", "start", "--engine", "superagent"], text=True, capture_output=True, timeout=40)
        self.assertEqual((0, ""), (started.returncode, started.stderr))
        self.assertEqual({"state": "core"}, json.loads(started.stdout)["driver"])
        self.running(self.default)
        self.assertFalse((self.base / "hc.log").exists())


@unittest.skipUnless((HOST.parent / "node_modules/@superagent/core/dist/index.js").is_file() and shutil.which("node"),
                     "build superagent/, then npm ci in superagent-host/")
class HostTests(Case):
    def setUp(self):
        super().setUp()
        os.environ.update(CHIEF_SUPERAGENT_NODE="node", CHIEF_SUPERAGENT_HOST=str(HOST), CHIEF_CODEX_BIN=str(self.program("codex", FAKE_CODEX)))

    def test_a_long_check_outlives_the_core_once_and_wakes_the_chief(self):
        root, work, d = self.profile("goal"), self.base / "work", self.drivers()
        ran, go, log = self.base / "ran", self.base / "go", root / "superagent/driver.log"
        work.mkdir()
        (work / "test_slow.py").write_text(SLOW_CHECK % (str(ran), str(go)))
        with closing(Store(root)) as s:
            s.db.execute("INSERT INTO worktrees VALUES(?,'work',?,'b','b','owned','a',NULL,0)", (str(work), str(work)))
            # What the native engine left behind.
            s.db.execute("INSERT INTO binding_history VALUES('h','m',NULL,?,'11111111-1111-4111-8111-111111111111',0,1,'superagent engine')",
                         (encode({"address": "t0", "core": "c", "created_ms": 1, "pid": 1, "foreground_pid": 1, "app": "codex", "session": None}),))
        self.addCleanup(go.touch)
        os.environ["CHIEF_ACTION"] = json.dumps({"kind": "check", "target": str(work), "argv": ["python3", "-m", "unittest", "test_slow"]})
        d.tick()
        wait(ran.exists)
        began = time.monotonic()
        d.close()
        self.assertLess(time.monotonic() - began, 7)
        self.assertFalse(lock_held(root / "driver.lock"))
        job, = (path for path in (root / "checks").iterdir() if path.is_dir())
        self.assertTrue(check_jobs.alive(job))
        self.drivers().tick()
        wait(lambda: lock_held(root / "driver.lock"))
        wait((job / check_jobs.DETACHED).exists, 60)  # the bridge of the first Host still stays its 45 seconds
        go.touch()
        wait(lambda: '"ingested":["criterion.check_finished:' in log.read_text(), 30)
        wait(lambda: not check_jobs.alive(job))
        self.assertEqual("x", ran.read_text())
        self.assertFalse((self.base / "hc.log").exists())

    def test_a_host_that_outlives_its_driver_ends_with_the_core(self):
        root, d = self.profile("goal"), self.drivers()
        with patch.dict(os.environ, CHIEF_ACTION='{"kind": "followup", "seconds": 3600}'):
            d.tick()
        log = root / "superagent/driver.log"
        wait(lambda: log.is_file() and '"ingested"' in log.read_text())
        driver = d.children[root][0]
        driver.kill()
        driver.wait()
        self.assertTrue(lock_held(root / "driver.lock"))
        d.close()
        wait(lambda: not lock_held(root / "driver.lock"), 7)

    def test_stopping_the_chief_ends_its_driver_while_the_core_runs(self):
        root, d = self.profile("goal"), self.drivers()
        d.tick()
        wait(lambda: lock_held(root / "driver.lock"))
        with closing(Store(root)) as s:
            s.set_mode("stopped")
        self.assertEqual(0, d.children[root][0].wait(20))
        self.assertFalse(lock_held(root / "driver.lock"))

    def test_a_chief_turn_in_progress_ends_with_the_core(self):
        turn, d = self.base / "turn", self.drivers()
        os.environ["CHIEF_CODEX_BIN"] = str(self.program("stubborn", '#!/bin/sh\ntrap "" TERM\nsleep 120 &\necho $$ $! > "%s"\nwait\n' % turn))
        self.profile("goal")
        d.tick()
        pids = wait(lambda: turn.is_file() and [int(pid) for pid in turn.read_text().split()])
        self.addCleanup(lambda: [kill(pid) for pid in pids])
        d.close()
        self.gone(*pids, seconds=1)

    def test_a_send_that_already_runs_is_finished_after_the_host_ends(self):
        root = self.base / "bare"
        root.mkdir()
        host = subprocess.Popen(["node", str(HOST), "--root", str(root)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={
            **os.environ, "CHIEF_PYTHON": str(self.program("bridge", FAKE_BRIDGE)), "CHIEF_ACTION": '{"kind": "send", "target": "t1", "text": "go"}'})
        self.addCleanup(lambda: (host.kill(), host.wait()))
        wait((root / "started").exists)
        host.terminate()
        self.assertEqual(0, host.wait(7))
        self.assertFalse((root / "finished").exists())
        wait((root / "finished").exists)


if __name__ == "__main__":
    unittest.main()
