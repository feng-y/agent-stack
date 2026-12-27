import os
from pathlib import Path
import subprocess


def worker_check(worktree):
    """Run inside the Worker tool call. Never report paths or raw Git diagnostics."""
    try:
        if Path.cwd() != worktree.resolve(strict=True):
            return {"ok": False, "reason": "wrong working directory"}
        env = dict(os.environ)
        def git(*args):
            return subprocess.check_output(["git", *args], env=env, text=True, stderr=subprocess.DEVNULL,
                                           timeout=5, stdin=subprocess.DEVNULL).strip()
        # Inherited GIT_DIR, GIT_WORK_TREE, etc. would point Git at another repository.
        for name in git("rev-parse", "--local-env-vars").split():
            env.pop(name, None)
        if Path(git("rev-parse", "--show-toplevel")).resolve() != Path.cwd():
            return {"ok": False, "reason": "not at worktree root"}
        head = git("rev-parse", "--verify", "HEAD^{commit}")
        branch = git("branch", "--show-current")
        if not branch:
            return {"ok": False, "reason": "detached HEAD"}
        return {"ok": True, "head": head, "branch": branch}
    except FileNotFoundError:
        return {"ok": False, "reason": "git or worktree unavailable"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "reason": "git timed out"}
    except (OSError, subprocess.CalledProcessError, UnicodeError):
        return {"ok": False, "reason": "cannot read Git checkout"}
