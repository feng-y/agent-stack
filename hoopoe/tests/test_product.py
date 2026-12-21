import sys
import tempfile
from pathlib import Path
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from chief_time.store import Store, Conflict
from chief_time.bridge import action_key
from chief_time.cli import reconcile_launches
from chief_time.views import brief, inspect_todo, render_page


def binding(address,pid=1):
    return {"address":address,"core":"test-core","created_ms":1,"pid":pid,
            "foreground_pid":pid,"app":"claude-code","session":None}


class ProductTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.s=Store(self.tmp.name)
        self.g=self.s.activate(binding("t1"),auto=True)["generation"]

    def tearDown(self):
        self.s.close()
        self.tmp.cleanup()

    def add(self,id,priority=0,depends=None,auto=True):
        return self.s.create_todo(id,"goal "+id,"real proof",["send","launch"],priority,auto,
                                  project="project",spec_ref="/repo/SPEC.md",depends_on=depends)

    def claim(self):
        w=self.s.prepare_wake(self.g)
        return w,self.s.claim(w,self.g)

    def test_dependency_graph_and_priority_release(self):
        self.add("a",5);self.add("b",100,["a"]);self.add("c",10)
        with self.assertRaises(Conflict):self.s.change_todo("a",1,depends_on=["b"])
        with self.assertRaises(Conflict):self.add("unknown",depends=["missing"])
        w,events=self.claim()
        self.assertEqual(["c","a"],[e["todo_id"] for e in events])
        with self.assertRaises(Conflict):self.s.prepare_action(self.g,"b",1,"wrong","launch",{},{"argv":["claude"]},w)
        self.s.change_todo("a",1,generation=self.g,status="completed",evidence=["actual test"])
        self.s.settle(w,self.g,"A verified; C retained")
        w2,events=self.claim()
        self.assertTrue(any(e["kind"]=="dependency.changed" and e["todo_id"]=="b" for e in events))
        self.assertTrue(self.s.ready(self.s.todo("b")))

    def test_dependency_revocation_fences_prepared_effect(self):
        self.add("a");self.s.change_todo("a",1,status="completed",evidence=["old proof"])
        self.add("b",depends=["a"])
        w,_=self.claim()
        self.s.prepare_action(self.g,"b",1,"launch-b","launch",{"cwd":"/repo"}, {"argv":["claude"]},w)
        self.s.change_todo("a",2,status="reviewing")
        with self.assertRaises(Conflict):self.s.begin_action("launch-b",self.g)
        self.assertFalse(self.s.ready(self.s.todo("b")))

    def test_decision_gate_and_versioned_answer(self):
        self.add("a");self.add("b")
        w,_=self.claim()
        q=self.s.ask("a",1,self.g,"choose 1 or 3","impact and recommendation")
        self.assertFalse(self.s.ready(q))
        with self.assertRaises(Conflict):self.s.prepare_action(self.g,"a",2,"bad","launch",{},{"argv":["claude"]},w)
        with self.assertRaises(Conflict):self.s.answer("a",2,"wrong","1")
        with self.assertRaises(Conflict):self.s.change_todo("a",2,generation=self.g,status="completed",evidence=["proof"])
        self.s.change_todo("b",1,generation=self.g,status="completed",evidence=["proof"])
        self.s.settle(w,self.g,"A needs a decision; B finished")
        self.assertIsNone(self.s.prepare_wake(self.g))
        resolved=self.s.answer("a",2,q["decision_id"],"1")
        self.assertTrue(self.s.ready(resolved))
        self.assertEqual("1",resolved["decision_answer"]["answer"])
        with self.assertRaises(Conflict):self.s.answer("a",3,q["decision_id"],"3")
        _,events=self.claim()
        self.assertIn("decision.answered",[e["kind"] for e in events])

    def test_changed_goal_supersedes_question(self):
        self.add("a")
        q=self.s.ask("a",1,self.g,"old question","old basis")
        self.s.change_todo("a",2,acceptance="changed contract")
        with self.assertRaises(Conflict):self.s.answer("a",3,q["decision_id"],"yes")
        self.assertIsNone(self.s.todo("a")["decision"])

    def test_action_dedup_across_progress_revisions(self):
        self.add("a")
        w,_=self.claim()
        target={"cwd":"/repo"};intent={"argv":["claude"]}
        key=action_key("a",1,"launch",target,intent)
        self.s.prepare_action(self.g,"a",1,key,"launch",target,intent,w)
        self.s.begin_action(key,self.g);self.s.action_result(key,"confirmed",{"address":"t2"})
        self.s.change_todo("a",1,generation=self.g,next_action="observe launch")
        self.assertEqual(key,action_key("a",2,"launch",target,intent))
        with self.assertRaises(Conflict):self.s.prepare_action(self.g,"a",2,"different-id","launch",target,intent,w)
        self.assertNotEqual(key,action_key("a",2,"launch",target,{**intent,"intent_ref":"new verified failure"}))

    def test_native_launch_association_is_identity_bound(self):
        self.add("a")
        w,_=self.claim()
        self.s.prepare_action(self.g,"a",1,"launch","launch",{"cwd":"/repo","machine":None},{"argv":["claude"]},w)
        self.s.begin_action("launch",self.g);self.s.action_result("launch","confirmed",{"address":"t2"})
        profile=self.s.profile()["id"]
        class HC:
            def __init__(self):self.match=False
            def read(self,address):
                return {"state":"live","cwd":"/repo","status":{"state":"idle"},"labels":{"chief.profile":profile,"chief.todo":"a","chief.action":"launch" if self.match else "wrong"}}
            def identify(self,address,t):return binding(address,2)
        h=HC();reconcile_launches(self.s,h)
        self.assertEqual([],self.s.workers())
        h.match=True;reconcile_launches(self.s,h);reconcile_launches(self.s,h)
        self.assertEqual(1,len(self.s.workers()))
        self.assertEqual("/repo",self.s.workers()[0]["worktree"])
        self.assertEqual(1,len(self.s.rows("SELECT id FROM inbox WHERE kind='worker.ready'")))
        self.assertEqual([],self.s.pending_launches())

    def test_directory_trust_is_a_durable_launch_blocker_not_worker_ready(self):
        from chief_time import launch_readiness, pipeline, web_api
        from chief_time.bridge import HCError
        self.add("a")
        w,_=self.claim()
        self.s.prepare_action(self.g,"a",1,"trust-launch","launch",{"cwd":"/repo","machine":None},{"argv":["claude"]},w)
        self.s.begin_action("trust-launch",self.g)
        self.s.action_result("trust-launch","confirmed",{"address":"t2"})
        profile=self.s.profile()["id"]
        class HC:
            mode = "trust"
            def read(self,address):
                return {"state":"live","cwd":"/repo","status":{"state":"idle"},
                        "labels":{"chief.profile":profile,"chief.todo":"a","chief.action":"trust-launch"}}
            def identify(self,address,t):
                return binding(address,2)
            def screen(self,address,*,lines):
                assert lines == 0
                if self.mode == "offline": raise HCError("lost connection")
                return {"text":"Quick safety check\nNo, exit\nYes, I trust this folder" if self.mode=="trust" else "",
                        "complete":self.mode!="truncated"}
        h=HC()
        reconcile_launches(self.s,h)
        reconcile_launches(self.s,h)
        self.assertFalse(self.s.workers())
        self.assertEqual(1,len(self.s.rows("SELECT id FROM inbox WHERE kind='worker.startup_blocked'")))
        spec={"id":pipeline.ROOK,"name":"Delivery","ownerTodoId":"a",
              "stages":[{"id":"development","title":"Development","acceptance":"verified candidate"}]}
        self.assertEqual("blocked",pipeline.project(self.s,spec)["stages"][0]["status"])
        self.assertEqual("t2",launch_readiness.pending(self.s)[0]["address"])
        self.assertEqual("blocked",web_api.work_state(self.s,[self.s.todo("a")],[])["status"])
        self.s.close()
        self.s=Store(self.tmp.name)
        for mode in ("offline","truncated"):
            h.mode=mode
            reconcile_launches(self.s,h)
            self.assertFalse(self.s.workers())
        h.mode="ready"
        reconcile_launches(self.s,h)
        reconcile_launches(self.s,h)
        self.assertEqual(1,len(self.s.workers()))
        self.assertEqual([],launch_readiness.pending(self.s))
        self.assertEqual(1,len(self.s.rows("SELECT id FROM inbox WHERE kind='worker.ready'")))
        self.assertEqual("confirmed",self.s.row("SELECT state FROM actions WHERE id='trust-launch'")["state"])

    def test_codex_resume_launch_needs_exact_session_not_a_title_match(self):
        self.add("a")
        w,_=self.claim()
        uid="33333333-3333-4333-8333-333333333333";expected="codex:id:"+uid
        self.s.prepare_action(self.g,"a",1,"resume-launch","launch",{"cwd":"/repo","machine":None},
                              {"argv":["codex","resume",uid],"expected_native_session":expected},w)
        self.s.begin_action("resume-launch",self.g)
        self.s.action_result("resume-launch","confirmed",{"address":"t2"})
        profile=self.s.profile()["id"]
        class HC:
            native={"state":"unresolved","reason":"no evidence"}
            def read(self,address):
                return {"state":"live","cwd":"/repo","status":{"state":"idle"},
                        "labels":{"chief.profile":profile,"chief.todo":"a","chief.action":"resume-launch"}}
            def identify(self,address,t):
                return {**binding(address,2),"app":"codex"}
            def screen(self,address,*,lines):
                return {"text":"","complete":True}
            def session_directory(self,machine=None):
                # hc-session matched the Codex thread by terminal title and cwd only.
                return {"t2":{"app":"codex","native_session":expected,"cwd":"/repo"}}
            def herdr_read(self,op,address,*args):
                b=self.identify(address,None)
                return {"identity":{k:b[k] for k in ("core","created_ms","pid","foreground_pid","app")},"native":self.native}
        h=HC()
        reconcile_launches(self.s,h)
        self.assertFalse(self.s.workers())
        h.native={"state":"resolved","session":uid,"source":"open_file","binding":"x"}
        reconcile_launches(self.s,h)
        self.assertEqual([expected],[w["native_session"] for w in self.s.workers()])

    def test_startup_prompt_requires_controls_and_separates_hook_review(self):
        from chief_time.launch_readiness import classify
        self.assertIsNone(classify("The old trace mentioned Quick safety check and directory trust."))
        self.assertEqual("hooks_review",classify("Hooks need review\n3. Continue without trusting (hooks won't run)"))
        self.assertEqual("directory_trust",classify("Do you trust the contents of this directory?\n1. Yes, continue\n2. No, exit"))

    def test_release_worker_preserves_session_and_prevents_dual_role(self):
        self.add("a");self.add("b");b=binding("t2",2)
        self.s.bind("a",b,"/repo")
        with self.assertRaises(Conflict):self.s.bind("b",b,"/repo")
        self.s.set_mode("manual")
        with self.assertRaises(Conflict):self.s.activate(b,replace=True)
        self.s.unbind("a","t2");self.s.bind("b",b,"/repo")
        self.assertEqual("b",self.s.workers()[0]["todo_id"])

    def test_unfinished_goal_is_not_forgotten_after_settlement(self):
        self.add("a");self.add("b",depends=["a"]);self.add("manual",auto=False)
        w,_=self.claim();self.s.settle(w,self.g,"await progress")
        self.assertEqual(1,len(self.s.ensure_followups(delay=10,stamp=100)))
        self.assertEqual([],self.s.ensure_followups(delay=10,stamp=100))
        self.assertEqual(0,self.s.fire_timers(109))
        self.assertEqual(1,self.s.fire_timers(110))
        _,events=self.claim()
        self.assertEqual(["a"],[e["todo_id"] for e in events])

    def test_expired_unclaimed_notification_fenced_before_requeue(self):
        self.add("a")
        w=self.s.prepare_wake(self.g)
        self.s.delivery(w,"uncertain",{"transport":"unknown"})
        self.assertTrue(self.s.supersede_unclaimed(w,self.g,minimum_age=0))
        with self.assertRaises(Conflict):self.s.claim(w,self.g)
        w2=self.s.prepare_wake(self.g);self.assertNotEqual(w,w2)
        self.s.delivery(w2,"uncertain",{"transport":"unknown"})
        self.assertFalse(self.s.supersede_unclaimed(w2,self.g,minimum_age=0))
        self.s.claim(w2,self.g);self.s.settle(w2,self.g,"resolved late delivery")

    def test_context_and_page_are_derived_and_escaped(self):
        self.add("a");self.add("b",depends=["a"])
        self.s.note("global-pref","preference","global","actual preference","user")
        self.s.note("secret-detail","lesson","project","not loaded wholesale","source")
        self.s.note("unrelated","lesson","other","unrelated","source")
        self.s.change_todo("a",1,goal="<script>alert(1)</script>",priority=99)
        overview=brief(self.s)
        self.assertEqual("a",overview["todos"][0]["id"])
        self.assertEqual("actual preference",overview["preferences"][0]["body"])
        detail=inspect_todo(self.s,"a")
        self.assertEqual({"global-pref","secret-detail"},{n["id"] for n in detail["memory"]})
        page=render_page(self.s)
        self.assertNotIn("<script>alert(1)</script>",page)
        self.assertIn("&lt;script&gt;",page)
        self.assertIn("等待依赖",page)
        self.assertNotIn("not loaded wholesale",page)

    def test_learning_context_is_scoped_bounded_and_never_authority(self):
        self.add("a");self.add("b")
        self.s.note("todo-pref","preference","a","specific preference","human decision")
        self.s.note("project-ref","project","project","canonical contract","repository evidence")
        self.s.note("todo-lesson","lesson","a","verify native result","verified receipt")
        self.s.note("project-lesson","lesson","project","check current candidate","verified artifact")
        self.s.note("retired","lesson","a","old rule","old evidence")
        self.s.retire_note("retired")
        self.s.note("unrelated","lesson","other","wrong project","other evidence")
        self.s.note("other-todo","lesson","b","wrong todo","other evidence")
        for i in range(8):
            self.s.note("global-lesson-"+str(i),"lesson","global","x"*1100,"source")
        before=self.s.todo("a")["authority"]
        detail=inspect_todo(self.s,"a",include_learning=True)
        learning=detail["learning"]
        self.assertEqual("none",learning["authority"])
        self.assertEqual(before,detail["todo"]["authority"])
        self.assertEqual(before,self.s.todo("a")["authority"])
        ids=[n["id"] for n in learning["notes"]]
        self.assertEqual(["todo-pref","project-ref","todo-lesson","project-lesson"],ids[:4])
        self.assertEqual(6,len(ids))
        self.assertTrue(all(n["source"] for n in learning["notes"]))
        self.assertTrue(all(len(n["body"])<=1000 for n in learning["notes"]))
        self.assertTrue(all(n["truncated"] for n in learning["notes"] if n["id"].startswith("global-lesson")))
        self.assertNotIn("learning",inspect_todo(self.s,"a"))
        self.assertNotIn("x"*1000,render_page(self.s))
        # An accumulation of scoped lessons must not starve transferable
        # global lessons and explicit user preferences.
        for i in range(8):
            self.s.note("specific-lesson-"+str(i),"lesson","a","local method","proof")
            self.s.note("specific-pref-"+str(i),"preference","a","local choice","human")
        self.s.note("global-pref","preference","global","shared choice","human")
        self.s.note("global-project","project","global","shared contract","repo")
        rows=inspect_todo(self.s,"a",include_learning=True)["learning"]["notes"]
        self.assertLessEqual(len(rows),10)
        self.assertEqual(2,sum(n["kind"]=="lesson" and n["scope"]=="global" for n in rows))
        self.assertIn("global-pref",[n["id"] for n in rows])
        self.assertIn("global-project",[n["id"] for n in rows])

    def test_recovery_observation_creates_one_new_event(self):
        self.add("a");self.s.bind("a",binding("t2",2))
        self.s.observe("a","t2",{"status":"blocked","turn":1})
        self.s.observe("a","t2",{"status":"idle","turn":1})
        self.s.observe("a","t2",{"status":"idle","turn":1})
        self.assertEqual(1,len(self.s.rows("SELECT id FROM inbox WHERE kind='worker.resumed'")))
        self.s.observe("a","t2",{"status":"blocked","turn":1})
        self.s.observe("a","t2",{"status":"idle","turn":1})
        self.assertEqual(2,len(self.s.rows("SELECT id FROM inbox WHERE kind='worker.resumed'")))

    def test_quiet_settlement_keeps_journal_not_notification(self):
        self.add("a")
        w,_=self.claim()
        self.s.settle(w,self.g,"no material change",quiet=True)
        self.assertEqual([],self.s.snapshot()["outbox"])
        self.assertEqual("no material change",self.s.row("SELECT summary FROM wakes WHERE id=?",(w,))["summary"])
        self.assertEqual([],self.s.snapshot()["pending"])

    def test_v1_profile_upgrade_preserves_goal_and_identity(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as root:
            db=sqlite3.connect(Path(root)/"chief.db")
            db.executescript("""
                CREATE TABLE chief(slot INTEGER PRIMARY KEY,id TEXT NOT NULL,generation INTEGER NOT NULL DEFAULT 0,
                    mode TEXT NOT NULL,binding TEXT,health TEXT NOT NULL DEFAULT 'unbound');
                CREATE TABLE todos(id TEXT PRIMARY KEY,goal TEXT NOT NULL,acceptance TEXT NOT NULL,
                    priority INTEGER NOT NULL DEFAULT 0,status TEXT NOT NULL,mode TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1,authority TEXT NOT NULL,next_action TEXT NOT NULL,
                    evidence TEXT NOT NULL DEFAULT '[]',decision TEXT,updated REAL NOT NULL);
                INSERT INTO chief(slot,id,generation,mode) VALUES(1,'prior-chief',7,'manual');
                INSERT INTO todos(id,goal,acceptance,priority,status,mode,revision,authority,next_action,evidence,decision,updated)
                    VALUES('old','old goal','actual proof',9,'blocked','auto',4,'["send"]','wait','[]','pending question',10);
                PRAGMA user_version=1;
            """)
            db.commit();db.close()
            migrated=Store(root)
            try:
                self.assertEqual("prior-chief",migrated.profile()["id"])
                self.assertEqual(7,migrated.profile()["generation"])
                old=migrated.todo("old")
                self.assertEqual(4,old["revision"])
                self.assertEqual("pending question",old["decision"])
                self.assertTrue(old["decision_id"])
                self.assertEqual([],old["depends_on"])
                self.assertEqual(11,migrated.db.execute("PRAGMA user_version").fetchone()[0])
            finally:migrated.close()

    def test_user_launch_profile_and_result_ack(self):
        self.s.save_launch_profile("configured",["zsh","-ic","pro_cc"])
        self.assertEqual(["zsh","-ic","pro_cc"],self.s.launch_profile("configured"))
        self.add("a");w,_=self.claim();self.s.settle(w,self.g,"observed")
        self.assertEqual(1,brief(self.s)["unread"])
        self.s.ack(["wake:"+w])
        self.assertEqual(0,brief(self.s)["unread"])

if __name__=="__main__":
    unittest.main()
