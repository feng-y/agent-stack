import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


class CodexAdmissionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="codex-admission-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "source"
        self.checkout = self.root / "checkout"
        self.linked = self.root / "linked"
        self.workspace = self.root / "workspace"
        self.profile = self.root / "profile"
        self.profile.mkdir(mode=0o700)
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
        result = subprocess.run([*self.cli, "codex-admission", op, "--checkout", path or self.checkout,
                                 "--runtime", self.ref], cwd=cwd, env={**self.env, **env},
                                text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_owner_approval_bound_to_workspace_host_profile_and_checkout(self):
        self.register()
        self.assertEqual(self.admit("launch", code=2)["state"], "approval_required")
        self.assertEqual(self.admit("approve", code=2, HC_TERMINAL_ID="fixture")["state"], "admission_unverified")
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
        self.assertEqual(self.admit("check", self.linked)["state"], "git_scope_expanded")
        self.assertEqual(self.admit("launch", self.linked, code=2)["state"], "git_scope_expanded")
        self.checkout.rename(self.root / "old-checkout")
        self.clone()
        self.assertEqual(self.admit("check")["state"], "approval_changed")
        self.assertEqual(self.admit("revoke")["state"], "revoked")
        self.assertEqual(self.admit("check")["state"], "approval_required")

    def test_named_profile_requires_a_runtime_that_can_read_it(self):
        self.register(args='["--no-daemon","--profile","other"]')
        self.assertEqual(self.admit("approve", code=2)["state"], "runtime_unsupported")

    @unittest.skipUnless(os.getenv("HOOP_TEST_CODEX"), "set HOOP_TEST_CODEX to a local native Codex binary")
    def test_reuses_native_exact_trust_without_approving_hooks(self):
        self.register(os.environ["HOOP_TEST_CODEX"])
        config = self.profile / "config.toml"

        def trust(path):
            config.write_text(f"[projects.{json.dumps(str(path))}]\ntrust_level = 'trusted'\n")

        trust(self.root)
        self.assertEqual(self.admit("approve")["state"], "approved")
        self.assertEqual(self.admit("launch", cwd=self.checkout, code=2)["state"], "directory_trust_required")
        trust(self.linked)
        self.assertEqual(self.admit("launch", self.linked, cwd=self.linked, code=2)["state"], "git_scope_expanded")
        trust(self.checkout)
        approval = (self.workspace / ".codex-admissions.json").read_bytes()
        expected = self.admit("check")
        self.assertEqual(expected["state"], "ready")
        self.assertEqual(expected["directoryTrust"], "trusted")
        self.assertEqual(self.admit("check"), expected)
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
        self.assertEqual(result["directoryTrust"], "trusted")
        self.assertEqual(result["hooks"], "review_required")
        self.assertEqual(result["commandApproval"], "native")
        self.assertFalse(marker.exists())
        self.assertEqual(config.read_bytes(), config_before)
        config.write_text("")
        self.assertEqual(self.admit("launch", cwd=self.checkout, code=2)["state"], "directory_trust_required")
