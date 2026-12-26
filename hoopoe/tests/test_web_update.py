"""Updating from the page: it only asks for what `hoopoe-core update` does, apart from the service, and reads back what came of it."""
import fcntl
import json
import os
from pathlib import Path
import time
from unittest.mock import patch

from chief_time import core_bridge, release_update, web_update
import test_web_api


class WebUpdateTest(test_web_api.WebApiTest):
    def setUp(self):
        super().setUp()
        self.root = self.base / "install"
        self.core = self.root / "current/bin/hoopoe-core"
        self.core.parent.mkdir(parents=True)
        self.catalog.mkdir(parents=True, exist_ok=True)  # a running Core made it
        self.published = release_update.published
        for mock in (patch.object(release_update, "home", lambda: self.root), patch.object(release_update, "published", lambda **_: {"version": "v9.0.0"}),
                     patch.dict(web_update._latest, {"at": 0.0, "version": None})):
            mock.start()
            self.addCleanup(mock.stop)
        self.login()

    def program(self, text):
        self.core.write_text("#!/bin/sh\n" + text)
        self.core.chmod(0o700)

    def ended(self):
        for _ in range(100):
            state = self.request("machines/update")[1]
            if not state["running"]:
                return state
            time.sleep(0.05)
        self.fail("still running")

    def test_check_bypasses_cached_release_without_starting_an_update(self):
        self.assertEqual(self.request("machines/update")[1]["latest"], "v9.0.0")
        release = json.dumps({"version": "v9.0.1", "commit": "a"*40,
                              "files": dict.fromkeys((release_update.ARCHIVE, release_update.INSTALLER), "b"*64)})
        with (patch.dict(os.environ, {"HOOPOE_RELEASE_URL": ""}),
              patch.object(release_update, "published", self.published),
              patch.object(release_update, "_fetch", return_value=release) as fetch):
            self.assertEqual(self.request("machines/check-update", {}, origin="https://example.invalid")[0], 403)
            self.assertEqual(self.request("machines/check-update", {})[:2], (200, {"latest":"v9.0.1","running":False,"failed":False,"text":""}))
            self.assertIn("release.json?", fetch.call_args.args[0])
            self.assertEqual(self.request("machines/update")[1]["latest"], "v9.0.1")
            fetch.side_effect = release_update.UpdateError("offline")
            self.assertIsNone(self.request("machines/check-update", {})[1]["latest"])
            fetch.side_effect = None
            self.assertEqual(self.request("machines/check-update", {})[1]["latest"], "v9.0.1")
        self.assertFalse((self.catalog / web_update.LOG).exists())

    def test_this_machine_is_updated_apart_from_the_service_and_the_page_reads_the_outcome(self):
        self.assertEqual(self.request("machines/update")[1], {"latest": "v9.0.0", "running": False, "text": "", "failed": False})
        self.program('sleep 0.4; echo "$@"')
        self.assertEqual(self.request("machines/update", {"key": "local", "version": "v9.0.0"})[:2], (200, {"started": True}))
        self.assertEqual(self.request("machines/update", {"key": "local", "version": "v9.0.0"})[0], 200)
        state = self.ended()
        self.assertFalse(state["failed"])
        self.assertIn("正在更新到 v9.0.0", state["text"])
        self.assertEqual(state["text"].splitlines()[-1], "update --yes --version v9.0.0")
        self.program("echo 读不了 3 个现有任务 >&2; exit 1")
        self.request("machines/update", {"key": "local", "version": "v9.0.0"})
        state = self.ended()
        self.assertEqual((state["text"].splitlines()[-1], state["failed"]), ("读不了 3 个现有任务", True))
        self.assertRegex(state["text"], r"v9\.0\.0.*\d\d:\d\d")

    def test_the_page_follows_the_lock_holder_even_after_a_long_silence(self):
        log = self.catalog / web_update.LOG
        log.write_text("正在安装 v8.0.0…\n")
        os.utime(log, (time.time() - 3600,) * 2)
        with (self.root / ".update.lock").open("w") as lock, patch.object(web_update.subprocess, "Popen") as spawn:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = self.request("machines/update")[1]
            self.assertTrue(state["running"])
            self.assertFalse(state["failed"])
            self.assertIn("正在安装 v8.0.0", state["text"])
            self.assertEqual(self.request("machines/update", {"key": "local", "version": "v9.0.0"})[0], 200)
            spawn.assert_not_called()
            self.assertEqual(log.read_text(), "正在安装 v8.0.0…\n")
        self.assertTrue(self.request("machines/update")[1]["failed"])

    def test_an_update_that_died_does_not_block_the_next(self):
        log = self.catalog / web_update.LOG
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("正在更新\n")
        self.assertTrue(self.request("machines/update")[1]["running"])
        os.utime(log, (time.time() - 3600,) * 2)
        self.assertEqual([self.request("machines/update")[1][k] for k in ("running", "failed")], [False, True])

    def test_another_machine_says_what_happened_and_nothing_else_is_accepted(self):
        with patch.object(core_bridge, "run", return_value={"ok": False, "text": "读不了"}) as run:
            self.assertEqual(self.request("machines/update", {"key": "dev", "version": "v9.0.0"})[1], {"ok": False, "text": "读不了"})
            run.assert_called_once_with("update-peer", "dev", "v9.0.0", timeout=350)
            for body in ({"key": "dev", "version": "v9.0.0; rm"}, {"key": "-x", "version": "v9.0.0"}):
                self.assertEqual(self.request("machines/update", body)[0], 400)
            self.assertEqual(run.call_count, 1)
        self.assertEqual(self.request("machines/update", {"key": "dev", "version": "v9.0.0"}, origin="https://example.invalid")[0], 403)

    def test_a_workspace_is_reconnected_only_from_this_machine(self):
        with patch.object(core_bridge, "run", return_value={"ok": True, "text": ""}) as run:
            self.assertEqual(self.request("machines/reconnect", {"key": "dev"})[:2], (200, {"ok": True, "text": ""}))
            run.assert_called_once_with("reconnect-peer", "dev", timeout=45)
            self.assertEqual([self.request("machines/reconnect", {"key": k})[0] for k in ("local", "-x")], [400, 400])
            self.assertEqual(self.request("machines/reconnect", {"key": "dev"}, origin="https://example.invalid")[0], 403)
            self.assertEqual(run.call_count, 1)

    def test_an_unreadable_release_page_is_no_error(self):
        def fail(**_):
            raise release_update.UpdateError("下载失败")
        with patch.object(release_update, "published", fail):
            self.assertIsNone(self.request("machines/update")[1]["latest"])


# The tests it inherits run in their own file.
for name in [n for n in dir(test_web_api.WebApiTest) if n.startswith("test_")]:
    setattr(WebUpdateTest, name, None)
del name, test_web_api
