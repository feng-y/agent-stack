"""Focused decision-only regressions and a disposable native config install."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
GUARD = HERE / "rm-root-guard.py"
CLI = HERE / "agent_environment.py"


def invoke(path, *args, payload=None):
    return subprocess.run([sys.executable, "-I", str(path), *args],
                          input=json.dumps(payload) if payload is not None else None,
                          text=True, capture_output=True, timeout=8)


def decide(command, cwd, hook=GUARD):
    r = invoke(hook, payload={"tool_name":"Bash", "cwd":str(cwd),
                             "tool_input":{"command":command}})
    if r.returncode:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] if r.stdout else None


class EnvironmentTest(unittest.TestCase):
    def test_cleanup_and_protection(self):
        with tempfile.TemporaryDirectory(prefix="sa-environment-test-") as scratch:
            d = Path(scratch)
            repo = d / "primary"
            repo.mkdir()
            (repo / ".git").mkdir()
            # Use a real linked worktree, not a fake .git marker.
            subprocess.run(["git","init","-q",str(repo)], check=True)
            subprocess.run(["git","-C",str(repo),"-c","user.name=fixture",
                            "-c","user.email=fixture@example.invalid",
                            "commit","--allow-empty","-qm","fixture"],check=True)
            worktree = d / "linked"
            subprocess.run(["git","-C",str(repo),"worktree","add","-q","--detach",str(worktree)],check=True)
            temp = d / "cleanup"
            temp.mkdir()
            (temp / "root-link").symlink_to("/")
            cases = [
                ("incident", f"D={temp}; mkdir -p $D/home && chmod 700 $D/home && ln -sf /tmp/unused $D/home/link; cd $D && rm -f out2.jsonl", None),
                ("quoted variable", f'D="{temp}"; rm -rf "${{D}}"', None),
                ("linear cd chain", f"D={temp}; cd $D && pwd && rm -rf generated", None),
                ("literal temp", f"rm -rf {temp}/generated", None),
                ("linked worktree", f"rm -rf {worktree}", None),
                ("primary checkout", f"rm -rf {repo}", "deny"),
                ("root", "rm -rf /", "deny"),
                ("tmp root", "rm -rf /tmp", "deny"),
                ("root variable", "D=/; rm -rf \"$D\"", "deny"),
                ("reassigned root", f'D={temp}; D=/; rm -rf "$D"', "deny"),
                ("root symlink traversal", f'D={temp}; rm -rf "$D/root-link/"', "deny"),
                ("conditional cd", f"true || cd {temp} && rm -rf .", "ask"),
                ("failed cd", "cd /no-such-sa-env-dir; rm -rf .", "ask"),
                ("unknown value", 'D=$(pwd); rm -rf "$D"', "ask"),
                ("conditional assignment", f'false && D={temp}; rm -rf "$D"', "ask"),
                ("single quoted reference", f"D={temp}; rm -rf '$D'", "ask"),
                ("mutation invalidates binding", f'D={temp}; read D; rm -rf "$D"', "ask"),
                ("readonly binding cannot be assumed", f'readonly D=/; D={temp}; rm -rf "$D"', "ask"),
                ("incident compound shell", f'ls /tmp | head -3; D={temp}; mkdir -p $D/home && chmod 700 $D/home && ln -sf /tmp/unused $D/home/link; cd $D && rm -f out2.jsonl; time TEST_HOME=$D/home printf "probe" > out2.jsonl 2> err2.txt', None),
            ]
            for name, command, expected in cases:
                with self.subTest(name=name):
                    self.assertEqual(decide(command, repo), expected)

    def test_install_doctor_and_drift(self):
        with tempfile.TemporaryDirectory(prefix="sa-env-install-") as home:
            home = Path(home)
            cfg = home / ".claude"
            hook = cfg / "hooks" / GUARD.name
            hook.parent.mkdir(parents=True)
            previous = b"# old local hook fixture\n"
            hook.write_bytes(previous)
            settings = {"unrelated":{"keep":True},"hooks":{"PreToolUse":[
                {"matcher":"Read","hooks":[{"type":"command","command":"unchanged"}]},
                {"matcher":"Bash","hooks":[{"type":"command","command":"python3 -I "+str(hook)}]}]}}
            raw = json.dumps(settings).encode()
            (cfg/"settings.json").write_bytes(raw)
            args = ("--home",str(home))
            refused = invoke(CLI, "install", *args)
            self.assertEqual(refused.returncode, 1)
            self.assertEqual(json.loads(refused.stdout)["refused"], "preflight")
            self.assertEqual(hook.read_bytes(), previous)
            self.assertFalse((home/".local").exists())
            adopted = invoke(CLI, "install", *args, "--adopt-sha256",hashlib.sha256(previous).hexdigest())
            self.assertEqual(adopted.returncode, 0, adopted.stdout+adopted.stderr)
            self.assertEqual((cfg/"settings.json").read_bytes(), raw)
            self.assertEqual(hook.read_bytes(), GUARD.read_bytes())
            installed = home/".local/bin/superagent-environment"
            self.assertTrue(os.access(installed,os.X_OK))
            self.assertEqual(invoke(installed,"doctor",*args).returncode,0)
            self.assertEqual(invoke(installed,"install",*args).returncode,0)
            self.assertEqual(decide("rm -rf /",home,hook),"deny")
            hook.write_bytes(previous)
            self.assertEqual(invoke(installed,"doctor",*args).returncode,1)
            # A new native config gets one registration, repeated installs
            # preserve all unrelated settings and do not duplicate the hook.
            fresh=home/"other-native-config"
            extra=("--claude-dir",str(fresh))
            self.assertEqual(invoke(installed,"install",*args,*extra).returncode,0)
            first=(fresh/"settings.json").read_bytes()
            self.assertEqual(invoke(installed,"install",*args,*extra).returncode,0)
            self.assertEqual((fresh/"settings.json").read_bytes(),first)
            data=home/".local/share/superagent/environment"
            (data/"manifest.json").write_text("{}")
            self.assertEqual(invoke(installed,"doctor",*args,*extra).returncode,1)

    def test_only_errors_before_the_first_write_are_refusals(self):
        sys.path.insert(0, str(HERE))
        import agent_environment as env
        sys.path.remove(str(HERE))
        with tempfile.TemporaryDirectory(prefix="sa-env-refusal-") as home:
            home = Path(home)
            cfg = home / ".claude"
            (cfg / "settings.json").parent.mkdir()
            (cfg / "settings.json").write_text('{"disableAllHooks": true}')
            with self.assertRaises(env.Refused):
                env.install(home, cfg)
            self.assertEqual(sorted(p.name for p in home.rglob("*")), [".claude", "settings.json"])
            (cfg / "settings.json").write_text("{}")
            real = env.write_atomic
            calls = []
            def changed_after_first_write(path, body, mode, previous):
                if calls:
                    raise ValueError("file changed during install: " + str(path))
                calls.append(path)
                real(path, body, mode, previous)
            env.write_atomic = changed_after_first_write
            try:
                with self.assertRaises(ValueError) as caught:
                    env.install(home, cfg)
            finally:
                env.write_atomic = real
            self.assertNotIsInstance(caught.exception, env.Refused)
            self.assertTrue(calls[0].exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
