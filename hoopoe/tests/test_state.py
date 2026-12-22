import concurrent.futures
import sys
import tempfile
from pathlib import Path
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from chief_time.store import Store, Conflict
from chief_time.cli import tick
from chief_time.bridge import HCError
from goal_fixture import accept


def binding(address="t1", pid=100, app="claude-code"):
    return {"address":address,"core":"core-test","created_ms":1,"pid":pid,
            "foreground_pid":pid,"app":app,"session":None}


class ChiefStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.s=Store(self.tmp.name)
        self.b=binding()
        self.g=self.s.activate(self.b,auto=True)["generation"]
        self.t=self.s.create_todo("a","deliver","actual artifact",["send","launch"],auto=True)
        self.w=binding("t2",200)
        self.w=self.s.bind("a",self.w)

    def tearDown(self):
        self.s.close()
        self.tmp.cleanup()

    def wake(self):
        w=self.s.prepare_wake(self.g)
        self.assertTrue(w)
        self.s.claim(w,self.g,turn=4)
        return w

    def prepare(self,w,key="act",todo="a",target=None):
        self.s.prepare_action(self.g,todo,self.s.todo(todo)["revision"],key,"send",target or self.w,{"message":"fix"},w)

    def test_claim_beats_late_delivery_and_duplicate(self):
        w=self.s.prepare_wake(self.g)
        self.assertEqual(1,len(self.s.claim(w,self.g,turn=4)))
        self.assertFalse(self.s.delivery(w,"uncertain",{"timeout":True}))
        with self.assertRaises(Conflict):self.s.claim(w,self.g)
        self.s.settle(w,self.g,"checked real outcome")
        self.assertIsNone(self.s.open_wake())
        self.assertEqual(1,len(self.s.snapshot()["outbox"]))

    def test_concurrent_wake_single_claim(self):
        def prepare(_):
            s=Store(self.tmp.name)
            try:return s.prepare_wake(self.g)
            finally:s.close()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as e:
            rs=list(e.map(prepare,range(8)))
        self.assertEqual(1,sum(bool(v) for v in rs))
        w=next(v for v in rs if v)
        def claim(_):
            s=Store(self.tmp.name)
            try:s.claim(w,self.g);return True
            except Conflict:return False
            finally:s.close()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as e:
            self.assertEqual(1,sum(e.map(claim,range(8))))

    def test_restart_preserves_unknown_and_requires_proof(self):
        w=self.s.prepare_wake(self.g)
        self.s.close();self.s=Store(self.tmp.name)
        self.s.recover_transport()
        self.assertEqual("uncertain",self.s.open_wake()["state"])
        self.assertIsNone(self.s.prepare_wake(self.g))
        self.s.claim(w,self.g)
        self.prepare(w);self.s.begin_action("act",self.g)
        self.s.close();self.s=Store(self.tmp.name)
        with self.assertRaises(Conflict):self.prepare(w)
        with self.assertRaises(Conflict):self.s.settle(w,self.g,"not sure")
        self.s.action_result("act","confirmed",{"proof":"native receipt"})
        self.s.settle(w,self.g,"resolved")

    def test_absence_allows_same_action_to_retry(self):
        w=self.wake()
        self.prepare(w);self.s.begin_action("act",self.g)
        self.s.action_result("act","absent",{"proof":"no external effect"})
        self.prepare(w);self.s.begin_action("act",self.g)
        self.s.action_result("act","confirmed",{"proof":"actual receipt"})
        with self.assertRaises(Conflict):self.prepare(w)
        self.s.settle(w,self.g,"complete")

    def test_manual_revocation_before_invoke(self):
        w=self.wake();self.prepare(w)
        self.s.change_todo("a",1,mode="manual")
        with self.assertRaises(Conflict):self.s.begin_action("act",self.g)
        self.assertEqual("cancelled",self.s.row("SELECT state FROM actions WHERE id='act'")["state"])
        self.s.settle(w,self.g,"human takeover")

    def test_inflight_survives_manual_takeover(self):
        w=self.wake();self.prepare(w);self.s.begin_action("act",self.g)
        self.s.set_mode("manual")
        self.s.action_result("act","confirmed",{"proof":"in-flight receipt"})
        with self.assertRaises(Conflict):self.prepare(w,key="new")
        self.s.settle(w,self.g,"stop new actions, account for old")

    def test_stale_generation_and_replacement(self):
        w=self.wake();self.prepare(w)
        self.s.set_mode("manual")
        new=self.s.activate(binding("t3",300,"codex"),auto=True,replace=True)
        self.assertEqual(self.g+1,new["generation"])
        with self.assertRaises(Conflict):self.s.claim(w,self.g)
        with self.assertRaises(Conflict):self.s.change_todo("a",1,generation=self.g,status="active")
        new_w=self.s.prepare_wake(new["generation"])
        self.assertNotEqual(new_w,w)
        self.assertEqual("abandoned",self.s.row("SELECT state FROM wakes WHERE id=?",(w,))["state"])

    def test_unknown_prevents_replacement(self):
        w=self.wake();self.prepare(w);self.s.begin_action("act",self.g)
        self.s.set_mode("manual")
        with self.assertRaises(Conflict):self.s.activate(binding("t3",300),auto=True,replace=True)
        self.s.action_result("act","absent",{"proof":"no delivery"})
        self.s.activate(binding("t3",300),auto=True,replace=True)

    def test_unknown_one_todo_does_not_block_another(self):
        self.s.create_todo("b","other","evidence",["send"],auto=True)
        b=self.s.bind("b",binding("t3",300))
        w=self.wake();self.prepare(w);self.s.begin_action("act",self.g)
        with self.assertRaises(Conflict):self.prepare(w,key="another")
        self.prepare(w,key="b-act",todo="b",target=b)
        self.s.begin_action("b-act",self.g)
        self.s.action_result("b-act","confirmed",{"proof":"sent"})
        self.s.settle(w,self.g,"B progressed; A awaits reconciliation",defer_unknown=True)
        self.assertEqual("unknown",self.s.row("SELECT state FROM actions WHERE id='act'")["state"])
        self.assertEqual(2,len(self.s.snapshot()["outbox"]))

    def test_timers_dedupe_and_events_during_wake(self):
        w=self.wake()
        self.s.timer("timer1","a",10,{"reason":"check"})
        self.assertEqual(1,self.s.fire_timers(10))
        self.assertEqual(0,self.s.fire_timers(11))
        self.s.settle(w,self.g,"initial")
        w2=self.s.prepare_wake(self.g)
        self.assertEqual(["timer:timer1"],[r["id"] for r in self.s.claim(w2,self.g)])
        self.s.settle(w2,self.g,"follow-up")

    def test_recovery_same_wake_no_replay(self):
        w=self.wake();self.prepare(w);self.s.begin_action("act",self.g)
        self.s.recover_running(w,self.g,"observed ended control turn")
        self.assertTrue(self.s.resume_claimed(w,self.g))
        self.s.claim(w,self.g,turn=5)
        with self.assertRaises(Conflict):self.prepare(w)
        self.s.action_result("act","confirmed",{"proof":"found original effect"})
        self.s.settle(w,self.g,"recovered")
        self.assertEqual(1,len(self.s.rows("SELECT * FROM actions")))

    def test_done_is_observation_not_acceptance(self):
        self.s.observe("a","t2",{"status":"done","turn":2})
        self.s.observe("a","t2",{"status":"done","turn":2})
        self.assertEqual("pending",self.s.todo("a")["status"])
        self.assertEqual(1,len(self.s.rows("SELECT id FROM inbox WHERE kind='worker.done'")))
        with self.assertRaises(Conflict):self.s.change_todo("a",1,generation=self.g,status="completed")
        self.s.change_todo("a",1,generation=self.g,status="completed",evidence=["test artifact"])
        self.assertEqual("acceptance",self.s.todo("a")["goal_state"])

    def test_identity_rebind_invalidates_prepared(self):
        w=self.wake();self.prepare(w)
        self.s.bind("a",binding("t2",201))
        with self.assertRaises(Conflict):self.s.begin_action("act",self.g)
        with self.assertRaises(Conflict):self.prepare(w,key="old")

    def test_scope_and_stale_revision(self):
        self.s.create_todo("manual","manual","proof",[],auto=False)
        w=self.wake()
        with self.assertRaises(Conflict):self.s.prepare_action(self.g,"a",0,"stale","send",self.w,{},w)
        with self.assertRaises(Conflict):self.s.prepare_action(self.g,"manual",1,"bad","send",self.w,{},w)
        with self.assertRaises(Conflict):self.s.change_todo("a",1,generation=self.g,authority=[])

    def test_completion_retires_pending_events_and_timers(self):
        w=self.wake()
        self.s.event("late","a","worker.done",{"turn":2})
        self.s.timer("future","a",100,{"reason":"follow up"})
        self.s.change_todo("a",1,generation=self.g,status="completed",evidence=["actual proof"])
        self.assertEqual("blocked",self.s.todo("a")["status"])
        accept(self.s,"a")
        self.assertEqual(0,self.s.fire_timers(101))
        self.assertIsNone(self.s.next_timer_due())
        self.assertEqual(1,self.s.row("SELECT cancelled FROM timers WHERE id='future'")["cancelled"])
        self.assertEqual("todo terminal: completed",self.s.row("SELECT disposition FROM inbox WHERE id='late'")["disposition"])
        self.s.settle(w,self.g,"verified")
        self.s.observe("a","t2",{"status":"done","turn":3})
        self.assertEqual([],self.s.snapshot()["pending"])
        with self.assertRaises(Conflict):self.s.timer("new","a",200,{})

    def test_terminal_events_retired_when_unclaimed_wake_released(self):
        w=self.s.prepare_wake(self.g)
        accept(self.s,"a")
        self.s.delivery(w,"not_sent",{"proof":"never sent"})
        self.s.event("arrived-late","a","worker.done",{})
        self.assertEqual([],self.s.snapshot()["pending"])
        self.assertEqual(2,len(self.s.rows("SELECT id FROM inbox WHERE settled=1 AND disposition IS NOT NULL")))

    def test_memory_persists_but_does_not_grant_authority(self):
        self.s.note("m","lesson","a","check real evidence","review/1")
        self.s.close();self.s=Store(self.tmp.name)
        self.assertEqual("check real evidence",self.s.row("SELECT body FROM memory WHERE id='m'")["body"])
        with self.assertRaises(Conflict):self.s.note("bad","authority","a","merge","inference")

    def test_paused_events_not_lost(self):
        self.s.change_todo("a",1,mode="paused")
        self.assertIsNone(self.s.prepare_wake(self.g))
        self.s.change_todo("a",2,mode="auto")
        w=self.s.prepare_wake(self.g)
        self.assertEqual(3,len(self.s.claim(w,self.g)))

    def test_driver_does_not_wake_busy_or_retry_unclaimed_unknown(self):
        class FakeHC:
            def __init__(self):self.status="working";self.sends=0
            def checked(self,b):return {"status":{"state":self.status},"turn":4}
            def observe(self,b):return {"status":"working","turn":1}
            def call(self,*args,**kwargs):
                assert args[0]=="read"
                return {"text":"Ask Codex to do anything"}
            def send(self,b,message):
                self.sends+=1
                raise HCError("transport interrupted")
        h=FakeHC()
        self.assertEqual("busy",tick(self.s,h)["state"]);self.assertEqual(0,h.sends)
        h.status="done"
        tick(self.s,h);self.assertEqual(1,h.sends)
        self.assertEqual("uncertain",self.s.open_wake()["state"])
        tick(self.s,h);self.assertEqual(1,h.sends)

    def test_bound_dispatch_timer_defers_boundedly_or_yields_to_candidate(self):
        from unittest.mock import patch
        from chief_time import dispatch_receipts
        view={"id":"attempt-a","state":"input_received","input":{"action":"sent"},
              "report":None,"workerId":"worker-a"}
        with patch.object(dispatch_receipts,"project",return_value=[view]):
            with self.assertRaises(Conflict):
                self.s.timer("invalid","a",100,{"awaitDispatch":"wrong"})
            self.s.timer("fallback","a",100,{"awaitDispatch":"attempt-a"})
            self.assertEqual(self.s.fire_timers(100,live_workers={"worker-a"}),0)
            self.assertEqual(self.s.next_timer_due(),160)
            self.assertEqual(self.s.fire_timers(160,live_workers={"worker-a"}),0)
            self.assertEqual(self.s.fire_timers(220,live_workers={"worker-a"}),1)
            self.assertIsNotNone(self.s.row("SELECT id FROM inbox WHERE id='timer:fallback'"))
            self.s.timer("after-result","a",300,{"awaitDispatch":"attempt-a"})
            self.s.event("candidate","a","worker.candidate_reported",{"dispatch":"attempt-a"})
            view["report"]={"candidate":"abc"}
            self.assertEqual(self.s.fire_timers(300,live_workers={"worker-a"}),0)
            self.assertEqual(self.s.row("SELECT settled FROM inbox WHERE id='candidate'")["settled"],0)
            self.assertEqual(self.s.row("SELECT cancelled FROM timers WHERE id='after-result'")["cancelled"],1)

    def test_dispatch_timer_without_a_fresh_working_observation_still_fires(self):
        from unittest.mock import patch
        from chief_time import dispatch_receipts
        view={"id":"attempt-a","state":"input_received","input":{"action":"sent"},
              "report":None,"workerId":"worker-a"}
        with patch.object(dispatch_receipts,"project",return_value=[view]):
            self.s.timer("ordinary","a",100,{"reason":"independent deadline"})
            self.s.timer("typed","a",100,{"awaitDispatch":"attempt-a"})
            self.assertEqual(self.s.fire_timers(100,live_workers={"another-worker"}),2)
            self.assertEqual(len(self.s.rows("SELECT id FROM inbox WHERE kind='timer.due'")),2)

    def test_candidate_waiting_behind_claimed_wake_is_visible_and_released_once(self):
        from unittest.mock import patch
        from chief_time import web_api
        from chief_time.pipeline import bind, ROOK
        from chief_time.deployment import atomic_json
        atomic_json(self.s.root/"thread.json",{"pipeline":bind(ROOK,"a")})
        w=self.wake()
        e="candidate-report:test"
        self.s.event("other","a","timer.due",{})
        self.s.event(e,"a","worker.candidate_reported",{"candidate":"3c29c55c"})
        self.s.event("manual","a","worker.done",{})
        old=self.s.row("SELECT created FROM inbox WHERE id=?",(e,))["created"]
        class FakeHC:
            sends=0
            state="working"
            def checked(self,b):return {"status":{"state":self.state},"turn":4}
            def observe(self,b):return {"status":"working","turn":1}
            def send(self,b,message):
                self.sends+=1
                return {"started":True}
        h=FakeHC()
        with patch("chief_time.store.now",return_value=old+121):
            self.assertEqual(tick(self.s,h)["state"],"open_wake")
            self.assertEqual(h.sends,0)
            self.assertIn("evidence queued",self.s.profile()["health"])
            back=web_api.get_state(self.s,"")["thread"]["supervisionBacklog"]
            self.assertEqual((back["pendingCount"],back["candidateCount"],back["delayed"]),(2,1,True))
        self.assertIsNone(self.s.row("SELECT wake_id FROM inbox WHERE id=?",(e,))["wake_id"])
        self.s.settle(w,self.g,"recorded and yielded")
        self.assertIsNone(web_api.get_state(self.s,"")["thread"]["supervisionBacklog"])
        h.state="done"
        next_w=tick(self.s,h)["wake"]
        self.assertNotEqual(w,next_w)
        ids=[x["id"] for x in self.s.claim(next_w,self.g,turn=5)]
        self.assertEqual(ids.count(e),1)
        self.assertLess(ids.index(e),ids.index("other"))
        self.assertEqual(h.sends,1)

    def test_driver_recovers_claimed_turn(self):
        w=self.wake()
        class FakeHC:
            def __init__(self):self.sends=[]
            def checked(self,b):return {"status":{"state":"done"},"turn":5}
            def observe(self,b):return {"status":"working","turn":1}
            def send(self,b,message):
                self.sends.append(message);return {"turn":5,"started":True}
        h=FakeHC()
        tick(self.s,h)
        self.assertEqual(1,len(h.sends))
        self.assertIn(w,h.sends[0])
        self.assertEqual("awaiting",self.s.open_wake()["state"])
        self.assertEqual(1,self.s.open_wake()["recoveries"])
        tick(self.s,h);self.assertEqual(1,len(h.sends))



class MultipleDecisions(unittest.TestCase):
    def test_second_ask_waits_behind_the_first_and_a_scope_change_supersedes_both(self):
        with tempfile.TemporaryDirectory() as d:
            s=Store(Path(d)/"p");g=s.activate({"address":"t1"},auto=True)["generation"]
            s.create_todo("w","goal","proof",[],auto=True)
            first=s.ask("w",1,g,"Q1","basis")["decision_id"]
            t=s.ask("w",2,g,"Q2","basis")
            self.assertEqual((first,"blocked"),(t["decision_id"],t["status"]))
            t=s.answer("w",3,first,"yes")
            self.assertEqual(("Q2","blocked"),(t["decision"],t["status"]))
            s.ask("w",4,g,"Q3","basis")
            s.change_todo("w",5,goal="new goal")
            self.assertEqual([],s.open_decisions("w"))
            self.assertIsNone(s.todo("w")["decision"])
            s.close()


if __name__=="__main__":
    unittest.main()
