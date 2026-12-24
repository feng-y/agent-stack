from contextlib import redirect_stdout
import fcntl
import io
import json
import multiprocessing
import os
from pathlib import Path
import sys
import tempfile
import time
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from chief_time import cli, deployment
from chief_time.store import Store
from test_identity import binding

OLD="a"*40
NEW="b"*40

def process(root, venv, interval=1, fd=None):
    # Real task driver process, inherited lock and exec; only native IO is stubbed.
    s=Store(root)
    try:
        with patch.object(sys,"prefix",str(venv)), \
             patch.object(cli,"reconcile_once",return_value={"state":"idle"}), \
             patch.object(cli,"watch_events",return_value=None):
            cli.driver(s,None,interval,fd)
    finally:
        s.close()

class DriverRolloutTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.s=Store(self.root)
        self.releases=self.root/"releases"
        for release in (OLD,NEW):
            prefix=self.releases/release
            (prefix/"bin").mkdir(parents=True)
            (prefix/"release-id").write_text(release)
            worker=prefix/"bin"/"hoopoe-cli"
            worker.write_text(f"#!/bin/sh\nexec {sys.executable} {Path(__file__).resolve()} '{prefix/'venv'}' \"$@\"\n")
            worker.chmod(0o700)
        self.addCleanup(self.s.close)
        self.s.activate(binding("t1",1),auto=True,worktree="/chief")
        self.s.event("next",None,"chief.started",{})
        self.profile=self.s.profile()

    def spin(self,predicate):
        until=time.monotonic()+30  # a new Python process on a busy machine; a passing check does not wait
        while time.monotonic()<until:
            if predicate():return
            time.sleep(.03)
        self.fail("Driver did not reach expected state")

    def spawn(self,release,interval=1):
        p=multiprocessing.get_context("spawn").Process(target=process,
              args=(self.root,self.releases/release/"venv",interval))
        p.start()
        def cleanup():
            if p.is_alive():p.terminate()
            p.join(5)
        self.addCleanup(cleanup)
        return p

    def run_cli(self,*args,expected=0):
        stdout=io.StringIO()
        with patch.object(sys,"argv",["hoopoe-cli","--root",str(self.root),"rollout-driver",*args]), \
             patch.object(deployment,"installed_driver_release",return_value=NEW),redirect_stdout(stdout):
            self.assertEqual(cli.main() or 0,expected)
        return json.loads(stdout.getvalue())

    def test_rollout_drains_only_after_active_wake_and_checks_new_reconcile(self):
        old=self.spawn(OLD)
        self.spin(lambda:deployment.driver_health(self.s)["loaded_release"]==OLD)
        wake=self.s.prepare_wake(self.profile["generation"])
        self.assertEqual("draining",self.run_cli("--wait","0.1",expected=2)["state"])
        time.sleep(1.25)
        self.assertTrue(old.is_alive())
        self.assertEqual(OLD,deployment.driver_health(self.s)["loaded_release"])
        self.s.delivery(wake,"not_sent",{})
        self.spin(lambda:deployment.driver_health(self.s)["loaded_release"]==NEW)
        self.assertTrue(old.is_alive())
        self.assertEqual(old.pid,deployment._driver_record(self.root,"driver.heartbeat")["pid"])
        self.assertEqual("verified",self.run_cli("--wait","0.1")["state"])
        self.assertEqual(self.s.profile(),self.profile)
        self.assertEqual([e["id"] for e in self.s.pending_events()],["next"])

    def test_idle_subscription_exits_on_driver_drain(self):
        executable=self.root/"hc"
        pid_file=self.root/"event-pid"
        executable.write_text("#!/bin/sh\necho $$ > "+str(pid_file)+"\nexec sleep 60\n")
        executable.chmod(0o700)
        stop=cli.DriverWatchStop()
        watcher=threading.Thread(target=cli.watch_events,
              args=(SimpleNamespace(executable=str(executable)),"fixture",threading.Event(),stop),
              daemon=True)
        watcher.start()
        try:self.spin(pid_file.is_file)
        finally:
            stop.set()
            watcher.join(2)
        self.assertFalse(watcher.is_alive())
        with self.assertRaises(ProcessLookupError):
            os.kill(int(pid_file.read_text()),0)

    def test_legacy_heartbeat_never_grants_permission_to_stop(self):
        with (self.root/"driver.lock").open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            deployment.atomic_json(self.root/"driver.heartbeat",{"at":time.time(),"pid":os.getpid(),"interval":1})
            self.assertEqual("unconfirmed_driver",self.run_cli()["state"])
            self.assertEqual("unconfirmed_driver",self.run_cli("--wait","0.1",expected=2)["state"])
            self.assertFalse((self.root/deployment.DRIVER_ROLLOUT).exists())

    def test_unknown_external_action_is_not_drained(self):
        self.s.create_todo("work","goal","proof",["send"],auto=True)
        with self.s.tx():
            self.s.db.execute("INSERT INTO actions(id,todo_id,generation,revision,kind,target,intent,state,updated) VALUES('a','work',1,1,'send','{}','{}','unknown',0)")
        deployment.atomic_json(self.root/deployment.DRIVER_ROLLOUT,
              {"source_instance":"driver-1","source_release":OLD,"target_release":NEW,"expires":time.time()+30})
        with patch.object(sys,"prefix",str(self.releases/OLD/"venv")):
            self.assertIsNone(deployment.driver_rollout_target(self.s,"driver-1",OLD))

    def test_exec_error_keeps_old_driver_and_can_be_retried(self):
        wrapper=self.releases/NEW/"bin"/"hoopoe-cli"
        valid=wrapper.read_text()
        wrapper.write_text("#!/missing-test-interpreter\n")
        old=self.spawn(OLD,interval=15)
        self.spin(lambda:deployment.driver_health(self.s)["loaded_release"]==OLD)
        before=deployment._driver_record(self.root,"driver.heartbeat")
        self.assertEqual("draining",self.run_cli()["state"])
        self.spin(lambda:self.run_cli()["state"]=="handoff_failed")
        self.assertTrue(old.is_alive())
        self.assertEqual(OLD,deployment.driver_health(self.s)["loaded_release"])
        self.assertEqual(before,deployment._driver_record(self.root,"driver.heartbeat"))
        wrapper.write_text(valid)
        self.assertEqual("draining",self.run_cli("--retry")["state"])
        self.spin(lambda:deployment.driver_health(self.s)["loaded_release"]==NEW)
        self.assertEqual(old.pid,deployment._driver_record(self.root,"driver.heartbeat")["pid"])

    def test_malformed_and_expired_request_require_explicit_retry(self):
        old=self.spawn(OLD)
        self.spin(lambda:deployment.driver_health(self.s)["loaded_release"]==OLD)
        wake=self.s.prepare_wake(self.profile["generation"])
        request=self.run_cli()
        request["expires"]="invalid"
        deployment.atomic_json(self.root/deployment.DRIVER_ROLLOUT,request)
        self.assertEqual("expired",self.run_cli()["state"])
        self.assertEqual("invalid",deployment._driver_record(self.root,deployment.DRIVER_ROLLOUT)["expires"])
        self.assertEqual("draining",self.run_cli("--retry")["state"])
        request["expires"]=time.time()-5
        deployment.atomic_json(self.root/deployment.DRIVER_ROLLOUT,request)
        self.s.delivery(wake,"not_sent",{})
        time.sleep(1.2)
        self.assertTrue(old.is_alive())
        self.assertEqual(OLD,deployment.driver_health(self.s)["loaded_release"])

if __name__=="__main__":
    if len(sys.argv)>2 and sys.argv[2]=="--root":
        venv,_,root,_,_,interval,_,fd=sys.argv[1:]
        process(Path(root),venv,float(interval),int(fd))
    else:unittest.main()
