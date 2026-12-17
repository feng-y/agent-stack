from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from chief_time.bridge import HCError
from chief_time.native_approval import decide, inspect
from chief_time.store import Conflict


class NativeApprovalTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        class S:
            root = Path(temp.name)
            transfer_id = None
            def profile(self):
                return {"transfer_id": self.transfer_id}
            def bound_worker(self, todo, address):
                if (todo, address) != ("work", "t1"):
                    raise Conflict("not bound")
            def workers(self):
                return [{"todo_id":"work","address":"t1","route_state":"bound","worker_id":"w1","binding":{"address":"t1"}}]
        self.s = S()

    def test_exact_one_shot_and_replay(self):
        h = FakeHC()
        self.assertEqual(inspect(self.s,h,"work","t1")["request"],"r1")
        with self.assertRaisesRegex(Conflict,"request changed"):
            decide(self.s,h,"work","t1","wrong","allow_once")
        self.assertEqual(h.keys,0)
        first=decide(self.s,h,"work","t1","r1","allow_once")
        self.assertEqual(first["state"],"returned")
        h.request = "next"
        self.assertEqual(decide(self.s,h,"work","t1","r1","allow_once"),first)
        with self.assertRaisesRegex(Conflict,"already exists"):
            decide(self.s,h,"work","t1","r1","deny")
        self.assertEqual(h.keys,1)

    def test_unknown_never_sends_twice(self):
        h=FakeHC()
        h.fail=True
        first=decide(self.s,h,"work","t1","r1","deny")
        self.assertEqual(first["state"],"unknown")
        self.assertEqual(decide(self.s,h,"work","t1","r1","deny"),first)
        self.assertEqual(h.keys,1)

    def test_no_unbound_or_replaced_worker(self):
        h=FakeHC()
        with self.assertRaisesRegex(Conflict,"not bound"):
            decide(self.s,h,"work","t2","r1","allow_once")
        h.verified=False
        with self.assertRaisesRegex(Conflict,"identity changed"):
            decide(self.s,h,"work","t1","r1","allow_once")
        self.assertEqual(h.keys,0)

    def test_transferred_profile_never_sends(self):
        h=FakeHC()
        self.s.transfer_id="moved"
        with self.assertRaisesRegex(Conflict,"transferred"):
            decide(self.s,h,"work","t1","r1","allow_once")
        self.assertEqual(h.keys,0)


class FakeHC:
    keys=0
    request="r1"
    fail=False
    verified=True
    def checked(self,binding):
        if not self.verified:
            raise Conflict("identity changed")
    def herdr_read(self,*args):
        return {"state":"ready","binding":"b","request_id":self.request,
                "prompt":{"native_call_id":"call","kind":"approval","tool":"Bash","command":"git status"}}
    def herdr_respond(self,address,binding,request,decision):
        self.keys += 1
        if self.fail:
            raise HCError("unknown","unconfirmed")
        return {"binding":binding,"request_id":request,"action":"approval","submission":"hc_returned","native_outcome":"settled"},None

class PipelineApprovalTest(unittest.TestCase):
    def setUp(self):
        from chief_time.core_peer import identity
        from chief_time.deployment import atomic_json
        from chief_time.handoff import META
        from chief_time.pipeline import ROOK, bind
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.catalog=Path(temp.name)
        self.key=identity(self.catalog,create=True)
        class S:
            def __init__(self,root):
                self.root=root
                self.root.mkdir()
                self.mode="auto"
                self.active="d1"
                self.wake_ok=True
                self.wake_scope=True
            def profile(self):
                return {"id":"p","mode":self.mode,"transfer_id":None}
            def check_generation(self,g):
                if g!=3:
                    raise Conflict("stale generation")
            def open_wake(self):
                return {"id":"wake","generation":3,"state":"running" if self.wake_ok else "awaiting"}
            def row(self,q,args):
                if "ORDER BY" in q:
                    return {"id":self.active}
                if "FROM inbox" in q:
                    return {"id":"event"} if self.wake_scope else None
                if "FROM actions" in q and args in (("d1",),("d2",)):
                    return {"id":args[0],"todo_id":"work","worker_id":"w1"}
                return None
            def todo(self,todo):
                return {"status":"active","mode":"auto"}
            def bound_worker(self,todo,address):
                if (todo,address)!=("work","t1"):
                    raise Conflict("not bound")
            def workers(self):
                return [{"todo_id":"work","address":"t1","route_state":"bound","worker_id":"w1","binding":{"address":"t1"}}]
        self.s=S(self.catalog/"goal")
        self.meta=self.s.root/META
        atomic_json(self.meta,{"pipeline":bind(ROOK,"work")})
        class H(FakeHC):
            def checked(self,binding):
                super().checked(binding)
                return {"labels":{"chief.profile":"p","chief.member":"w1","chief.role":"worker","chief.todo":"work","chief.action":"d1"}}
        self.h=H()

    def delegate(self,**args):
        from chief_time.native_approval import dispatch_approval
        return dispatch_approval(self.s,self.h,args.pop("dispatch","d1"),args.pop("generation",3),"wake",**args)

    def test_coordinator_can_inspect_but_does_not_decide_native_prompt(self):
        self.assertEqual(self.delegate()["request"],"r1")
        self.assertEqual(self.h.keys,0)
        with self.assertRaises(TypeError):
            self.delegate(request="r1",decision="allow_once")
        self.assertEqual(self.h.keys,0)
        self.assertEqual(decide(self.s,self.h,"work","t1","r1","allow_once")["state"],"returned")

    def test_inspection_is_scoped_to_current_dispatch_and_wake(self):
        with self.assertRaisesRegex(Conflict,"stale generation"):
            self.delegate(generation=2)
        self.s.wake_ok=False
        with self.assertRaisesRegex(Conflict,"current claimed"):
            self.delegate()
        self.s.wake_ok=True
        self.s.wake_scope=False
        with self.assertRaisesRegex(Conflict,"outside"):
            self.delegate()
        self.s.wake_scope=True
        self.s.active="d2"
        with self.assertRaisesRegex(Conflict,"stale Pipeline dispatch"):
            self.delegate()
        self.assertEqual(self.h.keys,0)
