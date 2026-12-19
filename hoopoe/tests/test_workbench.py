from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest

from test_delivery_continuation import installed_core, invoke
from test_execution_choices import fake_gateway


class WorkbenchTest(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("HOOPOE_TEST_BROWSER"), "opt-in installed Web acceptance")
    def test_empty_workspace_to_task_thread(self):
        with TemporaryDirectory() as directory, fake_gateway(False) as port:
            path = Path(directory)
            catalog, repo, worktrees = (path/name for name in ("catalog", "repo", "worktrees"))
            for folder in (catalog, repo, worktrees):
                folder.mkdir(mode=0o700)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            private_bot = catalog/"development-bot.md"
            private_bot.write_text("Only include evidence from the fixture.")
            private_bot.chmod(0o600)
            env = {**os.environ, "CHIEF_TIME_CATALOG":str(catalog), "HOOPOE_PEERS":str(path/"peers.json"),
                   "HOOPOE_NATIVE_RUNTIME_SOCKET":str(path/"runtime.sock"), "CHIEF_HC":"/usr/bin/false",
                   "CODEX_HOME":str(path/"codex"), "CLAUDE_CONFIG_DIR":str(path/"claude")}
            env.pop("HC_TERMINAL_ID", None)
            peer_id = invoke("core-peer-id", env=env, check=True).stdout.strip()

            def core(op, args):
                request = {"v":"hoopoe-core.v1", "id":"f"*32, "node":peer_id, "op":op, "args":args}
                reply = json.loads(invoke("core-peer", env=env, check=True, input=json.dumps(request)).stdout)
                self.assertEqual(reply["status"], 200, reply)
                return reply["data"]

            core("magpie-connect", {"action":"save", "port":str(port), "expect":"0"})
            options = core("task-options", {})
            self.assertNotIn(private_bot.read_text(), json.dumps(options))
            script = Path(__file__).resolve().parents[1]/"web/tests/workbench-acceptance.mjs"
            with installed_core(env) as (launch, read):
                run = subprocess.run(["node", str(script), str(repo), str(worktrees)], input=launch,
                                     text=True, timeout=105, capture_output=True)
                self.assertEqual(run.returncode, 0, run.stderr)
                browser = json.loads(run.stdout)
                goal = browser["created"]["thread"]
                self.assertEqual(browser["bot"], options["developmentBot"])
                self.assertEqual(read(goal=goal)["served"]["profileId"], browser["profile"])
            self.assertEqual(core("channels", {}), [{"name":"fixture","repo":str(repo),"worktreeRoot":str(worktrees)}])
            self.assertEqual([(t["thread"], t["channel"]) for t in core("goals", {})], [(goal, "fixture")])
            root = catalog/goal
            inspected = invoke("--root", str(root), "inspect", "work", env=env, check=True)
            detail = json.loads(inspected.stdout)
            self.assertEqual(detail["pipeline"]["id"], browser["pipeline"])
            self.assertEqual(detail["todo"]["authority"], [])
            self.assertEqual(detail["worktrees"], [])
            with closing(sqlite3.connect(f"file:{root/'chief.db'}?mode=ro", uri=True)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM actions").fetchone(), (0,))
            print("Workbench evidence " + json.dumps({**browser, "actions":0, "authority":[], "worktrees":0}), flush=True)
