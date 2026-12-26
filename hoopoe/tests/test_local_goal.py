"""Focused local Goal and normal retirement regressions."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from chief_time import group, pi_session, retirement
from chief_time.bridge import HCError
from chief_time.store import Conflict, Store
from goal_fixture import accept


class LocalGoal(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base=Path(directory.name)
        self.s=Store(self.base/"profile")
        self.addCleanup(self.s.close)
        self.g=self.s.activate({"address":"t1"},auto=True)["generation"]
        self.s.create_todo("work","goal","actual proof",["send","retire"],auto=True)
        self.native=self.base/"worker.jsonl"
        self.ref=self.base/"worker.ref"
        self.b={"address":"t2","created_ms":42,"core":"core","pid":10,"foreground_pid":10,
                "app":"pi","pi_id":"sid","pi_file":str(self.native),"pi_ref":str(self.ref)}
        self.b=self.s.bind("work",self.b)
        self.member=group.resolve(self.s,"t2")
        self.action="a"*40
        self.s.prepare_action(self.g,"work",1,self.action,"send",self.b,{"message":"verify"})
        self.s.begin_action(self.action,self.g)
        self.s.action_result(self.action,"confirmed",{"started":True})
        self.terminal={"state":"live","status":{"state":"done"},"pid":10,"created_ms":42,
                       "address":"t2","foreground":{"pid":10},"labels":{
                           "chief.profile":self.s.profile()["id"],"chief.role":"worker",
                           "chief.todo":"work","chief.member":self.member["member_id"]}}
        self.set_leaf("final")

    def set_leaf(self, leaf):
        self.ref.write_text(json.dumps({"pid":10,"sessionFile":str(self.native),"id":"sid","leafId":leaf}))
        timestamp="2099-01-01T00:00:00Z"
        rows=[{"type":"session","id":"sid"},
              {"type":"message","id":"input","timestamp":timestamp,"message":{"role":"user",
                     "content":group.marked("verify","chief-msg",self.action)}},
              {"type":"message","id":"sibling","parentId":"input","timestamp":timestamp,
                 "message":{"role":"assistant","stopReason":"stop","content":"unaccepted sibling"}},
              {"type":"message","id":"final","parentId":"input","timestamp":timestamp,
                 "message":{"role":"assistant","stopReason":"stop","content":"native proof"}}]
        self.native.write_text("".join(json.dumps(r)+"\n" for r in rows))

    def complete(self):
        group.sync_native(self.s,None,self.member,self.terminal)
        results=self.s.rows("SELECT id,body FROM group_native")
        self.assertEqual(["native proof"],[r["body"] for r in results])
        self.s.change_todo("work",1,generation=self.g,status="completed",evidence=["acceptance command passed"],
                           delivery=results[0]["id"])
        self.assertIsNone(self.s.row("SELECT 1 FROM actions WHERE kind='retire'"))
        accept(self.s,"work")

    def action_state(self):
        return self.s.row("SELECT state FROM actions WHERE kind='retire'")["state"]

    def test_exit_is_invoked_once_and_reconciles_after_receipt_loss(self):
        self.complete()
        calls=[]
        terminal=self.terminal

        class HC:
            checked=lambda _, b: terminal
            read=lambda _, a: terminal
            core=lambda _, a: "core"

            def send(_, b, message, **kwargs):
                calls.append((b,message))
                raise HCError("connection lost after input")

        hc=HC()
        retirement.advance(self.s,hc)
        self.assertEqual("unknown",self.action_state())
        retirement.advance(self.s,hc)
        self.assertEqual([(self.b,"/quit")],calls)
        terminal.update(state="finished",exit_code=0,finished_ms=100,created_ms=43)
        retirement.advance(self.s,hc)
        self.assertEqual("unknown",self.action_state())
        terminal.update(created_ms=42)
        retirement.advance(self.s,hc)
        self.assertEqual("confirmed",self.action_state())
        self.assertEqual([],self.s.workers(active_only=False))
        self.assertEqual("normal exit",self.s.row("SELECT reason FROM binding_history")["reason"])
        self.assertTrue(self.native.is_file())

    def test_human_takeover_cancels_prepared_retirement(self):
        self.complete()
        self.s.change_todo("work",self.s.todo("work")["revision"],mode="manual")
        retirement.advance(self.s,None)
        self.assertEqual("cancelled",self.action_state())
        self.assertEqual("t2",self.s.workers(active_only=False)[0]["address"])

    def test_neither_working_nor_changed_leaf_can_exit(self):
        self.complete()
        self.terminal["status"]["state"]="working"

        class HC:
            checked=lambda _, b: self.terminal

        retirement.advance(self.s,HC())
        self.assertEqual("prepared",self.action_state())
        self.terminal["status"]["state"]="done"
        self.set_leaf("sibling")
        retirement.advance(self.s,HC())
        self.assertEqual("prepared",self.action_state())
        self.assertNotEqual("final",pi_session.checked(self.b,self.terminal))

    def test_missing_native_delivery_rolls_back_completion(self):
        with self.assertRaises(Conflict):
            self.s.change_todo("work",1,generation=self.g,status="completed",evidence=["proof"],delivery="wrong")
        self.assertEqual("pending",self.s.todo("work")["status"])

    def test_goal_index_is_read_only_and_separates_context(self):
        env={**os.environ,"PYTHONPATH":str(Path(__file__).resolve().parents[1]/"src"),
             "XDG_STATE_HOME":str(self.base/"state")}
        env.pop("HC_TERMINAL_ID",None)

        def run(*argv):
            return json.loads(subprocess.check_output([sys.executable,"-m","chief_time",*argv],env=env,text=True))

        self.assertEqual([],run("goals"))
        self.assertFalse((self.base/"state").exists())
        for name in ("one","two"):
            run("--goal",name,"add","work",name,"--acceptance","test")
        self.assertEqual({"one":"one","two":"two"},{r["goal"]:r["todos"][0]["goal"] for r in run("goals")})
        self.assertFalse((self.base/"state/chief/default").exists())
        # A mistyped Task ID says so; it never leaves an empty Task in the list.
        for scope in (("--goal","onee"),("--root",str(self.base/"state/chief/goals/onee"))):
            typo=subprocess.run([sys.executable,"-m","chief_time",*scope,"status"],env=env,capture_output=True,text=True)
            self.assertEqual((2,{"error":"no Task named onee"}),(typo.returncode,json.loads(typo.stderr)))
        self.assertEqual(["one","two"],sorted(r["goal"] for r in run("goals")))
