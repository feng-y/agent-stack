"""The chief-time CLI as a real bound Chief against the isolated real Rook API.

A real Claude Code terminal is launched through hc and activated as the Chief; every Chief command
runs with that terminal's HC_TERMINAL_ID, so actor() verifies the live hc identity and labels.
Human commands run from the calling terminal. Rook calls go through the configured rook-chat script
and the isolated node wrapper from rook_isolated.py. A real Worker terminal is launched only after
the Rook gate admits it, and every terminal started here is killed afterwards.

  python3 rook_isolated.py start --checkout <rook checkout> --user chiefiso --user workeriso --user otheriso
  CHIEF_ROOK_ISOLATED=/tmp/chief-rook-isolated CHIEF_E2E_HC=1 python3 -m unittest test_rook_cli_e2e -v
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

SRC = str(Path(__file__).resolve().parents[1] / "src")
STATE = os.environ.get("CHIEF_ROOK_ISOLATED", "")
READY = bool(STATE and os.environ.get("CHIEF_E2E_HC") and (Path(STATE) / "state.json").exists())


def hc(*args):
    return json.loads(subprocess.run(["hc", *args], capture_output=True, text=True, check=True).stdout)


@unittest.skipUnless(READY, "needs rook_isolated.py running, hc, and CHIEF_E2E_HC=1 (launches real terminals)")
class RookCliEndToEnd(unittest.TestCase):
    def setUp(self):
        self.env = json.loads((Path(STATE) / "state.json").read_text())
        self.user = self.env["users"][0]
        self.tmp = tempfile.TemporaryDirectory()
        self.root = str(Path(self.tmp.name) / "profile")
        self.terminals = []
        probe = hc("run", "--json", "--bg", "--no-parent", "--no-notify", "--name", "ct-rook-e2e-" + uuid.uuid4().hex[:6],
                   "--cwd", self.tmp.name, "--", "zsh", "-ic", "pro_cc")
        self.chief = probe["address"]
        self.terminals.append(self.chief)
        for _ in range(40):
            t = hc("get", self.chief)
            if t.get("reported") and (t.get("status") or {}).get("app") == "claude-code":
                break
            time.sleep(1)
        else:
            self.fail("Chief probe never reported as claude-code")

    def tearDown(self):
        for t in self.terminals:
            subprocess.run(["hc", "kill", t], capture_output=True)
        self.tmp.cleanup()

    def run_cli(self, *args, chief=False, fault="", ok=True):
        env = {**os.environ, "PYTHONPATH": SRC, "CHIEF_ROOK_FAULT": fault}
        env["HC_TERMINAL_ID"] = self.chief if chief else os.environ.get("HC_TERMINAL_ID", "")
        p = subprocess.run([sys.executable, "-m", "chief_time.cli", "--root", self.root, *args], capture_output=True, text=True, env=env, timeout=180)
        if ok:
            self.assertEqual(0, p.returncode, p.stderr)
            return json.loads(p.stdout)
        self.assertNotEqual(0, p.returncode, p.stdout)
        return json.loads(p.stderr.strip().splitlines()[-1])["error"]

    def rook_as_user(self, action, **fields):
        payload = json.dumps({"action": action, "expectedUsername": self.user, **fields})
        p = subprocess.run([self.env["nodes"][self.user], self.env["script"]], input=payload, capture_output=True, text=True)
        return json.loads(p.stdout)

    def test_bound_chief_delegated_goal_to_gated_real_launch(self):
        g = self.run_cli("activate", "--terminal", self.chief, "--auto")["generation"]
        self.run_cli("rook-account", self.user, "--script", self.env["script"], "--node", self.env["nodes"][self.user],
                     "--allow", "send", "--allow", "launch", "--allow", "accept")
        self.assertIn("run from the bound Chief terminal", self.run_cli("rook-create", "-", "--generation", str(g), ok=False),
                      "only the bound Chief terminal creates Rook Tasks")
        self.run_cli("profile-add", "sleeper", json.dumps(["sh", "-c", "sleep 300"]))
        goal = "用户原话：给导出加增量模式，并保证旧格式可读 " + uuid.uuid4().hex[:6]
        message = self.run_cli("say", "@chief", goal)["message_id"]
        spec = {"message": message, "title": "导出增量 " + uuid.uuid4().hex[:6], "description": goal,
                "projectId": self.env["projectId"], "authority": ["send", "launch"],
                "details": {"criteria": ["增量导出与全量结果一致", "旧格式可读"], "plan": "先读现状再改", "priority": "high",
                            "relatedUrl": "", "evidence": []}}
        spec_file = Path(self.tmp.name) / "spec.json"
        spec_file.write_text(json.dumps(spec, ensure_ascii=False))
        lost = self.run_cli("rook-create", str(spec_file), "--generation", str(g), chief=True, fault="lose-after:POST")
        self.assertEqual("unknown", lost["state"])
        done = self.run_cli("rook-advance", lost["intent"], "--generation", str(g), chief=True)
        self.assertEqual("ready", done["state"], done)
        todo = done["todo"]
        task = int(todo.split("-")[1])
        self.assertEqual(1, len([x for x in self.rook_as_user("listTasks", q=spec["title"], mine=True)["items"] if x["title"] == spec["title"]]))
        shown = self.run_cli("rook-show", todo, "--refresh")
        self.assertEqual(("todo", True, goal), (shown["status"], shown["spec_confirmed"], self.run_cli("inspect", todo)["todo"]["goal"]))
        self.assertEqual(goal, [x for x in self.rook_as_user("getTaskActivity", taskId=task, after=0)["items"]
                                if x["kind"] == "message"][0]["text"], "the Rook Task carries the user's words")
        changes = Path(self.tmp.name) / "changes.json"
        changes.write_text(json.dumps({"criteria": ["放宽：只要能编译"]}))
        self.assertIn("cannot change the user's Rook Spec fields",
                      self.run_cli("rook-update", todo, str(changes), "--generation", str(g), chief=True, ok=False))

        # The user edits the Spec criteria in Rook with the same SSO; dispatch is held until the Chief confirms it.
        current = self.rook_as_user("getTaskDetails", taskId=task)
        edited = self.rook_as_user("updateTaskDetails", taskId=task, revision=current["revision"],
                                   **{**current["details"], "criteria": current["details"]["criteria"] + ["用户追加：先补回归测试"]})
        self.assertEqual("updated", edited["outcome"])
        rev = self.run_cli("inspect", todo)["todo"]["revision"]
        refused = self.run_cli("launch", todo, "--profile", "sleeper", "--cwd", self.tmp.name, "--generation", str(g),
                               "--revision", str(rev), chief=True, ok=False)
        self.assertIn("Spec changed or is unconfirmed", refused)
        changed = self.run_cli("rook-show", todo)
        self.assertEqual(["增量导出与全量结果一致", "旧格式可读", "用户追加：先补回归测试"], changed["spec"]["criteria"])
        self.assertIn("read it again", self.run_cli("rook-confirm-spec", todo, shown["spec_version"], "--generation", str(g), chief=True, ok=False))
        self.run_cli("rook-confirm-spec", todo, changed["spec_version"], "--generation", str(g), chief=True)
        rev = self.run_cli("inspect", todo)["todo"]["revision"]
        launched = self.run_cli("launch", todo, "--profile", "sleeper", "--cwd", self.tmp.name, "--generation", str(g),
                                "--revision", str(rev), chief=True)
        self.assertEqual("confirmed", launched["state"], launched)
        self.terminals.append(launched["receipt"]["address"])
        self.assertEqual("live", hc("get", launched["receipt"]["address"])["state"])

        said = self.run_cli("rook-act", todo, "message", "--text", "Chief：已按新计划派发", "--generation", str(g), chief=True)
        self.assertEqual("confirmed", said["state"])
        activity = self.rook_as_user("getTaskActivity", taskId=task, after=0)["items"]
        self.assertEqual("Chief：已按新计划派发", [x for x in activity if x["kind"] == "message"][-1]["text"])

        # A Worker asks on Rook; the Chief's poll sees it and replies on the same activity.
        worker = self.env["users"][1]

        def worker_call(action, **fields):
            payload = json.dumps({"action": action, "expectedUsername": worker, **fields})
            p = subprocess.run([self.env["nodes"][worker], self.env["script"]], input=payload, capture_output=True, text=True)
            return json.loads(p.stdout)

        def worker_rev():
            return worker_call("getTask", taskId=task)["task"]["revision"]

        self.assertNotIn("error", worker_call("claimTask", taskId=task, revision=worker_rev(), requestId=str(uuid.uuid4())))
        asked = worker_call("questionTask", taskId=task, revision=worker_rev(), requestId=str(uuid.uuid4()), text="接口要兼容旧版本吗？")
        self.assertNotIn("error", asked, asked)
        synced = self.run_cli("rook-sync")
        self.assertEqual(["question"], [e for x in synced if x.get("todo") == todo for e in x.get("events") or []])
        question = [x for x in self.run_cli("rook-activity", todo)["items"] if x["kind"] == "question"][-1]
        self.assertEqual(asked["eventId"], question["id"])
        replied = self.run_cli("rook-act", todo, "reply", "--text", "需要兼容", "--reply-to", str(question["id"]),
                               "--generation", str(g), chief=True)
        self.assertEqual("confirmed", replied["state"])
        reply = [x for x in self.rook_as_user("getTaskActivity", taskId=task, after=0)["items"] if x["kind"] == "reply"][-1]
        self.assertEqual(question["id"], reply["replyTo"])


if __name__ == "__main__":
    unittest.main()
