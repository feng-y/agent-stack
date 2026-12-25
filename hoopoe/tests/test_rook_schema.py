"""The current schema fences the RC6 Chief: an older binary refuses the profile instead of bypassing the Rook gate."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from chief_time.store import Store, Conflict
from chief_time import rook
from goal_fixture import accept

REPO = Path(__file__).resolve().parents[2]
RC6 = "acbb176c34d10aee3911fa8fca7afe3af77ba83c"


def binding(address, pid):
    return {"address": address, "core": "core-test", "created_ms": 1, "pid": pid, "foreground_pid": pid,
            "app": "claude-code", "session": None}


class RookSchema(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def rc6(self, root):
        src = self.base / "rc6"
        if not src.exists():
            src.mkdir()
            archive = subprocess.run(["git", "-C", str(REPO), "archive", RC6, "skills/chief-time/src"], capture_output=True, check=True).stdout
            subprocess.run(["tar", "-x", "-C", str(src)], input=archive, check=True)
        code = "import sys;sys.path.insert(0,sys.argv[1]);from chief_time.store import Store;Store(sys.argv[2]);print('opened')"
        return subprocess.run([sys.executable, "-I", "-c", code, str(src / "skills/chief-time/src"), str(root)], capture_output=True, text=True)

    def test_rc6_opens_its_own_profile_but_refuses_a_newer_schema(self):
        old = self.rc6(self.base / "old")
        self.assertEqual("opened", old.stdout.strip(), old.stderr)
        with self.assertRaisesRegex(Conflict, "is not migrated"):
            Store(self.base / "old")
        self.assertEqual("opened", self.rc6(self.base / "old").stdout.strip())
        Store(self.base / "new").close()
        refused = self.rc6(self.base / "new")
        self.assertIn("state schema is newer than this Chief", refused.stderr)

    def test_rook_account_does_not_gate_an_unlinked_goal(self):
        s = Store(self.base / "p")
        try:
            g = s.activate(binding("t1", 1), auto=True)["generation"]
            s.create_todo("legacy", "goal", "proof", ["launch"], auto=True)
            s.prepare_action(g, "legacy", 1, "k1", "launch", {"cwd": "/tmp"}, {"argv": ["x"]})
            s.cancel_action("k1", "probe")
            s.db.execute("INSERT INTO rook_account(slot,username,script,node,machine,script_sha,interface_sha,scopes,interval,configured)"
                         " VALUES(1,'u','/s','/n','','x','y','[]',60,0)")
            s.prepare_action(g, "legacy", 1, "k2", "launch", {"cwd": "/tmp"}, {"argv": ["y"]})
            self.assertIsNone(s.row("SELECT rook_spec FROM actions WHERE id='k2'")["rook_spec"])
        finally:
            s.close()

    def test_a_todo_of_a_rook_project_is_polled(self):
        script = self.base / "rook-chat.py"
        task = {"id": 7, "title": "t", "description": "", "status": "in_progress", "revision": 5,
                "projectId": "2f5e2d06-0394-4546-9b82-b17956dd505d"}
        script.write_text("import json,sys\ntask=%r\nprint(json.dumps({'getTask':{'task':task},'getTaskDetails':{'task':task,'revision':5,"
                          "'details':{'criteria':['c'],'relatedUrl':''}}}.get(json.load(sys.stdin)['action'],{'items':[],'next':None})))" % task)
        s = Store(self.base / "p")
        try:
            s.activate(binding("t1", 1), auto=True)
            s.db.execute("INSERT INTO rook_account(slot,username,script,node,machine,script_sha,interface_sha,scopes,interval,configured)"
                         " VALUES(1,'u',?,?,'','x','y','[]',60,0)", (str(script), sys.executable))
            s.db.execute("INSERT INTO timers(id,todo_id,due,payload) VALUES('rook.poll',NULL,0,'{}')")
            with s.tx():
                todo = rook._new_todo(s, task, "goal", {})
            self.assertEqual("rook:RK-7", s.todo(todo)["spec_ref"], "a client that names no server gives no address")
            self.assertIsNone(s.todo(todo)["rook"]["link"])
            script.write_text("# process.env.ROOK_APP_ORIGIN || 'https://rook.example'\n" + script.read_text())
            self.assertEqual("https://rook.example/chat?kanban=7", s.todo(todo)["rook"]["link"])
            with patch.dict(os.environ, {"ROOK_APP_ORIGIN": "https://other.example/"}):
                self.assertEqual("https://other.example/chat?kanban=7", s.todo(todo)["rook"]["link"])
            self.assertNotIn("error", rook.poll(s, force=True)[0])
            self.assertEqual((5, None), (rook.link(s, todo)["revision"], rook.link(s, todo)["error"]))
        finally:
            s.close()

    def test_rook_reopening_a_done_task_reopens_the_completed_todo(self):
        # Unit coverage with rook-chat-shaped replies: the isolated Rook cannot reopen a done collaboration Task.
        s = Store(self.base / "p")
        try:
            g = s.activate(binding("t1", 1), auto=True)["generation"]
            s.db.execute("INSERT INTO rook_account(slot,username,script,node,machine,script_sha,interface_sha,scopes,interval,configured)"
                         " VALUES(1,'u','/s','/n','','x','y','[]',60,0)")
            s.db.execute("INSERT INTO timers(id,todo_id,due,payload) VALUES('rook.poll',NULL,0,'{}')")
            details = {"criteria": ["c"], "plan": "p", "priority": "", "relatedUrl": "", "projectId": "", "evidence": []}
            remote = {"task": {"id": 7, "title": "t", "description": "", "status": "done", "revision": 5}}
            def tr(action, **fields):
                if action == "getTask":
                    return {"task": dict(remote["task"])}
                if action == "getTaskDetails":
                    return {"task": dict(remote["task"]), "details": details, "revision": remote["task"]["revision"]}
                return {"items": [], "next": None}
            s.create_todo("RK-7", "goal", "proof", ["rook"], auto=True)
            with s.tx():
                rook._link_row(s, "RK-7", remote["task"])
                rook._observe(s, "RK-7", tr("getTaskDetails"), confirm=True)
            s.change_todo("RK-7", 1, generation=g, status="completed", evidence=["accepted in Rook"])
            for status, revision in (("in_progress", 6), ("done", 7)):
                remote["task"] = {**remote["task"], "status": status, "revision": revision}
                with s.tx():
                    rook._observe(s, "RK-7", tr("getTaskDetails"))
                if status != "done":
                    with self.assertRaisesRegex(Conflict, "RK-7 as done"):
                        accept(s, "RK-7")
            accept(s, "RK-7")
            rook.poll(s, tr, force=True)
            self.assertEqual("completed", s.todo("RK-7")["status"], "no Rook change, no reopen")
            remote["task"] = {**remote["task"], "status": "in_progress", "revision": 8}
            rook.poll(s, tr, force=True)
            rook.poll(s, tr, force=True)
            self.assertEqual("active", s.todo("RK-7")["status"])
            self.assertEqual([{"task": "RK-7", "status": "in_progress", "revision": 8}],
                             [__import__("json").loads(r["payload"]) for r in s.rows("SELECT payload FROM inbox WHERE kind='rook.reopened'")])
        finally:
            s.close()


if __name__ == "__main__":
    unittest.main()
