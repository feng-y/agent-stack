import hashlib
import io
import json
import os
import platform
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
import unittest
from unittest import mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from chief_time import check_jobs,superagent_bridge
from chief_time.bridge import HCError
from chief_time.store import Store
from goal_fixture import accept


def alive(pid):
    """kill(0) settles it where orphans are reaped; a Linux container without a reaping init leaves a zombie."""
    try:
        os.kill(pid,0)
        return Path("/proc/%d/stat"%pid).read_text().rsplit(") ",1)[1][0]!="Z"
    except ProcessLookupError:
        return False
    except FileNotFoundError:  # it ended in between, or this system has no /proc
        return not Path("/proc/self").exists()


def call(request):
    out=io.StringIO()
    with mock.patch("sys.stdin",io.StringIO(json.dumps(request))),mock.patch("sys.stdout",out):
        code=superagent_bridge.main()
    return code,json.loads(out.getvalue())


def route(root,todo="todo-a",target="t1"):
    pin=call({"op":"worker_binding","root":root,"todo":todo,"target":target})[1]
    return {"worker_id":pin["workerId"],"route_epoch":pin["routeEpoch"]}


class SuperAgentBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=str(Path(self.tmp.name)/"chief")
        self.store=Store(self.root)
        self.store.create_todo("todo-a","goal","acceptance",["send"],auto=True)
        self.store.bind("todo-a",{"address":"t1","core":"c","created_ms":1,"pid":1,"foreground_pid":1,"app":"w","session":None})
        (Path(self.root)/"engine.json").write_text(json.dumps({"engine":"superagent"}))
        self.store.engage_superagent()

    def tearDown(self):
        self.store.close();self.tmp.cleanup()

    def revision(self):
        return self.store.todo("todo-a")["revision"]

    def test_serves_only_an_absolute_superagent_profile(self):
        self.assertEqual(call({"op":"poll","root":"relative"})[0],2)
        (Path(self.root)/"engine.json").write_text(json.dumps({"engine":"native"}))
        self.assertEqual(call({"op":"brief","root":self.root,"todo":"todo-a"})[0],2)

    def test_send_authority_is_rechecked_against_the_store(self):
        request={"op":"authorize","root":self.root,"kind":"hoopoe.send","todo":"todo-a","target":"t1","input":route(self.root)}
        self.assertEqual(call(request)[1]["decision"],"allow")
        self.assertEqual(call({**request,"target":"t9"})[0],2)
        self.store.change_todo("todo-a",self.revision(),authority=[])
        self.assertEqual(call(request)[1]["decision"],"deny")

    def send(self,operation,todo="todo-a",target="t1"):
        return call({"op":"send","root":self.root,"todo":todo,"target":target,"operationId":operation,
                     "revision":self.store.todo(todo)["revision"],"text":"go",**route(self.root,todo,target)})

    def status(self,operation):
        return call({"op":"status","root":self.root,"todo":"todo-a","operationId":operation})[1]["status"]

    def action(self,operation):
        return self.store.row("SELECT state FROM actions WHERE id=?",(superagent_bridge.action_id(operation),))["state"]

    def test_send_goes_through_the_action_journal(self):
        aid=superagent_bridge.action_id("op-1")
        with mock.patch.object(superagent_bridge.HC,"send",return_value={"started":True,"turn":4}) as sent:
            self.assertEqual(self.send("op-1"),(0,{"status":"confirmed","receipt":{"action":aid,"turn":4,"address":"t1"}}))
        self.assertEqual(sent.call_args.args[1],"go\n\n[chief-msg:"+aid+"]")
        self.assertEqual((self.action("op-1"),self.status("op-1")),("confirmed","confirmed"))

    def pin(self):
        return call({"op":"worker_binding","root":self.root,"todo":"todo-a","target":"t1"})

    def pinned_send(self,operation,pin):
        return call({"op":"send","root":self.root,"todo":"todo-a","target":"t1","operationId":operation,
                     "revision":self.revision(),"text":"go","worker_id":pin["workerId"],"route_epoch":pin["routeEpoch"]})

    def stored_binding(self):
        return json.loads(self.store.row("SELECT binding FROM workers WHERE address='t1'")["binding"])

    def test_first_bind_persists_the_route_epoch_that_pins_a_send(self):
        binding=self.stored_binding()
        epoch=binding.pop("route_epoch")
        self.assertRegex(epoch,"^[0-9a-f]{32}$")
        self.store.bind("todo-a",binding)
        self.assertEqual(self.stored_binding()["route_epoch"],epoch)
        worker=self.store.row("SELECT worker_id FROM workers WHERE address='t1'")["worker_id"]
        self.assertEqual(self.pin(),(0,{"workerId":worker,"routeEpoch":epoch,"address":"t1"}))
        aid=superagent_bridge.action_id("op-pin")
        with mock.patch.object(superagent_bridge.HC,"send",return_value={"started":True,"turn":2}) as sent:
            self.assertEqual(self.pinned_send("op-pin",self.pin()[1]),
                             (0,{"status":"confirmed","receipt":{"action":aid,"turn":2,"address":"t1"}}))
        self.assertEqual(sent.call_args.args[0]["route_epoch"],epoch)

    def test_a_send_pinned_before_a_rebind_is_refused_without_calling_hc(self):
        pin=self.pin()[1]
        old=self.stored_binding()
        self.assertTrue(self.store.rebind_worker(pin["workerId"],old,{**old,"pid":2},None,"test"))
        refused=(2,{"error":"Rejected","message":"Worker route_epoch changed; reconcile before retry"})
        self.assertEqual(call({"op":"authorize","root":self.root,"kind":"hoopoe.send","todo":"todo-a","target":"t1",
                               "input":{"worker_id":pin["workerId"],"route_epoch":pin["routeEpoch"]}}),refused)
        with mock.patch.object(superagent_bridge.HC,"send") as sent:
            self.assertEqual(self.pinned_send("op-stale",pin),refused)
        sent.assert_not_called()
        self.assertNotEqual(self.pin()[1]["routeEpoch"],pin["routeEpoch"])

    def test_a_send_without_a_route_pin_is_refused_without_calling_hc(self):
        refused=(2,{"error":"Rejected","message":"send has no Worker route pin"})
        self.assertEqual(call({"op":"authorize","root":self.root,"kind":"hoopoe.send","todo":"todo-a","target":"t1","input":{}}),refused)
        with mock.patch.object(superagent_bridge.HC,"send") as sent:
            self.assertEqual(call({"op":"send","root":self.root,"todo":"todo-a","target":"t1","operationId":"op-unpinned",
                                   "revision":self.revision(),"text":"go"}),refused)
        sent.assert_not_called()

    def test_a_binding_from_before_route_epochs_still_pins_a_send(self):
        self.store.db.execute("UPDATE workers SET binding=json_remove(binding,'$.route_epoch') WHERE address='t1'")
        pin=self.pin()[1]
        self.assertRegex(pin["routeEpoch"],"^legacy:[0-9a-f]{32}$")
        with mock.patch.object(superagent_bridge.HC,"send",return_value={"started":True}):
            self.assertEqual(self.pinned_send("op-legacy",pin)[1]["status"],"confirmed")

    def authorize_pipeline(self,*operations):
        return [call({"op":"authorize","root":self.root,"kind":"hoopoe.pipeline","todo":"todo-a","target":"todo-a",
                      "input":{"operation":op}})[1]["decision"] for op in operations]

    def test_pipeline_authority_is_read_from_the_effect_operation(self):
        operations=("merge","review","phase","reconcile","deploy",None,"spec")
        self.assertEqual(self.authorize_pipeline(*operations),["deny"]*6+["allow"])
        self.store.change_todo("todo-a",self.revision(),authority=["send","accept"])
        self.assertEqual(self.authorize_pipeline(*operations),["deny","allow","allow","allow","deny","deny","allow"])
        self.store.change_todo("todo-a",self.revision(),authority=["merge"])
        self.assertEqual(self.authorize_pipeline(*operations),["allow","allow","allow","allow","deny","deny","deny"])

    def pipeline(self,op,operation,**extra):
        return call({"op":op,"root":self.root,"todo":"todo-a","target":"todo-a","operationId":"op-"+operation,
                     "operation":operation,"revision":self.revision(),**extra})

    def test_the_chief_reads_a_changed_rook_spec_and_puts_exactly_that_one_in_force(self):
        from test_goal_revision_delivery import rook_spec
        brief=lambda:call({"op":"brief","root":self.root,"todo":"todo-a"})[1]
        self.assertNotIn("rook",brief())
        rook_spec(self.store,2,"CSV",confirm=True,todo="todo-a")
        old=self.store.todo("todo-a")["rook"]["spec_version"]
        rook_spec(self.store,3,"Excel",todo="todo-a")
        shown=brief()["rook"]
        self.assertEqual((["Excel"],False),(shown["spec"]["criteria"],shown["spec_confirmed"]))
        self.assertEqual(2,self.pipeline("pipeline","spec",target=old)[0],"a version it did not read last is refused")
        self.assertEqual({"status":"absent"},self.pipeline("pipeline_status","spec",target=shown["spec_version"])[1])
        before=self.revision()
        code,reply=self.pipeline("pipeline","spec",target=shown["spec_version"])
        self.assertEqual((0,{"from":before,"to":before+1}),(code,reply["receipt"]["fence"]))
        self.assertEqual((2,True),(self.store.todo("todo-a")["work_revision"],brief()["rook"]["spec_confirmed"]))
        for op in ("pipeline","pipeline_status"):
            self.assertEqual("confirmed",self.pipeline(op,"spec",target=shown["spec_version"])[1]["status"])
        self.assertEqual(2,self.store.todo("todo-a")["work_revision"],"a replayed effect starts nothing")

    def test_a_changed_spec_reaches_the_chief_past_an_open_question(self):
        from test_goal_revision_delivery import rook_spec
        rook_spec(self.store,2,"CSV",confirm=True,todo="todo-a")
        self.store.ask("todo-a",self.revision(),self.store.profile()["generation"],"What must change?","the Review failed",kind="repair")
        version=rook_spec(self.store,3,"Excel",todo="todo-a")
        self.assertIn("rook.spec_changed",[e["kind"] for e in self.store.pending_events()])
        self.assertEqual(["allow","deny"],self.authorize_pipeline("spec","phase"))
        self.assertEqual("confirmed",self.pipeline("pipeline","spec",target=version)[1]["status"])
        self.assertIsNone(self.store.todo("todo-a")["decision"],"the question was about the old Goal")

    def merge_action(self,state):
        self.store.db.execute("INSERT INTO actions(id,generation,todo_id,revision,kind,target,intent,state,created,updated,sender)"
                              " VALUES('m1',0,'todo-a',?,'merge','{}','{}',?,0,0,'chief')"
                              " ON CONFLICT(id) DO UPDATE SET state=excluded.state",(self.revision(),state))

    def test_a_merge_reports_its_core_outcome_instead_of_a_blanket_confirmation(self):
        from chief_time import delivery
        outcomes={}
        for state in ("unknown","absent","confirmed"):
            with mock.patch.object(delivery,"merge",return_value={"action":"m0","state":state,"receipt":{}}):
                code,reply=self.pipeline("pipeline","merge")
            outcomes[state]=(code,reply.get("status") or reply.get("kind"))
        self.assertEqual(outcomes,{"unknown":(3,"merge_unknown"),"absent":(0,"failed"),"confirmed":(0,"confirmed")})

    def test_an_unknown_merge_is_read_back_instead_of_merged_again(self):
        from chief_time import delivery
        self.merge_action("unknown")
        settled={"action":"m1","state":"confirmed","receipt":{"remote":"MR state"}}
        with mock.patch.object(delivery,"reconcile_merge",return_value=settled) as read_back, \
                mock.patch.object(delivery,"merge",side_effect=AssertionError("merged twice")):
            self.assertEqual(self.pipeline("pipeline","merge"),
                             (0,{"status":"confirmed","receipt":{"operation":"merge","result":settled}}))
        self.assertEqual(read_back.call_args.args[2],"m1")

    def test_a_paused_or_native_profile_runs_no_pipeline_operation(self):
        from chief_time import delivery
        with mock.patch.object(delivery,"merge",side_effect=AssertionError("merged while fenced")):
            self.store.set_mode("manual")
            self.assertEqual(self.pipeline("pipeline","merge"),(0,{"status":"deferred"}))
            self.store.set_mode("auto")
            (Path(self.root)/"engine.json").write_text(json.dumps({"engine":"native"}))
            self.assertEqual(self.pipeline("pipeline","merge")[0],2)
            self.assertEqual(self.pipeline("pipeline_status","merge")[0],2)

    def stage(self,stage,status="completed",evidence=(),pipeline_id=None):
        from chief_time import pipeline
        return {"phaseKey":"delivery/"+(pipeline_id or pipeline.DEFAULT)+"/"+stage,"status":status,"evidence":list(evidence)}

    def bind_pipeline(self,owner="todo-a"):
        """Bind the generic Pipeline to this Profile's Todo."""
        from chief_time import pipeline
        (Path(self.root)/"thread.json").write_text(json.dumps({"pipeline":pipeline.bind(todo_id=owner)}))

    def artifact(self,todo="todo-a"):
        path=Path(self.tmp.name)/(todo+".txt")
        path.write_text("evidence of "+todo)
        return "artifact:"+self.store.pin_artifact(todo,path=str(path),created_by="user",pinned_by="user",source_kind="user_attach")["versionId"]

    def stored(self):
        return [(r["phase_key"].rsplit("/",1)[1],r["status"]) for r in self.store.rows("SELECT * FROM phases ORDER BY ordinal")]

    def test_a_chief_stage_write_passes_the_pipeline_gate(self):
        self.bind_pipeline()
        self.store.create_todo("todo-b","goal","acceptance",[],auto=True)
        own,foreign=self.artifact(),self.artifact("todo-b")
        refused={
            "forged evidence":(self.stage("implementation",evidence=["not-an-artifact"]),"unowned artifact"),
            "forged artifact id":(self.stage("implementation",evidence=["artifact:"+"0"*32]),"unowned artifact"),
            "evidence of another Todo":(self.stage("implementation",evidence=[foreign]),"unowned artifact"),
            "no evidence":(self.stage("implementation"),"at least one pinned artifact"),
            "skipped earlier stage":(self.stage("delivery",evidence=[own]),"earlier Pipeline stage not completed"),
            "skipped to active":(self.stage("verification","active"),"earlier Pipeline stage not completed"),
            "another Pipeline":(self.stage("implementation",evidence=[own],pipeline_id="rook-delivery@1"),"stage not in bound Pipeline"),
            "a phase outside the Pipeline":({"phaseKey":"build","status":"active"},"stage not in bound Pipeline"),
            "unknown status":(self.stage("implementation","done",[own]),"unknown phase status"),
        }
        for name,(request,message) in refused.items():
            with self.subTest(name):
                code,reply=self.pipeline("pipeline","phase",**request)
                self.assertEqual((code,reply["error"]),(2,"Conflict"))
                self.assertIn(message,reply["message"])
                self.assertEqual(self.stored(),[])
        for stage in ("implementation","verification","delivery"):
            self.assertEqual(self.pipeline("pipeline","phase",**self.stage(stage,evidence=[own]))[1]["status"],"confirmed")
        self.assertEqual(self.stored(),[("implementation","completed"),("verification","completed"),("delivery","completed")])

    def test_a_stage_write_needs_the_bound_todo_and_the_decided_revision(self):
        self.bind_pipeline("todo-b")
        self.assertIn("only the bound delivery Todo",
                      self.pipeline("pipeline","phase",**self.stage("implementation","active"))[1]["message"])
        self.bind_pipeline()
        for revision,message in ((self.revision()-1,"todo revision changed"),(None,"decided Todo revision")):
            code,reply=self.pipeline("pipeline","phase",**{**self.stage("implementation","active"),"revision":revision})
            self.assertIn(message,reply.get("message") or reply["error"])
        self.assertEqual(self.stored(),[])

    def test_the_chief_cannot_record_a_stage_core_runs_on_native_workers(self):
        self.bind_pipeline()
        own=self.artifact()
        from chief_time import delivery
        self.store.event("native-pipeline:todo-a","todo-a","pipeline.native_plan",
                         {"goal_revision":1,"contract":delivery.contract(self.store.todo("todo-a"))})
        for request in (self.stage("implementation",evidence=[own]),self.stage("implementation","blocked")):
            self.assertIn("Core records this stage from its native receipt",
                          self.pipeline("pipeline","phase",**request)[1]["message"])
        self.assertEqual(self.stored(),[])
        # The user changed the Goal: that plan can never run again, so it no longer owns the stages.
        self.store.change_todo("todo-a",self.revision(),acceptance="a changed acceptance")
        self.assertIn("evidence",self.pipeline("pipeline","phase",**self.stage("implementation",evidence=[own]))[1]["message"])
        self.assertEqual(self.pipeline("pipeline","phase",**self.stage("implementation",evidence=[self.artifact()]))[1].get("status"),"confirmed")

    def test_pipeline_status_reads_the_core_row_of_its_own_operation(self):
        from chief_time import delivery
        self.bind_pipeline()
        phase=self.stage("implementation","active")
        self.assertEqual(self.pipeline("pipeline_status","reconcile"),(0,{"status":"absent"}))
        self.assertEqual(self.pipeline("pipeline_status","phase",**phase),(0,{"status":"unknown"}))
        self.assertEqual(self.pipeline("pipeline","phase",**phase)[1]["status"],"confirmed")
        self.assertEqual(self.pipeline("pipeline_status","phase",**phase)[1]["status"],"confirmed")
        self.assertEqual(self.pipeline("pipeline_status","phase",**{**phase,"status":"completed"}),(0,{"status":"unknown"}))
        self.assertEqual(self.pipeline("pipeline_status","merge"),(0,{"status":"unknown"}))
        self.merge_action("prepared")
        self.assertEqual(self.pipeline("pipeline_status","merge"),(0,{"status":"unknown"}))
        self.assertEqual(self.store.row("SELECT state FROM actions WHERE id='m1'")["state"],"cancelled")
        self.merge_action("unknown")
        with mock.patch.object(delivery,"reconcile_merge",return_value={"action":"m1","state":"unknown","receipt":{}}):
            self.assertEqual(self.pipeline("pipeline_status","merge"),(0,{"status":"unknown"}))
        self.merge_action("absent")
        self.assertEqual(self.pipeline("pipeline_status","merge"),(0,{"status":"absent"}))
        self.merge_action("confirmed")
        self.assertEqual(self.pipeline("pipeline_status","merge")[1]["status"],"confirmed")
        self.assertEqual(self.pipeline("pipeline_status","reconcile")[1]["status"],"confirmed")

    def test_a_live_review_of_another_candidate_does_not_confirm_a_review_effect(self):
        self.store.db.execute("INSERT INTO delivery_reviews(id,todo_id,target,head_sha,target_branch,base_sha,contract,reviewer,state,created,updated)"
                              " VALUES('rv0','todo-a','{}',?,'main',?,'c0','todo-a','open',0,0)",("a"*40,"b"*40))
        self.assertEqual(self.pipeline("pipeline_status","review"),(0,{"status":"unknown"}))

    def test_reconcile_reads_back_this_todos_unknown_merge(self):
        from chief_time import delivery
        self.assertEqual(self.pipeline("pipeline","reconcile"),
                         (0,{"status":"failed","retryable":False,"error":"this Todo has no merge action to reconcile"}))
        self.merge_action("unknown")
        absent={"action":"m1","state":"absent","receipt":{"remote":"MR state","state":"closed"}}
        with mock.patch.object(delivery,"reconcile_merge",return_value=absent) as read_back:
            self.assertEqual(self.pipeline("pipeline","reconcile"),
                             (0,{"status":"confirmed","receipt":{"operation":"reconcile","result":absent}}))
        self.assertEqual(read_back.call_args.args[2],"m1")
        with mock.patch.object(delivery,"reconcile_merge",return_value={**absent,"state":"unknown"}):
            code,reply=self.pipeline("pipeline","reconcile")
        self.assertEqual((code,reply["kind"]),(3,"merge_unknown"))

    def test_a_replayed_write_keeps_the_fence_only_its_own_key_proves(self):
        r=self.revision()
        update={"op":"update","root":self.root,"todo":"todo-a","operationId":"op-u","revision":r,"next_action":"verify"}
        self.assertEqual(call(update)[1]["receipt"]["fence"],{"from":r,"to":r+1})
        self.assertEqual(call(update)[1]["receipt"]["fence"],{"from":r,"to":r+1},"a replay after a lost receipt")
        self.bind_pipeline()
        phase={**self.stage("implementation","active"),"revision":r+1}
        for op in ("pipeline","pipeline","pipeline_status"):
            self.assertEqual(self.pipeline(op,"phase",**phase)[1]["receipt"]["fence"],{"from":r+1,"to":r+2},op)
        self.store.change_todo("todo-a",r+2,next_action="verify")
        self.assertNotIn("fence",call(update)[1]["receipt"],"a person wrote after it")
        for op in ("pipeline","pipeline_status"):
            self.assertNotIn("fence",self.pipeline(op,"phase",**phase)[1]["receipt"],op)
        ask={"op":"ask","root":self.root,"todo":"todo-a","operationId":"op-a","revision":r+3,"question":"Ship it?","basis":"tests pass"}
        self.assertEqual(call(ask)[1]["receipt"]["fence"],{"from":r+3,"to":r+4})
        # The ask_key proves the replayed Ask is this effect's own write.
        self.assertEqual(call(ask)[1]["receipt"]["fence"],{"from":r+3,"to":r+4})
        self.store.change_todo("todo-a",r+4,next_action="a person's note")
        self.assertNotIn("fence",call(ask)[1]["receipt"])

    def test_a_phase_already_in_place_proves_no_write_after_a_person_moved_the_revision(self):
        r=self.revision()
        self.bind_pipeline()
        phase=self.stage("implementation","active")
        call({"op":"pipeline","root":self.root,"todo":"todo-a","operationId":"op-earlier","operation":"phase","revision":r,**phase})
        self.store.change_todo("todo-a",r+1,next_action="a person's note")
        for op in ("pipeline","pipeline_status"):
            code,reply=self.pipeline(op,"phase",**phase,revision=r+1)
            self.assertEqual((code,reply["status"]),(0,"confirmed"),op)
            self.assertNotIn("fence",reply["receipt"],op)

    def test_a_busy_target_defers_the_effect_and_reuses_the_action(self):
        with mock.patch.object(superagent_bridge.HC,"send",side_effect=HCError("busy","not_ready_before_call")):
            self.assertEqual(self.send("op-1"),(0,{"status":"deferred"}))
        self.assertEqual((self.action("op-1"),self.status("op-1")),("absent","absent"))
        with mock.patch.object(superagent_bridge.HC,"send",return_value={"started":True}):
            self.assertEqual(self.send("op-1")[1]["status"],"confirmed")

    def test_only_a_matching_pending_send_is_shown_as_queued(self):
        from chief_time import group, web_api
        with mock.patch.object(superagent_bridge.HC,"send",side_effect=HCError("busy","not_ready_before_call")):
            self.send("op-1")
        path=Path(self.root)/"superagent"/"superagent.db"
        path.parent.mkdir(exist_ok=True)
        owner=self.store.profile()["id"]
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE superagent_document_v1(document_scope,owner_id,content)")
            for profile,todo,state,expected in [(owner,"todo-b","pending","absent"),("other","todo-a","pending","absent"),
                                               (owner,"todo-a","pending","queued"),(owner,"todo-a","denied","absent")]:
                record={"scope":{"module":"hoopoe","workRef":todo},"kind":"hoopoe.send","operationId":"op-1","state":state}
                db.execute("DELETE FROM superagent_document_v1")
                db.execute("INSERT INTO superagent_document_v1 VALUES ('superagent-effect',?,?)",(profile,json.dumps(record)))
                db.commit()
                row=next(r for r in group.timeline(self.store) if r["kind"]=="dispatch")
                self.assertEqual((row["state"],row["action_state"]),(expected,"absent"))
                self.assertEqual(web_api.dispatch_list(self.store)[0]["state"],"queued" if expected=="queued" else "failed")
                self.assertEqual(next(r for r in web_api.management(self.store) if r["kind"]=="dispatch")["state"],expected)
                if expected == "queued":
                    self.store.db.execute("UPDATE actions SET state='cancelled' WHERE kind='send'")
                    self.assertEqual(web_api.dispatch_list(self.store)[0]["state"], "queued")
                    self.store.db.execute("UPDATE actions SET state='absent' WHERE kind='send'")
        db.close()

    def test_an_unknown_send_is_never_resent_and_holds_only_its_todo(self):
        self.store.create_todo("todo-b","goal","acceptance",["send"],auto=True)
        self.store.bind("todo-b",{"address":"t2","core":"c","created_ms":2,"pid":2,"foreground_pid":2,"app":"w","session":None})
        with mock.patch.object(superagent_bridge.HC,"send",side_effect=HCError("hc returned non-JSON; outcome unconfirmed")):
            self.assertEqual(self.send("op-1")[0],3)
        self.assertEqual((self.action("op-1"),self.status("op-1")),("unknown","unknown"))
        with mock.patch.object(superagent_bridge.HC,"send",return_value={"started":True}) as sent:
            self.assertEqual(self.send("op-2")[1]["error"],"another action on this todo remains unresolved")
            self.assertEqual(self.send("op-1")[1]["error"],"action already recorded: unknown")
            self.assertEqual(sent.call_count,0)
            self.assertEqual(self.send("op-3","todo-b","t2")[1]["status"],"confirmed")
        evidence=call({"op":"update","root":self.root,"todo":"todo-a","revision":self.revision(),"status":"completed","evidence":["tests"]})[1]
        self.assertEqual(evidence["error"],"reconcile unknown actions before completing the todo")
        self.store.action_result(superagent_bridge.action_id("op-1"),"absent",{"evidence":"worker transcript has no such input"})
        self.assertEqual(self.status("op-1"),"absent")

    def test_a_crash_before_the_call_is_absent_and_fences_the_stale_executor(self):
        self.assertEqual(self.status("never-recorded"),"absent")
        aid=superagent_bridge.action_id("op-1")
        generation=self.store.profile()["generation"]
        self.store.prepare_action(generation,"todo-a",self.revision(),aid,"send",self.store.workers()[0]["binding"],{"message":"go"})
        self.assertEqual((self.status("op-1"),self.action("op-1")),("absent","cancelled"))
        with self.assertRaisesRegex(Exception,"action not prepared by current generation"):
            self.store.begin_action(aid,generation)

    def test_revocation_and_a_changed_todo_make_no_call(self):
        stale=self.revision()
        self.store.change_todo("todo-a",stale,authority=[])
        with mock.patch.object(superagent_bridge.HC,"send") as sent:
            self.assertEqual(self.send("op-1")[1]["error"],"action not authorized for todo")
            self.store.change_todo("todo-a",self.revision(),authority=["send"])
            request={"op":"send","root":self.root,"todo":"todo-a","target":"t1","operationId":"op-2","revision":stale,"text":"go",**route(self.root)}
            self.assertEqual(call(request)[1]["error"],"todo changed or not automatically managed")
            self.assertEqual(sent.call_count,0)

    def test_update_replays_idempotently_and_refuses_a_stale_change(self):
        rev=self.revision()
        request={"op":"update","root":self.root,"todo":"todo-a","revision":rev,"status":"active","next_action":"wait for tests"}
        self.assertEqual(call(request)[1]["status"],"confirmed")
        self.assertEqual(call(request)[1],{"status":"confirmed","receipt":{"revision":rev+1,"applied":"earlier"}})
        self.assertEqual(call({**request,"next_action":"something else"})[1]["status"],"failed")

    def test_completion_needs_explicit_evidence(self):
        request={"op":"update","root":self.root,"todo":"todo-a","revision":self.revision(),"status":"completed"}
        self.assertEqual(call(request)[1]["error"],"completion requires explicit acceptance evidence")
        self.assertEqual(self.store.todo("todo-a")["status"],"pending")

    def test_ask_dedupes_by_operation_id(self):
        request={"op":"ask","root":self.root,"todo":"todo-a","revision":self.revision(),"question":"Ship it?",
                 "basis":"tests pass","operationId":"hoopoe:todo-a:e1:0:ask"}
        first=call(request)[1]
        self.assertEqual(first["status"],"confirmed")
        self.assertEqual(call(request)[1]["receipt"]["revision"],first["receipt"]["revision"])
        self.assertEqual(self.store.row("SELECT COUNT(*) n FROM decisions")["n"],1)

    def test_check_defers_when_the_profile_pauses_during_worker_lookup(self):
        request={"op":"check","root":self.root,"todo":"todo-a","target":"t1","argv":["git","status"]}
        def lookup(address):
            self.store.set_mode("manual")
            return self.tmp.name
        with mock.patch.object(superagent_bridge,"cwd_of",side_effect=lookup), mock.patch.object(check_jobs,"criterion",return_value={}) as run:
            self.assertEqual(call(request),(0,{"status":"deferred"}))
            run.assert_not_called()
        self.store.set_mode("auto")
        with mock.patch.object(superagent_bridge,"cwd_of",return_value=self.tmp.name), mock.patch.object(check_jobs,"criterion",return_value={"exit":0}) as run:
            self.assertEqual(call(request)[1]["receipt"]["exit"],0)
            run.assert_called_once_with(mock.ANY,"todo-a",request["argv"],self.tmp.name,source=None)

    def test_check_runs_only_allowlisted_argv(self):
        request={"op":"check","root":self.root,"todo":"todo-a","target":"t1","argv":["rm","-rf","x"]}
        self.assertEqual(call(request)[1],{"status":"failed","retryable":False,"error":"check command is not on the allowlist"})
        with mock.patch.object(superagent_bridge,"cwd_of",return_value=self.tmp.name):
            reply=call({**request,"argv":["git","status","--short"]})[1]
        self.assertEqual((reply["status"],reply["receipt"]["argv"]),("confirmed",["git","status","--short"]))

    def delivery_todo(self, sha="a"*40):
        from chief_time import delivery as d, pipeline_observed
        from test_delivery import FakeGitLab, HOST, PROJECT, IID
        self.store.db.executescript(d.DDL)
        self.store.db.executescript(pipeline_observed.DDL)
        d.register_target(self.store,"todo-a",HOST,PROJECT,IID,["test"])
        gl=FakeGitLab()
        gl.set(sha)
        return gl

    def poll_bridge(self):
        with mock.patch("chief_time.identity.reconcile",return_value=[]),\
             mock.patch("chief_time.group.sync",return_value=0),\
             mock.patch("chief_time.cli.observe_workers"),\
             mock.patch("chief_time.retirement.advance"):
            return call({"op":"poll","root":self.root})[1]

    def test_poll_exposes_delivery_todos_only_in_auto_mode(self):
        self.delivery_todo()
        self.assertEqual(self.poll_bridge()["deliveryTodos"],["todo-a"])
        self.store.set_mode("manual")
        self.assertEqual(self.poll_bridge()["deliveryTodos"],[])

    def test_delivery_reconcile_is_deterministic_and_defers_outside_auto(self):
        from chief_time import delivery as d
        gl=self.delivery_todo()
        req={"op":"delivery_reconcile","root":self.root,"todo":"todo-a"}
        with mock.patch.object(d,"Transport",return_value=gl):
            first=call(req)
        self.assertEqual(first[0],0)
        self.assertEqual(first[1]["ci"]["status"],"passed")
        self.assertEqual(first[1]["forge"]["candidate"],"a"*40)
        with mock.patch.object(d,"Transport",return_value=gl):
            second=call(req)
        self.assertEqual(second[1]["ci"]["status"],"passed")
        n=self.store.row("SELECT count(*) n FROM inbox WHERE kind='pipeline.observed'")["n"]
        self.assertEqual(n,2,"identical readback writes one MR fact and one CI fact")
        self.store.set_mode("manual")
        self.assertEqual(call(req)[1],{"status":"deferred"})

    def test_delivery_reconcile_sees_a_new_head_while_an_old_ask_is_pending(self):
        from chief_time import delivery as d
        gl=self.delivery_todo()
        req={"op":"delivery_reconcile","root":self.root,"todo":"todo-a"}
        with mock.patch.object(d,"Transport",return_value=gl):
            call(req)
            t=self.store.todo("todo-a")
            self.store.ask("todo-a",t["revision"],self.store.profile()["generation"],"merge "+"a"*40+"?","old candidate")
            self.assertFalse(self.store.ready(self.store.todo("todo-a")))
            gl.set("b"*40,status="running")
            reply=call(req)[1]
        self.assertEqual(reply["forge"]["candidate"],"b"*40)
        self.assertEqual(reply["ci"]["candidate"],"b"*40)
        self.assertNotEqual(reply["ci"]["status"],"passed")

    def test_delivery_reconcile_sees_a_new_head_while_an_old_ask_is_pending(self):
        from chief_time import delivery as d
        gl=self.delivery_todo()
        req={"op":"delivery_reconcile","root":self.root,"todo":"todo-a"}
        with mock.patch.object(d,"Transport",return_value=gl):
            call(req)
            t=self.store.todo("todo-a")
            self.store.ask("todo-a",t["revision"],self.store.profile()["generation"],"merge "+"a"*40+"?","old candidate")
            self.assertFalse(self.store.ready(self.store.todo("todo-a")))
            gl.set("b"*40,status="running")
            reply=call(req)[1]
        self.assertEqual(reply["forge"]["candidate"],"b"*40)
        self.assertEqual(reply["ci"]["candidate"],"b"*40)
        self.assertNotEqual(reply["ci"]["status"],"passed")

    def test_delivery_reconcile_unknown_candidate_stays_unconfirmed(self):
        from chief_time import delivery as d
        gl=self.delivery_todo()
        gl.mr=mock.Mock(side_effect=d.TransportError("HTTP 502"))
        req={"op":"delivery_reconcile","root":self.root,"todo":"todo-a"}
        with mock.patch.object(d,"Transport",return_value=gl):
            reply=call(req)
        self.assertEqual(reply[0],0)
        self.assertFalse(reply[1]["forge"]["confirmed"])
        self.assertIn("HTTP 502",reply[1]["forge"]["reason"])
        self.assertEqual(self.store.row("SELECT count(*) n FROM delivery_observations")["n"],1)


class HumanSendTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=str(Path(self.tmp.name)/"chief")
        self.store=Store(self.root)
        self.store.create_todo("todo-a","goal","acceptance",["send"],auto=True)
        self.store.bind("todo-a",{"address":"t1","core":"c","created_ms":1,"pid":1,"foreground_pid":1,"app":"w","session":None})
        (Path(self.root)/"engine.json").write_text(json.dumps({"engine":"superagent"}))
        self.store.engage_superagent()

    def tearDown(self):
        self.store.close();self.tmp.cleanup()

    def poll(self):
        with mock.patch("chief_time.identity.reconcile",return_value=[]),\
             mock.patch("chief_time.group.sync",return_value=0),\
             mock.patch("chief_time.cli.observe_workers"),\
             mock.patch("chief_time.retirement.advance"):
            return call({"op":"poll","root":self.root})[1]

    def queued(self):
        w=self.store.workers()[0]
        return self.store.queue_human_send("todo-a",w["binding"],self.store.todo("todo-a")["revision"],"please inspect")

    def test_a_queued_person_message_is_exposed_in_fifo_and_sent_through_its_action(self):
        aid=self.queued()
        reply=self.poll()
        self.assertEqual(reply["human"],[{"id":aid,"todo":"todo-a","address":"t1","message":"please inspect","revision":self.store.todo("todo-a")["revision"]}])
        with mock.patch.object(superagent_bridge.HC,"send",return_value={"started":True,"turn":2}) as sent:
            self.assertEqual(call({"op":"human_send","root":self.root,"actionId":aid}),
                             (0,{"status":"confirmed","receipt":{"action":aid,"turn":2,"address":"t1"}}))
            self.assertEqual(sent.call_args.args[1],"please inspect\n\n[chief-msg:"+aid+"]")
            self.assertEqual(call({"op":"human_send","root":self.root,"actionId":aid})[1]["status"],"confirmed")
            self.assertEqual(sent.call_count,1)
        self.assertEqual(self.store.row("SELECT state FROM actions WHERE id=?",(aid,))["state"],"confirmed")
        self.assertEqual(self.poll()["human"],[])
        self.assertEqual(call({"op":"human_status","root":self.root,"actionId":aid})[1]["status"],"confirmed")

    def test_a_busy_target_keeps_the_message_queued_for_a_later_effect_retry(self):
        from chief_time import web_api
        aid=self.queued()
        with mock.patch.object(superagent_bridge.HC,"send",side_effect=HCError("busy","not_ready_before_call")):
            reply=call({"op":"human_send","root":self.root,"actionId":aid})[1]
        self.assertEqual(reply,{"status":"deferred"})
        self.assertEqual(web_api.dispatch_list(self.store)[0]["state"],"queued")
        self.assertEqual(next(r for r in web_api.management(self.store) if r["kind"]=="dispatch")["state"],"queued")
        self.assertEqual(self.store.row("SELECT state FROM actions WHERE id=?",(aid,))["state"],"prepared")
        self.assertEqual(call({"op":"human_status","root":self.root,"actionId":aid})[1]["status"],"absent")
        with mock.patch.object(superagent_bridge.HC,"send",return_value={"started":True,"turn":3}):
            self.assertEqual(call({"op":"human_send","root":self.root,"actionId":aid})[1]["status"],"confirmed")

    def test_an_unknown_person_send_is_never_resent(self):
        aid=self.queued()
        with mock.patch.object(superagent_bridge.HC,"send",side_effect=HCError("lost","unconfirmed")):
            self.assertEqual(call({"op":"human_send","root":self.root,"actionId":aid})[0],3)
        self.assertEqual((self.store.row("SELECT state FROM actions WHERE id=?",(aid,))["state"],
                          call({"op":"human_status","root":self.root,"actionId":aid})[1]["status"]),("unknown","unknown"))
        with mock.patch.object(superagent_bridge.HC,"send",return_value={"started":True}) as sent:
            self.assertEqual(call({"op":"human_send","root":self.root,"actionId":aid})[0],3)
            self.assertEqual(sent.call_count,0)
        self.assertEqual(self.store.row("SELECT state FROM actions WHERE id=?",(aid,))["state"],"unknown")

    def test_a_person_effect_resolution_also_closes_the_unknown_action(self):
        aid=self.queued()
        with mock.patch.object(superagent_bridge.HC,"send",side_effect=HCError("lost","unconfirmed")):
            self.assertEqual(call({"op":"human_send","root":self.root,"actionId":aid})[0],3)
        settled=call({"op":"human_settle","root":self.root,"actionId":aid,"outcome":"absent","evidence":"worker transcript has no such input"})
        self.assertEqual(settled,(0,{"action":aid,"state":"absent"}))
        self.assertEqual(self.store.row("SELECT state FROM actions WHERE id=?",(aid,))["state"],"absent")
        self.assertEqual(call({"op":"human_settle","root":self.root,"actionId":aid,"outcome":"absent","evidence":"checked"})[1]["state"],"absent")

    def test_manual_still_delivers_a_person_message_and_stopped_holds_it(self):
        aid=self.queued()
        self.store.set_mode("manual")
        self.assertEqual([m["id"] for m in self.poll()["human"]],[aid])
        self.store.set_mode("stopped")
        self.assertEqual(self.poll()["human"],[])
        with mock.patch.object(superagent_bridge.HC,"send") as send:
            self.assertEqual(call({"op":"human_send","root":self.root,"actionId":aid,"attempts":2,"maxAttempts":2})[1],{"status":"deferred"})
            send.assert_not_called()
        self.assertEqual(self.store.row("SELECT state FROM actions WHERE id=?",(aid,))["state"],"prepared")

    def test_last_unadmitted_attempt_releases_the_fifo_head_without_sending(self):
        head=self.queued()
        following=self.queued()
        self.store.db.execute("UPDATE workers SET route_state='detached' WHERE address='t1'")
        req={"op":"human_send","root":self.root,"actionId":head,"maxAttempts":2}
        with mock.patch.object(superagent_bridge.HC,"send") as send:
            first=call({**req,"attempts":1})[1]
            self.assertTrue(first["retryable"])
            self.assertEqual([m["id"] for m in self.poll()["human"]],[head])
            last=call({**req,"attempts":2})[1]
            self.assertEqual((last["status"],last["retryable"]),("failed",False))
            self.assertEqual(self.store.row("SELECT state FROM actions WHERE id=?",(head,))["state"],"cancelled")
            self.assertEqual([m["id"] for m in self.poll()["human"]],[following])
            send.assert_not_called()
        self.assertEqual([json.loads(r["payload"])["action"] for r in self.store.rows(
            "SELECT payload FROM inbox WHERE kind='human.send_cancelled'")],[head])

    def test_last_unadmitted_attempt_does_not_cancel_an_inflight_send(self):
        aid=self.queued()
        admit=Store.admit_human_send
        def competing_admission(store, action):
            self.assertTrue(admit(self.store,action))
            return admit(store,action)
        with mock.patch.object(Store,"admit_human_send",competing_admission),mock.patch.object(superagent_bridge.HC,"send") as send:
            code,reply=call({"op":"human_send","root":self.root,"actionId":aid,"attempts":2,"maxAttempts":2})
            self.assertEqual((code,reply["kind"]),(3,"human_send_unknown"))
            self.assertEqual(self.store.row("SELECT state FROM actions WHERE id=?",(aid,))["state"],"unknown")
            send.assert_not_called()
        self.assertEqual(self.store.rows("SELECT id FROM inbox WHERE kind='human.send_cancelled'"),[])

    def test_a_busy_worker_keeps_the_fifo_head_even_on_the_last_attempt(self):
        head,following=self.queued(),self.queued()
        req={"op":"human_send","root":self.root,"actionId":head,"attempts":10,"maxAttempts":10}
        with mock.patch.object(superagent_bridge.HC,"send",side_effect=HCError("busy","not_ready_before_call")):
            self.assertEqual(call(req),(0,{"status":"deferred"}))
        self.assertEqual([m["id"] for m in self.poll()["human"]],[head])
        with mock.patch.object(superagent_bridge.HC,"send",return_value={"started":True,"turn":3}) as sent:
            self.assertEqual(call(req)[1]["status"],"confirmed")
            self.assertEqual(call(req)[1]["status"],"confirmed")
            self.assertEqual(sent.call_count,1)
        self.assertEqual([m["id"] for m in self.poll()["human"]],[following])

    def test_manual_keeps_an_inflight_person_send_in_scope_for_claim_expiry(self):
        aid=self.queued()
        self.assertTrue(self.store.admit_human_send(aid))
        self.store.set_mode("manual")
        poll=self.poll()
        self.assertEqual((poll["human"],poll["todos"]),([],["todo-a"]))

    def test_manual_keeps_an_unknown_person_send_on_an_ended_todo_in_scope(self):
        aid=self.queued()
        self.assertTrue(self.store.admit_human_send(aid))
        self.store.set_mode("manual")
        self.store.db.execute("UPDATE todos SET status='cancelled' WHERE id='todo-a'")
        self.assertEqual(self.poll()["todos"],["todo-a"])
        self.store.set_mode("auto")
        poll=self.poll()
        self.assertEqual((poll["todos"],poll["settling"]),([],["todo-a"]))

    def test_manual_keeps_a_reply_confirmed_person_send_in_scope_so_its_effect_settles(self):
        aid=self.queued()
        self.assertTrue(self.store.admit_human_send(aid))
        self.store.set_mode("manual")
        self.store.db.execute("UPDATE actions SET state='confirmed',receipt=? WHERE id=?",
                              (json.dumps({"native_reply":"r1","source":"codex","transport_uncertain":True}),aid))
        self.assertEqual(self.poll()["todos"],["todo-a"])
        self.store.db.execute("UPDATE todos SET status='cancelled' WHERE id='todo-a'")
        self.assertEqual(self.poll()["todos"],[])
        self.store.db.execute("UPDATE todos SET status='pending' WHERE id='todo-a'")
        self.store.db.execute("UPDATE actions SET receipt=? WHERE id=?",(json.dumps({"sent":True}),aid))
        self.assertEqual(self.poll()["todos"],[])

    def test_manual_poll_ingests_native_controls_on_a_manual_todo_in_order(self):
        self.queued()
        self.store.set_mode("manual")
        ids=[self.store.queue_native_decision("todo-a","t1",card(),choice)["queued"] for choice in ("allow_once","revoke")]
        self.assertEqual([e["id"] for e in self.poll()["events"]],ids)

    def test_manual_mode_pauses_todos_and_still_admits_effect_resolution(self):
        self.store.set_mode("manual")
        self.assertEqual(self.poll()["todos"],[])
        self.assertEqual(self.poll()["human"],[])
        request={"op":"authorize","root":self.root,"kind":"hoopoe.send","todo":"todo-a","target":"t1","input":route(self.root)}
        self.assertEqual(call(request)[1]["decision"],"defer")
        queued=self.store.queue_effect_resolution("todo-a","hoopoe:op-1","absent","worker transcript has no such input")
        events=[e for e in self.poll()["events"] if e["kind"]=="effect.resolve"]
        self.assertEqual([(e["id"],e["payload"]) for e in events],
                         [(queued["queued"],{"operationId":"hoopoe:op-1","outcome":"absent","evidence":"worker transcript has no such input"})])
        self.store.set_mode("auto")
        self.assertEqual(self.poll()["todos"],["todo-a"])
        self.assertEqual(call(request)[1]["decision"],"allow")

    def test_a_pause_after_admission_defers_every_executor_before_any_call(self):
        self.store.set_mode("manual")
        native={"op":"native_decide","root":self.root,"worker":"t1","binding":"B1","request":"r1","decision":"allow_once"}
        check={"op":"check","root":self.root,"todo":"todo-a","target":"t1","argv":["git","status"]}
        with mock.patch.object(superagent_bridge.HC,"send") as sent,\
             mock.patch.object(superagent_bridge.HC,"herdr_respond") as responded,\
             mock.patch.object(check_jobs,"criterion") as ran:
            self.assertEqual(call({"op":"send","root":self.root,"todo":"todo-a","target":"t1","operationId":"op-paused",
                                   "revision":self.store.todo("todo-a")["revision"],"text":"go",**route(self.root)})[1],{"status":"deferred"})
            self.assertEqual(call(check)[1],{"status":"deferred"})
            self.assertEqual(call(native)[1],{"state":"deferred"})
            rev=self.store.todo("todo-a")["revision"]
            self.assertEqual(call({"op":"update","root":self.root,"todo":"todo-a","revision":rev,"next_action":"paused write"})[1],{"status":"deferred"})
            self.assertEqual(call({"op":"ask","root":self.root,"todo":"todo-a","revision":rev,"operationId":"ask-paused",
                                   "question":"which?","basis":"two paths"})[1],{"status":"deferred"})
            self.assertEqual(self.store.todo("todo-a")["revision"],rev)
            sent.assert_not_called();responded.assert_not_called();ran.assert_not_called()
        self.assertIsNone(self.store.row("SELECT id FROM actions WHERE id=?",(superagent_bridge.action_id("op-paused"),)))

    def test_effect_resolution_requires_a_person_evidence_and_an_unknown_effect_id(self):
        from chief_time.store import Conflict
        with self.assertRaisesRegex(Conflict,"concrete evidence"):
            self.store.queue_effect_resolution("todo-a","hoopoe:op-1","absent","")
        with self.assertRaisesRegex(Conflict,"confirmed or absent"):
            self.store.queue_effect_resolution("todo-a","hoopoe:op-1","unknown","checked")
        with self.assertRaisesRegex(Conflict,"operation id"):
            self.store.queue_effect_resolution("todo-a","","absent","checked")
        queued=self.store.queue_effect_resolution("todo-a","hoopoe:op-1","confirmed","worker screen shows the instruction")
        self.assertEqual(self.store.row("SELECT kind FROM inbox WHERE id=?",(queued["queued"],))["kind"],"effect.resolve")

    def test_effect_resolution_is_visible_after_the_todo_ends(self):
        accept(self.store,"todo-a")
        queued=self.store.queue_effect_resolution("todo-a","hoopoe:op-1","absent","worker transcript has no such input")
        self.assertIn(queued["queued"],[e["id"] for e in self.store.pending_events()])
        self.assertEqual(self.store.row("SELECT settled FROM inbox WHERE id=?",(queued["queued"],))["settled"],0)

    def test_only_a_person_queues_effect_resolution_through_the_cli(self):
        from chief_time import cli
        argv=["chief-time","--root",self.root,"resolve-effect","--todo","todo-a","--operation","hoopoe:op-1",
              "--outcome","absent","--evidence","worker transcript has no such input"]
        with mock.patch.dict("os.environ",{},clear=False),mock.patch.object(sys,"argv",argv),\
             mock.patch("sys.stdout",io.StringIO()) as out,mock.patch("sys.stderr",io.StringIO()):
            os.environ.pop("HC_TERMINAL_ID",None)
            self.assertEqual(cli.main(),0)
        queued=json.loads(out.getvalue())["queued"]
        row=self.store.row("SELECT kind,payload,settled FROM inbox WHERE id=?",(queued,))
        self.assertEqual((row["kind"],row["settled"]),("effect.resolve",0))
        self.assertEqual(json.loads(row["payload"]),{"operationId":"hoopoe:op-1","outcome":"absent",
                                                     "evidence":"worker transcript has no such input"})


class SuperAgentEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)/"chief"
        self.store=Store(self.root)
        self.store.create_todo("todo-a","goal","acceptance",["send"],auto=True)

    def tearDown(self):
        self.store.close();self.tmp.cleanup()

    def engage(self):
        (self.root/"engine.json").write_text(json.dumps({"engine":"superagent"}))
        return self.store.engage_superagent()

    def test_ack_hands_pending_rows_to_superagent_once(self):
        self.assertEqual(call({"op":"ack","root":str(self.root),"ids":[]})[0],2)
        self.assertEqual(self.engage()["mode"],"auto")
        pending=[e["id"] for e in self.store.pending_events()]
        self.assertEqual(pending,["todo:todo-a:1"])
        self.assertEqual(call({"op":"ack","root":str(self.root),"ids":pending}),(0,{"acked":1}))
        self.assertEqual(self.store.pending_events(),[])
        self.assertEqual(self.store.row("SELECT disposition FROM inbox WHERE id=?",(pending[0],))["disposition"],"superagent")

    def test_switch_archives_the_native_binding_and_fences_its_generation(self):
        self.store.activate({"address":"t0","app":"codex","session":None},auto=False)
        old=self.store.profile()["generation"]
        p=self.engage()
        self.assertEqual((p["binding"],p["generation"]),(None,old+1))
        self.assertEqual(self.store.row("SELECT reason FROM binding_history")["reason"],"superagent engine")
        self.store.check_generation(old+1)
        from chief_time.store import Conflict
        with self.assertRaises(Conflict):
            self.store.check_generation(old)

    def test_native_chief_commands_are_fenced_on_a_superagent_profile(self):
        from chief_time import cli
        from chief_time.store import Conflict
        self.engage()
        with self.assertRaisesRegex(Conflict,"SuperAgent host"):
            cli.actor(self.store,None,0)

    def unknown_native_action(self):
        self.store.db.execute("INSERT INTO actions(id,generation,todo_id,revision,kind,target,intent,state,created,updated,sender)"
                              " VALUES('a1',0,'todo-a',1,'send','t1','{}','unknown',0,0,'chief')")

    def switch(self):
        from chief_time import deployment
        with mock.patch.object(deployment,"start_driver",return_value={"state":"launched"}):
            return deployment.start_superagent(self.store,None)

    def test_refused_switch_keeps_the_native_owner(self):
        from chief_time import deployment
        from chief_time.store import Conflict
        self.unknown_native_action()
        with self.assertRaisesRegex(Conflict,"unknown native actions"):
            self.switch()
        self.assertEqual(deployment.engine(self.root),"native")
        deployment.native_only(self.store)
        self.assertEqual(self.store.profile()["mode"],"stopped")

    def test_switch_that_crashed_before_the_store_commit_converges(self):
        from chief_time import deployment
        from chief_time.store import Conflict
        (self.root/"engine.json").write_text(json.dumps({"engine":"superagent"}))
        self.unknown_native_action()
        with self.assertRaises(Conflict):
            self.switch()
        self.assertEqual(deployment.engine(self.root),"native")
        self.store.db.execute("UPDATE actions SET state='confirmed'")
        self.assertEqual(self.switch()["engine"],"superagent")
        self.assertEqual((deployment.engine(self.root),self.store.profile()["mode"]),("superagent","auto"))

    def test_refused_rerun_keeps_an_owning_superagent_engine(self):
        from chief_time import deployment
        from chief_time.store import Conflict
        self.switch()
        (self.root/"superagent").mkdir();(self.root/"superagent"/"superagent.db").write_bytes(b"")
        self.store.db.execute("UPDATE chief SET transfer_id='export-1' WHERE slot=1")
        with self.assertRaises(Conflict):
            self.switch()
        self.assertEqual(deployment.engine(self.root),"superagent")

    def test_stopped_superagent_profile_resumes_with_a_queued_person_message(self):
        from chief_time import deployment
        self.store.bind("todo-a",{"address":"t1","core":"c","created_ms":1,"pid":1,"foreground_pid":1,"app":"w","session":None})
        self.switch()
        (self.root/"superagent").mkdir();(self.root/"superagent"/"superagent.db").write_bytes(b"")
        self.store.set_mode("stopped")
        w=self.store.workers()[0]
        aid=self.store.queue_human_send("todo-a",w["binding"],self.store.todo("todo-a")["revision"],"queued while stopped")
        self.assertEqual(self.store.row("SELECT state FROM actions WHERE id=?",(aid,))["state"],"prepared")
        with mock.patch.object(deployment,"start_driver",return_value={"state":"launched"}):
            result=deployment.start_superagent(self.store,None)
        self.assertEqual((result["engine"],self.store.profile()["mode"]),("superagent","auto"))
        self.assertEqual(self.store.row("SELECT state FROM actions WHERE id=?",(aid,))["state"],"prepared")
        self.store.set_mode("stopped")
        with self.store.tx():
            self.store.db.execute("UPDATE actions SET state='unknown' WHERE id=?",(aid,))
        with mock.patch.object(deployment,"start_driver",return_value={"state":"launched"}):
            result=deployment.start_superagent(self.store,None)
        self.assertEqual((result["engine"],self.store.profile()["mode"]),("superagent","auto"))
        self.assertEqual(self.store.row("SELECT state FROM actions WHERE id=?",(aid,))["state"],"unknown")
        self.store.set_mode("stopped")
        with self.store.tx():
            self.store.db.execute("UPDATE actions SET sender='chief' WHERE id=?",(aid,))
        with mock.patch.object(deployment,"start_driver",return_value={"state":"launched"}):
            result=deployment.start_superagent(self.store,None)
        self.assertEqual((result["engine"],self.store.profile()["mode"]),("superagent","auto"))

    def test_invalid_engine_config_fences_instead_of_falling_back_to_native(self):
        from chief_time import deployment
        from chief_time.store import Conflict
        for body in ("{","{\"engine\":\"other\"}","[]"):
            (self.root/"engine.json").write_text(body)
            with self.assertRaises(Conflict):
                deployment.native_only(self.store)


COMPONENT=Path(__file__).resolve().parents[2]/"superagent"/"environment"/"agent_environment.py"


def card(request="r1",command="touch /tmp/sa-p2-x/ok",call_id="toolu_1",**prompt):
    return {"state":"ready","request_id":request,"binding":"B1",
            "prompt":{"kind":"approval","tool":"Bash","command":command,"native_call_id":call_id,"actions":["allow_once","deny"],**prompt}}


def receipt(submission="hc_returned",outcome="ran",request="r1",action="approval"):
    return {"request_id":request,"action":action,"submission":submission,"native_outcome":outcome,
            "atomic_session_check":False,"native_delivery":"unconfirmed"},None


def question(request="q1",call_id="toolu_q",text="Pick a color",multi=False):
    return {"state":"ready","request_id":request,"binding":"B1",
            "prompt":{"kind":"question","agent":"claude","native_call_id":call_id,"supports_other":True,"current":0,"stage":"question",
                      "questions":[{"id":"q0","header":"Color","text":text,"options":[{"label":"Red"},{"label":"Blue"}],"multi_select":multi}]}}


def answered(match=True,request="q1",action="question"):
    return {"request_id":request,"action":action,"submission":"hc_returned","native_outcome":"ran",
            "native_result":"confirmed" if match else "unknown","native_answer_match":match,"atomic_session_check":False},None


class PermissionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=str(Path(self.tmp.name)/"chief")
        self.store=Store(self.root)
        for todo,address in (("todo-a","t1"),("todo-b","t2")):
            self.store.create_todo(todo,"goal","acceptance",["send","permission"],auto=True)
            self.store.bind(todo,{"address":address,"core":"c","created_ms":1,"pid":1,"foreground_pid":1,"app":"w","session":None})
        (Path(self.root)/"engine.json").write_text(json.dumps({"engine":"superagent"}))
        self.store.engage_superagent()
        self.card=card()
        self.history=[]
        reads={"card":lambda: self.card,"history":lambda: {"events":self.history}}
        self.read=mock.patch.object(superagent_bridge.HC,"herdr_read",side_effect=lambda op,*a: reads[op]())
        self.read.start()

    def tearDown(self):
        self.read.stop();self.store.close();self.tmp.cleanup()

    def native(self,todo="todo-a",target="t1"):
        return call({"op":"native_request","root":self.root,"todo":todo,"target":target})

    def authorize(self,request,todo="todo-a",target="t1"):
        return call({"op":"authorize","root":self.root,"kind":"hoopoe.native","todo":todo,"target":target,"request":request})

    def test_a_held_decision_waits_only_while_its_prompt_is_still_live(self):
        decided=self.native()[1]
        w=self.store.workers()[0]
        self.store.queue_human_send("todo-a",w["binding"],self.store.todo("todo-a")["revision"],"please inspect")
        self.assertEqual(self.store.todo("todo-a")["mode"],"manual")
        self.assertEqual(self.authorize(decided)[1]["decision"],"defer")
        with mock.patch.object(superagent_bridge.HC,"herdr_read",side_effect=HCError("down","hc_unavailable")):
            self.assertEqual(self.authorize(decided)[1]["decision"],"defer")
        self.card=card(request="r2")
        self.assertEqual(self.authorize(decided)[1]["decision"],"deny")
        self.card=card()
        self.store.change_todo("todo-a",self.store.todo("todo-a")["revision"],status="cancelled")
        self.assertEqual(self.authorize(decided)[1]["decision"],"deny")

    def test_an_ended_todo_with_a_person_native_decision_stays_in_the_effect_scopes(self):
        self.store.queue_native_decision("todo-a","t1",card(),"allow_once")
        self.store.change_todo("todo-a",self.store.todo("todo-a")["revision"],status="cancelled")
        with mock.patch("chief_time.identity.reconcile",return_value=[]),mock.patch("chief_time.group.sync",return_value=0),\
             mock.patch("chief_time.cli.observe_workers"),mock.patch("chief_time.retirement.advance"):
            reply=call({"op":"poll","root":self.root})[1]
        self.assertEqual((reply["todos"],reply["settling"]),(["todo-b"],["todo-a"]))

    def test_the_native_request_is_the_live_prompt_of_a_worker_bound_to_this_todo(self):
        self.assertEqual(self.native(),(0,{"worker":"t1","binding":"B1","request":"r1","call":"toolu_1","tool":"Bash",
                                           "command":"touch /tmp/sa-p2-x/ok"}))
        self.card=question()
        self.assertEqual(self.native(),(0,{"worker":"t1","binding":"B1","request":"q1","call":"toolu_q","tool":"question",
                                           "command":'[{"id":"q0","header":"Color","text":"Pick a color","options":["Red","Blue"],'
                                                     '"multiSelect":false,"allowOther":true}]'}))
        for wrong,error in (({**card(),"state":"none"},"only a ready prompt bound to one native call"),(card(call_id=None),"only a ready prompt"),
                            (question(call_id=None),"only a ready prompt"),(card(tool="Write"),"only a Bash or exec approval, or a question"),
                            (card(kind="other"),"only a Bash or exec approval, or a question")):
            self.card=wrong
            self.assertIn(error,self.native()[1]["message"])
        self.card=card()
        self.assertEqual(self.native(target="t2")[1]["message"],"worker is not bound to this todo")
        self.store.change_todo("todo-a",self.store.todo("todo-a")["revision"],authority=["send"])
        self.assertEqual(self.native(),(2,{"error":"Rejected","message":"Todo does not grant native permission decisions"}))

    def test_delivery_rechecks_the_live_request_the_binding_and_the_todo_authority(self):
        decided=self.native()[1]
        self.assertEqual(self.authorize(decided)[1]["decision"],"allow")
        for changed in (card(request="r2"),card(command="touch /tmp/other"),card(call_id="toolu_2")):
            self.card=changed
            self.assertEqual(self.authorize(decided),(0,{"decision":"deny","reason":"the pending native request is not the one the person decided"}))
        self.card={"state":"none"}
        self.assertEqual(self.authorize(decided)[0],2)
        self.card=card()
        self.assertEqual(self.authorize(decided,todo="todo-b")[0],2)
        self.store.change_todo("todo-a",self.store.todo("todo-a")["revision"],authority=["send","permission"])
        self.card=question()
        asked=self.native()[1]
        self.assertEqual(self.authorize(asked)[1]["decision"],"allow")
        for changed in (question(request="q2"),question(text="Pick a size"),question(multi=True),question(call_id="toolu_q2")):
            self.card=changed
            self.assertEqual(self.authorize(asked)[1]["decision"],"deny","a changed question never receives the old answer")
        self.store.change_todo("todo-a",self.store.todo("todo-a")["revision"],authority=["send"])
        self.assertEqual(self.authorize(decided)[0],2)

    def test_native_admission_waits_for_its_todos_unacknowledged_person_controls(self):
        decided=self.native()[1]
        row=self.store.queue_native_decision("todo-a","t1",self.card,"revoke")
        self.assertEqual(self.authorize(decided)[1]["decision"],"defer")
        other=self.native("todo-b","t2")[1]
        self.assertEqual(self.authorize(other,"todo-b","t2")[1]["decision"],"allow")
        self.store.hand_to_superagent([row["queued"]])
        self.assertEqual(self.authorize(decided)[1]["decision"],"allow")

    def test_native_pause_before_receiver_admission_never_calls_respond(self):
        decide={"op":"native_decide","root":self.root,"worker":"t1","binding":"B1","request":"r1","decision":"allow_once"}
        receiver=mock.Mock()
        receiver.herdr_respond.return_value=receipt()
        def lookup():
            self.store.set_mode("manual")
            return receiver
        with mock.patch.object(superagent_bridge,"HC",side_effect=lookup):
            self.assertEqual(call(decide),(0,{"state":"deferred"}))
        receiver.herdr_respond.assert_not_called()

    def test_the_native_port_maps_herdr_receipts_and_proves_nothing_it_did_not_read(self):
        decide={"op":"native_decide","root":self.root,"worker":"t1","binding":"B1","request":"r1","decision":"allow_once"}
        with mock.patch.object(superagent_bridge.HC,"herdr_respond",return_value=receipt()) as approve:
            self.assertEqual(call(decide)[1],{"state":"returned","request":"r1","outcome":"ran","answerMatch":None,"detail":receipt()[0]})
        self.assertEqual(approve.call_args.args,("t1","B1","r1","allow_once",None))
        answer={"op":"native_decide","root":self.root,"worker":"t1","binding":"B1","request":"q1",
                "answers":[{"questionId":"q0","picks":[1]},{"questionId":"q1","picks":[],"other":"teal"}]}
        with mock.patch.object(superagent_bridge.HC,"herdr_respond",return_value=answered()) as respond:
            self.assertEqual(call(answer)[1],{"state":"returned","request":"q1","outcome":None,"answerMatch":True,"detail":answered()[0]})
        self.assertEqual(respond.call_args.args,("t1","B1","q1",None,
                                                 '[{"question_id": "q0", "picks": [1]}, {"question_id": "q1", "picks": [], "other": "teal"}]'))
        for unmatched in (answered(False),answered(None),answered(action="approval"),
                          ({**answered()[0],"submission":"unconfirmed"},None)):
            with mock.patch.object(superagent_bridge.HC,"herdr_respond",return_value=unmatched):
                self.assertIsNot(call(answer)[1]["answerMatch"],True)
        for unproven in (receipt("unconfirmed",None),receipt("already_claimed","ran"),receipt(action="question"),
                         ({"request_id":"r1","action":"approval","submission":"hc_returned"},None)):
            with mock.patch.object(superagent_bridge.HC,"herdr_respond",return_value=unproven):
                self.assertIsNone(call(decide)[1]["outcome"])
        with mock.patch.object(superagent_bridge.HC,"herdr_respond",return_value=(None,"changed")):
            self.assertEqual(call(decide),(0,{"state":"refused","reason":"changed"}))
        with mock.patch.object(superagent_bridge.HC,"herdr_respond",side_effect=HCError("lost","unconfirmed")):
            self.assertEqual(call(decide)[0],3)

    def test_readback_requires_exact_bound_worker_request_and_action_and_never_responds(self):
        req={"op":"native_receipt","root":self.root,"todo":"todo-a","worker":"t1","binding":"B1","request":"q1","tool":"question"}
        native={"binding":"B1","request_id":"q1","action":"question","native_result":"confirmed",
                "native_outcome":"ran","native_answer_match":True}
        with mock.patch.object(superagent_bridge.HC,"herdr_read",return_value={"receipt":native}) as read, \
             mock.patch.object(superagent_bridge.HC,"herdr_respond") as respond:
            self.assertEqual(call(req),(0,{"receipt":{"request":"q1","outcome":"ran","answerMatch":True}}))
            read.assert_called_once_with("interaction-receipt","t1","--binding=B1","--request=q1")
            respond.assert_not_called()
            self.assertEqual(call({**req,"binding":"B2"}),(0,{"receipt":None}))
            self.assertEqual(call({**req,"request":"q2"}),(0,{"receipt":None}))
            self.assertEqual(call({**req,"tool":"Bash"}),(0,{"receipt":None}))
            self.assertIn("worker is not bound",call({**req,"todo":"todo-b"})[1]["message"])
            self.assertEqual(read.call_count,4,"foreign Todo never reaches Herdr")
        uncertain={**native,"native_result":"unknown","native_outcome":"aborted"}
        with mock.patch.object(superagent_bridge.HC,"herdr_read",return_value={"receipt":uncertain}):
            self.assertEqual(call(req),(0,{"receipt":{"request":"q1","outcome":None,"answerMatch":False}}))

    def test_a_person_decision_or_answer_is_queued_for_superagent_and_never_stored_as_a_grant(self):
        queued=self.store.queue_native_decision("todo-a","t1",self.card,"allow_once")
        row=self.store.row("SELECT todo_id,kind,payload,settled FROM inbox WHERE id=?",(queued["queued"],))
        self.assertEqual((row["todo_id"],row["kind"],row["settled"]),("todo-a","native.decision",0))
        self.assertEqual(json.loads(row["payload"]),{"decision":"allow_once","request":self.native()[1]})
        self.assertIn(queued["queued"],[e["id"] for e in self.store.pending_events()])
        self.assertIsNone(self.store.row("SELECT name FROM sqlite_master WHERE name='permission_grants'"),"no Hoopoe grant table remains")
        self.assertEqual(self.store.queue_native_decision("todo-a","t1",self.card,"revoke")["decision"],"revoke")
        self.card=question()
        queued=self.store.queue_native_decision("todo-a","t1",self.card,"answer",[{"question_id":"q0","picks":[1]},{"question_id":"q1","picks":[],"other":"teal"}])
        self.assertEqual(json.loads(self.store.row("SELECT payload FROM inbox WHERE id=?",(queued["queued"],))["payload"]),
                         {"decision":"answer","request":self.native()[1],
                          "answers":[{"questionId":"q0","picks":[1]},{"questionId":"q1","picks":[],"other":"teal"}]})
        for args,error in ((("todo-a","t1",card(),"allow_always"),"allow_once, deny or answer, or revoked"),
                           (("todo-a","t2",card(),"deny"),"worker is not bound to this todo"),
                           (("todo-a","t1",question(),"deny"),"a question takes answers"),
                           (("todo-a","t1",card(),"answer",[]),"a question takes answers"),
                           (("todo-a","t1",question(),"answer"),"answers go with the decision answer"),
                           (("todo-a","t1",card(),"deny",[]),"answers go with the decision answer"),
                           (("todo-a","t1",question(),"answer",{"q0":[1]}),"answers are a JSON list"),
                           (("todo-a","t1",question(),"answer",[{"question_id":"q0","picks":[1],"note":"x"}]),"answers are a JSON list")):
            with self.assertRaisesRegex(Exception,error):
                self.store.queue_native_decision(*args)
        self.card=card()
        (Path(self.root)/"engine.json").write_text(json.dumps({"engine":"native"}))
        with self.assertRaisesRegex(Exception,"not on the SuperAgent engine"):
            self.store.queue_native_decision("todo-a","t1",self.card,"allow_once")

    def test_only_a_person_at_a_separate_terminal_decides_through_the_cli(self):
        from chief_time import cli
        from chief_time import group as group_chat
        base=["chief-time","--root",self.root,"grant-permission","--todo","todo-a","--worker","t1","--decision","allow_once"]
        def run(argv,members=()):
            with mock.patch.object(group_chat,"members",return_value=list(members)),mock.patch.dict("os.environ",{"HC_TERMINAL_ID":"t1"}),\
                 mock.patch.object(cli.HC,"herdr_read",side_effect=lambda op,*a: self.card),mock.patch.object(sys,"argv",argv),\
                 mock.patch("sys.stdout",io.StringIO()) as out,mock.patch("sys.stderr",io.StringIO()):
                return cli.main(),out.getvalue()
        self.assertEqual(run(base,[{"address":"t1"}])[0],2)
        self.assertEqual(self.store.rows("SELECT id FROM inbox WHERE kind='native.decision'"),[])
        code,out=run(base)
        self.assertEqual((code,json.loads(out)["request"]["request"]),(0,"r1"))
        self.assertEqual(run([*base[:-1],"deny","--answers","[]"])[0],2)
        self.assertEqual(run(["chief-time","--root",self.root,"revoke-permission","--todo","todo-a","--worker","t1"])[0],0)
        with self.assertRaises(SystemExit):
            run(["chief-time","--root",self.root,"revoke-permission"])
        self.card=question()
        self.assertEqual(run([*base[:-1],"answer","--answers",'[{"question_id":"q0","picks":[0]}]'])[0],0)
        decisions=[json.loads(r["payload"])["decision"] for r in self.store.rows("SELECT payload FROM inbox WHERE kind='native.decision' ORDER BY created")]
        self.assertEqual(decisions,["allow_once","revoke","answer"])

    def test_the_brief_recalls_scoped_learning_that_grants_nothing(self):
        self.store.note("pref-1","preference","global","Prefer small diffs","user correction")
        self.store.note("lesson-a","lesson","todo-a","Run unittest before review","verified run")
        self.store.note("lesson-b","lesson","todo-b","Other Todo only","verified run")
        with mock.patch.object(superagent_bridge,"cwd_of",side_effect=HCError("offline")):
            reply=call({"op":"brief","root":self.root,"todo":"todo-a"})[1]
        learning=reply["inspect"]["learning"]
        self.assertEqual((sorted(n["id"] for n in learning["notes"]),learning["authority"],"permissions" in reply),
                         (["lesson-a","pref-1"],"none",False))

class HerdrApproveTests(unittest.TestCase):
    def approve(self,stdout,exit_code=0,address="t1"):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp)/"out").write_text(stdout)
            tool=Path(tmp)/"herdr-tools"
            tool.write_text("#!/bin/sh\ncat %s/out\nexit %d\n" % (tmp,exit_code))
            tool.chmod(0o755)
            with mock.patch.dict("os.environ",{"CHIEF_HERDR_TOOLS":str(tool)}):
                return superagent_bridge.HC("hc").herdr_respond(address,"B1","r1","allow_once")

    def test_only_a_local_structured_refusal_sent_no_key(self):
        ok=json.dumps({"protocol":1,"ok":True,"result":{"submission":"hc_returned"}})
        self.assertEqual(self.approve(ok),({"submission":"hc_returned"},None))
        refused=json.dumps({"protocol":1,"ok":False,"error":{"code":"changed","message":"request changed"}})
        self.assertEqual(self.approve(refused,1),(None,"changed"))
        self.assertEqual(self.approve(refused.replace("changed","ambiguous"),1),(None,"ambiguous"))
        unconfirmed=json.dumps({"protocol":1,"ok":False,"error":{"code":"unconfirmed","message":"hc keys failed"}})
        crashed=json.dumps({"protocol":1,"ok":False,"error":{"code":"unavailable","message":"TypeError after a key"}})
        for stdout,code,address in ((unconfirmed,1,"t1"),(crashed,1,"t1"),(refused,1,"mac/t1"),(refused,0,"t1"),("not json",1,"t1"),
                                    (json.dumps({"protocol":2,"ok":True,"result":{}}),0,"t1")):
            with self.assertRaises(HCError) as e:
                self.approve(stdout,code,address)
            self.assertEqual(e.exception.kind,"unconfirmed")

    def test_an_answer_goes_through_herdr_tools_answer_with_the_granted_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            tool=Path(tmp)/"herdr-tools"
            tool.write_text('#!/bin/sh\nprintf "%%s\\n" "$@" > %s/args\necho \'{"protocol":1,"ok":true,"result":{}}\'\n' % tmp)
            tool.chmod(0o755)
            with mock.patch.dict("os.environ",{"CHIEF_HERDR_TOOLS":str(tool)}):
                superagent_bridge.HC("hc").herdr_respond("t1","B1","q1",None,'[{"question_id":"q0","picks":[1]}]')
            self.assertEqual((Path(tmp)/"args").read_text().splitlines(),
                             ["answer","t1","--binding=B1","--request=q1",'--answers=[{"question_id":"q0","picks":[1]}]'])


class EnvironmentRepairTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        base=Path(os.path.realpath(self.tmp.name))
        self.root=str(base/"chief")
        self.store=Store(self.root)
        self.store.create_todo("todo-a","goal","acceptance",["send","environment"],auto=True)
        self.store.create_todo("todo-b","goal","acceptance",["send","environment"],auto=True)
        (Path(self.root)/"engine.json").write_text(json.dumps({"engine":"superagent"}))
        self.store.engage_superagent()
        self.source=base/"component"
        self.source.mkdir()
        for name in ("agent_environment.py","rm-root-guard.py"):
            (self.source/name).write_bytes((COMPONENT.parent/name).read_bytes())
        self.env=mock.patch.dict("os.environ",{"CHIEF_SUPERAGENT_ENVIRONMENT":str(self.source/"agent_environment.py")})
        self.env.start()
        self.home,self.claude=str(base/"home"),str(base/"claude")
        self.run_component("install","--home",self.home,"--claude-dir",self.claude)
        self.drift(managed=True)
        self.grant=self.grant_for()

    def tearDown(self):
        self.env.stop();self.store.close();self.tmp.cleanup()

    def run_component(self,*args):
        with superagent_bridge.environment_snapshot() as (script,fingerprint):
            code,reply=superagent_bridge.environment(script,*args)
        return code,reply,fingerprint

    def grant_for(self,todo="todo-a",**change):
        _,doctor,fingerprint=self.run_component("doctor","--home",self.home,"--claude-dir",self.claude)
        args={"todo_id":todo,"host":platform.node(),"runtime":"claude-code","home":self.home,"claude_dir":self.claude,
              "operation":"install","version":doctor["version"],"fingerprint":fingerprint,**change}
        return self.store.grant_environment(**args)["id"]

    def upgrade_source(self,marker=None):
        cli=self.source/"agent_environment.py"
        body=cli.read_text().replace('VERSION = "','VERSION = "9.')
        if marker:
            body=body.replace("def main():","def main():\n    open(%r,'w').close()" % marker)
        cli.write_text(body)

    def drift(self,managed):
        hook=Path(self.claude)/"hooks"/"rm-root-guard.py"
        old=b"# an earlier managed guard\n"
        hook.write_bytes(old)
        manifest=Path(self.home)/".local/share/superagent/environment/manifest.json"
        data=json.loads(manifest.read_text())
        data["files"]["rm-root-guard.py"]=hashlib.sha256(old if managed else b"something else").hexdigest()
        manifest.write_text(json.dumps(data))

    def healthy(self):
        return self.run_component("doctor","--home",self.home,"--claude-dir",self.claude)[1]["ok"]

    def repair(self,operation="op-r1",target=None,todo="todo-a"):
        return call({"op":"repair","root":self.root,"todo":todo,"target":target or self.grant,"operationId":operation,
                     "revision":self.store.todo(todo)["revision"]})

    def status(self,operation="op-r1"):
        return call({"op":"repair_status","root":self.root,"operationId":operation})[1]["status"]

    def state(self,operation="op-r1"):
        return self.store.row("SELECT state FROM actions WHERE id=?",(superagent_bridge.action_id(operation),))["state"]

    def in_flight(self,operation="op-r1"):
        aid=superagent_bridge.action_id(operation);generation=self.store.profile()["generation"]
        g=self.store.row("SELECT * FROM environment_grants WHERE id=?",(self.grant,))
        target={"grant":g["id"],**{k:g[k] for k in ("host","runtime","home","claude_dir","operation")}}
        self.store.prepare_action(generation,"todo-a",self.store.todo("todo-a")["revision"],aid,"environment",target,{"operation":operation})
        _,doctor,fingerprint=self.run_component("doctor","--home",self.home,"--claude-dir",self.claude)
        self.store.begin_action(aid,generation,superagent_bridge.evidence(g,doctor,fingerprint,operation))

    def test_a_granted_repair_fixes_managed_drift_and_its_status_confirms(self):
        self.assertFalse(self.healthy())
        code,reply=self.repair()
        self.assertEqual((code,reply["status"],reply["receipt"]["before"]["ok"],reply["receipt"]["after"]["ok"]),(0,"confirmed",False,True))
        self.assertTrue(self.healthy())
        self.assertEqual(self.status(),"confirmed")
        with mock.patch.object(superagent_bridge,"environment",side_effect=AssertionError("no second install")):
            self.assertEqual(self.repair()[1]["status"],"confirmed")

    def test_a_pause_defers_a_repair_before_any_install(self):
        self.store.set_mode("manual")
        with mock.patch.object(superagent_bridge,"environment",side_effect=AssertionError("no component call")):
            self.assertEqual(self.repair()[1],{"status":"deferred"})
        real=superagent_bridge.environment
        installs=[]
        def no_install(script,op,*args,**kw):
            installs.append(op)
            return real(script,op,*args,**kw)
        with mock.patch.object(superagent_bridge,"paused",side_effect=[False,True]),\
             mock.patch.object(superagent_bridge,"environment",side_effect=no_install):
            self.assertEqual(self.repair()[1],{"status":"deferred"})
        self.assertEqual(installs,["doctor"])
        self.assertIsNone(self.store.row("SELECT state FROM actions WHERE id=?",(superagent_bridge.action_id("op-r1"),)))
        self.assertFalse(self.healthy())

    def test_no_repair_runs_outside_the_grant(self):
        request={"op":"authorize","root":self.root,"kind":"hoopoe.environment","todo":"todo-a","target":self.grant}
        self.assertEqual(call(request)[1]["decision"],"allow")
        self.assertEqual(call({**request,"todo":"todo-b"})[1]["decision"],"deny")
        self.assertEqual(self.repair("op-b",todo="todo-b")[1]["error"],"environment repair is outside an active user grant")
        self.store.revoke_environment(self.grant)
        self.assertEqual(call(request)[1]["decision"],"deny")
        self.assertEqual(self.repair()[1]["error"],"environment repair is outside an active user grant")
        for n,change in enumerate(({"version":"0.0.9"},{"fingerprint":"0"*64},{"host":"another-host"})):
            self.assertEqual(self.repair("op-e%d"%n,self.grant_for(**change))[1]["error"],"current environment evidence differs from the grant")
        current=self.grant_for()
        self.store.change_todo("todo-a",self.store.todo("todo-a")["revision"],authority=["send"])
        self.assertEqual(call({**request,"target":current})[1]["decision"],"deny")
        self.assertEqual(self.repair("op-r3",current)[1]["error"],"action not authorized for todo")
        self.assertFalse(self.healthy())
        with self.assertRaisesRegex(Exception,"only the claude-code install repair is supported"):
            self.grant_for(operation="adopt")
        with self.assertRaisesRegex(Exception,"canonical absolute target"):
            self.grant_for(home=self.home+"/../home")

    def test_a_target_redirected_by_a_link_is_outside_the_grant(self):
        moved=self.home+"-moved"
        os.rename(self.home,moved);os.symlink(moved,self.home)
        self.assertEqual(self.repair()[1]["error"],"current environment evidence differs from the grant")
        self.assertFalse(self.run_component("doctor","--home",moved,"--claude-dir",self.claude)[1]["ok"])

    def test_only_a_first_attempt_preflight_refusal_is_absent(self):
        self.drift(managed=False)
        hook=(Path(self.claude)/"hooks"/"rm-root-guard.py").read_bytes()
        code,reply=self.repair()
        self.assertEqual((code,reply["status"],reply["retryable"]),(0,"failed",False))
        self.assertIn("--adopt-sha256",reply["error"])
        self.assertEqual((Path(self.claude)/"hooks"/"rm-root-guard.py").read_bytes(),hook)
        self.assertEqual((self.state(),self.status()),("absent","absent"))
        self.in_flight("op-r2")
        self.assertEqual(self.repair("op-r2")[0],3)
        self.assertEqual((self.state("op-r2"),self.status("op-r2")),("unknown","unknown"))

    def test_a_first_attempt_error_without_a_structured_refusal_stays_unknown(self):
        real=superagent_bridge.environment
        reasons=("unmanaged native hook; explicit --adopt-sha256 required after review","file changed during install: x")
        for n,reason in enumerate(reasons):
            def failed(script,*args,**kw):
                return (1,{"ok":False,"version":"0.1.1","reason":reason}) if args[0]=="install" else real(script,*args,**kw)
            with mock.patch.object(superagent_bridge,"environment",side_effect=failed):
                self.assertEqual(self.repair("op-u%d"%n)[0],3)
            self.assertEqual(self.state("op-u%d"%n),"unknown")
            self.store.action_result(superagent_bridge.action_id("op-u%d"%n),"absent",{"reason":"test reset"})

    def test_a_timed_out_install_stays_unknown(self):
        real=superagent_bridge.environment
        def timed_out(script,*args,**kw):
            return (None,{"ok":False,"reason":"superagent-environment timed out"}) if args[0]=="install" else real(script,*args,**kw)
        with mock.patch.object(superagent_bridge,"environment",side_effect=timed_out):
            self.assertEqual(self.repair()[0],3)
        self.assertEqual((self.state(),self.status()),("unknown","unknown"))

    def test_status_confirms_only_health_from_the_granted_artifact(self):
        self.in_flight()
        self.run_component("install","--home",self.home,"--claude-dir",self.claude)
        original=(self.source/"agent_environment.py").read_bytes()
        self.upgrade_source()
        self.assertEqual(self.status(),"unknown")
        (self.source/"agent_environment.py").write_bytes(original)
        self.assertEqual(self.status(),"confirmed")

    def test_an_upgraded_component_does_not_widen_the_old_grant(self):
        self.upgrade_source()
        self.assertEqual(self.repair()[1]["error"],"current environment evidence differs from the grant")
        self.assertFalse(self.healthy())

    def test_a_component_swapped_after_the_snapshot_never_runs(self):
        marker=Path(self.home)/"swapped-artifact-ran"
        original=(self.source/"agent_environment.py").read_bytes()
        real=superagent_bridge.environment
        def swap_then_run(script,*args,**kw):
            if not marker.with_suffix(".swapped").exists():
                marker.with_suffix(".swapped").touch()
                self.upgrade_source(marker=str(marker))
            return real(script,*args,**kw)
        with mock.patch.object(superagent_bridge,"environment",side_effect=swap_then_run):
            reply=self.repair()[1]
        self.assertFalse(marker.exists())
        self.assertEqual(reply["status"],"confirmed")
        installed=Path(self.home)/".local/share/superagent/environment/agent_environment.py"
        self.assertEqual(installed.read_bytes(),original)

    def test_a_retry_rechecks_the_current_scope(self):
        self.in_flight()
        self.store.change_todo("todo-a",self.store.todo("todo-a")["revision"],next_action="a person changed the Todo")
        self.assertEqual(self.repair()[1]["error"],"environment repair lost authority")
        self.assertEqual((self.state(),self.healthy()),("unknown",False))

    def test_a_revoke_that_wins_the_race_stops_the_requeued_repair(self):
        self.in_flight()
        self.store.revoke_environment(self.grant)
        self.assertEqual(self.repair()[1]["error"],"environment repair is outside an active user grant")
        self.assertEqual((self.state(),self.healthy()),("unknown",False))

    def test_recovery_from_anomaly_to_receipt_holds_one_action_per_todo(self):
        self.store.bind("todo-a",{"address":"t1","core":"c","created_ms":1,"pid":1,"foreground_pid":1,"app":"w","session":None})
        brief=lambda:superagent_bridge.brief({"root":self.root,"todo":"todo-a"})["environment"]
        self.assertEqual([(g["id"],g["doctor"]["ok"]) for g in brief()],[(self.grant,False)])
        send=lambda op:call({"op":"send","root":self.root,"todo":"todo-a","target":"t1","operationId":op,
                             "revision":self.store.todo("todo-a")["revision"],"text":"finish",**route(self.root)})
        self.in_flight()
        with mock.patch.object(superagent_bridge.HC,"send",return_value={"started":True}) as sent:
            self.assertEqual(send("op-s1")[1]["error"],"another action on this todo remains unresolved")
            completed=call({"op":"update","root":self.root,"todo":"todo-a","revision":self.store.todo("todo-a")["revision"],
                            "status":"completed","evidence":["tests"]})[1]
            self.assertEqual(completed["error"],"reconcile unknown actions before completing the todo")
            self.assertEqual(self.repair()[1]["status"],"confirmed")
            self.assertEqual([(g["id"],g["doctor"]["ok"]) for g in brief()],[(self.grant,True)])
            self.assertEqual(send("op-s2")[1]["status"],"confirmed")
            self.assertEqual(sent.call_count,1)

    def test_a_second_executor_waits_for_the_target_lock(self):
        g=self.store.row("SELECT * FROM environment_grants WHERE id=?",(self.grant,))
        with superagent_bridge.target_lock(g) as locked:
            self.assertTrue(locked)
            reply=self.repair()[1]
        self.assertEqual((reply["status"],reply["retryable"],self.healthy()),("failed",True,False))
        self.assertIsNone(self.store.row("SELECT id FROM actions WHERE kind='environment'"))

    def test_a_killed_parent_leaves_its_writer_holding_the_target_lock(self):
        pidfile=Path(self.home)/"writer.pid"
        cli=self.source/"agent_environment.py"
        cli.write_text(cli.read_text().replace("    write_atomic(*manifest)\n",
            "    write_atomic(*manifest)\n    Path(%r).write_text('%%d %%s\\n' %% (os.getpid(), HERE))\n    __import__('time').sleep(3)\n" % str(pidfile)))
        self.grant=self.grant_for()
        src=str(Path(superagent_bridge.__file__).parents[1])
        parent=subprocess.Popen([sys.executable,"-m","chief_time.superagent_bridge"],stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,
                                env={**os.environ,"PYTHONPATH":src,"PYTHONDONTWRITEBYTECODE":"1"})
        parent.stdin.write(json.dumps({"op":"repair","root":self.root,"todo":"todo-a","target":self.grant,"operationId":"op-r1",
                                       "revision":self.store.todo("todo-a")["revision"]}).encode())
        parent.stdin.close()
        for _ in range(200):
            if pidfile.exists() and pidfile.read_text().endswith("\n"):
                break
            time.sleep(0.05)
        os.kill(parent.pid,signal.SIGKILL);parent.wait()
        pid,snapshot=pidfile.read_text().split(" ",1)
        writer,snapshot=int(pid),Path(snapshot.strip())
        self.assertEqual((snapshot.parent,snapshot.name.startswith("hoopoe-environment-")),(Path(tempfile.gettempdir()),True))
        self.addCleanup(shutil.rmtree,snapshot,True)
        self.assertTrue(alive(writer))
        g=self.store.row("SELECT * FROM environment_grants WHERE id=?",(self.grant,))
        with superagent_bridge.target_lock(g) as lock:
            self.assertIsNone(lock)
        self.assertEqual((self.status(),self.state()),("unknown","unknown"))
        reply=self.repair()[1]
        self.assertEqual((reply["status"],reply["retryable"]),("failed",True))
        for _ in range(400):
            if not alive(writer):
                break
            time.sleep(0.05)
        self.assertFalse(alive(writer))
        self.assertEqual((self.status(),self.healthy()),("confirmed",True))

    def test_another_profile_on_this_host_shares_the_target_lock(self):
        other=Store(str(Path(self.root).with_name("other-chief")))
        try:
            other.create_todo("todo-o","goal","acceptance",["environment"],auto=True)
            _,doctor,fingerprint=self.run_component("doctor","--home",self.home,"--claude-dir",self.claude)
            same=other.grant_environment("todo-o",platform.node(),"claude-code",self.home,self.claude,"install",doctor["version"],fingerprint)
            shared_claude={**same,"home":str(other.root)}
            for held in (same,shared_claude):
                with superagent_bridge.target_lock(held) as locked:
                    self.assertTrue(locked)
                    reply=self.repair()[1]
                self.assertEqual((reply["status"],reply["retryable"]),("failed",True))
            self.assertEqual(self.repair()[1]["status"],"confirmed")
        finally:
            other.close()
