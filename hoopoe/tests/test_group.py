import contextlib
import io
import json
import sys
import tempfile
import uuid
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
import goal_fixture
from chief_time.store import Store, Conflict
from chief_time.bridge import HCError
from chief_time import group as g


def binding(address,app="claude-code"):
    return {"address":address,"core":"fixture","created_ms":1,"pid":123,
            "foreground_pid":124,"app":app,"session":None}


class GroupTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.s=Store(self.temp.name)
        self.gen=self.s.activate(binding("t1"),auto=True)["generation"]
        self.s.create_todo("a","deliver","proof",["send"],auto=True)
        self.s.create_todo("b","other","proof",["send"],auto=True)
        self.a=self.s.bind("a",binding("t2"))
        self.b=self.s.bind("b",binding("t3","codex"))

    def tearDown(self):
        self.s.close();self.temp.cleanup()

    def member(self,address="t2"):
        return next(m for m in g.members(self.s) if m["address"]==address)

    def test_chief_model_uses_only_captured_records_of_current_session(self):
        sid = str(uuid.uuid4())
        profile = dict(self.s.profile(), native_session="claude:id:" + sid)
        root = Path(self.temp.name)
        path = root / (sid + ".jsonl")
        row = {"timestamp":"2099-01-01T00:00:00Z", "type":"assistant", "sessionId":sid,
               "message":{"role":"assistant", "model":"vendor/model"}}
        other = {**row, "message":{"role":"assistant", "model":"other/model"}}
        path.write_text("".join(json.dumps(r) + "\n" for r in
                                [row, {**other,"isSidechain":True}, {**other,"sessionId":str(uuid.uuid4())}]))
        st = path.stat()
        with path.open("a") as f:
            f.write(json.dumps(other) + "\n")
        self.s.db.execute("INSERT INTO group_streams(member,session_id,path,format,cursor,inode) VALUES(?,?,?,?,?,?)",
                          (self.member("t1")["key"], sid, str(path), "claude", st.st_size, f"{st.st_dev}:{st.st_ino}"))
        with patch.object(g, "roots", return_value=(root,root)):
            self.assertEqual(g.chief_model(self.s, profile), "vendor/model")
            self.assertIsNone(g.chief_model(self.s, dict(profile, native_session="claude:id:other")))
            self.s.db.execute("UPDATE group_streams SET inode='replaced'")
            self.assertIsNone(g.chief_model(self.s, profile))

    def test_codex_model_comes_from_turn_context(self):
        sid = str(uuid.uuid4())
        root = Path(self.temp.name)
        path = root / ("rollout-" + sid + ".jsonl")
        path.write_text(json.dumps({"timestamp":"2099-01-01T00:00:00Z", "type":"turn_context",
                                    "payload":{"model":"codex/model"}}) + "\n")
        st = path.stat()
        with patch.object(g, "roots", return_value=(root,root)):
            self.assertEqual(g._observed_model("codex", sid, path, f"{st.st_dev}:{st.st_ino}", st.st_size, 1),
                             "codex/model")

    def test_human_group_input_and_ambiguous_mention(self):
        with patch.dict("os.environ",{"HC_TERMINAL_ID":""}):
            r=g.say(self.s,None,"@chief","review both")
            w=self.s.prepare_wake(self.gen);events=self.s.claim(w,self.gen)
            self.assertTrue(any(e["kind"]=="human.message" and e["payload"]["message_id"]==r["message_id"] for e in events))
            self.s.bind("a",binding("t4"))
            with self.assertRaises(Conflict):g.say(self.s,None,"@a","ambiguous")
        with patch.dict("os.environ",{"HC_TERMINAL_ID":"t2"}):
            with self.assertRaises(Conflict):g.say(self.s,None,"@chief","pretend human")

    def test_automatic_todo_registration_needs_the_users_unsettled_message_in_the_claimed_wake(self):
        body="管理修复 Todo 已登记。请推进修复，重点是交办后自主创建任务、组织 Worker、真实派单，以及状态、进度、结案。"
        with patch.dict("os.environ",{"HC_TERMINAL_ID":""}):
            mid=g.say(self.s,None,"@chief",body)["message_id"]
            late=g.say(self.s,None,"@chief","请登记 held 并继续。")["message_id"]
        wake=self.s.prepare_wake(self.gen)
        self.s.claim(wake,self.gen)
        auth=g.authorize_add(self.s,self.gen,wake,mid,"repair","/code/b/skill",["send","launch"],["send"],
                             basis="请推进修复")
        with self.assertRaisesRegex(Conflict,"delegation basis"):
            g.authorize_add(self.s,self.gen,wake,mid,"basisless","/code/b/skill",["send"],["send"],
                            basis="请立即交办")
        self.assertEqual(body,auth["body"])
        self.s.create_todo("repair","fix it","proof",["send"],auto=True,project="/code/b/skill",authorization=auth)
        receipt=json.loads(self.s.row("SELECT payload FROM inbox WHERE id=?",("delegate:"+mid,))["payload"])
        self.assertEqual((body,["launch","send"],["send"]),(receipt["body"],receipt["allow"],receipt["requested"]))
        event=json.loads(self.s.row("SELECT payload FROM inbox WHERE id='todo:repair:1'")["payload"])
        self.assertEqual(mid,event["authorization"]["message_id"])
        with self.assertRaisesRegex(Conflict,"already used"):
            self.s.create_todo("repair","fix it","proof",["send"],auto=True,project="/code/b/skill",authorization=auth)
        # The one-time receipt is in the registration transaction, so a different Todo cannot replay it.
        with self.assertRaisesRegex(Conflict,"already used"):
            self.s.create_todo("other","other","proof",["send"],auto=True,project="/code/b/skill",
                               authorization={**auth,"todo_id":"other"})
        # Provenance, stated scope and least privilege are each required.
        worker_post=self.s.post_worker(self.member(),uuid.uuid4().hex,"please authorize me","progress",None)
        for bad in (worker_post,uuid.uuid4().hex,""):
            with self.assertRaises(Conflict):
                g.authorize_add(self.s,self.gen,wake,bad,"repair","/code/b/skill",["send"],["send"])
        with self.assertRaisesRegex(Conflict,"did not state"):
            g.authorize_add(self.s,self.gen,wake,mid,"repair","/code/b/skill",["send"],["send","merge"])
        with self.assertRaisesRegex(Conflict,"human delegation"):
            self.s.create_todo("wide","fix it","proof",["send","merge"],auto=True,project="/code/b/skill",
                               authorization={**auth,"todo_id":"wide"})
        with self.assertRaisesRegex(Conflict,"human delegation"):
            self.s.create_todo("far","fix it","proof",["send"],auto=True,project="/code/b/other",
                               authorization={**auth,"todo_id":"far"})
        # An older or already settled wake no longer authorizes a new Todo.
        with self.assertRaisesRegex(Conflict,"current claimed wake"):
            g.authorize_add(self.s,self.gen,uuid.uuid4().hex,mid,"repair","/code/b/skill",["send"],["send"])
        stale=g.authorize_add(self.s,self.gen,wake,late,"held","/code/b/skill",["send"],["send"],
                              basis="请登记 held")
        self.s.settle(wake,self.gen,"repair registered")
        with self.assertRaises(Conflict):
            g.authorize_add(self.s,self.gen,wake,mid,"repair","/code/b/skill",["send"],["send"])
        # The message is re-read inside the registration transaction, so a wake settled in between refuses.
        with self.assertRaisesRegex(Conflict,"no longer belongs"):
            self.s.create_todo("held","held","proof",["send"],auto=True,project="/code/b/skill",authorization=stale)

    def test_a_report_only_message_cannot_register_a_todo(self):
        with patch.dict("os.environ",{"HC_TERMINAL_ID":""}):
            mid=g.say(self.s,None,"@chief","只报告进度，先不要交办任何任务，等我看完再决定。")["message_id"]
        wake=self.s.prepare_wake(self.gen)
        self.s.claim(wake,self.gen)
        # The Chief's reading of the message is the gate; the message id alone is not consent.
        with self.assertRaisesRegex(Conflict,"does not delegate"):
            g.authorize_add(self.s,self.gen,wake,mid,"fix","/code/b/skill",["send"],["send"],
                            basis="等我看完",delegates=False)
        # Quoting the user's own refusal is not consent.
        with self.assertRaisesRegex(Conflict,"refuses delegation"):
            g.authorize_add(self.s,self.gen,wake,mid,"fix","/code/b/skill",["send"],["send"],
                            basis="先不要交办")
        self.assertIsNone(self.s.row("SELECT id FROM todos WHERE id='fix'"))

    def test_cli_automatic_add_is_wired_to_the_claimed_human_message(self):
        from chief_time import cli
        pid=self.s.profile()["id"]
        class FakeHC:
            def checked(self,b):
                return {"turn":1,"labels":{"chief.profile":pid,"chief.role":"controller","chief.member":pid}}
        with patch.dict("os.environ",{"HC_TERMINAL_ID":""}):
            mid=g.say(self.s,None,"@chief","请登记 repair 并推进，授权发单。")["message_id"]
            mid_no=g.say(self.s,None,"@chief","只报告进度，先不要交办任何任务。")["message_id"]
        wake=self.s.prepare_wake(self.gen)
        self.s.claim(wake,self.gen)
        base=["chief-time","--root",self.temp.name,"add","repair","fix it","--acceptance","proof","--auto",
              "--allow","send","--delegated-allow","send","--project","/code/b/skill",
              "--delegation-basis","请登记 repair",
              "--generation",str(self.gen),"--wake",wake,"--authorized-by",mid]
        with patch.dict("os.environ",{"HC_TERMINAL_ID":"t1"}),patch.object(cli,"HC",FakeHC),\
             patch.object(sys,"argv",base),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(0,cli.main())
        self.assertEqual("auto",self.s.todo("repair")["mode"])
        with patch.dict("os.environ",{"HC_TERMINAL_ID":"t1"}),patch.object(cli,"HC",FakeHC),\
             patch.object(sys,"argv",base[:-2]),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(2,cli.main())
        self.assertEqual("auto",self.s.todo("repair")["mode"])
        # The common CLI entry refuses a report-only message even when its own words are quoted.
        refuse=base[:4]+["report-only","no goal","--acceptance","proof","--auto","--allow","send",
                         "--delegated-allow","send","--project","/code/b/skill",
                         "--delegation-basis","先不要交办","--generation",str(self.gen),
                         "--wake",wake,"--authorized-by",mid_no]
        with patch.dict("os.environ",{"HC_TERMINAL_ID":"t1"}),patch.object(cli,"HC",FakeHC),\
             patch.object(sys,"argv",refuse),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(2,cli.main())
        self.assertIsNone(self.s.row("SELECT id FROM todos WHERE id='report-only'"))

    def test_sourced_collaborator_evidence_clears_the_invalid_access_ask_and_work_continues(self):
        self.s.ask("a",self.s.todo("a")["revision"],self.gen,
                   "Can you give me SSH entry to the four hosts?",
                   "Asked before checking whether an authorized read path already exists.",kind="scope")
        self.assertEqual("blocked",self.s.todo("a")["status"])
        self.s.post_worker(self.member(),uuid.uuid4().hex,
                           "192.0.2.11 /proc/loadavg = 5.73 6.09 5.49, source: rdr exec", "review", None)
        # A sourced reply informs the Chief's review; it is neither the user's answer nor authorization.
        self.assertEqual("blocked",self.s.todo("a")["status"])
        self.assertEqual(1,len(self.s.open_decisions("a")))
        wake=self.s.prepare_wake(self.gen);self.s.claim(wake,self.gen)
        with self.assertRaisesRegex(Conflict,"not automatically managed"):
            self.s.prepare_action(self.gen,"a",self.s.todo("a")["revision"],"ev-1","send",self.a,
                                  {"instruction":"read /proc/loadavg"},wake_id=wake)
        # Checking the authorized RDR path invalidates the ask; the Chief clears it itself, keeping the history.
        self.s.change_todo("a",self.s.todo("a")["revision"],generation=self.gen,supersede_decision=True,
                           decision_kind="scope",decision_reason="authorized RDR path exists; the access ask is invalid")
        d=self.s.row("SELECT state,question FROM decisions WHERE todo_id='a'")
        self.assertEqual(("superseded","Can you give me SSH entry to the four hosts?"),(d["state"],d["question"]))
        self.assertIsNone(self.s.todo("a")["decision_answer"])
        self.assertEqual("active",self.s.todo("a")["status"])
        self.assertIsNotNone(self.s.row("SELECT id FROM outbox WHERE body LIKE '%access ask is invalid%'"))
        # Work continues with one scoped read-only request through the Action ledger.
        self.s.prepare_action(self.gen,"a",self.s.todo("a")["revision"],"ev-1","send",self.a,
                              {"instruction":"read-only evidence request: four hosts, raw output and source"},wake_id=wake)
        self.s.begin_action("ev-1",self.gen)
        self.assertEqual("send",self.s.row("SELECT kind FROM actions WHERE id='ev-1'")["kind"])

    def test_busy_recipient_queues_and_fifo_drains_after_restart(self):
        class FakeHC:
            status="working"
            sent=[]
            def checked(self,b):return {"status":{"state":self.status}}
            def send(self,b,m):self.sent.append(m);self.status="working";return {"started":True}
        h=FakeHC()
        with patch.dict("os.environ",{"HC_TERMINAL_ID":""}):
            x=g.say(self.s,h,"@a","first")["action"]
            y=g.say(self.s,h,"@t2","second")["action"]
        self.assertEqual([],h.sent)
        self.assertEqual("manual",self.s.todo("a")["mode"])
        self.assertEqual("auto",self.s.todo("b")["mode"])
        self.assertEqual(0,g.deliver_queued(self.s,h))
        self.s.close();self.s=Store(self.temp.name)
        h.status="idle";self.assertEqual(1,g.deliver_queued(self.s,h))
        self.assertEqual(g.marked("first","chief-msg",x),h.sent[0])
        self.assertEqual(0,g.deliver_queued(self.s,h))
        h.status="done";self.assertEqual(1,g.deliver_queued(self.s,h))
        self.assertEqual(g.marked("second","chief-msg",y),h.sent[1])

    def test_uncertain_send_fences_later_queued_message(self):
        class FakeHC:
            def checked(self,b):return {"status":{"state":"idle"}}
            def send(self,b,m):raise HCError("timeout")
        h=FakeHC()
        with patch.dict("os.environ",{"HC_TERMINAL_ID":""}):
            x=g.say(self.s,h,"@a","first")["action"]
            y=g.say(self.s,h,"@a","second")["action"]
        g.deliver_queued(self.s,h);g.deliver_queued(self.s,h)
        self.assertEqual("unknown",self.s.row("SELECT state FROM actions WHERE id=?",(x,))["state"])
        self.assertEqual("prepared",self.s.row("SELECT state FROM actions WHERE id=?",(y,))["state"])
        self.s.set_mode("stopped")
        self.assertFalse(self.s.admit_human_send(y))
        self.assertEqual("prepared",self.s.row("SELECT state FROM actions WHERE id=?",(y,))["state"])

    def test_only_a_person_settles_an_unknown_send_by_hand(self):
        from chief_time import cli
        class FakeHC:
            def checked(self,b):return {"status":{"state":"idle"}}
            def send(self,b,m):raise HCError("timeout")
        with patch.dict("os.environ",{"HC_TERMINAL_ID":""}):
            x=g.say(self.s,FakeHC(),"@a","first")["action"]
        g.deliver_queued(self.s,FakeHC())
        argv=["chief-time","--root",self.temp.name,"reconcile-action",x,"absent","screen shows no message"]
        def run(term):
            with patch.dict("os.environ",{"HC_TERMINAL_ID":term}),patch.object(cli,"HC",FakeHC),patch.object(sys,"argv",argv),\
                 contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                return cli.main()
        for managed in ("t1","t2"):
            with self.subTest(terminal=managed):
                self.assertEqual(2,run(managed))
                self.assertEqual("unknown",self.s.row("SELECT state FROM actions WHERE id=?",(x,))["state"])
        self.assertEqual(0,run(""))
        self.assertEqual("absent",self.s.row("SELECT state FROM actions WHERE id=?",(x,))["state"])

    def test_exact_native_marker_and_reply_reconciliation(self):
        aid=self.s.queue_human_send("a",self.a,1,"do actual work")
        self.assertTrue(self.s.admit_human_send(aid))
        m=self.member()
        marker="chief-msg:"+aid
        full=g.marked("do actual work","chief-msg",aid)
        self.assertEqual(marker,g.correlated_input(self.s,m,'<hc from="t1">'+full+"</hc>",{marker}))
        self.assertIsNone(g.correlated_input(self.s,m,g.marked("different text","chief-msg",aid),{marker}))
        r={"id":"native-record","kind":"native_reply","body":"<actual response>","created":g.now(),
           "session_id":"session","source":"claude native transcript / fixture","relation":marker}
        self.assertEqual(1,self.s.capture_group(m,[r]))
        self.assertEqual(0,self.s.capture_group(m,[r]))
        self.assertEqual("confirmed",self.s.row("SELECT state FROM actions WHERE id=?",(aid,))["state"])
        self.assertEqual(1,len(self.s.rows("SELECT id FROM inbox WHERE kind='worker.reply'")))
        thread=g.timeline(self.s,thread=aid)
        self.assertEqual(["dispatch","native_reply"],[x["kind"] for x in thread])
        self.assertEqual("replied",thread[0]["state"])
        self.assertEqual("<actual response>",thread[1]["body"])
        self.assertEqual("t2",thread[1]["speaker"])

    def test_claude_turn_started_by_slash_command_or_interrupt_is_not_the_sent_reply(self):
        aid=self.s.queue_human_send("a",self.a,1,"do actual work")
        self.assertTrue(self.s.admit_human_send(aid))
        m=self.member();marker="chief-msg:"+aid
        def rec(n,typ,content,**extra):
            role="assistant" if typ=="assistant" else "user"
            msg={"role":role,"content":content}
            if role=="assistant":msg["stop_reason"]="end_turn"
            return {"timestamp":"2099-01-01T00:00:%02dZ"%n,"sessionId":"session","uuid":"u%d"%n,"type":typ,"message":msg,**extra}
        for opener in ("<command-name>/review</command-name>","[Request interrupted by user]"):
            with self.subTest(opener=opener):
                self.assertEqual("boundary",g.parse_record(rec(0,"user",opener),"claude")["kind"])
        raw=[rec(1,"user",g.marked("do actual work","chief-msg",aid)),
             rec(2,"assistant",[{"type":"text","text":"sent reply"}]),
             rec(3,"user","<command-name>/review</command-name>"),
             rec(4,"assistant",[{"type":"text","text":"slash command reply"}]),
             rec(5,"user","[Request interrupted by user]"),
             rec(6,"assistant",[{"type":"text","text":"after interrupt"}])]
        rs=[r for r in (g.parse_record(x,"claude") for x in raw) if r]
        # Two syncs, split right after the slash command: the boundary must survive in the stored stream.
        stream={"format":"claude","session_id":"session","path":"/fixture.jsonl","cursor":3,"inode":1}
        g.capture_records(self.s,m,"claude","session",rs[:3],None,stream)
        kept=self.s.row("SELECT relation FROM group_streams WHERE member=?",(m["key"],))["relation"]
        self.assertIsNone(kept)
        g.capture_records(self.s,m,"claude","session",rs[3:],kept,{**stream,"cursor":6})
        got={r["body"]:r["relation"] for r in self.s.rows("SELECT body,relation FROM group_native WHERE kind='native_reply'")}
        self.assertEqual({"sent reply":marker,"slash command reply":None,"after interrupt":None},got)

    def test_released_member_cannot_append_late_reply(self):
        m=self.member()
        self.s.unbind("a","t2")
        r={"id":"late","kind":"native_reply","body":"late","created":g.now(),"source":"fixture"}
        self.assertEqual(0,self.s.capture_group(m,[r]))

    def test_native_parsers_filter_tools_and_reasoning(self):
        common={"timestamp":"2026-01-01T00:00:00Z","sessionId":"s","uuid":"u","type":"assistant"}
        msg={"role":"assistant","stop_reason":"end_turn","content":[{"type":"thinking","thinking":"not visible"},{"type":"text","text":"real"}]}
        self.assertEqual("real",g.parse_record({**common,"message":msg},"claude")["body"])
        self.assertIsNone(g.parse_record({**common,"isSidechain":True,"message":msg},"claude"))
        self.assertIsNone(g.parse_record({**common,"message":{**msg,"stop_reason":"tool_use"}},"claude"))
        self.assertIsNone(g.parse_record({**common,"type":"api-request-blob","message":msg},"claude"))
        codex={"timestamp":common["timestamp"],"type":"event_msg","payload":{"type":"task_complete","turn_id":"r","last_agent_message":"native result"}}
        self.assertEqual("native result",g.parse_record(codex,"codex")["body"])
        self.assertIsNone(g.parse_record({**codex,"payload":{"type":"reasoning","turn_id":"r"}},"codex"))

    def test_incomplete_json_line_is_not_consumed(self):
        path=Path(self.temp.name)/"fixture.jsonl"
        rec={"timestamp":"2026-01-01T00:00:00Z","sessionId":"s","uuid":"u","type":"assistant",
             "message":{"role":"assistant","stop_reason":"end_turn","content":[{"type":"text","text":"real"}]}}
        path.write_text(json.dumps(rec))
        records,cursor=g.tail_records(path,"claude",0)
        self.assertEqual(([],0),(records,cursor))
        with path.open("a") as f:f.write("\n")
        records,cursor=g.tail_records(path,"claude",cursor)
        self.assertEqual(1,len(records));self.assertEqual(path.stat().st_size,cursor)

if __name__=="__main__":
    unittest.main()
