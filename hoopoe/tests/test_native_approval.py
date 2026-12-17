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
        return {"request_id":request,"action":"approval","submission":"hc_returned","native_outcome":"settled"},None
