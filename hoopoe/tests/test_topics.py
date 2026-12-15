"""A Topic owns a direction, its brief and an event cursor; a Todo is one task under it."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from chief_time.store import Store, Conflict

REPO = Path(__file__).resolve().parents[2]
V7 = "fb6baf39807c0432a6c1b3c2acfc9dbd18ae839f"


def binding(address="t1", pid=100):
    return {"address": address, "core": "core-test", "created_ms": 1, "pid": pid,
            "foreground_pid": pid, "app": "claude-code", "session": None}


class TopicTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = str(self.base / "profile")
        self.s = Store(self.root)
        self.g = self.s.activate(binding(), auto=True)["generation"]

    def tearDown(self):
        self.s.close()
        self.tmp.cleanup()

    def test_topic_owns_multiple_todos_and_brief_groups_them(self):
        from chief_time.views import brief, inspect_todo
        self.s.create_topic("T1", "direction", brief="ship the export rework")
        self.s.create_todo("a", "one", "proof", ["send"], auto=True, topic="T1")
        self.s.create_todo("b", "two", "proof", ["send"], auto=True, topic="T1")
        self.s.create_todo("c", "loose", "proof", ["send"], auto=True)
        self.assertEqual({"a", "b"}, set(self.s.topic("T1")["todos"]))
        data = brief(self.s)
        self.assertEqual([("T1", {"a", "b"})], [(t["id"], set(t["todos"])) for t in data["topics"]])
        self.assertEqual("T1", inspect_todo(self.s, "a")["topic"]["id"])
        self.assertIsNone(inspect_todo(self.s, "c")["topic"])

    def test_since_last_turn_uses_the_topic_cursor(self):
        self.s.create_topic("T1", "direction")
        self.s.create_todo("a", "one", "proof", ["send"], auto=True, topic="T1")
        self.assertEqual(["todo:a:1"], [e["id"] for e in self.s.topic_events("T1")])
        self.assertEqual(["todo:a:1"], [e["id"] for e in self.s.topic_events("T1")],
                         "a read without advance does not move the cursor")
        self.s.topic_events("T1", advance=True)
        self.assertEqual([], self.s.topic_events("T1"))
        self.s.event("later", "a", "worker.post", {"note": "x"})
        self.assertEqual(["later"], [e["id"] for e in self.s.topic_events("T1")])

    def test_moving_a_todo_does_not_reattribute_its_events(self):
        self.s.create_topic("T1", "one direction")
        self.s.create_topic("T2", "another")
        self.s.create_todo("a", "one", "proof", ["send"], auto=True, topic="T2")
        self.assertEqual(["todo:a:1"], [e["id"] for e in self.s.topic_events("T2")])
        self.s.topic_events("T2", advance=True)
        w = self.s.prepare_wake(self.g)
        self.s.claim(w, self.g)
        self.s.settle(w, self.g, "handled", quiet=True)
        self.s.change_todo("a", 1, topic="T1")
        self.assertEqual(["todo:a:2"], [e["id"] for e in self.s.topic_events("T1")],
                         "only the move's own event lands under the new Topic")
        self.assertEqual([], self.s.topic_events("T2"), "the old Topic keeps the past event settled")

    def test_unknown_topic_is_rejected_before_any_effect(self):
        with self.assertRaisesRegex(Conflict, "unknown topic"):
            self.s.create_todo("a", "one", "proof", ["send"], auto=True, topic="nope")
        self.assertFalse(self.s.row("SELECT id FROM todos WHERE id='a'"))

    def test_automatic_chief_can_update_only_the_brief(self):
        self.s.create_topic("T1", "direction")
        with self.assertRaisesRegex(Conflict, "cannot create a Topic direction"):
            self.s.create_topic("T2", "another direction", generation=self.g)
        self.assertFalse(self.s.row("SELECT id FROM topics WHERE id='T2'"))
        with self.assertRaisesRegex(Conflict, "cannot be empty"):
            self.s.change_topic("T1", goal=" ")
        with self.assertRaisesRegex(Conflict, "cannot change the user's Topic direction"):
            self.s.change_topic("T1", goal="new direction", generation=self.g)
        self.assertEqual("direction", self.s.topic("T1")["goal"])
        self.assertEqual("updated brief", self.s.change_topic("T1", brief="updated brief", generation=self.g)["brief"])

    def test_automatic_chief_files_an_unassigned_todo_but_cannot_move_it(self):
        self.s.create_topic("T1", "direction")
        self.s.create_topic("T2", "other direction")
        self.s.create_todo("a", "one", "proof", ["send"], auto=True)
        t = self.s.todo("a")
        self.assertEqual("T1", self.s.change_todo("a", t["revision"], generation=self.g, topic="T1")["topic_id"])
        with self.assertRaisesRegex(Conflict, "cannot move a Todo"):
            self.s.change_todo("a", 2, generation=self.g, topic="T2")
        with self.assertRaisesRegex(Conflict, "cannot move a Todo"):
            self.s.change_todo("a", 2, generation=self.g, topic="")

    def test_automatic_progress_update_keeps_a_filed_todo_in_its_topic(self):
        self.s.create_topic("T1", "direction")
        self.s.create_todo("a", "one", "proof", ["send"], auto=True, topic="T1")
        changed = self.s.change_todo("a", 1, generation=self.g, next_action="working")
        self.assertEqual(("T1", "working"), (changed["topic_id"], changed["next_action"]))

    def test_user_can_unassign_a_topic(self):
        self.s.create_topic("T1", "direction")
        self.s.create_todo("a", "one", "proof", ["send"], auto=True, topic="T1")
        self.assertIsNone(self.s.change_todo("a", 1, topic="")["topic_id"])

    def test_cli_creates_and_shows_a_topic(self):
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
        env.pop("HC_TERMINAL_ID", None)

        def run(*args):
            p = subprocess.run([sys.executable, "-m", "chief_time.cli", "--root", self.root, *args],
                               capture_output=True, text=True, env=env)
            self.assertEqual(0, p.returncode, p.stderr)
            return json.loads(p.stdout)

        self.assertEqual("T1", run("topic-add", "T1", "direction", "--brief", "first direction")["id"])
        run("add", "a", "one", "--acceptance", "proof", "--auto", "--topic", "T1")
        shown = run("topic-show", "T1", "--advance")
        self.assertEqual(["a"], shown["todos"])
        self.assertEqual(["todo:a:1"], [e["id"] for e in shown["events"]])
        self.assertEqual([], run("topic-show", "T1")["events"])
        self.assertEqual("T1", run("inspect", "a")["topic"]["id"])

    def test_real_v7_profile_migrates_with_its_todos(self):
        src = self.base / "v7src"
        src.mkdir()
        archive = subprocess.run(["git", "-C", str(REPO), "archive", V7, "skills/chief-time/src"],
                                 capture_output=True, check=True).stdout
        subprocess.run(["tar", "-x", "-C", str(src)], input=archive, check=True)
        profile = self.base / "v7profile"
        code = ("import sys;sys.path.insert(0,sys.argv[1]);from chief_time.store import Store;"
                "s=Store(sys.argv[2]);s.create_todo('a','one','proof',['send'],auto=True);s.close();print('ok')")
        made = subprocess.run([sys.executable, "-I", "-c", code, str(src / "skills/chief-time/src"), str(profile)],
                              capture_output=True, text=True)
        self.assertEqual("ok", made.stdout.strip(), made.stderr)
        old = Store(profile)
        try:
            self.assertEqual(11, old.db.execute("PRAGMA user_version").fetchone()[0])
            self.assertEqual(("one", None), (old.todo("a")["goal"], old.todo("a")["topic_id"]))
            old.create_topic("T1", "direction")
            self.assertEqual("T1", old.change_todo("a", 1, topic="T1")["topic_id"])
        finally:
            old.close()


if __name__ == "__main__":
    unittest.main()
