"""A Goal is a list of immutable revisions; only one the user confirmed may drive work."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from chief_time.store import Conflict, Store
from goal_fixture import accept


def binding(address, pid=1):
    return {"address": address, "core": "core-test", "created_ms": 1, "pid": pid, "foreground_pid": pid,
            "app": "claude-code", "session": None}


class GoalTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "p"
        self.s = Store(self.root)
        self.addCleanup(lambda: self.s.close())
        self.g = self.s.activate(binding("chief"), auto=True)["generation"]

    def confirmed(self):
        return self.s.create_todo("t", "ship A", ["tests pass", "docs updated"], ["send", "launch"], auto=True)

    def launch(self, key):
        return self.s.prepare_action(self.g, "t", self.s.todo("t")["revision"], key, "launch", {"cwd": "/tmp"}, {"argv": [key]})

    def reopen(self):
        self.s.close()
        self.s = Store(self.root)

    def test_a_goal_the_user_created_is_confirmed_and_numbers_its_criteria(self):
        t = self.confirmed()
        self.assertEqual((1, None, "running"), (t["goal_revision"], t["goal_draft"], t["goal_state"]))
        self.assertEqual([{"id": "c1", "text": "tests pass"}, {"id": "c2", "text": "docs updated"}], t["criteria"])
        self.assertEqual("tests pass\ndocs updated", t["acceptance"])

    def test_an_unconfirmed_goal_dispatches_nothing(self):
        t = self.s.create_todo("t", "ship A", "tests pass", ["send", "launch"], auto=True, draft=True)
        self.assertEqual((None, [], "review", False), (t["goal_revision"], t["authority"], t["goal_state"], self.s.ready(t)))
        with self.assertRaises(Conflict):
            self.launch("early")
        t = self.s.confirm_goal("t", 1)
        self.assertEqual((1, ["send", "launch"], "running"), (t["goal_revision"], t["authority"], t["goal_state"]))
        self.launch("now")
        self.assertEqual("prepared", self.s.row("SELECT state FROM actions WHERE id='now'")["state"])

    def test_a_chief_draft_leaves_the_confirmed_revision_in_force(self):
        t = self.confirmed()
        t = self.s.propose_goal("t", t["revision"], self.g, goal="ship B", acceptance=["tests pass", "bench passes"], basis="A is slow")
        self.assertEqual(("ship A", 1, 2, "running"), (t["goal"], t["goal_revision"], t["goal_draft"]["revision"], t["goal_state"]))
        self.launch("on-A")
        t = self.s.confirm_goal("t", 2)
        self.assertEqual(("ship B", 2, None), (t["goal"], t["goal_revision"], t["goal_draft"]))
        self.assertEqual([("c1", "tests pass"), ("c3", "bench passes")], [(c["id"], c["text"]) for c in t["criteria"]])
        self.assertEqual("cancelled", self.s.row("SELECT state FROM actions WHERE id='on-A'")["state"])
        self.assertTrue(self.s.row("SELECT 1 FROM inbox WHERE todo_id='t' AND kind='todo.changed' AND settled=0"))

    def test_confirming_anything_but_the_open_draft_fails(self):
        t = self.confirmed()
        for goal in ("ship B", "ship C"):
            t = self.s.propose_goal("t", t["revision"], self.g, goal=goal, basis="why")
        for wrong in (1, 2, 4):
            with self.assertRaisesRegex(Conflict, "not the open draft"):
                self.s.confirm_goal("t", wrong)
        self.assertEqual("ship A", self.s.todo("t")["goal"])
        self.assertEqual("ship C", self.s.confirm_goal("t", 3)["goal"])
        with self.assertRaisesRegex(Conflict, "not the open draft"):
            self.s.confirm_goal("t", 3)

    def test_a_user_change_takes_effect_at_once_and_closes_the_draft(self):
        t = self.confirmed()
        t = self.s.propose_goal("t", t["revision"], self.g, goal="ship B", basis="why")
        t = self.s.change_todo("t", t["revision"], goal="ship C")
        self.assertEqual(("ship C", 3, None), (t["goal"], t["goal_revision"], t["goal_draft"]))
        same = self.s.change_todo("t", t["revision"], goal="ship C", priority=5)
        self.assertEqual(3, same["goal_revision"])

    def test_criteria_are_compared_as_a_list_and_a_read_back_text_is_not_an_edit(self):
        t = self.confirmed()
        self.assertEqual(1, self.s.change_todo("t", t["revision"], acceptance=t["acceptance"])["goal_revision"])
        t = self.s.change_todo("t", t["revision"] + 1, acceptance=["docs updated", "tests pass"])
        self.assertEqual((2, ["c2", "c1"]), (t["goal_revision"], [c["id"] for c in t["criteria"]]))
        t = self.s.change_todo("t", t["revision"], acceptance=["docs updated"])
        t = self.s.change_todo("t", t["revision"], acceptance=["docs updated", "new"])
        self.assertEqual(["c2", "c3"], [c["id"] for c in t["criteria"]])

    def test_a_repeated_proposal_is_one_draft_and_its_notice_closes_with_it(self):
        t = self.confirmed()
        for _ in range(2):
            t = self.s.propose_goal("t", t["revision"], self.g, goal="ship B", basis="why")
        self.assertEqual(2, t["goal_draft"]["revision"])
        notice = "SELECT seen FROM outbox WHERE id='goal:t:2'"
        self.assertEqual(0, self.s.row(notice)["seen"])
        self.s.discard_goal("t", 2)
        self.assertEqual(1, self.s.row(notice)["seen"])

    def test_a_replaced_draft_closes_its_notice(self):
        t = self.confirmed()
        for goal in ("ship B", "ship C"):
            t = self.s.propose_goal("t", t["revision"], self.g, goal=goal, basis="why")
        self.s.change_todo("t", t["revision"], goal="ship D")
        self.assertEqual(0, self.s.row("SELECT COUNT(*) n FROM outbox WHERE kind='goal.proposed' AND seen=0")["n"])

    def test_an_automatic_caller_cannot_confirm(self):
        t = self.confirmed()
        t = self.s.propose_goal("t", t["revision"], self.g, goal="ship B", basis="why")
        with self.assertRaisesRegex(Conflict, "cannot change user authority or goal"):
            self.s.change_todo("t", t["revision"], generation=self.g, confirm_revision=2)
        self.assertEqual(1, self.s.todo("t")["goal_revision"])

    def test_editing_an_unconfirmed_goal_never_guesses_its_authority(self):
        t = self.s.create_todo("t", "ship A", "tests pass", ["send"], auto=True, draft=True)
        for partial in ({"goal": "ship B"}, {"authority": ["merge"]}, {"goal": "ship A"}):
            with self.assertRaisesRegex(Conflict, "not confirmed"):
                self.s.change_todo("t", t["revision"], **partial)
        t = self.s.change_todo("t", t["revision"], goal="ship A", acceptance="tests pass", authority=[])
        self.assertEqual((2, [], None), (t["goal_revision"], t["authority"], t["goal_draft"]))

    def test_confirming_closes_an_open_ask_and_the_goal_runs_again(self):
        t = self.confirmed()
        t = self.s.propose_goal("t", t["revision"], self.g, goal="ship B", basis="why")
        t = self.s.ask("t", t["revision"], self.g, "A or B?", "impact")
        self.assertEqual("needs_you", t["goal_state"])
        t = self.s.confirm_goal("t", 2)
        self.assertEqual(("running", None, True), (t["goal_state"], t["decision"], self.s.ready(t)))

    def test_discarding_a_draft_keeps_the_confirmed_goal(self):
        t = self.confirmed()
        t = self.s.propose_goal("t", t["revision"], self.g, goal="ship B", basis="why")
        t = self.s.discard_goal("t", 2)
        self.assertEqual(("ship A", 1, None), (t["goal"], t["goal_revision"], t["goal_draft"]))

    def test_discarding_the_only_draft_returns_to_aligning(self):
        self.s.create_todo("t", "ship A", "tests pass", ["send"], auto=True, draft=True)
        t = self.s.discard_goal("t", 1)
        self.assertEqual(("aligning", False), (t["goal_state"], self.s.ready(t)))
        with self.assertRaisesRegex(Conflict, "not confirmed"):
            self.s.change_todo("t", t["revision"], status="completed", evidence=["x"])
        t = self.s.propose_goal("t", t["revision"], self.g, goal="ship A2", basis="you said A2")
        self.assertEqual("review", t["goal_state"])

    def test_a_chief_cannot_propose_its_own_authority_or_change_a_goal_directly(self):
        t = self.confirmed()
        with self.assertRaises(TypeError):
            self.s.propose_goal("t", t["revision"], self.g, goal="x", basis="y", authority=["merge"])
        with self.assertRaisesRegex(Conflict, "cannot change user authority or goal"):
            self.s.change_todo("t", t["revision"], generation=self.g, goal="x")
        t = self.s.propose_goal("t", t["revision"], self.g, goal="ship B", basis="y")
        self.assertEqual(["send", "launch"], t["goal_draft"]["authority"])

    def test_a_completed_goal_reopens_when_the_user_changes_it(self):
        t = self.confirmed()
        t = accept(self.s, "t")
        self.assertEqual("complete", t["goal_state"])
        t = self.s.change_todo("t", t["revision"], acceptance=["tests pass"])
        self.assertEqual(("running", []), (t["goal_state"], t["evidence"]))

    def test_confirmed_content_cannot_be_rewritten(self):
        self.confirmed()
        for statement in ("UPDATE goal_revisions SET goal='x'", "UPDATE goal_revisions SET confirmed_at=NULL"):
            with self.assertRaisesRegex(sqlite3.DatabaseError, "immutable"):
                self.s.db.execute(statement)

    def test_restart_derives_the_same_state(self):
        t = self.confirmed()
        self.s.propose_goal("t", t["revision"], self.g, goal="ship B", basis="why")
        before = self.s.todo("t")
        self.reopen()
        self.assertEqual(before, self.s.todo("t"))

    def test_an_older_profile_is_refused_and_left_untouched(self):
        self.confirmed()
        self.s.close()
        path = self.root / "chief.db"
        with sqlite3.connect(path) as db:
            db.execute("PRAGMA user_version=11")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.close()
        before = path.read_bytes()
        with self.assertRaisesRegex(Conflict, "schema 11"):
            Store(self.root)
        self.assertEqual(before, path.read_bytes())
        with sqlite3.connect(path) as db:
            db.execute("PRAGMA user_version=12")
        db.close()
        before = path.read_bytes()
        with self.assertRaisesRegex(Conflict, "schema 12"):
            Store(self.root)
        self.assertEqual(before, path.read_bytes())

    def test_cli_proposes_confirms_and_refuses_a_managed_agent(self):
        self.confirmed()
        self.s.bind("t", binding("worker", 2))
        def cli(*args, term=None):
            env = {k: v for k, v in os.environ.items() if not k.startswith("HC_")}
            env.update(PYTHONPATH=os.pathsep.join(sys.path), **({"HC_TERMINAL_ID": term} if term else {}))
            r = subprocess.run([sys.executable, "-m", "chief_time", "--root", str(self.root), *args],
                               capture_output=True, text=True, env=env)
            return r.returncode, json.loads(r.stdout or r.stderr)
        t = self.s.todo("t")
        self.s.propose_goal("t", t["revision"], self.g, goal="ship B", basis="why")
        revision = str(self.s.todo("t")["revision"])
        for agent in ("chief", "worker"):
            for args in (("goal-confirm", "t", "2"), ("goal-discard", "t", "2"),
                         ("update", "t", "--revision", revision, "--goal", "mine"),
                         ("update", "t", "--revision", revision, "--allow", "merge")):
                code, reply = cli(*args, term=agent)
                self.assertNotEqual(0, code, (agent, args, reply))
        for args in (("goal-confirm", "t", "2"), ("answer", "t", "d", "yes", "--revision", revision),
                     ("resolve-effect", "--todo", "t", "--operation", "o", "--outcome", "absent", "--evidence", "e"),
                     ("worktree-cleanup", "/w", "main"), ("native-execution", "t", "submit", "-"), ("native-pipeline", "t", "-")):
            with mock.patch.dict(os.environ, {"HOOPOE_NATIVE_WORKER": "1"}):
                code, reply = cli(*args)
            self.assertEqual(2, code, args)
            self.assertRegex(reply["error"], "belongs to a person|local operator", args)
        self.assertEqual("ship A", self.s.todo("t")["goal"])
        code, reply = cli("goal-confirm", "t", "2")
        self.assertEqual((0, "ship B", 2), (code, reply["goal"], reply["goal_revision"]))


if __name__ == "__main__":
    unittest.main()
