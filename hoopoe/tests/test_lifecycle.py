import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
import goal_fixture
from chief_time.store import Store,Conflict,decode
from chief_time.bridge import HC,HCError,same_identity
from chief_time import lifecycle,survey
from goal_fixture import accept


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


def configure_author(repo):
    run(repo, "config", "user.email", "t@example.invalid")
    run(repo, "config", "user.name", "t")


def make_repo(root):
    repo=Path(root)/"repo";repo.mkdir()
    run(repo,"init","-q","-b","main")
    configure_author(repo)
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
        run(self.repo,"branch","chief/w2",run(self.repo,"commit-tree","-p","HEAD","-m","unmerged","HEAD^{tree}"))
        with self.assertRaisesRegex(Conflict,"分支上有没合入的提交"):lifecycle.create_worktree(self.s,"t",str(self.repo),self.base,"w2",authorization="ok")

    def test_automatic_chief_needs_worktree_authority(self):
        g=self.s.activate(binding("c",1),auto=True)["generation"]
        self.s.change_todo("t",1,mode="auto")
        rev=self.s.todo("t")["revision"]
        with self.assertRaisesRegex(Conflict,"not authorized"):self.create(generation=g,revision=rev)
        # Simulates the authority value main enables for Todos.
        with self.s.tx():goal_fixture.grant(self.s,"t",["worktree"])
        row=lifecycle.create_worktree(self.s,"t",str(self.repo),self.base,"w1",generation=g,revision=rev)
        self.assertEqual("owned",row["state"])
        self.assertEqual("chief",self.s.row("SELECT sender FROM actions WHERE kind='worktree'")["sender"])

    def test_recovery_does_not_take_another_todos_checkout(self):
        with patch.object(lifecycle,"_creating",side_effect=KeyboardInterrupt),self.assertRaises(KeyboardInterrupt):
            self.create()
        self.s.create_todo("other","ship","proof",["launch"])
        other=lifecycle.create_worktree(self.s,"other",str(self.repo),self.base,"w1",authorization="ok")
        with self.assertRaises(Conflict):self.create()
        self.assertEqual([other],lifecycle.worktrees(self.s))

    def test_interrupted_creation_settles_from_git_facts(self):
        real=lifecycle.git
        def crash(cwd,*args,**kw):
            p=real(cwd,*args,**kw)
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
        accept(self.s,"t")
        row=lifecycle.cleanup_worktree(self.s,self.h,path,"main",authorization="ok")
        self.assertEqual("removed",row["state"])
        self.assertFalse(path.exists())
        self.assertTrue(run(self.repo,"rev-parse","--verify","refs/heads/chief/w1"))
        self.assertTrue(decode(row["evidence"])["branch_kept"])
        self.assertEqual(["confirmed","confirmed"],[r["state"] for r in self.s.rows("SELECT state FROM actions WHERE kind='worktree'")])

    def test_cleanup_refuses_unowned_path(self):
        with self.assertRaisesRegex(Conflict,"not an owned"):
            lifecycle.cleanup_worktree(self.s,self.h,self.repo,"main",authorization="ok")


# A caller of ensure_worktree in its own process, which stops itself after the given number of commits.
CALLER='''
import os,signal,sys
from contextlib import contextmanager
from chief_time import lifecycle
from chief_time.store import Store
root,repo,name,commits,how=sys.argv[1:]
real,seen=Store.tx,[]
@contextmanager
def tx(self,*args,**kw):
    with real(self,*args,**kw):yield
    seen.append(1)
    if len(seen)==int(commits):os.kill(os.getpid(),getattr(signal,how))
s=Store(root)
Store.tx=tx
lifecycle.ensure_worktree(s,"t",repo,name,generation=s.profile()["generation"],revision=s.todo("t")["revision"])
'''


class InterruptedCreationTests(unittest.TestCase):
    """The writer is a real process and dies, or is suspended, at each point it can."""
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.origin,_=make_repo(self.tmp.name)
        self.repo=Path(self.tmp.name).resolve()/"clone"
        subprocess.run(["git","clone","-q",str(self.origin),str(self.repo)],check=True)
        configure_author(self.repo)
        self.s=Store(Path(self.tmp.name).resolve()/"state");self.addCleanup(self.s.close)
        self.s.create_todo("t","ship","proof",["worktree"],auto=True)
        self.s.activate(binding("c",1),auto=True)
        self.path=self.s.root/"worktrees"/"w1"
        self.h=FakeHC()

    def advance(self,name):
        (self.origin/name).write_text(name);run(self.origin,"add",name);run(self.origin,"commit","-qm",name)
        return run(self.origin,"rev-parse","HEAD")

    def start(self,commits=0,how="SIGKILL"):
        p=subprocess.Popen([sys.executable,"-c",CALLER,str(self.s.root),str(self.repo),"w1",str(commits),how],
                           env={**os.environ,"PYTHONPATH":str(Path(lifecycle.__file__).resolve().parents[1])},stderr=subprocess.PIPE,text=True)
        self.addCleanup(self.reap,p)
        return p

    def reap(self,p):
        if p.poll() is None:p.kill()
        p.communicate()

    def until(self,found):
        for _ in range(400):
            value=found()
            if value:return value
            time.sleep(.025)
        self.fail("never happened")

    def ensure(self):
        return lifecycle.ensure_worktree(self.s,"t",str(self.repo),"w1",generation=self.s.profile()["generation"],revision=self.s.todo("t")["revision"])

    def assertRebuilt(self,commit):
        row=self.ensure()
        self.assertEqual(("owned",commit),(row["state"],row["base"]))
        self.assertEqual((commit,"chief/w1",""),(run(self.path,"rev-parse","HEAD"),run(self.path,"branch","--show-current"),run(self.path,"status","--porcelain")))
        self.assertEqual([],self.s.rows("SELECT id FROM actions WHERE state IN ('prepared','unknown')"))
        self.assertEqual(row["path"],self.ensure()["path"])

    def slow_checkout(self):
        """Checking out b.txt blocks in a filter until `release` exists or 30 seconds passed, after a.txt is written."""
        (self.origin/".gitattributes").write_text("b.txt filter=slow\n");run(self.origin,"add",".gitattributes")
        self.advance("b.txt")
        gate=Path(self.tmp.name)/"slow.sh"
        gate.write_text('cd "%s"; echo $$ > entered; i=0\nwhile [ ! -e release ]; do sleep 0.02; i=$((i+1)); [ $i -lt 1500 ] || { touch expired; break; }; done\ncat\n'%self.tmp.name)
        run(self.repo,"config","filter.slow.smudge","sh "+str(gate))
        entered=Path(self.tmp.name)/"entered"
        return lambda:entered.exists() and entered.read_text().strip()

    def test_killed_after_each_commit_and_main_advanced_the_next_call_rebuilds_from_it(self):
        for commits,state in ((1,"prepared"),(2,"unknown"),(3,"unknown")):
            with self.subTest(commits):
                self.doCleanups();self.setUp()
                self.assertEqual(-signal.SIGKILL,self.start(commits).wait(30))
                self.assertEqual([state],[a["state"] for a in self.s.rows("SELECT state FROM actions")])
                self.assertRebuilt(self.advance("later"))

    def test_git_killed_half_way_is_cleaned_and_rebuilt(self):
        entered=self.slow_checkout();caller=self.start()
        git=os.getpgid(int(self.until(entered)))
        self.assertNotEqual(git,os.getpgid(caller.pid))
        caller.kill();caller.wait()
        os.killpg(git,signal.SIGKILL)
        self.assertEqual("chief/w1",run(self.path,"branch","--show-current"),"the branch is right although files are missing")
        (Path(self.tmp.name)/"release").touch()
        def rebuilt():
            try:self.assertRebuilt(run(self.origin,"rev-parse","HEAD"));return True
            except lifecycle.Busy:return False
        self.until(rebuilt)
        self.assertEqual("b.txt",(self.path/"b.txt").read_text())

    def test_git_that_outlives_its_caller_keeps_the_lock_and_its_checkout_is_then_used(self):
        entered=self.slow_checkout();caller=self.start()
        self.until(entered)
        caller.kill();caller.wait()
        with self.assertRaises(lifecycle.Busy):self.ensure()
        with self.assertRaises(lifecycle.Busy):lifecycle.cleanup_worktree(self.s,self.h,self.path,"main",authorization="ok")
        (Path(self.tmp.name)/"release").touch()
        def used():
            try:return self.ensure()
            except lifecycle.Busy:return None
        row=self.until(used)
        self.assertEqual(("owned",True),(row["state"],decode(row["evidence"])["recovered"]))
        self.assertEqual("b.txt",(self.path/"b.txt").read_text())
        self.assertEqual(1,len(self.s.rows("SELECT id FROM actions")))

    def unsettled(self):
        """A checkout Git finished whose creation nobody settled."""
        self.assertEqual(-signal.SIGKILL,self.start(3).wait(30))
        run(self.repo,"worktree","add","-q","-b","chief/w1",str(self.path),"origin/main")

    def test_a_finished_checkout_with_work_in_it_is_kept_whatever_state_the_work_is_in(self):
        for busy in (False,True):
            with self.subTest(index_lock=busy):
                self.doCleanups();self.setUp();self.unsettled()
                (self.path/"done.txt").write_text("done")
                run(self.path,"add","done.txt");run(self.path,"-c","user.email=t@example.invalid","-c","user.name=t","commit","-qm","work")
                head=run(self.path,"rev-parse","HEAD")
                (self.path/"draft.txt").write_text("draft")
                if busy:(Path(run(self.path,"rev-parse","--absolute-git-dir"))/"index.lock").touch()
                row=self.ensure()
                self.assertEqual(("owned",True),(row["state"],decode(row["evidence"])["recovered"]))
                self.assertEqual((head,"draft"),(run(self.path,"rev-parse","HEAD"),(self.path/"draft.txt").read_text()))
                self.assertEqual(["confirmed"],[a["state"] for a in self.s.rows("SELECT state FROM actions")])

    def test_a_finished_checkout_that_a_person_locked_is_kept_with_its_files(self):
        for reason in ((),("--reason","my draft")):
            with self.subTest(reason):
                self.doCleanups();self.setUp();self.unsettled()
                (self.path/"draft.txt").write_text("draft")
                run(self.repo,"worktree","lock",*reason,str(self.path))
                self.assertEqual("owned",self.ensure()["state"])
                self.assertEqual("draft",(self.path/"draft.txt").read_text())

    def test_a_finished_checkout_on_another_branch_is_left_to_the_person(self):
        self.unsettled()
        run(self.path,"switch","-qc","mine")
        (self.path/"draft.txt").write_text("draft")
        with self.assertRaisesRegex(Conflict,"is on mine instead of chief/w1; switch it back"):self.ensure()
        self.assertEqual("draft",(self.path/"draft.txt").read_text())
        run(self.path,"switch","-q","chief/w1")
        self.assertEqual("owned",self.ensure()["state"])
        self.assertEqual("draft",(self.path/"draft.txt").read_text())

    def test_a_checkout_whose_repository_cannot_be_read_is_kept(self):
        self.unsettled()
        (self.path/"draft.txt").write_text("draft")
        away=self.repo.with_name("away")
        real=lifecycle._settle_interrupted
        def unmounted(*args):
            self.repo.rename(away)
            try:return real(*args)
            finally:away.rename(self.repo)
        with patch.object(lifecycle,"_settle_interrupted",unmounted),self.assertRaisesRegex(Conflict,"cannot read repository"):self.ensure()
        self.assertEqual("draft",(self.path/"draft.txt").read_text())
        self.assertEqual("owned",self.ensure()["state"])

    def test_what_a_killed_git_left_is_removed_and_nothing_else_of_the_repository(self):
        import shutil
        for left in ("no directory","no .git file"):
            with self.subTest(left):
                self.doCleanups();self.setUp()
                other=Path(self.tmp.name).resolve()/"other"
                run(self.repo,"worktree","add","-q","-b","other",str(other),"origin/main")
                shutil.rmtree(other)
                self.unsettled()
                # `git worktree add` holds this file, with this text, until it is done.
                (Path(run(self.path,"rev-parse","--absolute-git-dir"))/"locked").write_text("initializing")
                if left=="no directory":shutil.rmtree(self.path)
                else:(self.path/".git").unlink()
                self.assertRebuilt(self.advance("later"))
                listed=run(self.repo,"worktree","list","--porcelain").splitlines()
                self.assertEqual(sorted("worktree "+str(p) for p in (self.repo,other,self.path)),sorted(l for l in listed if l.startswith("worktree ")))
                self.assertEqual([],[l for l in listed if l.startswith("locked")])

    def test_a_suspended_caller_holds_the_lock_and_its_work_survives_when_it_resumes(self):
        caller=self.start(2,"SIGSTOP")
        self.until(lambda:self.s.rows("SELECT id FROM actions WHERE state='unknown'"))
        self.until(lambda:Path("/proc/%d/stat"%caller.pid).read_text().rsplit(") ",1)[1][0]=="T")
        with self.assertRaises(lifecycle.Busy):self.ensure()
        caller.send_signal(signal.SIGCONT)
        self.assertEqual(0,caller.wait(30))
        self.assertRebuilt(run(self.origin,"rev-parse","HEAD"))
        self.assertEqual(1,len(self.s.rows("SELECT id FROM actions")))

    def test_a_checkout_that_fails_or_never_ends_is_removed_with_its_processes(self):
        entered=self.slow_checkout()
        with patch.object(lifecycle,"CHECKOUT_TIMEOUT",1),self.assertRaisesRegex(Conflict,"did not finish"):self.ensure()
        with self.assertRaises(ProcessLookupError):os.kill(int(entered()),0)
        self.assertFalse((Path(self.tmp.name)/"expired").exists())
        self.assertFalse(self.path.exists())
        self.assertEqual(["absent"],[a["state"] for a in self.s.rows("SELECT state FROM actions")])
        (Path(self.tmp.name)/"release").touch()
        self.assertRebuilt(run(self.origin,"rev-parse","HEAD"))

    def clean(self):
        self.assertEqual("removed",lifecycle.cleanup_worktree(self.s,self.h,self.path,"origin/main",authorization="ok")["state"])

    def test_a_cleaned_worktree_is_rebuilt_at_the_same_path_again_and_again(self):
        same=self.ensure()["base"]
        self.clean();self.assertRebuilt(same)
        self.clean();self.assertRebuilt(self.advance("later"))
        self.clean();self.assertRebuilt(self.advance("later still"))
        self.assertEqual(["confirmed"]*7,[a["state"] for a in self.s.rows("SELECT state FROM actions")])

    def test_a_rebuild_interrupted_after_each_commit_can_be_repeated_and_cleaned(self):
        for commits in (1,2,3):
            with self.subTest(commits):
                self.doCleanups();self.setUp()
                base=self.ensure()["base"];self.clean()
                self.assertEqual(-signal.SIGKILL,self.start(commits).wait(30))
                self.assertRebuilt(base)
                self.clean();self.assertRebuilt(base)

    def test_commits_that_main_does_not_have_are_never_reset(self):
        self.ensure();self.clean()
        kept=run(self.repo,"commit-tree","-p","origin/main","-m","kept","origin/main^{tree}")
        run(self.repo,"update-ref","refs/heads/chief/w1",kept)
        with self.assertRaisesRegex(Conflict,"分支上有没合入的提交"):self.ensure()
        self.assertEqual(kept,run(self.repo,"rev-parse","chief/w1"))
        self.assertFalse(self.path.exists())

    def test_cleanup_refuses_while_a_native_turn_runs_or_its_host_is_silent(self):
        from chief_time import native_execution
        self.ensure()
        native_execution.reserve_lane(self.s,"t",str(self.path))
        def answer(value):
            def request(path,req):
                self.assertEqual({"op":"state","task":self.s.profile()["id"]+":t"},req)
                if isinstance(value,Exception):raise value
                return {"pending":value}
            return patch.object(native_execution,"local_request",request)
        for value,reason in (([{"id":"turn"}],"still running"),(Conflict("native host is not running on this Workspace"),"cannot verify")):
            with answer(value),self.assertRaisesRegex(Conflict,reason):self.clean()
        self.assertEqual("owned",lifecycle.worktrees(self.s)[0]["state"])
        with answer([]):self.clean()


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
