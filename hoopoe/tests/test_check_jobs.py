"""Checks that outlast a follow-up and a turn: real processes, a real store and a real repository."""
from contextlib import closing
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from chief_time import acceptance, check_jobs, cli, followup, handoff, native_pipeline, pipeline
from chief_time.bridge import HC
from chief_time.store import decode
import test_native_pipeline as fixtures
from test_superagent_bridge import call


class CheckJobs(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.d = Path(temp.name).resolve()
        fixtures.SuperAgent(self)
        self.s, self.sha, self.plan = fixtures.NativePipelineTest.fixture(self, str(self.d), pipeline.DEFAULT)
        self.addCleanup(self.s.close)
        self.go, self.ran = self.d / "go", self.d / "ran"
        # Runs until the test lets it end or its directory is gone, and counts its runs.
        self.slow = ["sh", "-c", 'echo x >> "$1"; until [ -e "$2" ] || [ ! -e "$1" ]; do sleep 0.05; done; echo done', "sh", str(self.ran), str(self.go)]

    def until(self, look, what="it did not happen in time"):
        for _ in range(400):
            value = look()
            if value:
                return value
            time.sleep(0.05)
        self.fail(what)

    def job(self):
        return next(path for path in (self.s.root / "checks").iterdir() if path.is_dir())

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

    def long_check(self, source, argv=None):
        """A SuperAgent Chief asked for this criterion and was told to wait for the event."""
        if self.s.profile()["health"] != "superagent":
            handoff.atomic_json(self.s.root / "engine.json", {"engine": "superagent"})
            self.s.engage_superagent()
            self.s.change_todo("work", self.s.todo("work")["revision"], acceptance=[{"text": "works", "check": self.slow}])
        self.assertTrue(check_jobs.criterion(self.s, "work", argv or self.slow, self.plan["worktree"], wait=0, source=source)["running"])

    def kill(self):
        os.killpg(self.runner(), signal.SIGKILL)
        self.until(lambda: not check_jobs.alive(self.job()))

    def told(self):
        """What two polls hand to the Chief: (request, receipt) of each finished check."""
        with patch.dict(os.environ, CHIEF_HC="/usr/bin/false"):
            polls = [call({"op": "poll", "root": str(self.s.root)}) for _ in range(2)]
        first, second = ([(e["id"].removeprefix("check-finished:"), e["payload"]["receipt"]) for e in reply["events"] if e["kind"] == "criterion.check_finished"]
                         for _, reply in polls)
        self.assertEqual(first, second)
        return first

    DIED = {"exit": None, "tail": "", "evidence": "no result: the check's process ended without one"}

    @unittest.skipUnless(Path("/proc/self/cmdline").exists(), "finds the process by its arguments")
    def test_a_long_criterion_whose_process_was_killed_wakes_the_chief_once_and_is_not_run_again(self):
        self.long_check("op-1")
        self.until(self.ran.exists)
        self.assertEqual([], self.told())
        self.kill()
        self.assertEqual([("op-1", self.DIED)], self.told())
        self.assertIsNone(acceptance.read(self.s, self.s.todo("work"))[0]["result"])
        self.long_check("op-1")  # the same request, its asker lost
        self.assertEqual("x\n", self.ran.read_text())
        self.long_check("op-2")
        self.until(lambda: self.ran.read_text() == "x\nx\n")
        self.assertEqual([("op-1", self.DIED)], self.told())
        self.go.touch()
        self.until(lambda: not check_jobs.alive(self.job()))
        self.assertEqual([("op-1", None), ("op-2", 0)], [(source, receipt["exit"]) for source, receipt in self.told()])
        self.long_check("op-1")
        self.assertEqual("x\nx\n", self.ran.read_text())
        self.assertFalse(check_jobs.alive(self.job()))

    @unittest.skipUnless(Path("/proc/self/cmdline").exists(), "finds the process by its arguments")
    def test_a_result_whose_event_was_not_sent_is_told_by_the_core(self):
        # Not the criterion's own command: only its event writes to the Store, and the test holds that up.
        self.long_check("op-1", [*self.slow, "other"])
        self.until(self.ran.exists)
        self.s.db.execute("BEGIN IMMEDIATE")
        real = check_jobs.alive

        def ending(job):  # all of this happens while the Core looks at the job
            self.go.touch()
            self.until((job / check_jobs.RESULT).exists)
            os.killpg(self.runner(), signal.SIGKILL)
            self.until(lambda: not real(job))
            self.s.db.execute("ROLLBACK")
            return False
        with patch.object(check_jobs, "alive", ending):
            check_jobs.reconcile(self.s)
        self.assertEqual([("op-1", {"exit": 0, "tail": "done"})], self.told())

    def test_replaying_a_running_check_after_a_commit_keeps_the_original_job(self):
        self.long_check("op-1")
        self.until(self.ran.exists)
        subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "next"], cwd=self.plan["worktree"], check=True)
        self.long_check("op-1")
        self.go.touch()
        self.until(lambda: not any(check_jobs.alive(p.parent) for p in (self.s.root / "checks").glob("*/job.json")))
        self.assertEqual("x\n", self.ran.read_text())
        self.assertEqual(["op-1"], [source for source, _ in self.told()])

    def test_a_check_that_could_not_be_recorded_wakes_the_chief(self):
        self.long_check("op-1")
        self.until(self.ran.exists)
        self.s.db.execute("ALTER TABLE criterion_evidence RENAME TO away")
        self.go.touch()
        self.until(lambda: not check_jobs.alive(self.job()))
        self.s.db.execute("ALTER TABLE away RENAME TO criterion_evidence")
        self.assertIn("no such table", (self.job() / "runner.log").read_text())
        self.assertEqual([("op-1", self.DIED)], self.told())

    def test_a_check_that_ends_as_its_asker_leaves_is_told_once(self):
        real = check_jobs.follow

        def left(*args, **options):
            got = real(*args, **options)
            self.go.touch()
            self.until(lambda: not check_jobs.alive(self.job()))
            return got
        with patch.object(check_jobs, "follow", left):
            self.long_check("op-1")
        self.assertEqual([("op-1", 0)], [(source, receipt["exit"]) for source, receipt in self.told()])

    @unittest.skipUnless(Path("/proc/self/cmdline").exists(), "finds the process by its arguments")
    def test_a_job_that_starts_again_is_not_taken_for_the_dead_one(self):
        self.long_check("op-1")
        self.kill()
        real, seen = handoff.atomic_json, []

        def write(path, value):
            real(path, value)
            check_jobs.reconcile(self.s)
            seen.append(path.name)
        with patch.object(handoff, "atomic_json", write):
            self.long_check("op-2")
        self.assertIn(check_jobs.SPEC, seen)
        self.assertEqual([("op-1", self.DIED)], self.told(), "asked again before a poll, the first request is still answered")

    @unittest.skipUnless(Path("/proc/self/cmdline").exists(), "finds the process by its arguments")
    def test_a_dead_check_of_an_ended_or_unknown_todo_wakes_nobody(self):
        self.long_check("op-1")
        self.kill()
        spec = json.loads((self.job() / check_jobs.SPEC).read_text())
        gone = self.s.root / "checks/gone"
        gone.mkdir()
        handoff.atomic_json(gone / check_jobs.SPEC, {**spec, "todo": "gone", "record": "op-gone"})
        (gone / check_jobs.DETACHED).touch()
        self.s.db.execute("UPDATE todos SET status='cancelled'")
        self.assertEqual([], self.told())
        self.assertEqual([("check-finished:op-1", 1)], [tuple(r.values()) for r in self.s.rows("SELECT id,settled FROM inbox WHERE kind='criterion.check_finished'")])

    @unittest.skipUnless(Path("/proc/self/cmdline").exists(), "finds the process by its arguments")
    def test_a_native_driver_tells_its_chief_of_a_dead_check_too(self):
        self.assertTrue(check_jobs.criterion(self.s, "work", self.slow, self.plan["worktree"], wait=0, source="op-1")["running"])
        self.kill()
        for _ in range(2):
            cli.tick(self.s, HC("/usr/bin/false"))
        self.assertEqual([self.DIED], [decode(r["payload"])["receipt"] for r in self.s.rows("SELECT payload FROM inbox WHERE kind='criterion.check_finished'")])

    def test_a_request_whose_asker_was_lost_takes_the_result_it_already_has(self):
        self.go.touch()
        ask = lambda source: check_jobs.criterion(self.s, "work", self.slow, self.plan["worktree"], source=source)["exit"]
        self.assertEqual((0, 0, "x\n"), (ask("op-1"), ask("op-1"), self.ran.read_text()))
        self.assertEqual((0, "x\nx\n"), (ask("op-2"), self.ran.read_text()), "another request runs it anew")
        self.until(lambda: not check_jobs.alive(self.job()))
        check_jobs._settle(self.s, self.job())  # as a poll does that saw the job before it was asked for again
        self.assertIsNone(self.s.row("SELECT 1 FROM inbox WHERE kind='criterion.check_finished'"), "its asker already has the result")

    def test_a_failed_criterion_replays_its_receipt_even_after_a_new_request(self):
        argv = ["sh", "-c", 'echo x >> "$1"; test -e "$2"', "sh", str(self.ran), str(self.go)]
        ask = lambda source: check_jobs.criterion(self.s, "work", argv, self.plan["worktree"], source=source)["exit"]
        self.assertEqual(1, ask("op-1"))
        self.go.touch()
        self.assertEqual((1, "x\n"), (ask("op-1"), self.ran.read_text()))
        self.assertEqual((0, "x\nx\n"), (ask("op-2"), self.ran.read_text()))
        self.assertEqual((1, "x\nx\n"), (ask("op-1"), self.ran.read_text()))

        subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "next"], cwd=self.plan["worktree"], check=True)
        self.assertEqual((1, "x\nx\n"), (ask("op-1"), self.ran.read_text()))

    def test_another_request_after_a_failure_that_was_only_told_by_the_event_runs_the_command_anew(self):
        flag = self.d / "flag"
        argv = ["sh", "-c", 'echo x >> "$1"; until [ -e "$2" ] || [ ! -e "$1" ]; do sleep 0.05; done; test -e "$3"', "sh", str(self.ran), str(self.go), str(flag)]
        self.long_check("op-1", argv)
        self.until(self.ran.exists)
        self.go.touch()
        self.until(lambda: not check_jobs.alive(self.job()))
        self.assertEqual([("op-1", 1)], [(source, receipt["exit"]) for source, receipt in self.told()])
        flag.touch()
        self.assertEqual(0, check_jobs.criterion(self.s, "work", argv, self.plan["worktree"], source="op-2")["exit"])
        self.assertEqual("x\nx\n", self.ran.read_text())

    def test_a_check_starts_although_somebody_looks_at_its_job_at_that_moment(self):
        real, looks = check_jobs.fcntl.flock, []

        def busy(file, how):
            if not looks and sys._getframe(1).f_code is check_jobs._start.__code__:
                looks.append(file)
                raise BlockingIOError
            return real(file, how)
        with patch.object(check_jobs.fcntl, "flock", busy):
            self.long_check("op-1")
        self.assertEqual(1, len(looks))
        self.until(self.ran.exists)

    def test_a_job_nobody_can_look_at_is_not_called_dead(self):
        self.long_check("op-1")
        self.until(self.ran.exists)
        with patch.object(check_jobs.fcntl, "flock", side_effect=OSError(24, "Too many open files")):
            check_jobs.reconcile(self.s)
        self.assertEqual([], self.told())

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
