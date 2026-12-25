"""Driver facts before Chief readiness: start intent, observation, reconnect and health."""
import fcntl
import tempfile
import threading
import unittest
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from chief_time import cli, deployment, handoff, web_api
from chief_time.bridge import HCError
from chief_time.store import Conflict, Store, now
from test_lifecycle import FakeHC, binding


class DriverTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.s = Store(Path(self.tmp.name) / "state")
        self.addCleanup(self.s.close)
        self.h = FakeHC()
        self.h.executable = "hc"
        self.s.create_todo("t", "ship", "proof", ["send"], auto=True)
        self.worker = binding("t2", 2)
        self.h.add(self.worker, "/work")
        self.s.bind("t", self.worker, "/work")

    def intent(self, next_check):
        handoff.atomic_json(self.s.root / "thread.json", {"startIntent": {
            "state": "blocked", "reason": "native runtime not installed",
            "at": now(), "nextCheck": next_check, "attempts": 1}})

    def test_a_driver_that_starts_while_someone_asks_for_it_still_starts(self):
        with patch.object(deployment, "engine", return_value="superagent"), patch.object(deployment, "supervise_superagent", return_value="runs"), \
                (self.s.root / "driver.lock").open("a") as asking:
            fcntl.flock(asking, fcntl.LOCK_EX)
            threading.Timer(.2, fcntl.flock, (asking, fcntl.LOCK_UN)).start()
            self.assertEqual("runs", cli.driver(self.s, self.h, 1))
            fcntl.flock(asking, fcntl.LOCK_EX)
            with self.assertRaisesRegex(Conflict, "already running"):
                cli.driver(self.s, self.h, 1)

    def test_driver_observes_a_bound_worker_before_the_chief_is_ready(self):
        result = cli.reconcile_once(self.s, self.h)
        self.assertEqual("inactive", result["state"])
        self.assertEqual("working", self.s.workers()[0]["observed"]["status"])

    def test_pending_start_preserves_work_and_does_not_dispatch_a_wake(self):
        chief = binding("t1", 1)
        self.h.add(chief, "/chief")
        self.s.activate(chief, auto=True)
        self.intent(now() + 15)
        result = cli.tick(self.s, self.h)
        self.assertEqual("start_pending", result["state"])
        self.assertIsNone(self.s.open_wake())
        self.assertEqual("working", self.s.workers()[0]["observed"]["status"])

    def controller(self, address, number):
        b, owner = binding(address, number), self.s.profile()["id"]
        self.h.add(b, "/chief", {"chief.profile": owner, "chief.member": owner, "chief.role": "controller"})
        return b

    def test_only_a_terminal_that_is_over_counts_as_a_lost_chief_and_only_the_user_replaces_it(self):
        self.s.activate(self.controller("t1", 1), auto=True)
        self.s.event("incoming", "t", "human.message", {})
        self.s.prepare_wake(1)
        read = self.h.read
        def silent(address):
            if address == "t1":
                raise HCError("no answer", "unavailable")
            return read(address)
        with patch.object(self.h, "read", silent), patch.object(handoff, "start") as start:
            self.assertEqual("unavailable", cli.tick(self.s, self.h)["state"])
            self.assertNotEqual("chief terminal ended", self.s.profile()["health"], "no answer is no proof")
            self.assertEqual("unavailable", handoff.start_chief(self.s, self.h, 1, True)["state"])
            start.assert_not_called()
        self.h.terminals["t1"]["state"] = "finished"
        self.intent(now() + 900)  # an unfinished start must not hide it either
        self.assertEqual("unavailable", cli.tick(self.s, self.h)["state"])
        self.assertEqual(("chief terminal ended", None), (self.s.profile()["health"], deployment.start_intent(self.s.root)))
        self.s.create_todo("own", "ship", "proof", ["launch"], auto=True)
        task = {"creationFingerprint": "x", "pipeline": {"ownerTodoId": "own"}}
        self.assertEqual("lost", web_api.workbench_start(self.s, task, self.s.profile(), {})[0])
        state = lambda health: (self.s.set_health(health), web_api.workbench_start(self.s, task, self.s.profile(), {})[0])[1]
        self.assertEqual("running", state("ready"))
        deployment.atomic_json(self.s.root / "driver.heartbeat", {"pid": 2**31 - 1})
        self.assertEqual(["resume", "lost"], [state("ready"), state("chief terminal ended")], "after a reboot nobody is left to notice")
        deployment.heartbeat(self.s.root, 60)
        self.assertEqual("running", state("ready"))
        self.s.set_health("chief terminal ended")
        self.assertEqual("unavailable", handoff.start_chief(self.s, self.h, 1)["state"], "nothing replaces it by itself")
        def launch(*args, **kwargs):
            self.assertEqual("run", args[0])
            self.controller("t9", 9)
            self.h.terminals["t9"]["status"] = {"state": "idle", "app": "codex"}
            return {"address": "t9"}
        call = self.h.call
        with patch.object(self.h, "call", lambda *a, **k: launch(*a, **k) if a[0] == "run" else {"text": ""} if a[0] == "read" else call(*a)), \
                patch.object(self.s, "launch_profile", return_value=["codex"]), patch.object(deployment, "start_driver"):
            self.assertEqual("started", handoff.start_chief(self.s, self.h, 1, True)["state"])
        p = self.s.profile()
        self.assertEqual(("t9", "auto", 2, "ready"), (p["binding"]["address"], p["mode"], p["generation"], p["health"]))
        self.assertEqual(0, self.s.row("SELECT settled FROM inbox WHERE id='incoming'")["settled"], "the message waits for the new Chief")

    def test_a_chief_waiting_out_a_rate_limit_is_named_and_not_woken_again(self):
        self.s.activate(self.controller("t1", 1), auto=True)
        self.s.event("incoming", "t", "human.message", {})
        wake = self.s.prepare_wake(1)
        self.s.db.execute("UPDATE wakes SET updated=?", (now() - 60,))
        screen = {"text": "said: Rate limited, retrying in a minute, attempt 1/2\n\u273b Rate limited \u00b7 retrying in 57s \u00b7 attempt 8/10\n\u276f \n"}
        with patch.object(self.h, "call", lambda *a: screen):
            self.assertEqual({"state": "runtime_blocked", "reason": "rate_limit", "wake": wake}, cli.tick(self.s, self.h))
            self.assertEqual("chief runtime rate limited", self.s.profile()["health"])
            screen["text"] = "\u273b API error \u00b7 retrying in 25s \u00b7 attempt 1/10\n"
            self.assertEqual("retrying", cli.tick(self.s, self.h)["reason"])
            self.assertEqual("chief runtime retrying", self.s.profile()["health"])
            screen["text"] = "said: Rate limited, retrying in a minute, attempt 1/2\n\u276f \n"
            self.assertIsNone(handoff.native_retry(self.h, "t1"))
            cli.tick(self.s, self.h)
        self.assertNotIn("chief runtime", self.s.profile()["health"])

    def test_controller_permission_is_not_reported_as_running_or_resent(self):
        chief = binding("t1", 1)
        owner=self.s.profile()["id"]
        self.h.add(chief, "/chief", {"chief.profile":owner,"chief.member":owner,"chief.role":"controller"})
        self.s.activate(chief, auto=True)
        self.s.event("incoming", "t", "worker.done", {})
        wake = self.s.prepare_wake(1)
        self.h.terminals["t1"]["status"]={"state":"blocked","kind":"permission","msg":"private tool command"}
        with patch.object(self.h, "send", create=True) as send:
            self.assertEqual({"state":"approval_pending","wake":wake},cli.tick(self.s,self.h))
            send.assert_not_called()
        self.assertEqual("chief approval pending",self.s.profile()["health"])
        self.assertEqual(wake,self.s.open_wake()["id"])
        self.assertEqual(0,self.s.row("SELECT settled FROM inbox WHERE id='incoming'")["settled"])

    def test_controller_429_persists_blocked_without_ack_or_resend(self):
        from chief_time import web_api
        chief = binding("t1", 1)
        owner = self.s.profile()["id"]
        self.h.add(chief, "/chief", {"chief.profile":owner,"chief.member":owner,"chief.role":"controller"})
        self.s.activate(chief, auto=True)
        self.s.event("pending-on-limit", "t", "worker.done", {})
        wake = self.s.prepare_wake(1)
        self.h.terminals["t1"]["status"] = {"state":"error","msg":"API Error: Request rejected (429) private"}
        with patch.object(self.h, "send", create=True) as send:
            for _ in range(2):
                self.assertEqual({"state":"runtime_blocked","reason":"rate_limit","wake":wake},cli.tick(self.s,self.h))
            send.assert_not_called()
        self.assertEqual("chief runtime rate limited",self.s.profile()["health"])
        self.assertEqual("blocked",web_api.work_state(self.s,[self.s.todo("t")],[])["status"])
        self.assertEqual(0,self.s.row("SELECT settled FROM inbox WHERE id='pending-on-limit'")["settled"])
        self.assertEqual(wake,self.s.open_wake()["id"])

    def test_unclassified_dialog_preserves_the_wake_and_is_blocked(self):
        from chief_time import web_api
        chief = binding("t1", 1)
        owner = self.s.profile()["id"]
        self.h.add(chief, "/chief", {"chief.profile":owner,"chief.member":owner,"chief.role":"controller"})
        self.s.activate(chief, auto=True)
        self.s.event("pending-dialog", "t", "worker.done", {})
        wake = self.s.prepare_wake(1)
        self.h.terminals["t1"]["status"] = {"state":"blocked","msg":"dialog open"}
        with patch.object(self.h, "send", create=True) as send:
            self.assertEqual({"state":"native_dialog","wake":wake},cli.tick(self.s,self.h))
            send.assert_not_called()
        self.assertEqual("blocked",web_api.work_state(self.s,[self.s.todo("t")],[])["status"])
        self.assertEqual(0,self.s.row("SELECT settled FROM inbox WHERE id='pending-dialog'")["settled"])
        self.assertEqual(wake,self.s.open_wake()["id"])

    def test_a_missed_completion_event_is_found_by_the_next_fact_pass(self):
        cli.reconcile_once(self.s, self.h)
        terminal = self.h.terminals["t2"]
        terminal["status"]["state"] = "done"
        terminal["turn"] = 2
        cli.reconcile_once(self.s, self.h)
        event = self.s.row("SELECT kind FROM inbox WHERE todo_id='t' AND kind='worker.done'")
        self.assertEqual("worker.done", event["kind"])

    def test_a_failed_start_may_run_a_driver_but_a_plain_stopped_profile_may_not(self):
        with self.assertRaisesRegex(Conflict, "activate a Chief"):
            deployment.start_driver(self.s, self.h)

        class RunHC(FakeHC):
            def call(self, *args, **kw):
                if args[0] == "run":
                    self.ran = args
                    return {"address": "t9"}
                return super().call(*args, **kw)

        h = RunHC()
        self.intent(now() + 15)
        self.assertEqual({"address": "t9"}, deployment.start_driver(self.s, h))
        self.assertEqual("run", h.ran[0])
        prefix = Path(self.tmp.name)/"release"
        (prefix/"bin").mkdir(parents=True)
        (prefix/"release-id").touch()
        wrapper = prefix/"bin/hoopoe-cli"
        wrapper.touch()
        with patch.object(deployment.sys,"prefix",str(prefix/"venv")):
            deployment.start_driver(self.s, h)
        self.assertEqual(h.ran[h.ran.index("--")+1:], (str(wrapper),"--root",str(self.s.root),"driver"))

    def test_start_intent_is_retried_only_when_due_and_cleared_by_success(self):
        self.intent(now() + 60)
        with patch.object(handoff, "ensure_chief", return_value={"state": "blocked"}) as ensure:
            self.assertIsNone(cli.recover_start(self.s, self.h))
            ensure.assert_not_called()
        self.intent(now() - 1)
        with patch.object(handoff, "ensure_chief", return_value={"state": "blocked"}) as ensure:
            self.assertEqual({"state": "start_recovery", "chief": {"state": "blocked"}},
                             cli.recover_start(self.s, self.h))
            ensure.assert_called_once()
        handoff.clear_start(self.s.root)
        self.assertFalse(deployment.start_intent(self.s.root))

    def test_a_reconnected_event_stream_requests_an_immediate_reconcile(self):
        class Proc:
            def __init__(self):
                self.stdout = iter(())
            def poll(self):
                return None
            def terminate(self):
                pass
            def wait(self):
                return 0

        changed, stop = threading.Event(), threading.Event()
        with patch.object(cli.subprocess, "Popen", return_value=Proc()):
            thread = threading.Thread(target=cli.watch_events, args=(self.h, "p", changed, stop), daemon=True)
            thread.start()
            self.assertTrue(changed.wait(2))
            stop.set()
            thread.join(2)

    def test_driver_health_reads_the_last_completed_reconcile_not_only_the_lock(self):
        deployment.heartbeat(self.s.root, 300)
        self.assertEqual("not running", deployment.driver_health(self.s)["reason"])
        with (self.s.root / "driver.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertTrue(deployment.driver_health(self.s)["ok"])
            deployment.atomic_json(self.s.root / "driver.heartbeat",
                                   {"at": now() - 10000, "pid": 1, "interval": 300})
            stale = deployment.driver_health(self.s)
            self.assertFalse(stale["ok"])
            self.assertEqual("last reconcile is stale", stale["reason"])


if __name__ == "__main__":
    unittest.main()
