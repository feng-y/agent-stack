import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SRC = str(Path(__file__).resolve().parents[1] / "src")


class CliHelpTest(unittest.TestCase):
    def run_cli(self, *args):
        with tempfile.TemporaryDirectory() as home:
            return subprocess.run([sys.executable, "-m", "chief_time", *args], capture_output=True, text=True, timeout=30, env={**os.environ, "PYTHONPATH": SRC, "HOME": home, "CHIEF_TIME_CATALOG": home + "/goals"})

    def test_a_person_sees_a_short_help(self):
        for args in ((), ("help",), ("--help",)):
            done = self.run_cli(*args)
            self.assertEqual((done.returncode, len(done.stdout.splitlines()) < 16, "hoopoe-core" in done.stdout), (0, True, True))
            self.assertNotIn("survey-watch", done.stdout)

    def test_full_help_has_every_command_once(self):
        sys.path.insert(0, SRC)
        from chief_time.cli import GROUPS, parser
        grouped = " ".join(GROUPS.values()).split()
        self.assertEqual(sorted(grouped), sorted(parser()._subparsers._group_actions[0].choices))
        full = self.run_cli("help", "--full").stdout.split()
        self.assertEqual([n for n in grouped if n not in full], [])
        self.assertIn("--interval", self.run_cli("survey-watch", "--help").stdout)

    def test_a_slip_names_the_likely_command_and_an_agent_still_gets_json(self):
        done = self.run_cli("runtime")
        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertIn("没有这个命令：runtime。是不是要用：runtimes", done.stderr)
        self.assertEqual(self.run_cli("goals").stdout.strip(), "[]")

    def test_the_commands_in_the_help_exist(self):
        for args in (("goals",), ("runtimes",)):
            self.assertEqual(self.run_cli(*args).returncode, 0, args)
        self.assertNotIn("没有这个命令", self.run_cli("--goal", "x", "history").stderr + self.run_cli("doctor").stderr)


if __name__ == "__main__":
    unittest.main()
