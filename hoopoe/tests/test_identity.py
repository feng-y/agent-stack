import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
import goal_fixture
from chief_time.store import Store,Conflict,decode
from chief_time.bridge import HCError,same_identity
from chief_time import group as g
from chief_time import identity
from chief_time import native_reader

SID="claude:id:11111111-1111-4111-8111-111111111111"
SID2="claude:id:22222222-2222-4222-8222-222222222222"


def binding(address,pid=1,app="claude-code"):
    return {"address":address,"core":"isolated","created_ms":pid*100,"pid":pid,
            "foreground_pid":pid,"app":app,"session":None}


class FakeHC:
    def __init__(self):
        self.terminals={};self.directory={};self.disconnected=False;self.native={}
    def add(self,b,cwd="/repo",labels=None,sid=None):
        self.terminals[b["address"]]={"state":"live","address":b["address"],"reported":True,
            "status":{"state":"idle","app":b["app"]},"cwd":cwd,
            "foreground":{"pid":b["foreground_pid"],"cwd":cwd},"binding":b,"labels":labels or {}}
        if sid:self.directory[b["address"]]={"app":b["app"],"native_session":sid,"cwd":cwd}
    def read(self,address):
        if self.disconnected:raise HCError("disconnected","unavailable")
        if address not in self.terminals:raise HCError("missing","not_found")
        return self.terminals[address]
    def core(self,address):
        if self.disconnected:raise HCError("disconnected","unavailable")
        return "isolated"
    def identify(self,address,t=None):return dict((t or self.read(address))["binding"])
    def checked(self,b):
        t=self.read(b["address"])
        if t["state"]!="live" or not same_identity(b,t["binding"]):raise Conflict("identity changed")
        return t
    def session_directory(self,machine=None):return self.directory
    def herdr_read(self,op,address,*args):
        assert op=="inspect",op
        b=self.read(address)["binding"]
        native=self.native.get(address) or {"state":"unresolved","reason":"no evidence"}
        return {"identity":{k:b[k] for k in ("core","created_ms","pid","foreground_pid","app")},"native":native}
    def call(self,*args):
        if args[0]=="ls":return {"terminals":[{"address":a,"state":t["state"]} for a,t in self.terminals.items()]}
        if args[0]=="label":
            t=self.read(args[1])
            for v in args[2:]:k,val=v.split("=",1);t["labels"][k]=val
            return {}
        raise AssertionError(args)


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.s=Store(self.tmp.name)
        self.h=FakeHC()
        self.c=binding("t1",1);self.a=binding("t2",2)
        self.h.add(self.c,"/chief")
        self.h.add(self.a,sid=SID)
        self.g=self.s.activate(self.c,auto=True,worktree="/chief")["generation"]
        self.s.create_todo("a","deliver","proof",["send"],auto=True)
        self.a=self.s.bind("a",self.a,"/repo")
        identity.reconcile(self.s,self.h)
        self.wid=self.s.workers()[0]["worker_id"]
    def tearDown(self):self.s.close();self.tmp.cleanup()

    def test_hc_session_exact_rebind_queued_and_historical_address(self):
        aid=self.s.queue_human_send("a",self.a,1,"queued")
        self.h.terminals.pop("t2")
        self.h.add(binding("t8",8),sid=SID)
        events=identity.reconcile(self.s,self.h)
        self.assertEqual(1,len(events))
        w=self.s.workers()[0]
        self.assertEqual(self.wid,w["worker_id"])
        self.assertEqual("t8",w["address"])
        self.assertEqual(SID,w["native_session"])
        self.assertEqual("t8",self.s.queued_human()[0]["target"]["address"])
        self.assertEqual("t8",g.resolve(self.s,"@t2")["address"])
        self.assertEqual(aid,self.s.queued_human()[0]["id"])
        self.assertEqual([],identity.reconcile(self.s,self.h))

    def test_ambiguous_and_unavailable_do_not_rebind(self):
        self.h.terminals.pop("t2")
        self.h.add(binding("t8",8),sid=SID)
        self.h.add(binding("t9",9),sid=SID)
        self.assertEqual([],identity.reconcile(self.s,self.h))
        self.assertEqual("t2",self.s.workers()[0]["address"])
        self.assertEqual(1,len(self.s.rows("SELECT id FROM inbox WHERE kind='identity.ambiguous'")))
        self.h.terminals.pop("t9")
        self.h.disconnected=True
        self.assertEqual([],identity.reconcile(self.s,self.h))
        self.assertEqual("t2",self.s.workers()[0]["address"])

    def test_codex_title_heuristic_does_not_adopt(self):
        self.s.create_todo("b","other","proof",["send"],auto=True)
        self.h.add(binding("t3",3,"codex"))
        old=self.s.bind("b",binding("t3",3,"codex"),"/repo")
        wid=self.s.row("SELECT worker_id FROM workers WHERE todo_id='b'")["worker_id"]
        cs=SID.replace("claude:","codex:")
        self.assertTrue(self.s.remember_native(wid,old,cs))
        self.h.terminals.pop("t3")
        self.h.add(binding("t9",9,"codex"),sid=cs)
        self.assertEqual([],identity.reconcile(self.s,self.h))
        self.assertEqual("t3",self.s.row("SELECT address FROM workers WHERE todo_id='b'")["address"])

    def codex_worker(self):
        self.s.create_todo("b","other","proof",["send"],auto=True)
        self.h.add(binding("t3",3,"codex"))
        old=self.s.bind("b",binding("t3",3,"codex"),"/repo")
        return old,self.s.row("SELECT worker_id FROM workers WHERE todo_id='b'")["worker_id"]

    def test_codex_exact_native_evidence_records_and_recovers_session(self):
        old,wid=self.codex_worker()
        uid=SID.split(":")[2];cs="codex:id:"+uid
        self.h.native["t3"]={"state":"resolved","session":uid,"source":"open_file","binding":"x"}
        identity.reconcile(self.s,self.h)
        self.assertEqual(cs,self.s.row("SELECT native_session FROM workers WHERE worker_id=?",(wid,))["native_session"])
        self.h.terminals.pop("t3")
        self.h.add(binding("t9",9,"codex"))
        self.h.native["t9"]={"state":"resolved","session":uid,"source":"open_file","binding":"y"}
        events=identity.reconcile(self.s,self.h)
        self.assertEqual([("t9",cs)],[(e["address"],e["native_session"]) for e in events])
        self.assertEqual("t9",self.s.row("SELECT address FROM workers WHERE worker_id=?",(wid,))["address"])

    def test_codex_rollout_start_is_discovery_not_identity(self):
        old,wid=self.codex_worker()
        uid=SID.split(":")[2];cs="codex:id:"+uid
        self.assertTrue(self.s.remember_native(wid,old,cs))
        self.h.terminals.pop("t3")
        # Another Codex in the same cwd may have written the only new rollout.
        self.h.add(binding("t9",9,"codex"))
        self.h.native["t9"]={"state":"resolved","session":uid,"source":"codex_rollout_start","binding":"y"}
        self.assertEqual([],identity.reconcile(self.s,self.h))
        self.assertEqual("t3",self.s.row("SELECT address FROM workers WHERE worker_id=?",(wid,))["address"])

    def test_codex_evidence_for_a_different_process_is_ignored(self):
        old,wid=self.codex_worker()
        uid=SID.split(":")[2]
        self.s.remember_native(wid,old,"codex:id:"+uid)
        self.h.terminals.pop("t3")
        self.h.add(binding("t9",9,"codex"))
        self.h.native["t9"]={"state":"resolved","session":uid,"source":"open_file","binding":"y"}
        real=self.h.herdr_read
        def stale(op,address,*args):
            data=real(op,address,*args);data["identity"]=dict(data["identity"],pid=99);return data
        self.h.herdr_read=stale
        self.assertEqual([],identity.reconcile(self.s,self.h))
        self.assertEqual("t3",self.s.row("SELECT address FROM workers WHERE worker_id=?",(wid,))["address"])

    def ambiguous_events(self):
        return len(self.s.rows("SELECT id FROM inbox WHERE kind='identity.ambiguous'"))

    def test_codex_new_session_with_the_old_title_is_not_the_old_worker(self):
        old,wid=self.codex_worker()
        a=SID.split(":")[2];b=SID2.split(":")[2]
        self.assertTrue(self.s.remember_native(wid,old,"codex:id:"+a))
        self.h.terminals.pop("t3")
        # Same title and cwd; hc-session's title row even names the old thread.
        self.h.add(binding("t9",9,"codex"),sid="codex:id:"+a)
        self.h.native["t9"]={"state":"resolved","session":b,"source":"open_file","binding":"y"}
        self.assertEqual([],identity.reconcile(self.s,self.h))
        self.assertEqual("t3",self.s.row("SELECT address FROM workers WHERE worker_id=?",(wid,))["address"])

    def test_codex_conflicting_evidence_is_ambiguous_and_blocks_rebind(self):
        old,wid=self.codex_worker()
        a=SID.split(":")[2]
        self.assertTrue(self.s.remember_native(wid,old,"codex:id:"+a))
        self.h.terminals.pop("t3")
        self.h.add(binding("t8",8,"codex"));self.h.add(binding("t9",9,"codex"))
        self.h.native["t8"]={"state":"resolved","session":a,"source":"open_file","binding":"y"}
        self.h.native["t9"]={"state":"ambiguous","reason":"native session evidence disagrees"}
        self.assertEqual([],identity.reconcile(self.s,self.h))
        self.assertEqual("t3",self.s.row("SELECT address FROM workers WHERE worker_id=?",(wid,))["address"])
        self.assertEqual(1,self.ambiguous_events())

    def test_two_codex_terminals_proving_one_session_are_ambiguous(self):
        old,wid=self.codex_worker()
        a=SID.split(":")[2]
        self.assertTrue(self.s.remember_native(wid,old,"codex:id:"+a))
        self.h.terminals.pop("t3")
        for addr,pid in (("t8",8),("t9",9)):
            self.h.add(binding(addr,pid,"codex"))
            self.h.native[addr]={"state":"resolved","session":a,"source":"open_file","binding":addr}
        self.assertEqual([],identity.reconcile(self.s,self.h))
        self.assertEqual("t3",self.s.row("SELECT address FROM workers WHERE worker_id=?",(wid,))["address"])
        self.assertEqual(1,self.ambiguous_events())

    def test_codex_bound_terminal_with_conflicting_evidence_keeps_its_session(self):
        old,wid=self.codex_worker()
        a=SID.split(":")[2]
        self.assertTrue(self.s.remember_native(wid,old,"codex:id:"+a))
        self.h.native["t3"]={"state":"ambiguous","reason":"native session evidence disagrees"}
        self.h.add(binding("t9",9,"codex"),labels={"chief.profile":self.s.profile()["id"],"chief.role":"worker",
                                                  "chief.member":wid,"chief.todo":"b"})
        self.assertEqual([],identity.reconcile(self.s,self.h))
        w=self.s.row("SELECT address,native_session FROM workers WHERE worker_id=?",(wid,))
        self.assertEqual(("t3","codex:id:"+a),(w["address"],w["native_session"]))
        self.assertEqual(1,self.ambiguous_events())

    def test_attach_refuses_a_codex_terminal_with_conflicting_evidence(self):
        old,wid=self.codex_worker()
        with self.s.tx():self.s.db.execute("UPDATE workers SET route_state='detached' WHERE worker_id=?",(wid,))
        self.h.terminals.pop("t3")
        self.h.add(binding("t9",9,"codex"))
        self.h.native["t9"]={"state":"ambiguous","reason":"native session evidence disagrees"}
        with self.assertRaisesRegex(Conflict,"ambiguous"):identity.attach(self.s,self.h,wid,"t9")
        self.assertEqual("t3",self.s.row("SELECT address FROM workers WHERE worker_id=?",(wid,))["address"])

    def test_recovered_controller_requeues_wake_fences_old_generation(self):
        w=self.s.prepare_wake(self.g);self.s.claim(w,self.g)
        self.s.prepare_action(self.g,"a",1,"old","send",self.a,{"message":"old"},w)
        self.s.begin_action("old",self.g)
        labels=dict(self.h.terminals["t1"]["labels"])
        self.h.terminals.pop("t1")
        self.h.add(binding("t7",7),"/chief",labels)
        identity.reconcile(self.s,self.h)
        self.assertEqual(self.g+1,self.s.profile()["generation"])
        self.assertEqual("t7",self.s.profile()["binding"]["address"])
        self.assertEqual("abandoned",self.s.row("SELECT state FROM wakes WHERE id=?",(w,))["state"])
        self.assertEqual("unknown",self.s.row("SELECT state FROM actions WHERE id='old'")["state"])
        with self.assertRaises(Conflict):self.s.check_generation(self.g)
        self.assertIsNotNone(self.s.prepare_wake(self.g+1))

    def test_unknown_old_send_not_retargeted_and_same_session_reply_settles(self):
        w=self.s.prepare_wake(self.g);self.s.claim(w,self.g)
        self.s.prepare_action(self.g,"a",1,"x","send",self.a,{"message":"first"},w);self.s.begin_action("x",self.g)
        self.h.terminals.pop("t2");self.h.add(binding("t8",8),sid=SID)
        identity.reconcile(self.s,self.h)
        a=self.s.row("SELECT * FROM actions WHERE id='x'")
        self.assertEqual("t2",decode(a["target"])["address"])
        self.assertEqual("unknown",a["state"])
        m=g.resolve(self.s,"@a")
        self.assertTrue(g.same_recipient(a,m))
        record={"id":"real-final","kind":"native_reply","body":"actual","created":g.now(),"session_id":SID.split(":")[-1],"source":"native record","relation":"chief-msg:x"}
        stream={"format":"claude","session_id":SID.split(":")[-1],"path":"/native","cursor":1,"inode":"1:1","relation":None}
        self.assertEqual(1,self.s.capture_group(m,[record],stream))
        self.assertEqual("confirmed",self.s.row("SELECT state FROM actions WHERE id='x'")["state"])

    def test_changed_native_session_never_settles_old_unknown(self):
        w=self.s.prepare_wake(self.g);self.s.claim(w,self.g)
        self.s.prepare_action(self.g,"a",1,"x","send",self.a,{"message":"old"},w);self.s.begin_action("x",self.g)
        labels=dict(self.h.terminals["t2"]["labels"])
        self.h.terminals.pop("t2");self.h.add(binding("t8",8),labels=labels,sid=SID2)
        identity.reconcile(self.s,self.h)
        a=self.s.row("SELECT * FROM actions WHERE id='x'")
        self.assertFalse(g.same_recipient(a,g.resolve(self.s,"@a")))
        self.assertEqual("unknown",a["state"])

    def test_send_idempotent_after_rebind(self):
        mid="a"*32
        with patch.dict("os.environ",{"HC_TERMINAL_ID":""}):
            self.assertEqual(mid,g.say(self.s,self.h,"@a","one",mid)["action"])
            self.assertEqual(mid,g.say(self.s,self.h,"@a","one",mid)["action"])
            self.assertEqual(1,len(self.s.queued_human()))
            with self.assertRaises(Conflict):g.say(self.s,self.h,"@a","two",mid)
            with self.assertRaises(Conflict):g.say(self.s,self.h,"@chief","goal",mid)
            other="b"*32
            self.assertEqual(other,g.say(self.s,self.h,"@chief","goal",other)["message_id"])
            self.assertEqual(other,g.say(self.s,self.h,"@chief","goal",other)["message_id"])
            self.assertEqual(1,len(self.s.rows("SELECT id FROM group_inputs")))

    def test_pasted_content_envelope_exact_match(self):
        aid="a"*32
        self.s.queue_human_send("a",self.a,1,"hello",aid)
        m=g.resolve(self.s,"@a")
        payload=g.marked("hello","chief-msg",aid)
        wrapped='\n\n<pasted_content id="42">\n'+payload+'\n</pasted_content id="42">\n'
        self.assertEqual("chief-msg:"+aid,g.correlated_input(self.s,m,wrapped,{"chief-msg:"+aid}))
        self.assertIsNone(g.correlated_input(self.s,m,wrapped.replace("hello","different"),{"chief-msg:"+aid}))

    def test_native_reader_uses_exact_session_and_cursor(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"projects"/"-repo"/(SID.split(":")[-1]+".jsonl")
            path.parent.mkdir(parents=True)
            r={"type":"assistant","timestamp":"2026-12-09T01:00:00Z","sessionId":SID.split(":")[-1],"uuid":"r1",
               "message":{"role":"assistant","stop_reason":"end_turn","content":[{"type":"text","text":"native"}]}}
            path.write_text(json.dumps(r)+"\n")
            with patch.dict("os.environ",{"CLAUDE_CONFIG_DIR":d}):
                a=native_reader.read_exact("claude",SID.split(":")[-1])
                self.assertEqual("native",a["records"][0]["body"])
                b=native_reader.read_exact("claude",SID.split(":")[-1],a["cursor"],a["inode"])
                self.assertEqual([],b["records"])
                self.assertIsNone(native_reader.read_exact("claude",SID2.split(":")[-1]))

    def test_backfill_is_atomic_across_restart_and_partial_and_malformed_lines(self):
        import json
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as d, patch.dict("os.environ",{"CLAUDE_CONFIG_DIR":d}), patch.object(native_reader,"READ_BYTES",270):
            sid=SID.split(":")[-1]
            path=Path(d)/"projects"/"-repo"/(sid+".jsonl")
            path.parent.mkdir(parents=True)
            def line(uid):
                return (json.dumps({"type":"assistant","timestamp":datetime.now(timezone.utc).isoformat(),
                    "sessionId":sid,"uuid":uid,"message":{"role":"assistant","stop_reason":"end_turn","content":uid}},
                    separators=(",",":"))+"\n").encode()
            first, second, third=line("first"),line("second"),line("third")
            path.write_bytes(first+b'{"type":"ignored","padding":"'+b'x'*160+b'"}\n'+second[:-1])
            m=g.resolve(self.s,"@a")
            self.assertEqual(1,g.sync_native(self.s,self.h,m,self.h.read("t2")))
            g.sync_native(self.s,self.h,m,self.h.read("t2"))
            partial=self.s.row("SELECT cursor FROM group_streams WHERE member=?",(m["key"],))["cursor"]
            self.assertEqual(path.stat().st_size-len(second)+1,partial)
            self.s.close()
            self.s=Store(self.tmp.name)
            with path.open("ab") as f:f.write(b'\n{broken}\n'+third)
            self.assertEqual(1,g.sync_native(self.s,self.h,m,self.h.read("t2")))
            g.sync_native(self.s,self.h,m,self.h.read("t2"))
            g.sync_native(self.s,self.h,m,self.h.read("t2"))
            self.assertEqual(partial+len(second),self.s.row("SELECT cursor FROM group_streams WHERE member=?",(m["key"],))["cursor"])
            self.assertEqual(["first","second"],[r["body"] for r in self.s.rows("SELECT body FROM group_native ORDER BY captured")])
            self.assertEqual(2,len(self.s.rows("SELECT id FROM inbox WHERE kind='worker.reply'")))
            self.assertEqual(1,len(self.s.rows("SELECT id FROM inbox WHERE kind='worker.transcript_gap'")))
            self.assertEqual(1,len(self.s.rows("SELECT id FROM outbox WHERE kind='transcript_gap'")))

    def test_transcript_replacement_is_not_silently_adopted(self):
        import json
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as d, patch.dict("os.environ",{"CLAUDE_CONFIG_DIR":d}):
            sid=SID.split(":")[-1]; path=Path(d)/"projects"/"-repo"/(sid+".jsonl")
            path.parent.mkdir(parents=True)
            def line(uid):
                return json.dumps({"type":"assistant","timestamp":datetime.now(timezone.utc).isoformat(),
                                   "sessionId":sid,"uuid":uid,"message":{"role":"assistant","stop_reason":"end_turn","content":uid}})+"\n"
            path.write_text(line("before"))
            m=g.resolve(self.s,"@a")
            self.assertEqual(1,g.sync_native(self.s,self.h,m,self.h.read("t2")))
            before=self.s.row("SELECT cursor,inode FROM group_streams WHERE member=?",(m["key"],))
            path.rename(path.with_suffix(".old"))
            path.write_text(line("replacement"))
            self.assertEqual(0,g.sync_native(self.s,self.h,m,self.h.read("t2")))
            self.assertEqual(before,self.s.row("SELECT cursor,inode FROM group_streams WHERE member=?",(m["key"],)))
            self.assertEqual(1,len(self.s.rows("SELECT id FROM inbox WHERE kind='worker.transcript_gap'")))
            path.with_suffix(".old").rename(path)
            with path.open("a") as f:f.write(line("recovered"))
            self.assertEqual(1,g.sync_native(self.s,self.h,m,self.h.read("t2")))
            self.assertEqual(["before","recovered"],[r["body"] for r in self.s.rows("SELECT body FROM group_native ORDER BY captured")])

if __name__=="__main__":unittest.main()
