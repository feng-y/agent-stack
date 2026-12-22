from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import subprocess
import unittest
import uuid
import zipfile
from unittest.mock import patch

import goal_fixture
from chief_time import core_peer, deployment, delivery, execution_choices, group, handoff, lifecycle, pipeline, pipeline_proofs, runtime_catalog, web_api
from chief_time.store import Conflict, Store, encode, now
from goal_fixture import accept
from test_delivery import FakeGitLab, HOST, PROJECT, IID, binding
from test_lifecycle import FakeHC, make_repo


class DeliveryPipelineTests(unittest.TestCase):
    def test_binding_default_applies_to_new_tasks_only_and_no_legacy_guess(self):
        with TemporaryDirectory() as d:
            catalog = Path(d)
            with patch.dict(os.environ, {"HOOPOE_DEFAULT_PIPELINE": pipeline.ROOK}):
                root = handoff.create(catalog, "task-a", "independent", "Task A")
            with patch.dict(os.environ, {"HOOPOE_DEFAULT_PIPELINE": pipeline.DEFAULT}):
                second = handoff.create(catalog, "task-b", "Rook", "Task B")
            self.assertEqual(web_api.thread_summary(root)["pipeline"]["id"], pipeline.ROOK)
            self.assertEqual(web_api.thread_summary(second)["pipeline"]["id"], pipeline.DEFAULT)
            legacy = catalog / "legacy"
            with closing(Store(legacy)) as s:
                s.create_todo("work","legacy","evidence",[],auto=True)
                generation = s.activate(binding("t-chief",1),auto=True)["generation"]
                s.upsert_phase("work","ci","重跑 CI",0,"active",generation=generation)
                state=web_api.get_state(s,"")
            self.assertIsNone(state["thread"]["pipeline"])
            self.assertEqual(state["thread"]["phases"][0]["title"],"重跑 CI")

    def _worktree(self,s,d,todo):
        repo,base=make_repo(d)
        subprocess.run(["git","update-ref","refs/remotes/origin/main",base],cwd=repo,check=True)
        lifecycle.create_worktree(s,todo,str(repo),base,"isolated",authorization="test")
        path=s.root/"worktrees"/"isolated"
        subprocess.run(["git","commit","--allow-empty","-m","exact candidate"],cwd=path,
                       check=True,stdout=subprocess.DEVNULL)
        return str(path),subprocess.check_output(["git","rev-parse","HEAD"],cwd=path,text=True).strip()

    def test_development_bootstrap_does_not_pass_args_to_custom_commands(self):
        from chief_time.development_bot import READY_PROMPT, bootstrap
        self.assertEqual(bootstrap({"source":"native","argv":["codex","--no-daemon"]})[-1],READY_PROMPT)
        self.assertEqual(bootstrap({"source":"magpie","argv":["launcher"]}),["launcher","--hoopoe-development-ready"])
        self.assertEqual(bootstrap({"source":"custom","argv":["my-wrapper","--quiet"]}),["my-wrapper","--quiet"])

    def test_builtin_development_bot_pins_and_passes_the_real_goal(self):
        from chief_time import development_bot, superagent_bridge
        with TemporaryDirectory() as d:
            root=handoff.create(Path(d)/"goals","one","Fixture","Developer",pipeline_id=pipeline.ROOK,owner_todo_id="work",
                initial_todo={"goal":"Fix the fixture","acceptance":"One local check passes","authority":["launch","send","worktree"]})
            with closing(Store(root)) as s:
                g=s.activate(binding("t-chief",1),auto=True)["generation"]
                path,_=self._worktree(s,d,"work")
                worker={**binding("t-dev",3,"claude:id:11111111-1111-4111-8111-111111111111"),"core":"isolated"}
                intent={"argv":["claude"],"bot":development_bot.snapshot()}
                t={"cwd":path,"machine":None}
                revision=s.todo("work")["revision"]
                with self.assertRaisesRegex(Conflict, "owned Task worktree"):
                    s.prepare_action(g,"work",revision,"wrong-path","launch",{"cwd":d},intent)
                s.prepare_action(g,"work",revision,"launch-one","launch",t,intent)
                s.begin_action("launch-one",g)
                s.action_result("launch-one","confirmed",{"address":"t-dev"})
                s.associate_launch("launch-one",worker,path,native_status="idle")
                revision=s.todo("work")["revision"]
                s.prepare_action(g,"work",revision,"launch-two","launch",t,{**intent,"intent_ref":"second-slot"})
                with self.assertRaisesRegex(Conflict,"at most two"):
                    pipeline.guard_development_launch(s,"work",t,{**intent,"intent_ref":"third-slot"},"launch-three")
                s.cancel_action("launch-two","fixture complete")
                fake=FakeHC()
                sent=[]
                def send(target,text,ready_only=False):
                    sent.append((target,text,ready_only))
                    return {"started":True,"turn":"one"}
                fake.send=send
                req={"root":str(root),"todo":"work","target":"t-dev","revision":revision,"operationId":"first",
                     "text":"Start work"}
                with patch.object(superagent_bridge,"managed_store",return_value=s), patch.object(superagent_bridge,"HC",return_value=fake), patch.object(superagent_bridge,"paused",return_value=False):
                    pin=superagent_bridge.worker_binding(req)
                    response=superagent_bridge.send({**req,"worker_id":pin["workerId"],"route_epoch":pin["routeEpoch"]})
                self.assertEqual(response["status"],"confirmed",response)
                self.assertEqual(len(sent),1)
                for value in ("hoopoe-development@"+intent["bot"]["version"],"Fix the fixture","One local check passes","Start work"):
                    self.assertIn(value,sent[0][1])
                self.assertTrue(sent[0][2])
                self.assertNotIn(s.todo("work")["status"],("completed","cancelled"))
                self.assertEqual(development_bot.instruction(s,"work","other-worker","other"),"other")

    def test_portable_bot_does_not_impose_worktree_on_generic_pipeline(self):
        from chief_time import development_bot
        with TemporaryDirectory() as d:
            root=handoff.create(Path(d)/"goals","generic","Fixture","Review a checkout",
                                pipeline_id=pipeline.DEFAULT,owner_todo_id="work")
            with closing(Store(root)) as s:
                s.create_todo("work","Read code","Record observations",["launch"],auto=True)
                pipeline.guard_development_launch(s,"work",{"cwd":d,"machine":None},
                    {"bot":development_bot.snapshot()},"launch-generic")
                self.assertIn("assigned scope",development_bot.snapshot()["job"])
                self.assertNotIn("worktree",development_bot.snapshot()["job"])

    def test_five_gates_forge_guard_and_historical_transfer(self):
        with TemporaryDirectory() as d:
            catalog=Path(d)/"src"
            task_request={"requestId":"a"*32,"title":"Isolated Task","project":"Rook","goal":"Fixture only",
                          "acceptance":"same candidate and complete evidence","pipeline":pipeline.ROOK,"scope":"develop"}
            admitted=core_peer.local_call(catalog,"task-create",task_request)
            self.assertEqual(admitted["status"],200)
            self.assertEqual(core_peer.local_call(catalog,"task-create",task_request),admitted)
            root=catalog/admitted["data"]["thread"]
            m=handoff.meta(root);m.update(summary="Fixture only",deliveryDueAt=2345678900,deliveredAt=None)
            handoff.atomic_json(root/"thread.json",m)
            bind=m["pipeline"]
            with closing(Store(root)) as s:
                # The fixture grants merge independently; task creation does not.
                self.assertNotIn("merge",s.todo("work")["authority"])
                goal_fixture.grant(s,"work",["worktree","send","launch","merge"])
                s.create_todo("reviewer","review","independent",["send"],auto=True)
                g=s.activate(binding("t-chief",1),auto=True)["generation"]
                path,sha=self._worktree(s,d,"work")
                fake=Path(d)/"claude"
                fake.write_text("#!/bin/sh\nexit 0\n");fake.chmod(0o700)
                with patch("chief_time.execution_choices.executable",return_value=str(fake)):
                    ref=execution_choices.ensure_choice(catalog,"native:claude-code","sonnet")
                runtime_catalog.pin(root,"development",ref)
                runtime=runtime_catalog.select(root,"development")
                launch_intent={"argv":runtime["argv"],"runtime":{"role":"development",**{k:v for k,v in runtime.items() if k!="argv"}}}
                target={"cwd":path,"machine":None}
                sid="claude:id:11111111-1111-4111-8111-111111111111"
                worker={**binding("t-dev",3,sid),"core":"isolated"}
                h=FakeHC();h.add(worker,path)
                rev=s.todo("work")["revision"]
                s.prepare_action(g,"work",rev,"fixture-launch","launch",target,launch_intent)
                s.begin_action("fixture-launch",g)
                s.action_result("fixture-launch","confirmed",{"address":"t-dev"})
                self.assertEqual(pipeline.project(s,bind)["stages"][0]["status"],"pending")
                s.associate_launch("fixture-launch",worker,path,native_status="idle")
                s.db.execute("UPDATE todos SET status='active' WHERE id='work'")
                started=pipeline.project(s,bind)
                self.assertEqual(started["currentId"],"development")
                self.assertEqual(started["stages"][0]["status"],"active")
                self.assertEqual(started["stages"][0]["evidence"],[])
                self.assertEqual(started["stages"][1]["status"],"pending")
                wid=s.workers()[0]["worker_id"]
                h.disconnected=True
                self.assertIsNone(lifecycle.recovery_plan(s,h,wid)["launch"])
                h.disconnected=False;h.terminals.pop("t-dev")
                launch=lifecycle.recovery_plan(s,h,wid)
                self.assertIsNotNone(launch["launch"],launch)
                self.assertEqual(launch["launch"]["runtime"]["ref"],ref)
                self.assertEqual(launch["launch"]["expected_native_session"],sid)
                resume_intent={**launch_intent,"argv":launch["launch"]["argv"],"expected_native_session":sid,
                               "recover_worker":wid,"previous_binding":s.workers()[0]["binding"]}
                s.prepare_action(g,"work",s.todo("work")["revision"],"fixture-recovery","launch",target,resume_intent)
                s.begin_action("fixture-recovery",g)
                s.action_result("fixture-recovery","confirmed",{"address":"t-resumed"})
                self.assertTrue(s.associate_launch("fixture-recovery",{**binding("t-resumed",4,sid),"core":"isolated"},path,native_status="idle"))
                self.assertEqual(s.workers()[0]["worker_id"],wid)
                gl=FakeGitLab();gl.set(sha)
                delivery.register_target(s,"work",HOST,PROJECT,IID,["test","lint"])
                s.bind("reviewer",binding("t-review",7))
                reviewer=next(r for r in group.members(s) if r["address"]=="t-review")
                def version(category,label):
                    return s.pin_artifact("work",url="https://example.org/"+label,version=sha,
                                          title=label,category=category,created_by="user",pinned_by="user")["versionId"]
                unrelated=version("design","plain-design")
                code=version("code","candidate")
                def gate(stage, payload):
                    r=pipeline_proofs.attest(s,bind,"work",stage,payload)
                    return pipeline.record(s,bind,"work",stage,"completed",[r["ref"]],g,s.todo("work")["revision"])
                with self.assertRaisesRegex(Conflict,"typed receipt"):
                    pipeline.record(s,bind,"work","development","completed",["artifact:"+unrelated],g,s.todo("work")["revision"])
                gate("development",{"candidate":sha,"artifact":code,"check_id":"ci:100","environment":"worktree","worktree":path})
                gl.mr_state["diff_refs"]["base_sha"]=s.row("SELECT base FROM worktrees WHERE path=?", (path,))["base"]
                pipeline.record(s,bind,"work","review","active",[],g,s.todo("work")["revision"])
                recorded=s.row("SELECT created,updated FROM phases WHERE phase_key=?",(pipeline.key(bind,"review"),))
                stages=pipeline.project(s,bind)["stages"]
                self.assertEqual((stages[1]["created"],stages[1]["updated"]),(recorded["created"],recorded["updated"]))
                self.assertEqual((stages[2]["created"],stages[2]["updated"]),(None,None))
                review=delivery.open_review(s,gl,"work",reviewer["member_id"])
                s.capture_group(reviewer,[{"id":uuid.uuid4().hex,"kind":"native_reply","created":now(),"source":"fixture",
                                "body":f"checked the same candidate\n[chief-review:{review['id']} sha={sha} verdict=pass]"}])
                delivery.collect_verdicts(s)
                gate("review",{"review_id":review["id"]})
                with self.assertRaisesRegex(Conflict,"Multica"):
                    delivery.merge(s,gl,g,"work")
                self.assertEqual([],gl.merges())
                tested=version("backtest","same-candidate-eval")
                with self.assertRaisesRegex(Conflict,"development candidate"):
                    gate("multica",{"candidate":"b"*40,"artifact":tested,"upload_id":"m:44","evaluation_id":"m:55","environment":"multica"})
                gate("multica",{"candidate":sha,"artifact":tested,"upload_id":"m:44","evaluation_id":"m:55","environment":"multica"})
                outcome=delivery.merge(s,gl,g,"work")
                self.assertEqual(outcome["state"],"confirmed")
                self.assertEqual(len(gl.merges()),1)
                gate("merge",{"action_id":outcome["action"]})
                self.assertEqual(pipeline.project(s,bind)["stages"][-1]["status"],"pending")
                with self.assertRaisesRegex(Conflict,"matching versioned evidence"):
                    gate("production",{"candidate":sha,"artifact":unrelated,"deployment_id":"p:77",
                                       "merge_commit":outcome["receipt"]["merge_commit_sha"],"environment":"production","traffic":"main"})
                deployed=version("report","deployment-readback")
                with self.assertRaisesRegex(Conflict,"actual main-traffic"):
                    gate("production",{"candidate":sha,"artifact":deployed,"deployment_id":"p:77",
                                       "merge_commit":outcome["receipt"]["merge_commit_sha"],"environment":"production","traffic":"canary"})
                gate("production",{"candidate":sha,"artifact":deployed,"deployment_id":"p:77",
                                   "merge_commit":outcome["receipt"]["merge_commit_sha"],"environment":"production","traffic":"main"})
                source_state=web_api.get_state(s,"")["thread"]["pipeline"]
                self.assertEqual([x["status"] for x in source_state["stages"]],["completed"]*5)
                self.assertEqual(source_state["stages"][-1]["receipt"]["source"],"operator-readback")
                s.set_mode("stopped")
                archive=Path(d)/"r.zip";deployment.export_profile(s,archive)
            corrupted=Path(d)/"corrupted.zip"
            with zipfile.ZipFile(archive) as before,zipfile.ZipFile(corrupted,"w") as after:
                for name in before.namelist():
                    data=before.read(name)
                    after.writestr(name, data+b" " if name=="task.json" else data)
            with self.assertRaisesRegex(Conflict,"task snapshot checksum"):
                deployment.import_profile(Path(d)/"bad",corrupted)
            dest=Path(d)/"dest"/"oncall"; result=deployment.import_profile(dest,archive)
            with closing(Store(dest)) as s:
                dest_state=web_api.get_state(s,"")["thread"]
                self.assertEqual(dest_state["pipeline"],source_state)
                self.assertEqual(dest_state["deliveryDueAt"],2345678900)
                self.assertEqual(dest_state["goal"],"Fixture only")
                self.assertNotIn("startIntent",handoff.meta(dest))
            self.assertEqual(result["mode"],"stopped")

    def test_operator_takeover_enters_review_once_without_authorizing_any_later_stage(self):
        with TemporaryDirectory() as d:
            root=handoff.create(Path(d)/"goals","task","Rook","task",pipeline_id=pipeline.ROOK,owner_todo_id="work",
                initial_todo={"goal":"fixture","acceptance":"verified build","authority":["worktree","launch","send"]})
            with closing(Store(root)) as s:
                bound=handoff.meta(root)["pipeline"]
                path,sha=self._worktree(s,d,"work")
                t=s.todo("work")
                s.change_todo("work",t["revision"],mode="manual",status="reviewing")
                revision=s.todo("work")["revision"]
                v=s.pin_artifact("work",url="https://example.org/candidate",version=sha,title="test evidence",
                                 category="code",created_by="user",pinned_by="user")["versionId"]
                r=pipeline_proofs.attest(s,bound,"work","development",
                    {"candidate":sha,"artifact":v,"check_id":"ci:9","environment":"worktree","worktree":path})
                gl=FakeGitLab()
                delivery.register_target(s,"work",HOST,PROJECT,IID,["test","lint"])
                gl.set("d"*40)
                gl.mr_state["diff_refs"]["base_sha"]=r["proof"]["base"]
                with self.assertRaisesRegex(Conflict,"do not match"):
                    pipeline.enter_rook_review(s,bound,"work",r["ref"],revision,gl)
                gl.set(sha,status="pending")
                gl.mr_state["diff_refs"]["base_sha"]=r["proof"]["base"]
                with self.assertRaisesRegex(Conflict,"revision changed"):
                    pipeline.enter_rook_review(s,bound,"work",r["ref"],revision-1,gl)
                dirty=Path(path)/"dirty"
                dirty.write_text("change")
                with self.assertRaisesRegex(Conflict,"worktree no longer"):
                    pipeline.enter_rook_review(s,bound,"work",r["ref"],revision,gl)
                dirty.unlink()
                self.assertFalse(s.rows("SELECT * FROM phases"))
                write=s._upsert_phase_row
                def fail_review(*args):
                    if args[1].endswith("/review"):
                        raise Conflict("simulated second write failure")
                    return write(*args)
                with patch.object(s,"_upsert_phase_row",side_effect=fail_review):
                    with self.assertRaisesRegex(Conflict,"second write"):
                        pipeline.enter_rook_review(s,bound,"work",r["ref"],revision,gl)
                self.assertFalse(s.rows("SELECT * FROM phases"))
                self.assertEqual(s.todo("work")["revision"],revision)
                opened=pipeline.enter_rook_review(s,bound,"work",r["ref"],revision,gl)
                self.assertEqual(opened["candidate"],sha)
                self.assertEqual(opened["pipeline"]["currentId"],"review")
                self.assertEqual([x["status"] for x in opened["pipeline"]["stages"]],
                                 ["completed","active","pending","pending","pending"])
                self.assertEqual(json.loads(s.row("SELECT payload FROM inbox WHERE kind='pipeline.review_started'")["payload"])["actor"],"operator")
                after=s.todo("work")["revision"]
                self.assertTrue(pipeline.enter_rook_review(s,bound,"work",r["ref"],revision,gl)["alreadyApplied"])
                self.assertEqual(s.todo("work")["revision"],after)
                self.assertEqual(s.rows("SELECT * FROM delivery_reviews"),[])
                self.assertEqual(gl.merges(),[])

    def test_operator_rejection_returns_to_development_and_retains_old_proof(self):
        with TemporaryDirectory() as d:
            root=handoff.create(Path(d)/"goals","task","Rook","task",pipeline_id=pipeline.ROOK,owner_todo_id="work",
                initial_todo={"goal":"fixture","acceptance":"verified build","authority":["worktree","launch","send"]})
            with closing(Store(root)) as s:
                bound=handoff.meta(root)["pipeline"]
                path,sha=self._worktree(s,d,"work")
                t=s.todo("work")
                s.change_todo("work",t["revision"],mode="manual",status="reviewing")
                def artifact(category,label):
                    return s.pin_artifact("work",url="https://example.org/"+label,version=sha,title=label,
                                          category=category,created_by="user",pinned_by="user")["versionId"]
                v=artifact("code","proof")
                report=artifact("review","findings")
                r=pipeline_proofs.attest(s,bound,"work","development",
                    {"candidate":sha,"artifact":v,"check_id":"ci:9","environment":"worktree","worktree":path})
                gl=FakeGitLab();gl.set(sha);gl.mr_state["diff_refs"]["base_sha"]=r["proof"]["base"]
                delivery.register_target(s,"work",HOST,PROJECT,IID,["test"])
                pipeline.enter_rook_review(s,bound,"work",r["ref"],s.todo("work")["revision"],gl)
                current=s.todo("work")["revision"]
                with self.assertRaisesRegex(Conflict,"current reviewed candidate"):
                    pipeline.return_rook_development(s,bound,"work","0"*40,report,current)
                with self.assertRaisesRegex(Conflict,"Review artifact"):
                    pipeline.return_rook_development(s,bound,"work",sha,v,current)
                returned=pipeline.return_rook_development(s,bound,"work",sha,report,current)
                self.assertEqual([x["status"] for x in returned["pipeline"]["stages"]],
                                 ["active","pending","pending","pending","pending"])
                self.assertEqual(pipeline_proofs.read(s,"work",bound,"development",[r["ref"]])["candidate"],sha)
                evt=json.loads(s.row("SELECT payload FROM inbox WHERE kind='pipeline.review_returned'")["payload"])
                self.assertEqual((evt["candidate"],evt["developmentReceipt"],evt["reviewArtifact"]),(sha,r["ref"],report))
                self.assertTrue(pipeline.return_rook_development(s,bound,"work",sha,report,current)["alreadyApplied"])
                self.assertEqual(gl.merges(),[])

    def test_old_bare_artifacts_show_unverified_and_cap_counts_live_and_unassociated(self):
        with TemporaryDirectory() as d:
            root=handoff.create(Path(d)/"goals","task","Rook","task",pipeline_id=pipeline.ROOK)
            with closing(Store(root)) as s:
                s.create_todo("work","work","proof",["launch"],auto=True)
                g=s.activate(binding("t-chief",1),auto=True)["generation"]
                path,_=self._worktree(s,d,"work")
                bound=handoff.meta(root)["pipeline"]
                with self.assertRaisesRegex(Conflict,"written through pipeline.record"):
                    s.upsert_phase("work",pipeline.key(bound,"production"),"fake",400,"completed",
                                   evidence=["unverified string"],generation=g)
                with s.tx():
                    s._upsert_phase_row("work",pipeline.key(bound,"production"),"fake",400,"completed","",
                                        ["unverified string"],None)
                self.assertEqual(pipeline.project(s,bound)["stages"][-1]["status"],"unverified")
                s.bind("work",binding("t-live1",4),path)
                expect=s.todo("work")["revision"]
                t={"cwd":path,"machine":None}
                s.prepare_action(g,"work",expect,"l2","launch",t,{"argv":["codex"],"intent_ref":"worker2"})
                s.begin_action("l2",g)
                s.action_result("l2","confirmed",{"address":"t-live2"})
                with self.assertRaisesRegex(Conflict,"two running"):
                    s.prepare_action(g,"work",expect,"l3","launch",t,{"argv":["codex"],"intent_ref":"worker3"})
                s.associate_launch("l2",binding("t-live2",5),path)
                with self.assertRaisesRegex(Conflict,"two running"):
                    s.prepare_action(g,"work",expect,"l3","launch",t,{"argv":["codex"],"intent_ref":"worker3"})
                s.observe("work","t-live1",{"status":"finished"})
                s.prepare_action(g,"work",expect,"l3","launch",t,{"argv":["codex"],"intent_ref":"worker3"})


class ObservedPipelineTests(unittest.TestCase):
    def test_observed_release_does_not_seal_any_gate(self):
        from chief_time import pipeline_observed
        with TemporaryDirectory() as d:
            root=handoff.create(Path(d)/"goals","task","Rook","Task",pipeline_id=pipeline.ROOK,owner_todo_id="work",
                                initial_todo={"goal":"fix","acceptance":"proof","authority":["send"]})
            with closing(Store(root)) as s:
                delivery.register_target(s,"work",HOST,PROJECT,IID,["test"])
                gl=FakeGitLab()
                bound=handoff.meta(root)["pipeline"]
                gl.mr_state.update(state="merged",merge_commit_sha="d"*40)
                delivery.refresh(s,gl,"work")
                art=s.pin_artifact("work",url="https://example.org/build/9",version="d"*40,
                    title="Build readback",category="report",created_by="user",pinned_by="user")["versionId"]
                fact={"status":"building","candidate":gl.mr_state["sha"],"mergeCommit":"d"*40,"run":"build:9","artifact":art}
                with self.assertRaisesRegex(Conflict,"match current"):
                    pipeline_observed.record_release(s,"work","production",{**fact,"mergeCommit":"c"*40})
                pipeline_observed.record_release(s,"work","production",fact)
                stages=pipeline.project(s,bound)["stages"]
                self.assertEqual([p["status"] for p in stages],["pending"]*5)
                self.assertEqual([p.get("observed",{}).get("status") for p in stages],[None,None,None,"merged","building"])
                self.assertFalse(any(p.get("receipt") for p in stages))
                self.assertNotIn("delivery",pipeline.project(s,bound))
                from unittest.mock import patch
                with patch.object(s,"_event",side_effect=RuntimeError("admission failed")):
                    with self.assertRaisesRegex(RuntimeError,"admission failed"):
                        pipeline_observed.record_release(s,"work","production",{**fact,"status":"live","run":"caster:9"})
                self.assertNotIn("delivery",pipeline.project(s,bound))
                pipeline_observed.record_release(s,"work","production",{**fact,"status":"live","run":"caster:9"})
                current=pipeline.project(s,bound)
                self.assertEqual(current["delivery"]["status"],"live")
                self.assertEqual(current["delivery"]["version"],"d"*40)
                self.assertIn("review",current["delivery"]["unrecordedGates"])
                self.assertEqual([p["status"] for p in current["stages"]],["pending"]*5)
                self.assertEqual(s.row("SELECT count(*) AS n FROM inbox WHERE kind='pipeline.observed'")["n"],3)
                pipeline_observed.record_release(s,"work","production",{**fact,"status":"live","run":"caster:9"})
                self.assertEqual(s.row("SELECT count(*) AS n FROM inbox WHERE kind='pipeline.observed'")["n"],3)
                with self.assertRaisesRegex(Conflict,"stale"):
                    pipeline_observed.record_release(s,"work","production",fact)
                self.assertEqual(pipeline.project(s,bound)["delivery"]["status"],"live")
                self.assertEqual(s.row("SELECT count(*) AS n FROM inbox WHERE kind='pipeline.observed' AND settled=0")["n"],0)
                gl.set("b"*40)
                delivery.refresh(s,gl,"work")
                self.assertNotIn("observed",pipeline.project(s,bound)["stages"][-1])
                self.assertNotIn("delivery",pipeline.project(s,bound))

    def test_caster_callback_requires_exact_app_sha_and_healthy_instances(self):
        from chief_time import caster_observed, followup, pipeline_observed
        with TemporaryDirectory() as d:
            root=handoff.create(Path(d)/"goals","task","Rook","Task",pipeline_id=pipeline.ROOK,owner_todo_id="work",
                                initial_todo={"goal":"fix","acceptance":"proof","authority":["send"]})
            with closing(Store(root)) as s:
                delivery.register_target(s,"work",HOST,PROJECT,IID,["test"])
                gl=FakeGitLab()
                gl.mr_state.update(state="merged",merge_commit_sha="d"*40)
                dep={"id":9,"status":"init","application":{"id":45104},
                     "pod_template":{"version":"d"*40+"-nyx"},"scale_instances":2}
                instance={"version":"d"*40+"-nyx","status":"Running","health":"healthy"}
                instances=[instance]
                def read(connector, operation, params):
                    if connector=="caster":
                        self.assertEqual(params,{"deployment_id":9})
                        return dep
                    self.assertEqual(params,{"app_id":"45104","zone":""})
                    return instances
                def callback():
                    return caster_observed.observe(s,"work","production",9,gl,read)
                self.assertEqual(caster_observed.preflight(s,"work","production","d"*40,gl)["app"],45104)
                with self.assertRaisesRegex(Conflict,"exact bound MR"):
                    caster_observed.preflight(s,"work","production","e"*40,gl)
                dep["application"]["id"]=44960
                with self.assertRaisesRegex(Conflict,"app and revision"):
                    callback()
                dep["application"]["id"]=45104
                dep["pod_template"]["version"]="e"*40+"-nyx"
                with self.assertRaisesRegex(Conflict,"app and revision"):
                    callback()
                dep["pod_template"]["version"]="d"*40+"-nyx"
                self.assertEqual(callback()["status"],"created")
                with patch("chief_time.followup.caster_observed.observe",side_effect=caster_observed.observe) as observe:
                    facts=pipeline_observed.current(s,"work")
                    self.assertIsNone(followup._read_release(s,"work",facts,gl))
                    observe.assert_not_called()
                observe = caster_observed.observe
                with patch("chief_time.followup.pipeline.project",return_value={"currentId":"production"}), \
                     patch("chief_time.followup.caster_observed.observe",
                           side_effect=lambda s,t,stage,run,transport: observe(s,t,stage,run,transport,read)) as poll:
                    self.assertEqual(followup._read_release(s,"work",facts,gl),{
                        "stage":"production","run":"caster:9","revision":"d"*40,"status":"created"})
                    poll.assert_called_once_with(s,"work","production",9,gl)
                dep["status"]="finished"
                self.assertEqual(callback()["status"],"deploying")
                instances.append(instance)
                self.assertTrue(callback()["changed"])
                replay=callback()
                self.assertFalse(replay["changed"])
                self.assertEqual(callback()["artifact"],replay["artifact"])
                # cf10045 requires an existing version of category report.
                # Check its exact old predicate before claiming rollback-safe.
                fact=pipeline_observed.current(s,"work")["production"]
                self.assertEqual(fact["artifact"],replay["artifact"])
                self.assertTrue(pipeline_observed._artifact(s,"work",fact["artifact"],"report"))
                p=web_api.get_state(s,"")["thread"]["pipeline"]
                self.assertEqual(p["delivery"]["status"],"live")
                self.assertEqual([x["status"] for x in p["stages"]],["pending"]*5)
                self.assertTrue(all(x["settled"] for x in s.rows("SELECT settled FROM inbox WHERE kind='pipeline.observed'")))

class StalePipelineCandidateTests(unittest.TestCase):
    def test_todo_completion_rejects_stale_pipeline_candidate(self):
        with TemporaryDirectory() as d:
            root = handoff.create(Path(d) / "goals", "task", "Rook", "Task",
                                  pipeline_id=pipeline.ROOK, owner_todo_id="work",
                                  initial_todo={"goal": "fix", "acceptance": "proof",
                                                "authority": ["send"]})
            with closing(Store(root)) as s:
                generation = s.activate(binding("chief", 1), auto=True)["generation"]
                todo = s.todo("work")
                with self.assertRaisesRegex(Conflict, "formal Pipeline acceptance: development"):
                    s.change_todo("work", todo["revision"], generation=generation,
                                  status="completed", evidence=["stale worker done"])
                self.assertEqual("pending", s.todo("work")["status"])

    def test_completed_stages_on_an_unsealed_candidate_cannot_complete_the_todo(self):
        stages = [{"id": stage["id"], "status": "completed"} for stage in pipeline.TEMPLATES[pipeline.ROOK]["stages"]]
        for sealed, expected in ((False, "pending"), (True, "completed")):
            with self.subTest(sealed=sealed), TemporaryDirectory() as d:
                root = handoff.create(Path(d) / "goals", "task", "Rook", "Task",
                                      pipeline_id=pipeline.ROOK, owner_todo_id="work",
                                      initial_todo={"goal": "fix", "acceptance": "proof",
                                                    "authority": ["send"]})
                with closing(Store(root)) as s:
                    generation = s.activate(binding("chief", 1), auto=True)["generation"]
                    view = {"stages": stages, "candidateIdentity": {"todoId": "work", "sealed": sealed,
                                                                    "candidate": "a" * 40}}
                    with patch.object(pipeline, "project", return_value=view):
                        change = lambda: s.change_todo("work", s.todo("work")["revision"], generation=generation,
                                                       status="completed", evidence=["worker done"])
                        if sealed:
                            change()
                            accept(s, "work")
                        else:
                            with self.assertRaisesRegex(Conflict, "every Pipeline stage sealed against the current candidate"):
                                change()
                    self.assertEqual(expected, s.todo("work")["status"])

    def test_a_standard_pipeline_completes_on_its_stages_without_candidate_sealing(self):
        with TemporaryDirectory() as d:
            root = handoff.create(Path(d) / "goals", "task", "Standard", "Task",
                                  pipeline_id=pipeline.DEFAULT, owner_todo_id="work",
                                  initial_todo={"goal": "fix", "acceptance": "proof",
                                                "authority": ["send"]})
            with closing(Store(root)) as s:
                generation = s.activate(binding("chief", 1), auto=True)["generation"]
                view = {"stages": [{"id": x["id"], "status": "completed"}
                                   for x in pipeline.TEMPLATES[pipeline.DEFAULT]["stages"]]}
                with patch.object(pipeline, "project", return_value=view):
                    s.change_todo("work", s.todo("work")["revision"], generation=generation,
                                  status="completed", evidence=["generic pipeline done"])
                    accept(s, "work")
                self.assertEqual("completed", s.todo("work")["status"])

    def test_a_pipeline_without_a_projection_cannot_complete_the_todo(self):
        with TemporaryDirectory() as d:
            root = handoff.create(Path(d) / "goals", "task", "Standard", "Task",
                                  pipeline_id=pipeline.DEFAULT, owner_todo_id="work",
                                  initial_todo={"goal": "fix", "acceptance": "proof",
                                                "authority": ["send"]})
            with closing(Store(root)) as s:
                generation = s.activate(binding("chief", 1), auto=True)["generation"]
                with patch.object(pipeline, "project", return_value=None):
                    with self.assertRaisesRegex(Conflict, "valid pinned Pipeline"):
                        s.change_todo("work", s.todo("work")["revision"], generation=generation,
                                      status="completed", evidence=["malformed projection"])
                self.assertEqual("pending", s.todo("work")["status"])
