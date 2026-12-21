import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from chief_time.store import Store,Conflict,decode
from chief_time.bridge import HC,HCError,same_identity
from chief_time import lifecycle,survey


def binding(address,pid,app="claude-code"):
    return {"address":address,"core":"isolated","created_ms":pid*100,"pid":pid,
            "foreground_pid":pid,"app":app,"session":None}


class FakeHC:
    observe=HC.observe
    def __init__(self):
        self.terminals={};self.directory={};self.disconnected=False;self.label_error=None;self.labels_applied=[]
    def add(self,b,cwd,labels=None):
        self.terminals[b["address"]]={"state":"live","address":b["address"],"reported":True,"turn":1,
            "status":{"state":"working","app":b["app"]},"cwd":cwd,
            "foreground":{"pid":b["foreground_pid"],"cwd":cwd},"binding":b,"labels":dict(labels or {}),"created_ms":b["created_ms"],"pid":b["pid"]}
    def core(self,address):
        if self.disconnected:raise HCError('disconnected','unavailable')
        return 'isolated'
    def read(self,address):
        if self.disconnected:raise HCError("disconnected","unavailable")
        if address not in self.terminals:raise HCError("missing","not_found")
        return self.terminals[address]
    def identify(self,address,t=None):
        t=t or self.read(address)
        if t["state"]!="live":raise Conflict("target is not a live reporting agent")
        return dict(t["binding"])
    def checked(self,b):
        t=self.read(b["address"])
        if not same_identity(b,self.identify(b["address"],t)):raise Conflict("identity changed")
        return t
    def session_directory(self,machine=None):return self.directory
    def call(self,*args,**kw):
        if args[0]=="ls":
            if self.disconnected:raise HCError("disconnected","unavailable")
            return {"terminals":[{"address":a,"state":t["state"]} for a,t in self.terminals.items()]}
        if args[0]=="label":
            if self.label_error:raise self.label_error
            t=self.read(args[1]);self.labels_applied.append(args[1])
            for v in args[2:]:k,val=v.split("=",1);t["labels"][k]=val
            return {}
        raise AssertionError(args)


def run(cwd,*args):
    return subprocess.run(["git","-C",str(cwd),*args],check=True,capture_output=True,text=True).stdout.strip()


def make_repo(root):
    repo=Path(root)/"repo";repo.mkdir()
    run(repo,"init","-q","-b","main");run(repo,"config","user.email","t@example.invalid");run(repo,"config","user.name","t")
    (repo/"a.txt").write_text("a\n");run(repo,"add","a.txt");run(repo,"commit","-qm","base")
    return repo.resolve(),run(repo,"rev-parse","HEAD")


class AdoptionTests(unittest.TestCase):
    def setUp(self):
        env=patch.dict(os.environ);env.start();self.addCleanup(env.stop);os.environ.pop("HC_TERMINAL_ID",None)
        self.tmp=tempfile.TemporaryDirectory()
        self.s=Store(Path(self.tmp.name)/"state")
        self.h=FakeHC()
        self.chief=binding("c",1);self.h.add(self.chief,"/chief",{"chief.role":"controller","chief.profile":self.s.profile()["id"]})
        self.s.activate(self.chief,worktree="/chief")
        self.b2=binding("t2",2);self.b3=binding("t3",3)
        self.h.add(self.b2,"/repo/a");self.h.add(self.b3,"/repo/b")
        self.write_survey()
    def tearDown(self):self.s.close();self.tmp.cleanup()

    def write_survey(self,sid="s1"):
        sessions=[{"address":a,"identity":dict(t["binding"]),"worktree":t["cwd"],"sources":[]} for a,t in self.h.terminals.items() if a!="c"]
        survey.atomic_json(self.s.root/"survey.json",{"survey_id":sid,"observed_at":1,"project":None,"sessions":sessions,"assessment":None})

    def plan(self,sid="s1"):
        return {"survey_id":sid,"todos":[
            {"id":"later","goal":"ship b","acceptance":"tests pass","authority":["send"],"priority":1,"project":"/repo",
             "spec_ref":"spec#b","depends_on":["first"],"addresses":["t3"]},
            {"id":"first","goal":"ship a","acceptance":"review ok","authority":[],"priority":2,"project":"/repo",
             "spec_ref":"spec#a","depends_on":[],"addresses":["t2"]}]}

    def test_batch_creates_binds_and_labels_then_is_idempotent(self):
        r=lifecycle.adopt_batch(self.s,self.h,self.plan())
        self.assertFalse(r["partial"])
        self.assertEqual({("first","t2","/repo/a"),("later","t3","/repo/b")},{(w["todo_id"],w["address"],w["worktree"]) for w in self.s.workers()})
        later=self.s.todo("later")
        self.assertEqual((["send"],["first"],"manual","spec#b",1),(later["authority"],later["depends_on"],later["mode"],later["spec_ref"],later["priority"]))
        self.assertEqual("first",self.h.terminals["t2"]["labels"]["chief.todo"])
        self.assertEqual(2,len(self.s.rows("SELECT id FROM inbox WHERE kind='worker.adopted'")))
        before=self.s.snapshot();labelled=list(self.h.labels_applied)
        again=lifecycle.adopt_batch(self.s,self.h,self.plan())
        self.assertEqual(["unchanged","unchanged"],[w["bound"] for w in again["workers"]])
        self.assertEqual(["unchanged","unchanged"],[w["label"] for w in again["workers"]])
        self.assertEqual(labelled,self.h.labels_applied)
        self.assertEqual(before["workers"],self.s.snapshot()["workers"])

    def assertRefusedWithoutChange(self,plan=None):
        before=self.s.snapshot()
        with self.assertRaises(Conflict):lifecycle.adopt_batch(self.s,self.h,plan or self.plan())
        self.assertEqual(before,self.s.snapshot())
        self.assertEqual([],self.h.labels_applied)

    def test_whole_batch_refused_before_any_effect(self):
        cases={
          "stale survey":lambda:None,
          "foreign chief":lambda:self.h.terminals["t3"]["labels"].update({"chief.profile":"other"}),
          "controller":lambda:self.h.terminals["t3"]["labels"].update({"chief.role":"controller"}),
          "replaced process":lambda:self.h.terminals["t3"]["binding"].update(pid=99),
          "moved worktree":lambda:self.h.terminals["t3"]["foreground"].update(cwd="/elsewhere"),
        }
        for name,mutate in cases.items():
            with self.subTest(name):
                self.tearDown();self.setUp();mutate()
                self.assertRefusedWithoutChange(self.plan("old") if name=="stale survey" else None)

    def test_other_todo_and_missing_explicit_fields_refused(self):
        self.s.create_todo("x","other","proof",[])
        self.s.bind("x",self.b3,"/repo/b")
        self.assertRefusedWithoutChange()
        plan=self.plan();del plan["todos"][0]["authority"]
        self.assertRefusedWithoutChange(plan)
        plan=self.plan();plan["todos"][0]["depends_on"]=["later"]
        self.assertRefusedWithoutChange(plan)

    def test_changed_existing_todo_definition_refused(self):
        self.s.create_todo("first","different goal","review ok",[],2,False,"/repo","spec#a",[])
        self.assertRefusedWithoutChange()

    def test_label_failure_is_visible_after_atomic_store_change(self):
        self.h.label_error=HCError("label refused","unavailable")
        r=lifecycle.adopt_batch(self.s,self.h,self.plan())
        self.assertTrue(r["partial"])
        self.assertTrue(all(w["label"].startswith("failed") for w in r["workers"]))
        self.assertEqual(2,len(self.s.workers()))
        self.assertEqual(2,len(self.s.rows("SELECT id FROM inbox WHERE kind='worker.label_failed'")))


class WorktreeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.s=Store(Path(self.tmp.name)/"state")
        self.repo,self.base=make_repo(self.tmp.name)
        self.s.create_todo("t","ship","proof",["launch"])
        self.h=FakeHC()
    def tearDown(self):self.s.close();self.tmp.cleanup()

    def create(self,**kw):
        return lifecycle.create_worktree(self.s,"t",str(self.repo),self.base,"w1",authorization="user asked for w1",**kw)

    def test_create_records_actual_evidence_and_is_idempotent(self):
        row=self.create()
        path=self.s.root/"worktrees"/"w1"
        self.assertEqual(("owned",str(path),"chief/w1"),(row["state"],row["path"],row["branch"]))
        self.assertEqual(self.base,run(path,"rev-parse","HEAD"))
        a=self.s.row("SELECT * FROM actions WHERE kind='worktree'")
        self.assertEqual(("confirmed","human"),(a["state"],a["sender"]))
        self.assertEqual(self.base,decode(a["receipt"])["head"])
        self.assertEqual("user asked for w1",decode(a["intent"])["authorization"])
        self.assertEqual(row,self.create())
        self.assertEqual(1,len(self.s.rows("SELECT id FROM actions")))

    def test_refuses_inexact_or_unauthorized_requests(self):
        for kw in ({"commit":"HEAD"},{"repo":"repo"},{"name":"../x"},{"authorization":" "}):
            with self.subTest(kw):
                args={"repo":str(self.repo),"commit":self.base,"name":"w1","authorization":"ok",**kw}
                with self.assertRaises(Conflict):
                    lifecycle.create_worktree(self.s,"t",args["repo"],args["commit"],args["name"],authorization=args["authorization"])
        self.assertFalse((self.s.root/"worktrees"/"w1").exists())
        run(self.repo,"branch","chief/w2")
        with self.assertRaises(Conflict):lifecycle.create_worktree(self.s,"t",str(self.repo),self.base,"w2",authorization="ok")

    def test_automatic_chief_needs_worktree_authority(self):
        g=self.s.activate(binding("c",1),auto=True)["generation"]
        self.s.change_todo("t",1,mode="auto")
        rev=self.s.todo("t")["revision"]
        with self.assertRaisesRegex(Conflict,"not authorized"):self.create(generation=g,revision=rev)
        # Simulates the authority value main enables for Todos.
        with self.s.tx():self.s.db.execute("UPDATE todos SET authority='[\"worktree\"]' WHERE id='t'")
        row=lifecycle.create_worktree(self.s,"t",str(self.repo),self.base,"w1",generation=g,revision=rev)
        self.assertEqual("owned",row["state"])
        self.assertEqual("chief",self.s.row("SELECT sender FROM actions WHERE kind='worktree'")["sender"])

    def test_interrupted_creation_settles_from_git_facts(self):
        real=lifecycle.git
        def crash(cwd,*args):
            p=real(cwd,*args)
            if args[:2]==("worktree","add"):raise KeyboardInterrupt
            return p
        with patch.object(lifecycle,"git",crash),self.assertRaises(KeyboardInterrupt):self.create()
        self.assertEqual("creating",lifecycle.worktrees(self.s)[0]["state"])
        self.assertEqual("unknown",self.s.row("SELECT state FROM actions")["state"])
        self.assertEqual("owned",self.create()["state"])
        self.assertEqual("confirmed",self.s.row("SELECT state FROM actions")["state"])

    def test_cleanup_requires_clean_integrated_and_no_live_worker(self):
        path=Path(self.create()["path"])
        (path/"b.txt").write_text("b\n")
        with self.assertRaisesRegex(Conflict,"uncommitted"):lifecycle.cleanup_worktree(self.s,self.h,path,"main",authorization="ok")
        run(path,"add","b.txt");run(path,"-c","user.email=t@example.invalid","-c","user.name=t","commit","-qm","work")
        with self.assertRaisesRegex(Conflict,"not integrated"):lifecycle.cleanup_worktree(self.s,self.h,path,"main",authorization="ok")
        run(self.repo,"merge","-q","--ff-only","chief/w1")
        w=binding("t9",9);self.h.add(w,str(path));self.s.bind("t",w,str(path))
        with self.assertRaisesRegex(Conflict,"still bound"):lifecycle.cleanup_worktree(self.s,self.h,path,"main",authorization="ok")
        self.s.unbind("t","t9")
        with self.assertRaisesRegex(Conflict,"live terminal t9"):lifecycle.cleanup_worktree(self.s,self.h,path,"main",authorization="ok")
        self.h.disconnected=True
        with self.assertRaisesRegex(Conflict,"cannot verify"):lifecycle.cleanup_worktree(self.s,self.h,path,"main",authorization="ok")
        self.h.disconnected=False;self.h.terminals["t9"]["state"]="finished"
        self.s.change_todo("t",self.s.todo("t")["revision"],status="completed",evidence=["merged"])
        row=lifecycle.cleanup_worktree(self.s,self.h,path,"main",authorization="ok")
        self.assertEqual("removed",row["state"])
        self.assertFalse(path.exists())
        self.assertTrue(run(self.repo,"rev-parse","--verify","refs/heads/chief/w1"))
        self.assertTrue(decode(row["evidence"])["branch_kept"])
        self.assertEqual(["confirmed","confirmed"],[r["state"] for r in self.s.rows("SELECT state FROM actions WHERE kind='worktree'")])

    def test_cleanup_refuses_unowned_path(self):
        with self.assertRaisesRegex(Conflict,"not an owned"):
            lifecycle.cleanup_worktree(self.s,self.h,self.repo,"main",authorization="ok")


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.s=Store(Path(self.tmp.name)/"state")
        self.repo,self.base=make_repo(self.tmp.name)
        self.s.create_todo("t","ship","proof",["send","launch"],auto=True)
        self.path=self.s.root/"worktrees"/"w1"
        lifecycle.create_worktree(self.s,"t",str(self.repo),self.base,"w1",authorization="ok")
        self.s.save_launch_profile("claude",["claude","--model","x"])
        self.h=FakeHC();self.b=binding("t5",5);self.h.add(self.b,str(self.path))
        self.b=self.s.bind("t",self.b,str(self.path))
        self.wid=self.s.workers()[0]["worker_id"]
    def tearDown(self):self.s.close();self.tmp.cleanup()

    def plan(self):return lifecycle.recovery_plan(self.s,self.h,self.wid,"claude")

    def test_missing_worker_gets_bounded_launch_plan_in_verified_worktree(self):
        self.h.terminals.pop("t5")
        before=self.s.snapshot()
        p=self.plan()
        self.assertEqual("missing",p["diagnosis"])
        self.assertEqual(["claude","--model","x"],p["launch"]["argv"])
        self.assertEqual(str(self.path),p["launch"]["cwd"])
        self.assertTrue(p["launch"]["intent_ref"].startswith("recover:"+self.wid+":"))
        self.assertEqual(self.b,p["previous_binding"])
        self.assertIn("recover-worker",p["steps"][-1])
        self.assertEqual(before,self.s.snapshot())

    def test_unreachable_live_and_replaced_are_not_relaunched(self):
        self.assertEqual(("working",None),(self.plan()["diagnosis"],self.plan()["launch"]))
        self.h.terminals["t5"]["binding"]=binding("t5",6)
        self.assertEqual(("identity_changed",None),(self.plan()["diagnosis"],self.plan()["launch"]))
        self.h.disconnected=True
        self.assertEqual(("unreachable",None),(self.plan()["diagnosis"],self.plan()["launch"]))

    def test_finished_worker_with_native_session_elsewhere_reconciles(self):
        sid="claude:id:11111111-1111-4111-8111-111111111111"
        with self.s.tx():self.s.db.execute("UPDATE workers SET native_session=? WHERE worker_id=?",(sid,self.wid))
        self.h.terminals["t5"]["state"]="finished"
        self.h.directory={"t7":{"native_session":sid}}
        p=self.plan()
        self.assertEqual(("finished",None),(p["diagnosis"],p["launch"]))
        self.assertIn("t7",p["steps"][-1])

    def test_finished_worker_is_not_relaunched_over_unidentified_live_agent_in_worktree(self):
        # hc 0.1.23 + hc-session report no native session id, so continuity is unverified.
        self.h.terminals["t5"].update(state="finished",status=None,exit_code=0,reason="exited")
        self.h.add(binding("t7",7),str(self.path/"sub"))
        p=self.plan()
        self.assertEqual(("finished",None),(p["diagnosis"],p["launch"]))
        self.assertTrue(any("t7" in x for x in p["steps"]))
        self.h.terminals["t7"]["state"]="finished"
        self.assertTrue(self.plan()["launch"])

    def test_managed_recovery_never_uses_new_role_pin_or_replaces_native_thread(self):
        from unittest.mock import patch
        from chief_time import execution_choices, runtime_catalog
        fake=Path(self.tmp.name)/"claude"
        fake.write_text("#!/bin/sh\nexit 0\n");fake.chmod(0o700)
        catalog=self.s.root.parent
        sid="claude:id:11111111-1111-4111-8111-111111111111"
        wrong="claude:id:22222222-2222-4222-8222-222222222222"
        gen=self.s.activate(binding("c",1),auto=True)["generation"]
        rev=self.s.todo("t")["revision"]
        original={**binding("t5",5),"session":sid}
        self.h.terminals["t5"]["binding"]=original
        original=self.s.bind("t",original,str(self.path))
        with patch("chief_time.execution_choices.executable",return_value=str(fake)):
            pinned=execution_choices.ensure_choice(catalog,"native:claude-code","sonnet")
            next_pin=execution_choices.ensure_choice(catalog,"native:claude-code","opus")
        runtime_catalog.pin(self.s.root,"development",pinned)
        chosen=runtime_catalog.select(self.s.root,"development")
        target={"cwd":str(self.path),"machine":None}
        intent={"argv":chosen["argv"],"runtime":{"role":"development",**{k:v for k,v in chosen.items() if k!="argv"}}}
        self.s.prepare_action(gen,"t",rev,"original-managed","launch",target,intent)
        self.s.begin_action("original-managed",gen)
        self.s.action_result("original-managed","confirmed",{"address":"t5"})
        self.s.associate_launch("original-managed",original,str(self.path),native_status="idle")
        self.assertEqual(self.s.row("SELECT worker_id FROM actions WHERE id='original-managed'")["worker_id"],self.wid)
        runtime_catalog.pin(self.s.root,"development",next_pin)
        self.h.disconnected=True
        self.assertIsNone(lifecycle.recovery_plan(self.s,self.h,self.wid)["launch"])
        self.h.disconnected=False
        self.h.terminals.pop("t5")
        plan=lifecycle.recovery_plan(self.s,self.h,self.wid)
        self.assertEqual(plan["launch"]["runtime"]["ref"],pinned)
        self.assertEqual(plan["launch"]["argv"],[str(fake),"--model","sonnet","--resume",sid.split(":")[-1]])
        self.assertIsNone(lifecycle.recovery_plan(self.s,self.h,self.wid,"claude")["launch"])
        intent={"argv":plan["launch"]["argv"],"runtime":plan["launch"]["runtime"],
                "expected_native_session":sid,"recover_worker":self.wid,"previous_binding":original}
        self.s.prepare_action(gen,"t",rev,"recover-managed","launch",target,intent)
        self.s.begin_action("recover-managed",gen)
        self.s.action_result("recover-managed","confirmed",{"address":"t6"})
        with self.assertRaisesRegex(Conflict,"same native session"):
            self.s.associate_launch("recover-managed",{**binding("t6",6),"session":wrong},str(self.path))
        self.assertIsNone(lifecycle.recovery_plan(self.s,self.h,self.wid)["launch"])
        self.assertTrue(self.s.associate_launch("recover-managed",{**binding("t6",6),"session":sid},str(self.path),native_status="idle"))
        self.assertEqual(self.s.workers()[0]["worker_id"],self.wid)
        self.assertEqual(self.s.workers()[0]["native_session"],sid)

    def test_recovery_launch_rebinds_existing_logical_member(self):
        self.h.terminals.pop("t5")
        plan=self.plan()
        gen=self.s.activate(binding("c",1),auto=True)["generation"]
        revision=self.s.todo("t")["revision"]
        target={"cwd":str(self.path),"machine":None}
        intent={"argv":plan["launch"]["argv"],"recover_worker":self.wid,"previous_binding":self.b}
        self.s.prepare_action(gen,"t",revision,"recovery","launch",target,intent)
        self.s.begin_action("recovery",gen)
        self.s.action_result("recovery","confirmed",{"address":"t6"})
        self.assertTrue(self.s.associate_launch("recovery",binding("t6",6),str(self.path),native_status="idle"))
        workers=self.s.workers()
        self.assertEqual([(self.wid,"t6")],[(w["worker_id"],w["address"]) for w in workers])
        self.assertEqual("bound",self.s.row("SELECT association FROM actions WHERE id='recovery'")["association"])
        self.assertFalse(self.s.pending_launches())

    def test_blockers_stop_relaunch(self):
        self.h.terminals.pop("t5")
        for i in range(2):
            with self.s.tx():
                self.s.db.execute("INSERT INTO actions(id,todo_id,generation,revision,kind,target,intent,state,updated) VALUES(?,?,0,1,'launch','{}',?,'confirmed',0)",
                                  ("r"+str(i),"t",'{"argv": ["claude"], "intent_ref": "recover:old'+str(i)+'"}'))
        self.assertIsNone(self.plan()["launch"])
        with self.s.tx():self.s.db.execute("DELETE FROM actions WHERE kind='launch'")
        with self.s.tx():self.s.db.execute("UPDATE worktrees SET state='removed'")
        p=self.plan()
        self.assertIsNone(p["launch"])
        self.assertTrue(any("removed" in x for x in p["steps"]))


class WatchTests(unittest.TestCase):
    def test_watch_change_dedup_and_transport_loss(self):
        with tempfile.TemporaryDirectory() as d:
            s=Store(d)
            try:
                h=FakeHC()
                h.discover=lambda project: [{"binding":binding("t2",2),"status":"working","worktree":"/x","title":"work"}]
                state=survey.watch(s,"/x",30)
                first=state["due"]
                self.assertTrue(survey.poll_watch(s,h,first)["changed"])
                self.assertFalse(survey.poll_watch(s,h,first+30)["changed"])
                self.assertEqual(1,len(s.rows("SELECT id FROM inbox WHERE kind='survey.changed'")))
                h.discover=lambda project: (_ for _ in ()).throw(HCError("offline","unavailable"))
                self.assertTrue(survey.poll_watch(s,h,first+60)["error"])
                survey.poll_watch(s,h,first+90)
                self.assertEqual(1,len(s.rows("SELECT id FROM inbox WHERE kind='survey.unavailable'")))
                self.assertFalse(s.workers())
                self.assertFalse(survey.watch(s,off=True)["enabled"])
                self.assertIsNone(survey.poll_watch(s,h,first+120))
            finally:s.close()


if __name__=="__main__":
    unittest.main()
