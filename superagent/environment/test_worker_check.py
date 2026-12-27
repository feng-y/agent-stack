import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from worker_check import worker_check


class WorkerCheckTest(unittest.TestCase):
    def test_branch_passes_and_detached_head_is_refused(self):
        previous = Path.cwd()
        # Drop inherited GIT_* so helper commands only ever touch the temporary repository.
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp).resolve()

            def git(*args):
                return subprocess.check_output(
                    ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                     "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
                    cwd=repo, env=env, text=True, timeout=5).strip()

            git("init", "-q")
            git("checkout", "-q", "-b", "dev")
            git("commit", "-q", "--allow-empty", "-m", "init")
            head = git("rev-parse", "HEAD")
            os.chdir(repo)
            try:
                self.assertEqual(worker_check(repo), {"ok": True, "head": head, "branch": "dev"})
                git("checkout", "-q", "--detach")
                self.assertEqual(worker_check(repo), {"ok": False, "reason": "detached HEAD"})
            finally:
                os.chdir(previous)

    def test_inherited_git_dir_does_not_redirect_to_decoy_repository(self):
        previous = Path.cwd()
        # Drop inherited GIT_* so helper commands only ever touch the temporary repositories.
        clean_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        helper_env = {**clean_env, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}

        def git(repo, *args):
            return subprocess.check_output(
                ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                 "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
                cwd=repo, env=helper_env, text=True, timeout=5).strip()

        def refs(repo):
            return (git(repo, "symbolic-ref", "HEAD"),
                    git(repo, "for-each-ref", "--format=%(refname) %(objectname)"))

        with tempfile.TemporaryDirectory() as temp:
            target, decoy = Path(temp).resolve() / "target", Path(temp).resolve() / "decoy"
            for repo, branch in ((target, "dev"), (decoy, "decoy")):
                repo.mkdir()
                git(repo, "init", "-q")
                git(repo, "checkout", "-q", "-b", branch)
                git(repo, "commit", "-q", "--allow-empty", "-m", branch)
            head = git(target, "rev-parse", "HEAD")
            self.assertNotEqual(head, git(decoy, "rev-parse", "HEAD"))
            decoy_refs = refs(decoy)
            os.chdir(target)
            try:
                injected = {**clean_env, "GIT_DIR": str(decoy / ".git")}
                with mock.patch.dict(os.environ, injected, clear=True):
                    result = worker_check(target)
            finally:
                os.chdir(previous)
            self.assertEqual(refs(decoy), decoy_refs)
            self.assertEqual(result, {"ok": True, "head": head, "branch": "dev"})


if __name__ == "__main__":
    unittest.main()
