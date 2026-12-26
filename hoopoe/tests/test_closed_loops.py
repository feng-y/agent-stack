"""What a page can make, it can also take back: never while it is in use, and never the records or files behind it."""
from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import goal_fixture
from chief_time import core_peer, execution_choices, web_api
from chief_time.store import Store


class ClosedLoops(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.catalog = self.base / "goals"
        self.catalog.mkdir()
        core_peer.identity(self.catalog, create=True)

    def call(self, op, **args):
        return core_peer.local_call(self.catalog, op, args)

    def ok(self, op, **args):
        reply = self.call(op, **args)
        self.assertEqual(reply["status"], 200, reply)
        return reply["data"]

    def project(self):
        repo, trees = self.base / "repo", self.base / "trees"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        trees.mkdir()
        self.ok("channel-link", name="demo", repo=str(repo), worktreeRoot=str(trees))
        return repo

    def task(self, scope="observe"):
        return self.ok("task-create", requestId="a" * 32, title="t", project="demo", channel="demo", goal="g", acceptance="a",
                       pipeline=self.ok("task-options")["defaultPipeline"], scope=scope)["thread"]

    def act(self, goal, action, revision=None):
        state = self.ok("state", goal=goal)
        todo = state["todos"][0]
        return self.call("goal", goal=goal, profile=state["served"]["profileId"], todoId=todo["id"], action=action,
                         revision=str(todo["revision"] if revision is None else revision), seen="")

    def test_a_task_can_be_authorised_paused_cancelled_and_taken_up_again(self):
        self.project()
        goal = self.task()
        start = lambda: self.ok("state", goal=goal)["thread"]["workbenchStart"]
        self.assertEqual(start(), "observe")
        self.assertEqual(self.act(goal, "authorize", 99)["status"], 409)
        self.assertEqual(self.act(goal, "authorize")["status"], 200)
        self.assertEqual(start(), "configure", "only the choice of a program is left")
        self.assertEqual(self.act(goal, "authorize")["status"], 409)
        self.assertEqual(self.act(goal, "resume")["status"], 409)
        self.assertEqual(self.act(goal, "pause")["data"]["mode"], "paused")
        self.assertEqual(self.act(goal, "resume")["data"]["mode"], "auto")
        self.assertEqual(self.act(goal, "cancel")["data"]["status"], "cancelled")
        self.assertEqual((start(), self.act(goal, "pause")["status"]), ("inactive", 409))
        self.assertEqual(self.act(goal, "reopen")["data"]["status"], "pending")
        with closing(Store(self.catalog / goal)) as s:
            self.assertEqual(set(s.todo("work")["authority"]), {"worktree", "launch", "send"})
            self.assertEqual(s.row("SELECT count(*) n FROM actions")["n"], 0)

    def test_a_project_is_only_unlinked(self):
        repo = self.project()
        goal = self.task()
        self.assertEqual(self.call("channel-unlink", name="demo", repo="/else")["status"], 409)
        self.ok("channel-unlink", name="demo", repo=str(repo))
        self.assertEqual(self.ok("channels"), [])
        self.assertTrue((repo / ".git").is_dir())
        self.assertEqual([t["channel"] for t in self.ok("goals")], ["demo"])
        self.assertEqual(self.ok("state", goal=goal)["todos"][0]["goal"], "g")

    def test_a_program_of_ones_own_comes_and_goes(self):
        program = self.base / "my-claude"
        program.write_text("#!/bin/sh\nexit 0\n")
        add = lambda **over: self.call("runtime-add", **{"name": "mine", "kind": "claude-code", "executable": str(program), "args": "--fast", **over})
        self.assertEqual(add()["status"], 400, "not executable yet")
        program.chmod(0o700)
        self.assertEqual([add(name="Mine")["status"], add(executable="my-claude")["status"], add(executable="/bin/sh")["status"], add(args="--api-key x")["status"]], [400, 400, 409, 409])
        ref = add()["data"]["ref"]
        offered = lambda: [c["id"] for c in self.ok("runtime-choices")["choices"] if c["source"] == "custom"]
        self.assertEqual(offered(), [ref])
        self.ok("runtime-default", role="chief", choice=ref, model="", expect="")
        self.assertEqual(self.call("runtime-remove", ref=ref)["status"], 409)
        self.ok("runtime-default", role="chief", choice="", model="", expect=ref)
        self.ok("runtime-remove", ref=ref)
        self.assertEqual((offered(), self.call("runtime-remove", ref=ref)["status"], self.call("runtime-default", role="chief", choice=ref, model="", expect="")["status"]), ([], 409, 409))
        self.assertIn(ref, json.loads((self.catalog / ".runtimes.json").read_text()), "a Task that uses this version still finds it")
        self.assertEqual((add()["data"]["ref"], offered()), (ref, [ref]))
        codex = add(name="cx", kind="codex")["data"]["ref"]
        self.assertIn("--no-daemon", json.loads((self.catalog / ".runtimes.json").read_text())[codex]["argv"])

    def test_magpie_is_disconnected_only_when_no_role_uses_it(self):
        execution_choices.configure_gateway(self.catalog, 4555)
        self.assertEqual(self.call("magpie-connect", action="remove", port="1", expect="1")["status"], 409)
        self.ok("magpie-connect", action="remove", port="4555", expect="4555")
        self.assertIsNone(execution_choices.gateway(self.catalog))

    def test_a_draft_template_can_be_dropped(self):
        write = lambda **body: self.call("pipeline-template-write", payload=json.dumps(body))
        stages = [{"id": "do", "title": "Do", "acceptance": "done"}]
        self.assertEqual(write(action="draft", slug="own", expect=0, definition={"name": "Own", "stages": stages})["status"], 200)
        self.assertEqual(write(action="discard", slug="own", expect=1)["status"], 200)
        self.assertEqual(self.ok("pipeline-templates")["templates"], [])


if __name__ == "__main__":
    unittest.main()
