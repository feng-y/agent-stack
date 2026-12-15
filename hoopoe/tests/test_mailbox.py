import json
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from chief_time.store import Store, Conflict
from chief_time import group as g
from chief_time.bridge import HCError, action_key
from test_group import binding


class MailboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.s=Store(self.tmp.name)
        self.gen=self.s.activate(binding("t1"),auto=True)["generation"]
        self.s.create_todo("a","one","proof",["send"],auto=True)
        self.s.create_todo("b","two","proof",["send"],auto=True)
        self.s.bind("a",binding("t2"))
        self.s.bind("b",binding("t3"))
        self.h=self.HC(self.s)
    def tearDown(self):
        self.s.close();self.tmp.cleanup()
    class HC:
        def __init__(self,s):
            self.s=s;self.status="working";self.turn=2;self.sent=[]
        def checked(self,b):
            m=next(x for x in g.members(self.s) if x["address"]==b["address"])
            return {"turn":self.turn,"status":{"state":self.status},"labels":{
                "chief.profile":self.s.profile()["id"],"chief.role":"worker",
                "chief.member":m["member_id"],"chief.todo":m["todo_id"]}}
        def send(self,b,msg):
            self.sent.append((b["address"],msg));return {"started":True}
    def post(self,text="Need choice",kind="help",mid=None,reply_to=None,term="t2"):
        with patch.dict("os.environ",{"HC_TERMINAL_ID":term}):
            return g.post(self.s,self.h,text,kind,mid,reply_to)["message_id"]
    def reply(self,mid,body="Use A",member="t2"):
        wake=self.s.prepare_wake(self.gen)
        if wake:self.s.claim(wake,self.gen)
        else:wake=self.s.open_wake()["id"]
        m=g.resolve(self.s,member,automatic=True)
        t=self.s.todo(m["todo_id"])
        intent={"message":body,"reply_to":mid}
        aid=action_key(t["id"],t["revision"],"send",{"member_id":m["member_id"]},intent)
        self.s.prepare_action(self.gen,t["id"],t["revision"],aid,"send",m["binding"],intent,wake,reply_to=mid)
        return aid,wake
    def test_active_post_dedup_and_scope(self):
        mid=self.post(mid="a"*32)
        self.assertEqual(mid,self.post(mid="a"*32))
        self.assertEqual(1,len(self.s.rows("SELECT id FROM inbox WHERE kind='worker.post'")))
        with self.assertRaises(Conflict):self.post("changed",mid="a"*32)
        with self.assertRaises(Conflict):self.post(term="t9")
        self.assertEqual("worker_post",g.timeline(self.s)[-1]["kind"])
        self.assertEqual("Chief",g.timeline(self.s)[-1]["target"])
        self.assertEqual("auto",self.s.todo("a")["mode"])
    def test_post_while_chief_stopped_survives_recovery(self):
        self.s.set_mode("stopped")
        mid=self.post()
        self.s.close();self.s=Store(self.tmp.name);self.h.s=self.s
        self.s.set_mode("auto")
        wake=self.s.prepare_wake(self.gen)
        e=self.s.claim(wake,self.gen)
        self.assertTrue(any(x["kind"]=="worker.post" and x["payload"]["message_id"]==mid for x in e))
    def test_reply_pull_does_not_double_send(self):
        mid=self.post()
        aid,wake=self.reply(mid)
        self.s.settle(wake,self.gen,"Reply queued")
        self.assertEqual(0,g.deliver_replies(self.s,self.h))
        with patch.dict("os.environ",{"HC_TERMINAL_ID":"t2"}):
            r=g.mail(self.s,self.h,mid)
            self.assertEqual("Use A",r["replies"][0]["message"])
            self.assertEqual(r,g.mail(self.s,self.h,mid))
        self.h.status="done"
        self.assertEqual(0,g.deliver_replies(self.s,self.h))
        self.assertEqual([],self.h.sent)
        t=g.timeline(self.s,thread="post:"+mid)
        self.assertEqual(["worker_post","dispatch"],[x["kind"] for x in t])
        self.assertEqual("delivered",t[-1]["state"])
        self.assertTrue(self.s.row("SELECT receipt FROM actions WHERE id=?",(aid,))["receipt"])
    def test_parked_worker_receives_native_reply_not_second_pull(self):
        mid=self.post()
        aid,wake=self.reply(mid)
        self.s.settle(wake,self.gen,"Reply queued")
        self.h.status="done"
        self.assertEqual(1,g.deliver_replies(self.s,self.h))
        self.assertEqual([("t2",g.marked("Use A","chief-msg",aid))],self.h.sent)
        with patch.dict("os.environ",{"HC_TERMINAL_ID":"t2"}):
            r=g.mail(self.s,self.h,mid)
        self.assertNotIn("message",r["replies"][0])
        self.assertEqual("hc",r["replies"][0]["delivery"])
        self.assertEqual(0,g.deliver_replies(self.s,self.h))
    def test_reply_cannot_target_other_worker_or_bypass_gate(self):
        mid=self.post()
        with self.assertRaises(Conflict):self.reply(mid,member="t3")
        aid,wake=self.reply(mid)
        with patch.dict("os.environ",{"HC_TERMINAL_ID":"t3"}):
            with self.assertRaises(Conflict):g.mail(self.s,self.h,mid)
        self.s.change_todo("a",1,mode="manual")
        with patch.dict("os.environ",{"HC_TERMINAL_ID":"t2"}):
            self.assertEqual("cancelled",g.mail(self.s,self.h,mid)["replies"][0]["state"])
        self.assertEqual(0,g.deliver_replies(self.s,self.h))
    def test_new_evidence_wakes_goal_with_pending_decision_but_no_send(self):
        wake=self.s.prepare_wake(self.gen);self.s.claim(wake,self.gen)
        self.s.ask("a",1,self.gen,"which","choice")
        self.s.settle(wake,self.gen,"await decision")
        mid=self.post()
        wake=self.s.prepare_wake(self.gen);e=self.s.claim(wake,self.gen)
        self.assertTrue(any(x["kind"]=="worker.post" for x in e))
        with self.assertRaises(Conflict):self.reply(mid)
    def test_coordination_is_source_linked_and_deduplicated(self):
        mid=self.post("Found shared dependency bug")
        wake=self.s.prepare_wake(self.gen);self.s.claim(wake,self.gen)
        ident=self.s.coordinate(self.gen,wake,mid,"b",1,"Check the same dependency")
        self.assertEqual(ident,self.s.coordinate(self.gen,wake,mid,"b",1,"Check the same dependency"))
        self.assertEqual("a",json.loads(self.s.row("SELECT payload FROM inbox WHERE id=?",(ident,))["payload"])["source_todo"])
        self.assertEqual([],self.s.todo("b")["depends_on"])
        with self.assertRaises(Conflict):self.s.coordinate(self.gen,wake,mid,"a",1,"wrong")
        self.s.settle(wake,self.gen,"coordinate")
        wake=self.s.prepare_wake(self.gen);e=self.s.claim(wake,self.gen)
        self.assertTrue(any(x["kind"]=="goal.coordination" for x in e))
    def test_stale_binding_rejected(self):
        old=g.resolve(self.s,"t2",automatic=True)
        self.s.unbind("a","t2")
        with self.assertRaises(Conflict):self.s.post_worker(old,"x","old","help",None)

if __name__=="__main__":unittest.main()
