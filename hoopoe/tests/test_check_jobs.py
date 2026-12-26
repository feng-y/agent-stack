"""Checks that outlast a follow-up and a turn: real processes, a real store and a real repository."""
from contextlib import closing
import json
import os
from pathlib import Path
import signal
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from chief_time import acceptance, check_jobs, followup, native_pipeline, pipeline
from chief_time.store import decode
import test_native_pipeline as fixtures


class CheckJobs(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.d = Path(temp.name).resolve()
        fixtures.SuperAgent(self)
        self.s, self.sha, self.plan = fixtures.NativePipelineTest.fixture(self, str(self.d), pipeline.DEFAULT)
        self.addCleanup(self.s.close)
        self.go, self.ran = self.d / "go", self.d / "ran"
        # Runs until the test lets it end, and counts its runs.
        self.slow = ["sh", "-c", 'echo x >> "$1"; until [ -e "$2" ]; do sleep 0.05; done; echo done', "sh", str(self.ran), str(self.go)]

    def until(self, look, what="it did not happen in time"):
        for _ in range(400):
            value = look()
            if value:
                return value
            time.sleep(0.05)
        self.fail(what)

    def job(self):
        return next((self.s.root / "checks").iterdir())

    def runner(self):
        for entry in Path("/proc").glob("[0-9]*/cmdline"):
            try:
                words = entry.read_bytes().split(b"\0")
            except OSError:
                continue
            if check_jobs.RUNNER.encode() in words and str(self.job()).encode() in words:
                return int(entry.parent.name)

    def test_a_long_check_blocks_nobody_is_started_once_and_its_end_is_a_receipt(self):
        wire, plan = fixtures.Wire(self.sha), {**self.plan, "checks": [["git", "diff", "--check"], self.slow]}
        step = lambda: native_pipeline.step(self.s, "work", plan, wire)
        with patch.object(check_jobs, "AT_ONCE", 0):
            step()
            self.assertEqual("checking", step()["state"])
            self.until(self.ran.exists)
            begin = time.monotonic()
            self.assertEqual(["checking", "checking"], [step()["state"], step()["state"]])
            self.assertLess(time.monotonic() - begin, 4)
            shown = pipeline.project(self.s, native_pipeline.handoff.meta(self.s.root)["pipeline"])["checking"]
            self.assertEqual((2, 2), (shown["index"], shown["total"]))
            name = decode(self.s.row("SELECT payload FROM inbox WHERE id='native-pipeline:work'")["payload"])["checkpoint"]["job"]
            self.assertFalse(check_jobs.ended(self.s.root, name))
            self.go.touch()
            self.until(lambda: check_jobs.ended(self.s.root, name))
            done = step()
        self.assertEqual(("stage_completed", "x\n"), (done["state"], self.ran.read_text()))
        self.assertEqual("check-job:%s:1:ended" % name, followup.check_receipt(self.s.root, followup.CHECK + name))

    @unittest.skipUnless(Path("/proc/self/cmdline").exists(), "finds the process by its arguments")
    def test_a_check_whose_process_died_is_run_again_but_not_for_ever(self):
        ask = lambda: check_jobs.follow(self.s.root, "work", 1, "k", [self.slow], self.plan["worktree"], wait=0)
        for run in (1, 2, 3):
            self.assertIn("running", ask())
            self.until(lambda: self.ran.exists() and self.ran.read_text() == "x\n" * run)
            os.killpg(self.runner(), signal.SIGKILL)
            self.until(lambda: not check_jobs.alive(self.job()))
        self.assertIn("ended 3 times without a result", ask()["error"])
        self.go.touch()  # ends the commands the dead runners left behind

    def test_a_failed_check_is_told_once_and_can_be_run_again(self):
        flag = self.d / "flag"
        ask = lambda: check_jobs.follow(self.s.root, "work", 1, "k", [["test", "-e", str(flag)]], self.plan["worktree"], wait=20)
        self.assertEqual((False, 1), (ask()["passed"], json.loads((self.job() / "last-result.json").read_text())["results"][0]["exit"]))
        flag.touch()
        self.assertTrue(ask()["passed"])
        flag.unlink()
        self.assertTrue(ask()["passed"], "a pass of the same candidate stands")

    def test_a_command_stops_at_the_limit_and_when_its_goal_is_gone(self):
        spec = {"root": str(self.s.root), "todo": "work", "revision": self.s.todo("work")["work_revision"]}
        with (self.d / "log").open("wb") as log, patch.object(check_jobs, "ASK", 0):
            with patch.object(check_jobs, "HOURS", 0):
                self.assertEqual((None, "did not finish in 0 hours"), check_jobs._command(["sleep", "60"], str(self.d), log, spec))
            self.assertTrue(check_jobs._wanted(spec))
            self.s.db.execute("UPDATE todos SET status='cancelled'")
            self.assertEqual((None, "stopped: the Goal it checks has ended or changed"), check_jobs._command(["sleep", "60"], str(self.d), log, spec))
            self.assertIn("cannot run", check_jobs._command(["/no/such/program"], str(self.d), log, spec)[1])

    def test_a_long_criterion_is_recorded_by_the_core_and_wakes_the_chief_once(self):
        t = self.s.todo("work")
        self.s.change_todo("work", t["revision"], acceptance=[{"text": "works", "check": self.slow}])
        ask = lambda wait: check_jobs.criterion(self.s, "work", self.slow, self.plan["worktree"], wait=wait)
        self.assertTrue(ask(0)["running"])
        self.until(self.ran.exists)
        self.assertTrue(ask(0)["running"], "asking again joins the one that runs")
        self.go.touch()
        event = self.until(lambda: self.s.row("SELECT payload,settled FROM inbox WHERE kind='criterion.check_finished'"))
        self.assertEqual((0, 0, "recorded"), (event["settled"], decode(event["payload"])["receipt"]["exit"], decode(event["payload"])["receipt"]["evidence"]))
        self.assertEqual("passed", acceptance.read(self.s, self.s.todo("work"))[0]["result"])
        self.until(lambda: not check_jobs.alive(self.job()))
        self.assertEqual((0, "recorded"), (lambda r: (r["exit"], r["evidence"]))(ask(20)), "a quick one answers at once")
        self.assertEqual((1, "x\nx\n"), (self.s.row("SELECT count(*) AS n FROM inbox WHERE kind='criterion.check_finished'")["n"], self.ran.read_text()))

    def test_a_request_whose_asker_was_lost_takes_the_result_it_already_has(self):
        self.go.touch()
        ask = lambda source: check_jobs.criterion(self.s, "work", self.slow, self.plan["worktree"], source=source)["exit"]
        self.assertEqual((0, 0, "x\n"), (ask("op-1"), ask("op-1"), self.ran.read_text()))
        self.assertEqual((0, "x\nx\n"), (ask("op-2"), self.ran.read_text()), "another request runs it anew")

    def test_a_waiting_core_turns_the_end_of_a_check_into_one_receipt(self):
        self.assertIn("running", check_jobs.follow(self.s.root, "work", 1, "k", [self.slow], self.plan["worktree"], wait=0))
        core = native_pipeline.Runner(self.d, request=lambda *a: self.fail("a check is not a native turn"))
        self.addCleanup(core.stop_event.set)
        core.follow([{"root": str(self.s.root), "todo": "work", "socket": "/s", "task": followup.CHECK + self.job().name}])
        time.sleep(1.2)
        self.assertEqual([], core.receipts)
        self.go.touch()
        self.until(lambda: core.receipts)
        self.until(lambda: not core.readers)
        self.assertEqual([{"root": str(self.s.root), "todo": "work", "eventId": "check-job:%s:1:ended" % self.job().name}], core.receipts)


if __name__ == "__main__":
    unittest.main()
