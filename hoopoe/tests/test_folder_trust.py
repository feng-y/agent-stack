import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import goal_fixture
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

    def test_unadmitted_launch_does_not_change_native_config(self):
        before=self.cfg.read_bytes()
        self.assertIsNone(self.run_prepare())
        self.assertEqual(before,self.cfg.read_bytes())

    def test_pipeline_launch_supplies_its_own_exact_worktree_authority(self):
        from chief_time import handoff, pipeline
        self.s.db.execute("UPDATE todos SET mode='auto' WHERE id='work'")
        goal_fixture.grant(self.s,"work",["launch","worktree"])
        handoff.atomic_json(self.s.root / "thread.json", {"pipeline":pipeline.bind(pipeline.ROOK, "work")})
        g=self.s.activate({"address":"t-chief","core":"test-core","created_ms":1,"pid":1,
                           "foreground_pid":1,"app":"claude-code","session":None},auto=True)["generation"]
        a=self.admitted
        a["intent"]["argv"]=[str(self.exe)]
        self.assertIsNone(self.run_prepare())  # task authority alone does not grant an unadmitted launch
        self.s.prepare_action(g,"work",self.s.todo("work")["revision"],a["id"],"launch",a["target"],a["intent"])
        self.assertIsNone(self.run_prepare())  # only after begin_action
        self.s.begin_action(a["id"],g)
        self.assertEqual("granted",self.run_prepare())
        proof=json.loads(self.s.row("SELECT payload FROM inbox WHERE kind='worker.folder_trust'")["payload"])
        self.assertEqual("pipeline-launch",proof["authority"])
        self.assertEqual([self.tree]+["/different"],sorted(json.loads(self.cfg.read_bytes())["projects"],key=lambda x:x=="/different"))

    def test_bundle_does_not_offer_second_authorization_controls(self):
        from chief_time.cli import parser
        commands=next(x.choices for x in parser()._actions if isinstance(x.choices,dict))
        for obsolete in ("folder-trust-policy","pipeline-approval-policy","dispatch-permission-decide"):
            self.assertNotIn(obsolete,commands)
        self.assertIn("permission-show",commands)
        self.assertIn("grant-permission",commands)

    def test_symlink_config_not_modified(self):
        src = self.cfg.with_name(".linked.json")
        src.symlink_to(self.cfg)
        before = self.cfg.read_bytes()
        with self.assertRaises(OSError):
            folder_trust._write_claude(src, self.tree)
        self.assertEqual(before, self.cfg.read_bytes())

    def test_codex_trust_updates_only_exact_project(self):
        base = self.cfg.parent / "codex-home"
        base.mkdir(mode=0o700)
        cfg = base / "config.toml"
        cfg.write_text("[other]\nkeep = true\n")
        cfg.chmod(0o600)
        self.assertEqual("granted", folder_trust._write_codex(cfg, self.tree))
        text = cfg.read_text()
        self.assertIn("[other]\nkeep = true", text)
        self.assertIn("[projects.\"" + self.tree + "\"]\ntrust_level = \"trusted\"", text)
        self.assertEqual("already-trusted", folder_trust._write_codex(cfg, self.tree))
