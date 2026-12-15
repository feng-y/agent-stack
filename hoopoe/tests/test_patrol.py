import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from chief_time.store import Store, Conflict
from chief_time import group as g
from chief_time.views import ui_state
from test_group import binding


class PatrolTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.s=Store(self.tmp.name)
        self.gen=self.s.activate(binding("t1"),auto=True)["generation"]
        self.s.create_todo("a","ship","proof",["send"],auto=True)
        self.s.bind("a",binding("t2"))
        self.s.change_todo("a",1,status="blocked",next_action="external validation")
        self.s.observe("a","t2",{"status":"done","turn":1})
        w=self.claim()
        self.s.settle(w,self.gen,"material blocker")
        self.record(w,"initial","actual blocker")

    def tearDown(self):
        self.s.close();self.tmp.cleanup()

    def claim(self):
        w=self.s.prepare_wake(self.gen);self.assertIsNotNone(w);self.s.claim(w,self.gen);return w

    def record(self,w,id,body,role="chief"):
        m=next(x for x in g.members(self.s) if x["role"]==role)
        self.s.capture_group(m,[{"id":id,"kind":"native_reply","body":body,
          "created":g.now(),"source":"fixture","relation":"chief-wake:"+w}])

    def poll(self,id,quiet=True):
        self.s.timer(id,"a",0,{"reason":"external check"})
        self.s.fire_timers()
        w=self.claim()
        self.s.settle(w,self.gen,"no change" if quiet else "new finding",quiet=quiet)
        self.record(w,"native-"+id,"no change" if quiet else "new finding")
        return w

    def test_filter_before_limit_and_keep_audit(self):
        for i in range(6):self.poll("check"+str(i))
        self.assertEqual(6,g.patrol_count(self.s))
        self.assertEqual(1,len([x for x in g.timeline(self.s,2) if x["kind"]=="native_reply"]))
        self.assertIn("native:initial",[x["id"] for x in g.timeline(self.s,2)])
        self.assertNotIn("native:initial",[x["id"] for x in g.timeline(self.s,2,include_patrol=True)])
        self.assertEqual(6,len([x for x in g.timeline(self.s,100,include_patrol=True) if x["body"]=="no change"]))
        self.assertEqual(7,self.s.row("SELECT COUNT(*) n FROM group_native")["n"])
        self.assertEqual(6,ui_state(self.s)["patrol_count"])

    def test_preserve_nonquiet_uncertain_and_human_event(self):
        self.poll("material",quiet=False)
        self.s.group_input("what changed?")
        self.s.timer("mixed","a",0,{"reason":"check"})
        self.s.fire_timers()
        w=self.claim();self.s.settle(w,self.gen,"actual user response",quiet=True)
        self.record(w,"mixed-reply","actual user response")
        self.s.timer("failed","a",0,{"reason":"check"});self.s.fire_timers()
        w=self.s.prepare_wake(self.gen);self.s.delivery(w,"uncertain",{"reason":"provider error"})
        self.record(w,"api-error","API Error 429")
        ids={x["id"] for x in g.timeline(self.s,100)}
        self.assertTrue({"native:native-material","native:mixed-reply","native:api-error"}<=ids)
        self.assertEqual(0,g.patrol_count(self.s))

    def test_green_ci_for_the_current_head_ends_the_wait_and_advances_once(self):
        # The waiting record was a backfill timer polling this PR, not a reusable loop.
        self.s.timer("ci-watch","a",0,{"reason":"PR #212 checks still running"})
        self.assertEqual(1,self.s.fire_timers())
        w=self.claim()
        head="cc548551e71de45bd6b8294dd40aefd31d650987"
        self.s.prepare_action(self.gen,"a",self.s.todo("a")["revision"],"ci-read","send",binding("t2"),
                              {"instruction":"read run 48961010840 back from the repository"},wake_id=w)
        self.s.begin_action("ci-read",self.gen)
        self.s.action_result("ci-read","confirmed",{"started":True,"run":48961010840,"head":head})
        art=self.s.pin_artifact("a",url="https://github.com/feng-y/skill/pull/212",version=head,
                                title="PR #212",category="report",created_by="chief",pinned_by="chief",
                                source_kind="chief_cite",generation=self.gen,
                                expected_revision=self.s.todo("a")["revision"])
        self.s.record_management_fact(
            "a","ci-green","milestone","required CI passed",
            "Read the workflow run and its jobs back from the repository",
            "check run 48961010840","run 48961010840 success, 4 jobs, head "+head,
            "action","ci-read",refs=[{"kind":"artifact","id":art["id"]}],
            generation=self.gen,expected_revision=self.s.todo("a")["revision"])
        # Fresh evidence re-enters management; the fired timer does not fire again.
        self.s.settle(w,self.gen,"CI green for the current head; advance the authorized next step")
        self.assertEqual(0,self.s.fire_timers())
        self.s.change_todo("a",self.s.todo("a")["revision"],generation=self.gen,status="active",
                           next_action="advance with the authorized next step")
        self.assertEqual("active",self.s.todo("a")["status"])
        self.s.prepare_action(self.gen,"a",self.s.todo("a")["revision"],"advance","send",binding("t2"),
                              {"instruction":"continue the authorized work"})
        self.s.begin_action("advance",self.gen)
        self.s.action_result("advance","confirmed",{"started":True})
        # The same green evidence cannot send a second advance.
        with self.assertRaisesRegex(Conflict,"same logical action"):
            self.s.prepare_action(self.gen,"a",self.s.todo("a")["revision"],"advance-again","send",binding("t2"),
                                  {"instruction":"continue the authorized work"})
        # A separate real blocker still stops the advance.
        self.s.ask("a",self.s.todo("a")["revision"],self.gen,"Merge PR #212?",
                   "The maintainer must decide the merge.",kind="merge")
        with self.assertRaises(Conflict):
            self.s.prepare_action(self.gen,"a",self.s.todo("a")["revision"],"advance-2","send",binding("t2"),
                                  {"instruction":"continue with the merge"})

    def test_unchanged_quiescent_blocker_does_not_rearm(self):
        self.poll("quiet")
        self.assertTrue(self.s.waiting_after_quiet_patrol(self.s.todo("a")))
        self.assertEqual([],self.s.ensure_followups())
        # Explicit external job timer remains effective.
        self.s.timer("external","a",0,{"reason":"known external completion"})
        self.assertEqual(1,self.s.fire_timers())
        w=self.claim()
        self.s.settle(w,self.gen,"new evidence")
        self.assertFalse(self.s.waiting_after_quiet_patrol(self.s.todo("a")))
        self.assertEqual(1,len(self.s.ensure_followups()))

    def test_goal_revision_and_worker_progress_reenter(self):
        self.poll("quiet")
        self.s.change_todo("a",2,next_action="new operator evidence")
        self.assertFalse(self.s.waiting_after_quiet_patrol(self.s.todo("a")))
        w=self.claim();self.s.settle(w,self.gen,"inspect evidence")
        self.poll("quiet2")
        self.s.observe("a","t2",{"status":"working","turn":2})
        self.assertFalse(self.s.waiting_after_quiet_patrol(self.s.todo("a")))
        self.assertEqual(1,len(self.s.ensure_followups()))

    def test_active_goal_keeps_safety_poll(self):
        self.s.change_todo("a",2,status="active")
        w=self.claim();self.s.settle(w,self.gen,"active")
        self.poll("quiet")
        self.assertEqual(1,len(self.s.ensure_followups()))


if __name__=="__main__":unittest.main()
