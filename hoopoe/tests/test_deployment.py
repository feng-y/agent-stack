from contextlib import closing
import sqlite3
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
import goal_fixture
from chief_time.store import Store,Conflict,decode
from chief_time.deployment import export_profile,import_profile
from chief_time import identity
from test_identity import FakeHC,binding,SID

class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.base=Path(self.tmp.name)
        self.s=Store(self.base/"source")
        self.a=binding("t2",2)
        self.s.activate(binding("t1",1),auto=True,worktree="/chief")
        self.s.create_todo("a","repair","proof",["send"],auto=True)
        self.a=self.s.bind("a",self.a,"/repo")
        self.wid=self.s.workers()[0]["worker_id"]
        self.s.remember_native(self.wid,self.a,SID)
        self.s.note("memory","preference","global","keep","test")
    def tearDown(self):
        self.s.close();self.tmp.cleanup()
    def moved(self):
        self.s.set_mode("stopped")
        result=export_profile(self.s,self.base/"profile.zip")
        restore=import_profile(self.base/"target",self.base/"profile.zip")
        self.assertEqual(result["profile_id"],restore["profile_id"])
        return Store(self.base/"target")
    def test_stopped_transfer_preserves_and_fences(self):
        aid=self.s.queue_human_send("a",self.a,1,"queued")
        self.s.group_input("goal","a"*32)
        with self.assertRaises(Conflict):export_profile(self.s,self.base/"bad.zip")
        t=self.moved()
        try:
            self.assertIsNone(t.profile()["binding"])
            self.assertEqual("stopped",t.profile()["mode"])
            self.assertEqual(self.wid,t.workers()[0]["worker_id"])
            self.assertEqual("detached",t.workers()[0]["route_state"])
            self.assertEqual(aid,t.queued_human()[0]["id"])
            self.assertEqual("keep",t.row("SELECT body FROM memory WHERE id='memory'")["body"])
            self.assertEqual(1,t.row("SELECT COUNT(*) n FROM group_inputs")["n"])
            with self.assertRaises(Conflict):self.s.set_mode("auto")
            with self.assertRaises(Conflict):self.s.group_input("cannot write source")
            with self.assertRaises(Conflict):self.s.activate(binding("t9",9),auto=True,replace=True)
            with self.assertRaises(Conflict):import_profile(self.base/"target",self.base/"profile.zip")
        finally:t.close()
    def test_new_core_bare_id_is_not_trusted(self):
        aid=self.s.queue_human_send("a",self.a,1,"queued")
        t=self.moved()
        try:
            h=FakeHC();h.locations=lambda:{None:"different-core"}
            b={**binding("t2",2),"core":"different-core"}
            h.add(b,"/repo",{"chief.profile":t.profile()["id"],"chief.role":"worker","chief.member":self.wid,"chief.todo":"a"},SID)
            t.activate({**binding("t1",1),"core":"different-core"},auto=True)
            self.assertEqual([],identity.recover_detached(t,h))
            self.assertEqual("detached",t.workers()[0]["route_state"])
            self.assertFalse(t.admit_human_send(aid))
            identity.attach(t,h,self.wid,"t2")
            self.assertEqual("bound",t.workers()[0]["route_state"])
            self.assertEqual("different-core",t.queued_human()[0]["target"]["core"])
            self.assertTrue(t.admit_human_send(aid))
        finally:t.close()
    def test_same_core_automatic_restore(self):
        aid=self.s.queue_human_send("a",self.a,1,"queued")
        t=self.moved()
        try:
            h=FakeHC();h.locations=lambda:{None:"isolated"}
            h.add(binding("t8",8),"/repo",sid=SID)
            self.assertEqual(1,len(identity.recover_detached(t,h)))
            self.assertEqual("t8",t.queued_human()[0]["target"]["address"])
            self.assertEqual(self.wid,t.workers()[0]["worker_id"])
            self.assertEqual(aid,t.queued_human()[0]["id"])
        finally:t.close()
    def test_unknown_effect_remains_original_and_blocks_replay(self):
        aid=self.s.queue_human_send("a",self.a,1,"maybe sent")
        self.assertTrue(self.s.admit_human_send(aid))
        t=self.moved()
        try:
            self.assertEqual("unknown",t.row("SELECT state FROM actions WHERE id=?",(aid,))["state"])
            self.assertEqual("t2",decode(t.row("SELECT target FROM actions WHERE id=?",(aid,))["target"])["address"])
            t.activate(binding("t9",9),auto=True)
            h=FakeHC();h.locations=lambda:{None:"isolated"};h.add(binding("t8",8),"/repo",sid=SID)
            identity.recover_detached(t,h)
            w=t.workers()[0]
            second=t.queue_human_send("a",w["binding"],t.todo("a")["revision"],"later")
            self.assertFalse(t.admit_human_send(second))
        finally:t.close()
    def test_bad_checksum_rejected_without_target(self):
        t=self.moved();t.close()
        with zipfile.ZipFile(self.base/"profile.zip") as z:
            m=z.read("manifest.json");body=z.read("chief.db")
        with zipfile.ZipFile(self.base/"corrupt.zip","w") as z:
            z.writestr("manifest.json",m);z.writestr("chief.db",body+b"x")
        with self.assertRaises(Conflict):import_profile(self.base/"corrupt-target",self.base/"corrupt.zip")
        self.assertFalse((self.base/"corrupt-target").exists())
    def test_export_preserves_open_wake_events_not_old_claim(self):
        p=self.s.profile();wake=self.s.prepare_wake(p["generation"]);self.s.claim(wake,p["generation"])
        t=self.moved()
        try:
            self.assertEqual("abandoned",t.row("SELECT state FROM wakes WHERE id=?",(wake,))["state"])
            self.assertIsNone(t.open_wake())
            self.assertGreater(t.row("SELECT COUNT(*) n FROM inbox WHERE settled=0 AND wake_id IS NULL")["n"],0)
        finally:t.close()

class SuperAgentStartTests(unittest.TestCase):
    """No Core runs here. tests/test_drivers.py starts a Chief that a running Core picks up."""
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name).resolve()
        hc=self.base/"hc"
        hc.write_text('#!/bin/sh\necho "$@" >> "%s"\nexit 1\n'%(self.base/"hc.log"));hc.chmod(0o700)
        self.env={**{k:v for k,v in os.environ.items() if k!="HC_TERMINAL_ID"},"PYTHONPATH":str(Path(__file__).resolve().parents[1]/"src"),
                  "CHIEF_HC":str(hc),"CHIEF_HOME":str(self.base/"default"),"CHIEF_TIME_CATALOG":str(self.base/"goals")}
    def run_cli(self,*args):
        return subprocess.run([sys.executable,"-m","chief_time",*args],env=self.env,text=True,capture_output=True,timeout=40)
    def test_the_core_is_named_when_it_is_not_running(self):
        done=self.run_cli("start","--engine","superagent")
        self.assertEqual((0,{"state":"waiting_for_core"}),(done.returncode,json.loads(done.stdout)["driver"]))
        self.assertIn("hoopoe-core start",done.stderr)
        self.assertFalse((self.base/"hc.log").exists())
    def test_a_switch_that_was_not_accepted_is_not_reported_as_running(self):
        self.assertEqual(0,self.run_cli("status").returncode)
        (self.base/"default"/"engine.json").write_text('{"engine":"superagent"}')
        with closing(sqlite3.connect(self.base/"default"/"chief.db")) as db,db:db.execute("UPDATE chief SET mode='auto'")
        done=self.run_cli("start-driver")
        self.assertEqual(2,done.returncode)
        self.assertIn("start the SuperAgent engine before starting its driver",json.loads(done.stderr)["error"])
    def test_a_profile_that_no_core_manages_is_not_reported_as_running(self):
        root=self.base/"else where"
        for command in (("start","--engine","superagent"),("start-driver",)):
            done=self.run_cli("--root",str(root),*command)
            self.assertEqual(2,done.returncode)
            error=json.loads(done.stderr)["error"]
            self.assertIn("Chief is not running",error)
            self.assertIn("hoopoe-cli --root '%s' driver"%root,error)
        self.assertFalse((self.base/"hc.log").exists())

if __name__=="__main__":unittest.main()
