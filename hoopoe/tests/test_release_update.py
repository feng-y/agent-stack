"""Updating: verify before installing, never switch to a release that cannot read the tasks, and come back when it does not serve."""
import hashlib
import json
import os
from pathlib import Path
import plistlib
import sys
from threading import Barrier
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from chief_time import autostart, release_update as update, service, web_update

OLD, NEW = "a" * 40, "b" * 40


class UpdateTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.add(OLD)
        update._switch(self.root, OLD)
        self.site = self.root / "site"
        self.site.mkdir()
        self.publish()
        self.said, self.restarts, self.service = [], [], None
        for mock in (patch.object(update, "home", lambda: self.root), patch.dict(os.environ, {"HOOPOE_RELEASE_URL": self.site.as_uri()}),
                     patch.object(service, "running", lambda catalog: self.service), patch.object(service, "_unrecorded", lambda catalog: None)):
            mock.start()
            self.addCleanup(mock.stop)
        os.environ.pop("HC_TERMINAL_ID", None)

    def add(self, commit, unreadable=0):
        folder = self.root / "releases" / commit / "bin"
        folder.mkdir(parents=True)
        core = folder / "hoopoe-core"
        core.write_text(f"#!/bin/sh\necho '{{\"tasks\":{{\"unreadable\":{unreadable}}}}}'\nexit 3\n")
        core.chmod(0o700)
        (folder.parent / "release-id").write_text(commit + "\n")

    def publish(self, **over):
        files = {name: hashlib.sha256(name.encode()).hexdigest() for name in (update.ARCHIVE, update.INSTALLER)}
        for name in files:
            (self.site / name).write_text(name)
        (self.site / "release.json").write_text(json.dumps({"version": "v0.2.0", "commit": NEW, "files": files, **over}))

    def change(self, **args):
        return update.change(self.root / "goals", say=self.said.append, **{"agree": lambda question: True, **args})

    def restarting(self, *problems):
        answers = iter(problems)
        def restart(catalog, root, commit, seen):
            self.restarts.append(commit)
            return next(answers)
        return patch.object(update, "_restart", restart)

    def test_update_and_rollback_move_one_link_and_remember_the_other(self):
        self.assertEqual(self.change(check=True), 0)
        self.assertIn("有新版本：v0.2.0", self.said[-1])
        self.assertEqual(update.current(self.root), OLD)
        self.add(NEW)
        self.service = {"manager": "launchd", "pid": 1, "origin": "http://127.0.0.1:1", "release": OLD}
        with self.restarting(None, None):
            self.change()
            self.assertEqual((update.current(self.root), self.restarts), (NEW, [NEW]))
            self.change()
            self.assertIn("已经是最新", self.said[-1])
            self.change(rollback=True)
        self.assertEqual((update.current(self.root), self.restarts), (OLD, [NEW, OLD]))

    def test_another_update_can_finish_while_the_terminal_waits(self):
        self.add(NEW)

        def confirm(question):
            self.change()
            return True

        self.change(agree=confirm)
        self.assertEqual(update.current(self.root), NEW)
        self.assertEqual((self.root / "previous").read_text().strip(), OLD)
        self.assertIn("已经是最新", self.said[-1])

    def test_a_confirmation_cannot_overwrite_a_different_update_or_rollback_target(self):
        newer = "c" * 40
        self.add(NEW)
        self.add(newer)
        with self.assertRaisesRegex(update.UpdateError, "已变"):
            self.change(agree=lambda _: update._switch(self.root, newer) or True)
        self.assertEqual(update.current(self.root), newer)
        previous = self.root / "previous"
        previous.write_text(OLD)
        with self.assertRaisesRegex(update.UpdateError, "已变"):
            self.change(rollback=True, agree=lambda _: previous.write_text(NEW))
        self.assertEqual(update.current(self.root), newer)

    def test_a_busy_update_identifies_its_target_and_start_time(self):
        self.add(NEW)

        def check_owner(root, release):
            with self.assertRaisesRegex(update.UpdateError, r"v0\.2\.0.*\d{4}-\d\d-\d\d \d\d:\d\d:\d\d"):
                self.change()

        with patch.object(update, "_install", check_owner):
            self.change()
        self.assertIsNone(update.updating(self.root))

    def test_a_terminal_cannot_overwrite_a_web_update_waiting_for_release_metadata(self):
        self.add(NEW)
        catalog = self.root / "goals"
        catalog.mkdir()
        with patch.object(web_update, "_launch"):
            web_update.start(catalog, "v9.0.0")
        log = catalog / web_update.LOG
        original = log.read_text()
        with self.assertRaisesRegex(update.UpdateError, r"v9\.0\.0.*\d\d:\d\d"):
            self.change()
        self.assertEqual(log.read_text(), original)
        self.assertEqual(update.current(self.root), OLD)

    def test_the_page_reports_a_terminal_failure_after_the_lock_is_released(self):
        self.add(NEW, unreadable=1)
        catalog = self.root / "goals"
        catalog.mkdir()
        log = catalog / web_update.LOG
        log.write_text("旧进度\n")
        os.utime(log, (1, 1))
        with self.assertRaisesRegex(update.UpdateError, "读不了"):
            self.change()
        with patch.object(web_update, "latest", return_value=None):
            state = web_update.state(catalog)
        self.assertTrue(state["failed"])
        self.assertIn("读不了 1 个现有任务", state["text"])
        self.assertIn("v0.2.0", state["text"])
        self.assertNotIn("旧进度", state["text"])

    def test_it_says_from_which_version_to_which_and_waits_for_a_yes(self):
        self.add(NEW)
        (self.root / "releases" / OLD / "release-version").write_text("v0.1.0\n")
        self.service = {"manager": "launchd", "pid": 1, "origin": "http://127.0.0.1:1", "release": OLD}
        asked = []
        with self.restarting():
            self.assertEqual(self.change(agree=lambda question: asked.append(question)), 0)
        self.assertEqual((asked, self.said), (["从 v0.1.0 (aaaaaaaa) 更新到 v0.2.0 (bbbbbbbb)，会重启服务。"], ["没有更新"]))
        with patch.object(sys, "stdin") as typed:
            typed.isatty.return_value = False
            with self.assertRaisesRegex(update.UpdateError, "加 --yes"):
                self.change(agree=update.ask)
            typed.isatty.return_value = True
            for answer, agreed in (("", False), ("n", False), ("Y", True), (EOFError, False), (KeyboardInterrupt, False)):
                with patch("builtins.input", side_effect=[answer]), patch("builtins.print"):
                    self.assertEqual(update.ask("?"), agreed, answer)
        self.assertEqual((update.current(self.root), self.restarts), (OLD, []))

    def test_parallel_downloads_verify_both_files_before_execution(self):
        ready = Barrier(2, timeout=5)
        fetch = update._fetch
        release = update.published()
        def download(url, limit):
            ready.wait()
            return fetch(url, limit)
        (self.site / update.INSTALLER).write_text("changed")
        with patch.object(update, "_fetch", download), patch.object(update.subprocess, "run") as execute:
            with self.assertRaisesRegex(update.UpdateError, "校验值不符"):
                update._install(self.root, release)
            execute.assert_not_called()
        self.assertFalse(list(self.root.glob(".update-*")))

    def test_nothing_is_switched_unless_the_new_release_is_whole_and_reads_every_task(self):
        with self.assertRaisesRegex(update.UpdateError, "安装失败"):
            self.change()  # digests match, but this archive is not a release
        (self.site / update.ARCHIVE).write_text("tampered")
        with self.assertRaisesRegex(update.UpdateError, "校验值不符"):
            self.change()
        for bad in ({"commit": "../x"}, {"version": "latest"}, {"files": {}}):
            self.publish(**bad)
            with self.assertRaisesRegex(update.UpdateError, "发布信息格式不对"):
                self.change()
        self.publish()
        self.add(NEW, unreadable=26)
        with self.assertRaisesRegex(update.UpdateError, "读不了 26 个现有任务"):
            self.change()
        (self.root / "releases" / NEW / "bin/hoopoe-core").write_text("#!/bin/sh\nexit 1\n")
        with self.assertRaisesRegex(update.UpdateError, "不能检查现有任务"):
            self.change()
        self.assertEqual(update.current(self.root), OLD)
        self.assertFalse((self.root / "previous").exists())
        self.assertEqual([p.name for p in self.root.glob(".update-*")], [])

    def test_a_release_that_does_not_serve_is_taken_back(self):
        self.add(NEW)
        self.service = {"manager": "launchd", "pid": 1, "origin": "http://127.0.0.1:1", "release": OLD}
        with self.restarting("没有启动", None), self.assertRaisesRegex(update.UpdateError, "没有启动\n已退回"):
            self.change()
        self.assertEqual((update.current(self.root), self.restarts), (OLD, [NEW, OLD]))
        self.assertFalse((self.root / "previous").exists())

    def test_a_service_it_cannot_start_again_is_left_alone(self):
        self.add(NEW)
        for manager, env, reason in ((None, {}, "先停掉它"), ("hoopoe-core", {"HC_TERMINAL_ID": "t1"}, "hc 终端"),
                                     ("hoopoe-core", {"HOOPOE_NATIVE_WORKER": "1"}, "native Worker")):
            self.service = {"manager": manager, "pid": 1, "origin": "http://127.0.0.1:1", "release": OLD}
            with patch.dict(os.environ, env), self.restarting(), self.assertRaisesRegex(update.UpdateError, reason):
                self.change()
        self.assertEqual((update.current(self.root), self.restarts), (OLD, []))


class AutostartTests(unittest.TestCase):
    def test_definitions_keep_the_data_directory_and_quote_paths(self):
        env = {"PATH": "/usr/bin", "CHIEF_TIME_CATALOG": '/data/a "b" 100%/$x', "SECRET_TOKEN": "no"}
        args = (Path("/home/me/my apps/hoopoe-core"), 8765, Path("/s/start.url"), Path("/s/core.log"))
        with patch.dict(os.environ, env, clear=True):
            with patch.object(sys, "platform", "darwin"):
                mac = plistlib.loads(autostart._definition(*args))
            with patch.object(sys, "platform", "linux"):
                unit = autostart._definition(*args).decode()
        self.assertEqual(mac["ProgramArguments"], ["/home/me/my apps/hoopoe-core", "serve", "--port", "8765", "--start-file", "/s/start.url"])
        self.assertEqual(mac["EnvironmentVariables"], {"PATH": "/usr/bin", "CHIEF_TIME_CATALOG": env["CHIEF_TIME_CATALOG"], "HOOPOE_MANAGER": "launchd"})
        self.assertEqual((mac["KeepAlive"], mac["RunAtLoad"], mac["Umask"]), (True, True, 0o077))
        self.assertIn("[Unit]\nDescription=Hoopoe\nStartLimitIntervalSec=0\n", unit)
        self.assertIn('ExecStart="/home/me/my apps/hoopoe-core" "serve"', unit)
        self.assertIn('Environment="CHIEF_TIME_CATALOG=/data/a \\"b\\" 100%%/$x"', unit)
        self.assertIn("\nKillMode=process\n", unit)
        self.assertNotIn("SECRET", unit + str(mac))


if __name__ == "__main__":
    unittest.main()
