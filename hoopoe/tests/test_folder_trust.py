import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from chief_time import execution_choices, folder_trust, lifecycle, runtime_catalog
from chief_time.store import Store
from test_lifecycle import make_repo


class FolderTrustTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.catalog = base / "catalog"
        self.s = Store(self.catalog / "goal")
        self.addCleanup(self.s.close)
        self.s.create_todo("work", "implement", "verify", ["launch"])
        repo, commit = make_repo(str(base))
        self.repo = str(Path(repo).resolve())
        self.tree = str(self.s.root / "worktrees" / "fixture")
        lifecycle.create_worktree(self.s, "work", self.repo, commit, "fixture", authorization="operator")
        self.exe = base / "claude"
        self.exe.write_text("#!/bin/sh\nexit 0\n")
        self.exe.chmod(0o700)
        with patch.object(execution_choices, "executable", return_value=str(self.exe)):
            self.ref = execution_choices.ensure_choice(self.catalog, "native:claude-code", "sonnet")
        self.cfg = base / ".claude.json"
        self.cfg.write_text('{"other":{"keep":true},"projects":{"/different":{"hasTrustDialogAccepted":false}}}')
        self.cfg.chmod(0o600)
        self.admitted = {"id": "launch-one", "todo_id": "work", "target": {"cwd": self.tree, "machine": None},
                         "intent": {"runtime": {"kind": "claude-code", "source": "native",
                                                "role": "development", "ref": self.ref}}}

    def run_prepare(self):
        with patch.object(folder_trust, "_claude_config", return_value=self.cfg):
            return folder_trust.prepare(self.s, self.admitted)

    def test_default_does_not_write_and_exact_authorization_is_idempotent(self):
        before = self.cfg.read_bytes()
        self.assertEqual([], folder_trust.policy(self.catalog, "show")["rules"])
        self.assertIsNone(self.run_prepare())
        self.assertEqual(before, self.cfg.read_bytes())
        folder_trust.policy(self.catalog, "allow", self.repo, self.ref)
        self.assertEqual("granted", self.run_prepare())
        self.assertEqual("already-trusted", self.run_prepare())
        data = json.loads(self.cfg.read_bytes())
        self.assertEqual({"keep": True}, data["other"])
        self.assertEqual({"/different": {"hasTrustDialogAccepted": False},
                          self.tree: {"hasTrustDialogAccepted": True}}, data["projects"])
        self.assertEqual(1, len(self.s.rows("SELECT id FROM inbox WHERE kind='worker.folder_trust'")))
        folder_trust.policy(self.catalog, "revoke", self.repo, self.ref)
        self.assertIsNone(self.run_prepare())

    def test_repo_settings_remote_checkout_and_locked_config_do_not_gain_trust(self):
        folder_trust.policy(self.catalog, "allow", self.repo, self.ref)
        before = self.cfg.read_bytes()
        lock = self.cfg.with_name(self.cfg.name + ".lock")
        lock.mkdir()
        self.assertEqual("config-busy", self.run_prepare())
        self.assertTrue(lock.is_dir())
        lock.rmdir()
        hook_file = Path(self.tree) / ".mcp.json"
        hook_file.write_text("{}")
        self.assertEqual("repository-settings-need-review", self.run_prepare())
        hook_file.unlink()
        self.admitted["target"]["cwd"] = self.repo
        self.assertIsNone(self.run_prepare())
        self.admitted["target"].update(cwd=self.tree, machine="other")
        self.assertIsNone(self.run_prepare())
        self.assertEqual(before, self.cfg.read_bytes())

    def test_wrapper_needs_owner_selected_native_config(self):
        wrapper = runtime_catalog.register(self.catalog, "iscc-test", "claude-code", str(self.exe), [])
        with self.assertRaisesRegex(Exception, "explicitly selected"):
            folder_trust.policy(self.catalog, "allow", self.repo, wrapper["ref"])
        folder_trust.policy(self.catalog, "allow", self.repo, wrapper["ref"], str(self.cfg))
        self.admitted["intent"]["runtime"].update(source="custom", ref=wrapper["ref"])
        self.assertEqual("granted", self.run_prepare())
        self.assertTrue(json.loads(self.cfg.read_bytes())["projects"][self.tree]["hasTrustDialogAccepted"])

    def test_symlink_config_not_modified(self):
        src = self.cfg.with_name(".linked.json")
        src.symlink_to(self.cfg)
        before = self.cfg.read_bytes()
        with self.assertRaises(OSError):
            folder_trust._write_claude(src, self.tree)
        self.assertEqual(before, self.cfg.read_bytes())
