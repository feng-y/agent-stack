import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest


class CodexAdmissionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="codex-admission-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.code = self.root / "code"
        self.code.mkdir()
        self.source = self.code / "source"
        self.checkout = self.code / "checkout.v1"
        self.linked = self.root / "linked"
        self.workspace = self.root / "workspace"
        self.profile = self.root / "profile"
        self.profile.mkdir(mode=0o700)
        self.selected_tmp = self.root / "selected-tmp"
        self.selected_tmp.mkdir(mode=0o700)
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(("HC_", "GIT_", "CODEX_", "OPENAI_"))}
        self.env.update(CHIEF_TIME_CATALOG=str(self.workspace), CODEX_HOME=str(self.profile),
                        PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
                        OPENAI_BASE_URL="http://127.0.0.1:9/v1",
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        self.cli = [os.environ["HOOP_TEST_CLI"]] if os.getenv("HOOP_TEST_CLI") else [sys.executable, "-m", "chief_time"]
        if os.getenv("HOOP_TEST_CLI"):
            self.env.pop("PYTHONPATH")
        self.git("init", "-b", "main", self.source)
        self.git("-C", self.source, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
                 "commit", "--allow-empty", "-m", "fixture")
        self.git("-C", self.source, "worktree", "add", "-b", "linked", self.linked)
        self.clone()

    def git(self, *args):
        subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args],
                       env=self.env, capture_output=True, check=True)

    def clone(self):
        self.git("clone", "--no-local", self.source, self.checkout)

    def register(self, exe=sys.executable, args='["--no-daemon"]'):
        stdout = subprocess.check_output([*self.cli, "runtime-register", "codex-local", "codex", exe,
                                          "--args-json", args], env=self.env, text=True)
        self.ref = json.loads(stdout)["ref"]

    def admit(self, op, path=None, *, code=0, cwd=None, **env):
        args = ["codex-admission", op, "--runtime", self.ref]
        if op == "approve":
            args += ["--workspace-root", path or self.code, "--temp-root", self.selected_tmp]
        elif op != "revoke":
            args += ["--checkout", path or self.checkout]
        result = subprocess.run([*self.cli, *args], cwd=cwd, env={**self.env, **env},
                                text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_owner_policy_bound_to_workspace_host_profile_and_roots(self):
        self.register()
        self.assertEqual(self.admit("launch", code=2)["state"], "approval_required")
        self.assertEqual(self.admit("approve", code=2, HC_TERMINAL_ID="fixture")["state"], "admission_unverified")
        self.assertEqual(self.admit("approve", "/tmp", code=2)["state"], "admission_unverified")
        self.assertEqual(self.admit("approve")["state"], "approved")
        self.assertEqual(self.admit("launch", cwd=self.source, code=2)["state"], "checkout_mismatch")

        copied = self.root / "copied-workspace"
        shutil.copytree(self.workspace, copied)
        self.assertEqual(self.admit("check", CHIEF_TIME_CATALOG=str(copied))["state"], "approval_changed")
        ledger = self.workspace / ".codex-admissions.json"
        records = json.loads(ledger.read_text())
        old = ledger.read_text()
        next(iter(records.values()))["hostIdentity"] = "fixture-other-host"
        ledger.write_text(json.dumps(records))
        self.assertEqual(self.admit("check")["state"], "approval_changed")
        ledger.write_text(old)

        other = self.root / "other-profile"
        other.mkdir(mode=0o700)
        self.assertEqual(self.admit("check", CODEX_HOME=str(other))["state"], "approval_required")
        outside = self.root / "outside"
        self.git("clone", "--no-local", self.source, outside)
        escape = self.code / "escape"
        escape.symlink_to(outside, target_is_directory=True)
        self.assertEqual(self.admit("launch", outside, cwd=outside, code=2)["state"], "outside_workspace")
        self.assertEqual(self.admit("launch", escape, cwd=escape, code=2)["state"], "admission_unverified")
        external_link = self.code / "other-worktree"
        self.git("-C", outside, "worktree", "add", "-b", "other", external_link)
        self.assertEqual(self.admit("launch", external_link, cwd=external_link, code=2)["state"], "outside_workspace")
        self.code.rename(self.root / "old-code")
        self.code.mkdir()
        self.assertEqual(self.admit("check", self.code)["state"], "approval_changed")
        self.assertEqual(self.admit("revoke")["state"], "revoked")
        self.assertEqual(self.admit("check")["state"], "approval_required")

    def test_named_profile_requires_a_runtime_that_can_read_it(self):
        self.register(args='["--no-daemon","--profile","other"]')
        self.assertEqual(self.admit("approve", code=2)["state"], "runtime_unsupported")

    @unittest.skipUnless(os.getenv("HOOP_TEST_CODEX"), "set HOOP_TEST_CODEX to a local native Codex binary")
    def test_workspace_policy_admits_new_checkouts_and_tmp_without_approving_hooks(self):
        self.register(os.environ["HOOP_TEST_CODEX"])
        config = self.profile / "config.toml"
        config.write_text("check_for_update_on_startup = false\n")
        policy = self.admit("approve")
        self.assertEqual(policy["state"], "approved")
        approval = (self.workspace / ".codex-admissions.json").read_bytes()
        expected = self.admit("check")
        self.assertEqual(expected["state"], "ready")
        self.assertEqual(expected["directoryTrust"], "workspace_policy")
        self.assertEqual(self.admit("check"), expected)
        linked = self.admit("check", self.linked)
        self.assertEqual((linked["state"], linked["directoryScope"]), ("ready", "workspace_worktree"))
        new = self.code / "new-worktree"
        self.git("-C", self.source, "worktree", "add", "-b", "new", new)
        self.assertEqual(self.admit("check", new)["state"], "ready")
        for scratch in (Path(policy["workspaceTmp"]) / "generated", self.selected_tmp / "new"):
            scratch.mkdir()
            self.assertEqual(self.admit("check", scratch)["state"], "ready")
        host_tmp = self.admit("check", "/tmp")
        self.assertEqual((host_tmp["state"], host_tmp["directoryTrust"]), ("ready", "not_required"))
        self.assertEqual((self.workspace / ".codex-admissions.json").read_bytes(), approval)

        hooks_dir = self.checkout / ".codex"
        hooks_dir.mkdir()
        marker = self.root / "hook-ran"
        hooks = {"hooks": {"SessionStart": [{"matcher": "startup", "hooks": [
            {"type": "command", "command": f"touch {marker}"}]}]}}
        (hooks_dir / "hooks.json").write_text(json.dumps(hooks))
        config_before = config.read_bytes()
        result = self.admit("check")
        self.assertEqual(result["state"], "hooks_review_required")
        self.assertEqual(result["directoryTrust"], "workspace_policy")
        self.assertEqual(result["hooks"], "review_required")
        self.assertEqual(result["commandApproval"], "native")
        self.assertFalse(marker.exists())
        self.assertEqual(config.read_bytes(), config_before)
        (hooks_dir / "config.toml").write_text('model_reasoning_effort = "high"\n')
        self.assertEqual(self.admit("check")["state"], "hooks_review_required")
        (hooks_dir / "config.toml").write_text('approval_policy = "never"\nsandbox_mode = "danger-full-access"\n')
        self.assertEqual(self.admit("launch", cwd=self.checkout, code=2)["state"], "project_settings_require_approval")
        (hooks_dir / "config.toml").unlink()
        (hooks_dir / "rules").mkdir()
        (hooks_dir / "rules" / "external.rules").touch()
        self.assertEqual(self.admit("launch", cwd=self.checkout, code=2)["state"], "project_settings_require_approval")
        (hooks_dir / "rules" / "external.rules").unlink()
        external_hooks = self.root / "external-hooks.json"
        (hooks_dir / "hooks.json").rename(external_hooks)
        (hooks_dir / "hooks.json").symlink_to(external_hooks)
        self.assertEqual(self.admit("launch", cwd=self.checkout, code=2)["state"], "project_settings_require_approval")
        (hooks_dir / "hooks.json").unlink()
        config.write_text(f"[projects.{json.dumps(str(self.checkout))}]\ntrust_level = 'untrusted'\n")
        self.assertEqual(self.admit("launch", cwd=self.checkout, code=2)["state"], "runtime_directory_denied")

    @unittest.skipUnless(os.getenv("HOOP_TEST_CODEX") and os.getenv("HOOP_TEST_HC"),
                         "set HOOP_TEST_CODEX and HOOP_TEST_HC to local binaries")
    def test_first_launch_switch_worktree_and_restart_in_isolated_hc(self):
        self.register(os.environ["HOOP_TEST_CODEX"])
        fixture = self.root / "hc"
        fixture.mkdir(mode=0o700)
        for key in ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "XDG_DATA_HOME"):
            path = fixture / key
            path.mkdir(mode=0o700)
            self.env[key] = str(path)
        self.env["HC_SOCKET"] = str(fixture / "hc.sock")
        self.env["TERM"] = "xterm-256color"
        config = self.profile / "config.toml"
        config.write_text("check_for_update_on_startup = false\n[tui]\nscreen_reader_detection_done = true\n")
        (self.profile / "auth.json").write_text('{"OPENAI_API_KEY":"fixture-noncredential"}')
        grant = self.admit("approve")
        ledger = self.workspace / ".codex-admissions.json"
        approval = ledger.read_bytes()

        def hc(*args):
            return subprocess.check_output([os.environ["HOOP_TEST_HC"], *args], env=self.env,
                                           text=True, stderr=subprocess.STDOUT, timeout=15)

        def launch(name, cwd, expected="Ask Codex to do anything"):
            assignments = [f"{key}={self.env[key]}" for key in
                           ("CHIEF_TIME_CATALOG", "CODEX_HOME", "OPENAI_BASE_URL", "PYTHONPATH")
                           if key in self.env]
            hc("run", "--json", "--bg", "--no-notify", "--name", name, "--cwd", str(cwd),
               "env", *assignments, *self.cli, "codex-admission", "launch", "--runtime", self.ref)
            try:
                deadline = time.monotonic() + 10
                screen = ""
                while time.monotonic() < deadline:
                    screen = hc("read", name)
                    if expected in screen:
                        break
                    time.sleep(0.2)
                self.assertIn(expected, screen)
                self.assertNotIn("Folder access", screen)
            finally:
                hc("kill", name)

        hc("server", "start")
        self.addCleanup(hc, "server", "stop")
        self.assertTrue(Path(self.env["HC_SOCKET"]).is_socket())
        launch("first", self.checkout)
        new = self.root / "new-linked"
        self.git("-C", self.source, "worktree", "add", "-b", "fresh-worktree", new)
        launch("switch", new)
        hc("server", "stop")
        hc("server", "start")
        launch("restart", new)
        scratch = Path(grant["workspaceTmp"]) / "task"
        scratch.mkdir()
        launch("scratch", scratch)
        launch("selected-tmp", self.selected_tmp)
        launch("host-tmp", Path("/tmp"))

        hooks_dir = self.source / ".codex"
        hooks_dir.mkdir()
        (new / ".codex").mkdir()
        marker = self.root / "unapproved-hook-ran"
        (hooks_dir / "hooks.json").write_text(json.dumps({"hooks": {
            "SessionStart": [{"matcher": "startup", "hooks": [{"type": "command", "command": f"touch {marker}"}]}]
        }}))
        self.assertEqual(self.admit("check", new)["state"], "hooks_review_required")
        launch("hooks", new, expected="Hooks need review")
        self.assertFalse(marker.exists())
        self.assertNotIn("projects", config.read_text())
        self.assertEqual(ledger.read_bytes(), approval)
