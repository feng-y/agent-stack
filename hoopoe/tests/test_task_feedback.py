from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from chief_time import deployment, execution_choices, handoff, pipeline, runtime_catalog, superagent_bridge, task_feedback, web_api
from chief_time.store import Store, decode
from test_delivery_continuation import eventually, installed_core, installed_native_host, invoke
from test_lifecycle import binding
import test_native_pipeline as native

NOTE = "Keep the local check in the acceptance evidence."


class TaskFeedbackTest(unittest.TestCase):
    def env(self,root,path):
        env = {**os.environ,"CHIEF_TIME_CATALOG":str(root.parent),
               "HOOPOE_NATIVE_RUNTIME_SOCKET":str(path/"runtime.sock"),
               "HOOPOE_PEERS":str(path/"peers.json"),"CHIEF_HC":"/usr/bin/false"}
        env.pop("HC_TERMINAL_ID",None)
        return env

    def browser(self,launch,*args):
        path = Path(__file__).resolve().parents[1]/"web/tests/task-feedback-acceptance.mjs"
        completed = subprocess.run(["node", str(path), *args], input=launch, text=True,
                                   capture_output=True, timeout=30)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return completed.stdout

    def test_bound_hc_note_claim_and_settle_without_duplicate_or_new_authority(self):
        with TemporaryDirectory() as d:
            root = handoff.create(Path(d)/"goals","task","Fixture","Observe",
                                  pipeline_id=pipeline.ROOK,owner_todo_id="work",
                                  initial_todo={"goal":"Observe","acceptance":"Evidence","authority":[]})
            message = "f"*32
            carrier = task_feedback.HC_PREFIX+message
            with closing(Store(root)) as s:
                profile = s.activate(binding("fixture-chief",1),auto=True)
                t = s.todo("work")
                s.change_todo("work",t["revision"],status="active",mode="auto")
                prior = s.todo("work")
                first = task_feedback.accept(s,"work",NOTE,message)
                self.assertEqual(first["state"],"feedback_chief_queued")
                self.assertEqual(task_feedback.route(s,profile["id"],"work"),0)
                self.assertEqual([item["id"] for item in s.pending_events() if item["id"]==carrier],[carrier])
                self.assertFalse(s.row("SELECT 1 FROM group_inputs WHERE id=?",(message,)))
                wake = s.prepare_wake(profile["generation"])
                self.assertEqual(task_feedback.accept(s,"work",NOTE,message),first)
                self.assertEqual([e["payload"]["body"] for e in s.claim(wake,profile["generation"]) if e["id"]==carrier],[NOTE])
                self.assertEqual(task_feedback.accept(s,"work",NOTE,message)["state"],"feedback_chief_claimed")
                s.settle(wake,profile["generation"],"Routed note checked; no stage or authority changed.")
                self.assertEqual(s.todo("work"),prior)
                self.assertFalse(s.rows("SELECT id FROM actions"))
            with closing(Store(root)) as s:
                final = task_feedback.accept(s,"work",NOTE,message)
                self.assertEqual((final["state"],final["supervisionWake"]),("feedback_chief_settled",wake))
                self.assertEqual(len(task_feedback.timeline(s,"work",20)),1)
                self.assertEqual(s.pending_events(),[])
                self.assertFalse(s.prepare_wake(profile["generation"]))

    def test_hc_note_survives_unconfirmed_send_and_waits_while_paused(self):
        with TemporaryDirectory() as d:
            root = handoff.create(Path(d)/"goals","task","Fixture","Observe",
                                  pipeline_id=pipeline.ROOK,owner_todo_id="work",
                                  initial_todo={"goal":"Observe","acceptance":"Evidence","authority":[]})
            message = "7"*32
            event_id = task_feedback.HC_PREFIX+message
            with closing(Store(root)) as s:
                profile=s.activate(binding("fixture-chief",1),auto=True)
                t=s.todo("work")
                s.change_todo("work",t["revision"],status="active",mode="paused")
                task_feedback.accept(s,"work",NOTE,message)
                self.assertNotIn(event_id,[e["id"] for e in s.pending_events()])
                t=s.todo("work")
                s.change_todo("work",t["revision"],mode="auto")
                wake=s.prepare_wake(profile["generation"])
                s.delivery(wake,"uncertain",{"reason":"transport busy"})
                note=task_feedback.accept(s,"work",NOTE,message)
                self.assertEqual(note["state"],"feedback_chief_queued")
                self.assertIsNone(s.prepare_wake(profile["generation"]))
                self.assertEqual(s.row("SELECT count(*) AS count FROM inbox WHERE id=?",(event_id,))["count"],1)
                self.assertFalse(s.rows("SELECT id FROM actions"))

    def test_superagent_feedback_readback_survives_handoff_and_restart(self):
        with TemporaryDirectory() as d:
            root = handoff.create(Path(d)/"goals", "task", "Fixture", "Observe", pipeline_id=pipeline.ROOK,
                                  owner_todo_id="work", metadata={"creationFingerprint":"fixture"},
                                  initial_todo={"goal":"Observe","acceptance":"Evidence","authority":["launch"]})
            message = "1"*32
            event = task_feedback.HC_PREFIX+message
            with closing(Store(root)) as s:
                generation=s.activate(binding("fixture-chief",1),auto=True)["generation"]
                s.change_todo("work",s.todo("work")["revision"],mode="auto")
                self.assertEqual(task_feedback.accept(s,"work",NOTE,message)["state"],"feedback_chief_queued")
                first=s.prepare_wake(generation)
                s.delivery(first,"uncertain",{"reason":"no durable claim observed"})
                self.assertTrue(s.supersede_unclaimed(first,generation,minimum_age=0))
                wake=s.prepare_wake(generation)
                s.delivery(wake,"uncertain",{"reason":"no durable claim observed"})
                self.assertEqual(task_feedback.accept(s,"work",NOTE,message)["state"],"feedback_chief_blocked")
                pick={"source":"magpie","kind":"codex"}
                with patch.object(runtime_catalog,"bindings",return_value={"chief":pick}), \
                     patch.object(runtime_catalog,"select",return_value=pick), \
                     patch.object(deployment,"start_driver",return_value={"state":"core"}):
                    start=web_api.ensure_task_chief(s)
                self.assertEqual((start["state"],start["engine"]),("started","superagent"))
                self.assertIsNone(s.profile()["binding"])
                profile=s.profile()["id"]
                self.assertEqual(s.row("SELECT state FROM wakes WHERE id=?",(wake,))["state"],"abandoned")
                self.assertIn(event,[r["id"] for r in s.pending_events()])
                s.hand_to_superagent([event])
                self.assertEqual(task_feedback.accept(s,"work",NOTE,message)["state"],"feedback_chief_queued")
            path=root/"superagent"/"superagent.db"
            path.parent.mkdir()
            scope={"module":"hoopoe","owner":profile,"workRef":"work"}
            record={"scope":scope,"eventId":"hoopoe:inbox:"+event,"state":"done",
                    "ack":{"outcome":"done","at":1000,"runId":"run-1"}}
            run={"scope":scope,"runId":"run-1","state":"completed","outcome":"The check stays in acceptance."}
            with closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TABLE superagent_document_v1 (document_scope, owner_id, content)")
                db.executemany("INSERT INTO superagent_document_v1 VALUES (?,?,?)",
                               [("superagent-event",profile,json.dumps(record)),("superagent-run",profile,json.dumps(run))])
                db.commit()
            with closing(Store(root)) as s:
                got=task_feedback.accept(s,"work",NOTE,message)
                self.assertEqual((got["state"],got["supervisionRun"]),("feedback_chief_settled","run-1"))
                self.assertEqual(got["supervisionReply"],run["outcome"])
                self.assertEqual([(row["kind"],row["relation"]) for row in task_feedback.timeline(s,"work",10)],
                                 [("human_input","chief-run:run-1"),("native_reply","chief-run:run-1")])
                self.assertFalse(s.rows("SELECT id FROM actions"))

    def test_new_workbench_codex_chief_owns_its_task_feedback(self):
        with TemporaryDirectory() as d:
            catalog = Path(d)/"goals"
            root = handoff.create(catalog, "task", "Fixture", "Observe", pipeline_id=pipeline.ROOK,
                                  owner_todo_id="work", metadata={"creationFingerprint":"fixture"},
                                  initial_todo={"goal":"Observe","acceptance":"Evidence","authority":["launch"]})
            with patch.object(execution_choices,"executable",return_value="/bin/true"):
                ref = execution_choices.ensure_choice(catalog,"native:codex","")
            runtime_catalog.set_default(catalog,"chief",ref,"")
            with closing(Store(root)) as s, patch.object(deployment,"start_driver",return_value={"state":"core"}):
                self.assertEqual(web_api.ensure_task_chief(s)["engine"],"superagent")
                msg = "a"*32
                self.assertEqual(task_feedback.accept(s,"work",NOTE,msg)["state"],"feedback_chief_queued")
                self.assertEqual([e["id"] for e in s.pending_events() if e["kind"]=="human.message"], [task_feedback.HC_PREFIX+msg])

    def test_workbench_feedback_waits_for_core_owned_chief_and_survives_restart(self):
        with TemporaryDirectory() as d:
            root = handoff.create(Path(d)/"goals", "task", "Fixture", "Observe", pipeline_id=pipeline.ROOK,
                                  owner_todo_id="work", metadata={"creationFingerprint":"fixture"},
                                  initial_todo={"goal":"Observe","acceptance":"Evidence","authority":["launch"]})
            message, old = "a"*32, "b"*32
            carrier = task_feedback.HC_PREFIX+message
            with closing(Store(root)) as s:
                profile = s.profile()["id"]
                s.change_todo("work",s.todo("work")["revision"],mode="auto")
                task_feedback.accept(s,"work",NOTE,old)
                with s.tx():
                    s.db.execute("UPDATE inbox SET settled=1, disposition=? WHERE id=?",
                                 (task_feedback.ROUTED,"task-feedback:"+old))
                first = task_feedback.accept(s,"work",NOTE,message)
                self.assertEqual(first["state"],"feedback_chief_waiting")
                self.assertEqual(task_feedback.route(s,profile,"work"),0)
                self.assertFalse(any(e["id"] == carrier for e in s.pending_events()))
            pick = {"source":"magpie","kind":"codex"}
            with patch.object(runtime_catalog,"bindings",return_value={"chief":pick}), \
                 patch.object(runtime_catalog,"select",return_value=pick), \
                 patch.object(deployment,"start_driver",return_value={"state":"core"}):
                with closing(Store(root)) as s:
                    self.assertEqual(web_api.ensure_task_chief(s)["engine"],"superagent")
                    s.change_todo("work",s.todo("work")["revision"],mode="paused")
                def feedback():
                    return [e for e in superagent_bridge.poll({"root":str(root)})["events"]
                            if e["id"].startswith(task_feedback.HC_PREFIX)]
                self.assertEqual(feedback(),[])
                with closing(Store(root)) as s:
                    self.assertEqual(task_feedback.accept(s,"work",NOTE,message),first)
                    s.change_todo("work",s.todo("work")["revision"],mode="auto")
                with patch.object(runtime_catalog,"bindings",return_value={}):
                    self.assertEqual(feedback(),[])
                self.assertEqual([e["id"] for e in feedback()],[carrier])
                with closing(Store(root)) as s:
                    self.assertEqual(task_feedback.accept(s,"work",NOTE,message)["state"],"feedback_chief_queued")
                    self.assertEqual(task_feedback.accept(s,"work",NOTE,old)["state"],"feedback_no_route")
                    s.hand_to_superagent([carrier])
                self.assertEqual(feedback(),[])
                with closing(Store(root)) as s:
                    self.assertFalse(s.rows("SELECT id FROM actions"))

    def test_direct_pipeline_claims_its_own_note_even_with_a_bound_chief(self):
        with TemporaryDirectory() as d:
            root = handoff.create(Path(d)/"goals","task","Fixture","Observe",
                                  pipeline_id=pipeline.ROOK,owner_todo_id="work",
                                  initial_todo={"goal":"Observe","acceptance":"Evidence","authority":[]})
            with closing(Store(root)) as s:
                profile=s.activate(binding("fixture-chief",1),auto=True)
                message="e"*32
                s.event("native-pipeline:work","work","pipeline.native_plan",{})
                self.assertEqual(task_feedback.accept(s,"work",NOTE,message)["state"],"received")
                self.assertFalse(s.row("SELECT 1 FROM inbox WHERE id=?",(task_feedback.HC_PREFIX+message,)))
                self.assertEqual(task_feedback.route(s,profile["id"],"work"),1)
                self.assertEqual(task_feedback.accept(s,"work",NOTE,message)["state"],"feedback_waiting")

    def test_http_hc_note_progress_does_not_imply_worker_or_stage_completion(self):
        with TemporaryDirectory() as d:
            path = Path(d)
            root = handoff.create(path/"goals","task","Fixture","Observe",
                                  pipeline_id=pipeline.ROOK,owner_todo_id="work",
                                  initial_todo={"goal":"Observe","acceptance":"Evidence","authority":[]})
            with closing(Store(root)) as s:
                profile=s.activate(binding("fixture-chief",1),auto=True)
                t=s.todo("work")
                s.change_todo("work",t["revision"],status="active",mode="auto")
            msg={"recipient":"@task","profile":profile["id"],"messageId":"8"*32,"body":NOTE}
            with installed_core(self.env(root,path)) as (launch,read):
                accepted=read("messages",msg)
                self.assertEqual(accepted["state"],"feedback_chief_queued")
                with closing(Store(root)) as s:
                    wake=s.prepare_wake(profile["generation"])
                    s.claim(wake,profile["generation"])
                def shown():
                    rows=[r for r in read()["messages"] if r["id"]=="input:"+msg["messageId"]]
                    self.assertEqual(len(rows),1)
                    return rows[0]["feedbackReceipt"]
                self.assertEqual(shown()["state"],"feedback_chief_claimed")
                with closing(Store(root)) as s:
                    s.settle(wake,profile["generation"],"Supervision reconciled; development still in progress.")
                    self.assertFalse(s.rows("SELECT id FROM actions"))
                done=shown()
                self.assertEqual((done["state"],done["supervisionWake"]),("feedback_chief_settled",wake))
                self.assertNotIn("verification",done)
                self.assertEqual(read("messages",msg),done)
                if os.environ.get("HOOPOE_TEST_BROWSER"):
                    self.browser(launch,"--supervision")

    def test_unbound_task_intake_and_scope(self):
        with TemporaryDirectory() as d:
            path = Path(d)
            root = handoff.create(path/"goals","task","Fixture","Observe",pipeline_id=pipeline.ROOK,
                                  owner_todo_id="work",initial_todo={"goal":"Observe","acceptance":"Evidence","authority":[]})
            with closing(Store(root)) as s:
                profile = s.profile()["id"]
            body = {"recipient":"@task","profile":profile,"messageId":"a"*32,"body":"An observation"}
            with installed_core(self.env(root,path)) as (_,read):
                with self.assertRaises(HTTPError) as forbidden:
                    read("messages",{**body,"kind":"repair","action":"before","candidate":"b"*40})
                self.assertEqual(forbidden.exception.code,403)
                with self.assertRaises(HTTPError) as wrong_profile:
                    read("messages",{**body,"profile":"other"})
                self.assertEqual(wrong_profile.exception.code,409)
                receipt = read("messages",body)
                self.assertEqual((receipt["state"],receipt["target"]),("received","Task"))
                def observed():
                    return next((m for m in read()["messages"] if m["id"]=="input:"+"a"*32),{})
                eventually(observed,lambda m:m.get("state")=="feedback_no_route")
                self.assertEqual(read("messages",{k:v for k,v in body.items() if k!="recipient"})["acceptedAt"],
                                 receipt["acceptedAt"])
                env = self.env(root,path)
                node = invoke("core-peer-id",env=env,check=True).stdout.strip()
                got = invoke("core-peer",env=env,check=True,input=json.dumps(
                    {"v":"hoopoe-core.v1","id":"c"*32,"op":"message","node":node,"args":{"goal":"task",**body}}))
                self.assertEqual(json.loads(got.stdout)["data"]["acceptedAt"],receipt["acceptedAt"])
            with closing(Store(root)) as s:
                self.assertEqual(s.pending_events(),[])
                self.assertFalse(s.rows("SELECT * FROM actions"))

    def test_duplicate_note_preserves_active_task_and_prepared_action(self):
        with TemporaryDirectory() as d:
            path = Path(d)
            root, other = [handoff.create(path/"goals", name, "Fixture", name, pipeline_id=pipeline.DEFAULT,
                                         owner_todo_id="work", initial_todo={
                                             "goal":"Develop","acceptance":"Evidence","authority":["send"]})
                           for name in ("task","other-task")]
            handoff.atomic_json(root/"engine.json",{"engine":"superagent"})
            target = binding("fixture-worker",1)
            with closing(Store(root)) as s:
                profile = s.engage_superagent()
                todo = s.change_todo("work",s.todo("work")["revision"],status="active")
                target = s.bind("work",target)
                s.prepare_action(profile["generation"],"work",todo["revision"],"existing-send","send",
                                 target,{"message":"Run the existing check"})
                action = s.row("SELECT * FROM actions WHERE id='existing-send'")
                self.assertEqual(action["state"],"prepared")
            body = {"recipient":"@task","profile":profile["id"],"messageId":"d"*32,"body":NOTE}
            env = self.env(root,path)

            def assert_preserved(read):
                state = read()
                saved = next(t for t in state["todos"] if t["id"]=="work")
                self.assertFalse(state["profile"]["bindingPresent"])
                self.assertEqual((saved["status"],saved["mode"],saved["revision"]),
                                 ("active","auto",todo["revision"]))
                with closing(Store(root)) as s:
                    self.assertEqual(s.rows("SELECT * FROM actions"),[action])
                    self.assertFalse(s.rows("SELECT 1 FROM inbox WHERE kind='pipeline.native_repair_requested'"))

            with installed_core(env) as (_,read):
                assert_preserved(read)
                read("messages",body)  # Discard the response to simulate a lost intake receipt.
                assert_preserved(read)
            with installed_core(env) as (_,read):
                def find_receipt():
                    return next((m["feedbackReceipt"] for m in read()["messages"]
                                 if m["id"]=="input:"+body["messageId"]),{})
                accepted = eventually(find_receipt,lambda r:r.get("state")=="feedback_no_route")
                self.assertEqual(read("messages",body),accepted)
                for goal, request in (("task",{**body,"body":"changed feedback"}),("other-task",body)):
                    with self.assertRaises(HTTPError) as conflict:
                        read("messages",request,goal=goal)
                    self.assertEqual(conflict.exception.code,409)
                assert_preserved(read)
            with closing(Store(root)) as s, closing(Store(other)) as other_store:
                self.assertEqual(s.rows("SELECT id,todo_id,settled FROM inbox WHERE kind='task.feedback'"),
                                 [{"id":"task-feedback:"+body["messageId"],"todo_id":"work","settled":1}])
                self.assertFalse(other_store.rows("SELECT 1 FROM inbox WHERE kind='task.feedback'"))
            print("FEEDBACK note_after_core_restart=1 task=active/auto original_action=prepared "
                  "repair_dispatches=0 body_and_task_conflicts=409")

    def test_one_repair_after_busy_worker_and_core_restart(self):
        with TemporaryDirectory() as d:
            path = Path(d)
            store, candidate, plan = native.NativePipelineTest().fixture(d,pipeline.DEFAULT)
            with closing(store):
                root, profile = store.root, store.profile()["id"]
            socket = path/"runtime.sock"
            plan["development"] = {"runtime":"claude"}
            plan["checks"] = [["git","diff","--check"],["git","status","--porcelain"]]
            config = path/"plan.json"
            config.write_text(json.dumps(plan))
            env = self.env(root,path)
            base = ("--root",str(root))

            def turns():
                with closing(sqlite3.connect(runtime)) as conn:
                    return conn.execute("SELECT id,state,outcome FROM runtime_turn ORDER BY rowid").fetchall()

            def events(kind):
                with closing(Store(root)) as s:
                    return [decode(r["payload"]) for r in s.rows(
                        "SELECT payload FROM inbox WHERE kind=? ORDER BY created,rowid",(kind,))]

            with installed_native_host(path,socket,"claude-feedback.py") as runtime:
                start = invoke(*base,"native-pipeline","work",str(config),env=env,check=True)
                original = json.loads(start.stdout)["turn"]
                with installed_core(env) as (launch,read):
                    eventually(turns,lambda rows:rows and rows[0][1]=="received")
                    self.assertFalse(read()["profile"]["bindingPresent"])
                    if os.environ.get("HOOPOE_TEST_BROWSER"):
                        note = json.loads(self.browser(launch))
                    else:
                        note = read("messages",{"profile":profile,"messageId":"1"*32,"body":NOTE})
                    self.assertEqual(turns(),[(original,"received",None)])
                    self.assertFalse(events("pipeline.native_repair_requested"))
                    # The bridge commits intake before Core reads the next native stage.
                    eventually(lambda:events("pipeline.followup_checked"),
                               lambda rows:any(r.get("feedbackRouted")==1 for r in rows))
                    (path/"release-development").touch()
                    busy = eventually(turns,lambda rows:len(rows)==2 and rows[-1][1]=="received")
                    note_id = "input:"+note["messageId"]
                    def message(mid):
                        return next(m for m in read()["messages"] if m["id"]==mid)["feedbackReceipt"]
                    note_receipt = eventually(lambda:message(note_id),lambda m:m.get("inputReceipt"))
                    self.assertEqual(note_receipt["dispatch"],busy[-1][0])
                    feedback = {"recipient":"@task","profile":profile,"messageId":"2"*32,"kind":"repair",
                                "action":original,"candidate":candidate,"body":"Correct the fixture output",
                                "evidence":"fixture acceptance check"}
                    ack = read("messages",feedback)
                    self.assertEqual(ack["state"],"received")
                    with self.assertRaises(HTTPError) as collision:
                        read("messages",{**feedback,"body":"different content"})
                    self.assertEqual(collision.exception.code,409)
                    legacy = invoke(*base,"say","@chief",feedback["body"],"--message-id",feedback["messageId"],
                                    "--profile",profile,"--kind","repair","--action",original,"--candidate",candidate,
                                    "--evidence",feedback["evidence"],env=env,check=True)
                    self.assertEqual(json.loads(legacy.stdout)["acceptedAt"],ack["acceptedAt"])
                    eventually(lambda:events("pipeline.followup_checked"),
                               lambda rows:sum(r.get("feedbackRouted",0) for r in rows)==2)
                    self.assertEqual(turns(),busy)
                    self.assertFalse(events("pipeline.native_repair_requested"))
                with installed_core(env) as (launch,read):
                    self.assertEqual(read("messages",feedback)["acceptedAt"],ack["acceptedAt"])
                    self.assertEqual(turns(),busy)
                    self.assertEqual(message("input:"+"2"*32)["state"],"feedback_waiting")
                    (path/"release-review").touch()
                    submitted = eventually(turns,lambda rows:len(rows)==3 and rows[-1][1]=="submitted")
                # The original repair Worker acknowledges input while Core is down.
                (path/"accept-repair").touch()
                reached = eventually(turns,lambda rows:rows[-1]==(submitted[-1][0],"received",None))
                with installed_core(env) as (launch,read):
                    self.assertEqual(read("messages",feedback)["acceptedAt"],ack["acceptedAt"])
                    repaired = eventually(lambda:message("input:"+"2"*32),lambda m:m.get("inputReceipt"))
                    self.assertEqual(repaired["dispatch"],reached[-1][0])
                    observed_pipeline = read()["thread"]["pipeline"]
                    observed = observed_pipeline["workerObservation"]
                    self.assertEqual(observed["dispatch"], reached[-1][0])
                    self.assertEqual(observed["stage"], observed_pipeline["stages"][0]["id"])
                    self.assertEqual(observed["stage"], observed_pipeline["currentId"])
                    self.assertEqual(observed["state"], "received")
                    self.assertNotIn("candidate",repaired)
                    if os.environ.get("HOOPOE_TEST_BROWSER"):
                        self.browser(launch, "--received", reached[-1][0][-18:])
                    self.assertEqual(len(events("pipeline.native_repair_requested")),1)
                    (path/"release-repair").touch()
                    proven = eventually(lambda:message("input:"+"2"*32),lambda m:m.get("verification"),timeout=35)
                    self.assertEqual(read("messages",feedback),proven)
                    self.assertNotEqual(proven["candidate"],candidate)
                    self.assertEqual(len(turns()),4)
                    current_pipeline = read()["thread"]["pipeline"]
                    self.assertEqual([v["status"] for v in current_pipeline["stages"]],
                                     ["completed","completed","pending"])
                    self.assertNotIn("workerObservation",current_pipeline)
                    if os.environ.get("HOOPOE_TEST_BROWSER"):
                        self.browser(launch, "--verified", proven["candidate"])
                dispatches = [json.loads(line) for line in (path/"runtime.log").read_text().splitlines()]
                self.assertEqual([r["role"] for r in dispatches],["development","review","repair","review"])
                self.assertNotIn(NOTE,dispatches[0]["prompt"])
                self.assertIn(NOTE,dispatches[1]["prompt"])
                self.assertEqual(len({r["session"] for r in dispatches}),4)
                self.assertEqual(dispatches[2]["cwd"],plan["worktree"])
                with closing(Store(root)) as s:
                    self.assertEqual(s.rows("SELECT kind FROM actions"),[{"kind":"worktree"}])
                    self.assertFalse(s.rows("SELECT * FROM delivery_targets"))
                    self.assertFalse(s.rows("SELECT * FROM group_inputs"))
                    self.assertEqual(len(events("task.feedback")),2)
                print(f"FEEDBACK {ack['messageId']} original={candidate} repaired={proven['candidate']} "
                      f"dispatch={proven['dispatch']} native={proven['inputReceipt']['nativeTurnId']} "
                      "repair_dispatches=1 merge_release_actions=0")
