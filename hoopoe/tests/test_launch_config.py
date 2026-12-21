import contextlib
import io
import os
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from chief_time import cli
from chief_time.bridge import HCError
from chief_time.launch_config import refusal, resolve
from chief_time.store import Store


class LaunchConfigTests(unittest.TestCase):
    def test_default_keeps_the_workspace_entry_and_configuration(self):
        with TemporaryDirectory() as directory:
            argv, receipt = resolve(["/opt/codex", "--no-daemon"], directory)
        self.assertEqual(argv, ["/opt/codex", "--no-daemon"])
        self.assertEqual(receipt["effective_entry_point"], "/opt/codex")
        self.assertEqual(receipt["model"], None)
        self.assertEqual(receipt["sandbox_provenance"], "workspace")
        self.assertEqual(receipt["approval_provenance"], "workspace")
        self.assertEqual(receipt["overrides"], {})

    def test_explicit_model_override_records_value_and_source(self):
        with TemporaryDirectory() as directory:
            argv, receipt = resolve(["/opt/codex", "--no-daemon", "--model", "old"], directory,
                                    source="runtime:development", model="new", model_source="pipeline")
        self.assertEqual(argv, ["/opt/codex", "--no-daemon", "--model", "new"])
        self.assertEqual(receipt["model"], "new")
        self.assertEqual(receipt["overrides"], {"model": {"value": "new", "source": "pipeline"}})

    def test_argv_sandbox_and_approval_are_not_reported_as_workspace(self):
        cases = [
            (["/opt/codex", "--no-daemon"], ("workspace", None), ("workspace", None)),
            (["/opt/codex", "--no-daemon", "-s", "read-only", "--ask-for-approval=never"],
             ("argv", "read-only"), ("argv", "never")),
            (["/opt/codex", "--no-daemon", "--dangerously-bypass-approvals-and-sandbox"],
             ("argv", "--dangerously-bypass-approvals-and-sandbox"),
             ("argv", "--dangerously-bypass-approvals-and-sandbox")),
            (["/opt/codex", "--no-daemon", "-c", "sandbox_mode=danger-full-access", "-c", "approval_policy=never"],
             ("argv", "sandbox_mode=danger-full-access"), ("argv", "approval_policy=never")),
            (["/opt/codex", "--no-daemon", "--profile", "ci"], ("argv", "--profile ci"), ("argv", "--profile ci")),
            (["/opt/claude", "--permission-mode", "bypassPermissions"], ("workspace", None), ("argv", "bypassPermissions")),
            (["/opt/claude", "--dangerously-skip-permissions"], ("workspace", None), ("argv", "--dangerously-skip-permissions")),
            (["/opt/claude", "--settings", '{"apiKeyHelper":"secret"}'], ("argv", "--settings"), ("argv", "--settings")),
        ]
        with TemporaryDirectory() as directory:
            for argv, sandbox, approval in cases:
                with self.subTest(argv=argv):
                    _, receipt = resolve(argv, directory)
                    self.assertEqual((receipt["sandbox_provenance"], receipt["sandbox"]), sandbox)
                    self.assertEqual((receipt["approval_provenance"], receipt["approval"]), approval)
                    self.assertNotIn("secret", repr(receipt))

    def test_host_refusal_is_retained_without_a_policy_retry(self):
        error = HCError("repository refused launch", "repository_refused")
        evidence = refusal(error, {"effective_entry_point": "/opt/codex", "cwd": "/repo"})
        self.assertEqual(evidence["error"], "repository refused launch")
        self.assertEqual(evidence["source"], "host")
        self.assertEqual(evidence["kind"], "repository_refused")
        self.assertEqual(evidence["launch"]["cwd"], "/repo")


class DefaultLaunchTests(unittest.TestCase):
    def test_launch_without_override_or_development_binding_is_refused(self):
        with TemporaryDirectory() as directory:
            s = Store(directory)
            self.addCleanup(s.close)
            g = s.activate({"address": "t1", "machine": "", "core": "c", "pid": 100}, auto=True)["generation"]
            s.create_todo("work", "implement", "verify", ["launch"], auto=True)
            s.save_launch_profile("chief", ["claude"])
            launched = []

            class FakeHC:
                def launch(self, *args):
                    launched.append(args)
                    return {"address": "t2"}

            argv = ["chief-time", "--root", directory, "launch", "work", "--generation", str(g),
                    "--revision", str(s.todo("work")["revision"]), "--cwd", directory]
            err = io.StringIO()
            with mock.patch.object(cli, "HC", FakeHC), mock.patch.object(cli.identity, "reconcile"), \
                 mock.patch.object(cli, "actor"), mock.patch.object(cli, "reconcile_launches"), \
                 mock.patch.object(sys, "argv", argv), \
                 mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t1"}), \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                code = cli.main()
            self.assertEqual(2, code)
            self.assertIn("no development runtime is bound", err.getvalue())
            self.assertEqual([], launched)
            self.assertEqual([], s.rows("SELECT id FROM actions"))


if __name__ == "__main__":
    unittest.main()
