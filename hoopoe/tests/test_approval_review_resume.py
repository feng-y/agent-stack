"""The native-driver path: exact approval → durable wake → candidate-bound Review."""
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from chief_time import cli, delivery, handoff, native_approval, pipeline, pipeline_proofs
from chief_time.bridge import HCError
from chief_time.store import Conflict, Store
from test_delivery import FakeGitLab, HOST, PROJECT, IID, binding
from test_delivery_continuation import installed_core
from test_lifecycle import FakeHC
import test_pipeline


class NativeHC(FakeHC):
    executable = "hc"
    def __init__(self):
        super().__init__()
        self.receipt = None
        self.keys = 0
        self.wakes = []

    def herdr_read(self, call, address, *flags):
        if call == "card" and address == "t-dev":
            return {"state":"ready","binding":"exact-request-binding","request_id":"r1",
                    "prompt":{"native_call_id":"c1","kind":"approval","tool":"Bash","command":"run fixture check"}}
        if call == "interaction-receipt":
            assert address == "t-dev" and flags == ("--binding=exact-request-binding","--request=r1")
            return {"receipt":self.receipt}
        raise AssertionError((call,address,flags))

    def herdr_respond(self, address, binding, request, decision):
        self.keys += 1
        if self.receipt is None:
            raise HCError("response lost","unconfirmed")
        return {**self.receipt,"submission":"hc_returned"},None

    def confirm(self, outcome="ran", binding="exact-request-binding"):
        self.receipt = {"binding":binding,"request_id":"r1","action":"approval",
                        "native_outcome":outcome,"native_result":{"ran":"confirmed","rejected":"declined"}[outcome]}

    def send(self, target, text, **kwargs):
        self.wakes.append(text)
        return {"started":True}


class ApprovalReviewResumeTests(unittest.TestCase):
    def setUp(self):
        td=TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.tmp=Path(td.name)
        root=handoff.create(self.tmp/"goals","task","Rook","Task",pipeline_id=pipeline.ROOK,owner_todo_id="work",
                            initial_todo={"goal":"fix fixture","acceptance":"fixture check passes",
                                          "authority":["worktree","launch","send"]})
        self.s=Store(root)
        self.addCleanup(self.s.close)
        self.h=NativeHC()
        self.gl=FakeGitLab()
        self.transport=self.gl
        self.dev=binding("t-dev",200)
        self.chief=binding("t-chief",100)
        self.path,self.sha=test_pipeline.DeliveryPipelineTests._worktree(self,self.s,str(self.tmp),"work")
        self.s.bind("work", self.dev, self.path)
        dev_member=self.s.row("SELECT worker_id FROM workers WHERE address='t-dev'")["worker_id"]
        self.h.add(self.dev,self.path,{"chief.profile":self.s.profile()["id"],"chief.member":dev_member,
                                       "chief.role":"worker","chief.todo":"work"})
        reviewer=binding("t-review",300)
        self.s.create_todo("reviewer","review","read only",["send"],auto=True)
        self.s.bind("reviewer",reviewer)
        owner=self.s.profile()["id"]
        self.h.add(self.chief,"/chief",{"chief.profile":owner,"chief.member":owner,"chief.role":"controller"})
        member=self.s.row("SELECT worker_id FROM workers WHERE address='t-review'")["worker_id"]
        self.h.add(reviewer,"/review",{"chief.profile":owner,"chief.member":member,"chief.role":"worker","chief.todo":"reviewer"})
        self.h.terminals["t-chief"]["status"]["state"]="idle"
        self.g=self.s.activate(self.chief,auto=True)["generation"]
        self.s.change_todo("work",self.s.todo("work")["revision"],mode="auto",status="active")
        self.h.terminals["t-review"]["status"]["state"]="done"
        delivery.register_target(self.s,"work",HOST,PROJECT,IID,["test","lint"])
        self.gl.set(self.sha)
        self.gl.mr_state["diff_refs"]["base_sha"]=self.s.row("SELECT base FROM worktrees WHERE path=?",(self.path,))["base"]
        cli.observe_workers(self.s,self.h)
        # Simulate the earlier dispatch wake being settled before this approval.
        prior=self.s.prepare_wake(self.g)
        if prior:
            self.s.delivery(prior,"awaiting",{})
            self.s.claim(prior,self.g)
            self.s.settle(prior,self.g,"previous dispatch")

    def call(self, cmd, *args, terminal="t-chief", ok=True):
        env={"HC_TERMINAL_ID":terminal}
        with patch.dict(os.environ,env), patch.object(cli,"HC",return_value=self.h), patch.object(delivery,"Transport",return_value=self.transport), patch.object(sys,"argv",["hoopoe-cli","--root",str(self.s.root),cmd,*args]), redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            rc=cli.main()
        if ok:
            self.assertIn(rc,(None,0),err.getvalue())
            return json.loads(out.getvalue())
        self.assertEqual(rc,2, out.getvalue())
        return json.loads(err.getvalue())["error"]

    def count(self):
        return self.s.row("SELECT COUNT(*) AS n FROM inbox WHERE kind='worker.approval_resolved'")["n"]

    def local_approval(self, decision="allow_once"):
        return self.call("grant-permission","--todo","work","--worker","t-dev","--request","r1","--decision",decision,
                         terminal="operator")

    def isolated_forge(self):
        mr = {**self.gl.mr_state, "iid":7, "web_url":"https://gitlab.example.test/team/repo/-/merge_requests/7"}
        delivery.register_target(self.s,"work","gitlab.example.test","team/repo",7,["test"])
        (self.tmp/"forge.json").write_text(json.dumps({"mr":mr}))
        fixture=Path(__file__).with_name("fixtures")/"gitlab-continuation.py"
        glab=self.tmp/"glab"
        glab.write_text(f"#!{sys.executable}\n"+fixture.read_text())
        glab.chmod(0o700)
        self.transport=delivery.GlabTransport(str(glab))
        mode=self.tmp/"mode"
        mode.write_text("exact")
        return mode

    def test_recovered_wake_reads_existing_mr_without_redispatching_stale_review(self):
        mode=self.isolated_forge()
        bound=handoff.meta(self.s.root)["pipeline"]
        report=self.tmp/"development.txt"
        report.write_text("fixture Development proof")
        artifact=self.s.pin_artifact("work",path=str(report),category="code",title="Development",
                                     created_by="user",pinned_by="user",source_kind="user_attach")["versionId"]
        proof=pipeline_proofs.attest(self.s,bound,"work","development",{
            "candidate":self.sha,"worktree":self.path,"artifact":artifact,"environment":"worktree","check_id":"fixture"})
        pipeline.record(self.s,bound,"work","development","completed",[proof["ref"]],self.g,self.s.todo("work")["revision"])
        pipeline.record(self.s,bound,"work","review","active",[],self.g,self.s.todo("work")["revision"])
        self.s.event("stale-review","work","timer.due",{})
        prior_actions=self.s.rows("SELECT id,state FROM actions")
        wake=self.s.prepare_wake(self.g)
        self.s.claim(wake,self.g,turn=0)
        workflow=("--generation",str(self.g),"--wake",wake)
        for turn, state in enumerate(("unreadable","merged"),1):
            mode.write_text(state)
            self.h.terminals["t-chief"]["turn"]=turn
            self.assertEqual(self.call("tick")["wake"],wake)
            expected="unconfirmed" if state=="unreadable" else "merged"
            self.assertIn(f"readback {expected}. Hold Review dispatch",self.h.wakes[-1])
            self.call("claim",wake,"--generation",str(self.g))
            failure=self.call("review-open","work","t-review",*workflow,ok=False)
            self.assertIn("fixture HTTP 502" if state=="unreadable" else "remote MR is merged",failure)
            result=self.call("review-status","work")
            self.assertEqual(result["target"]["mr"],7)
            self.assertEqual(result["forge"]["confirmed"],state=="merged")
            self.assertEqual(result["reviews"],[])
        self.assertEqual(result["forge"]["mergeCommit"],"d"*40)
        self.assertEqual(result["forge"]["candidate"],self.sha)
        self.assertEqual(len(self.h.wakes),2)  # The same Chief wake, no Worker send or launch.
        self.assertEqual(self.s.rows("SELECT id,state FROM actions"),prior_actions)
        self.assertEqual(self.s.row("SELECT settled FROM inbox WHERE id='stale-review'")["settled"],0)
        self.assertEqual([json.loads(line) for line in (self.tmp/"forge.log").read_text().splitlines()],
                         [["projects/team%2Frepo/merge_requests/7"]]*4)
        env={**os.environ,"CHIEF_TIME_CATALOG":str(self.s.root.parent),
             "HOOPOE_NATIVE_RUNTIME_SOCKET":str(self.tmp/"no-native.sock"),"CHIEF_HC":str(self.tmp/"no-hc"),
             "HOOPOE_PEERS":str(self.tmp/"peers.json")}
        with installed_core(env) as (_, state):
            projected=state()["thread"]["pipeline"]
        self.assertEqual(projected["stages"][3]["observed"],result["forge"])
        self.assertEqual([stage["status"] for stage in projected["stages"]],
                         ["completed","active","pending","pending","pending"])
        self.assertTrue(all("receipt" not in stage for stage in projected["stages"][1:]))

    def test_native_tick_recovers_a_late_exact_receipt_and_scoped_cli_requests_review(self):
        forge_mode=self.isolated_forge()
        self.assertEqual(self.local_approval()["state"],"unknown")
        self.assertEqual(self.count(),0)
        self.h.confirm()
        result=cli.tick(self.s,self.h)
        self.assertEqual(result["state"],"wake")
        wake=self.s.open_wake()["id"]
        self.assertEqual(self.s.events_for(wake)[0]["kind"],"worker.approval_resolved")
        self.assertEqual(self.count(),1)
        self.s.claim(wake,self.g)
        workflow=("--generation",str(self.g),"--wake",wake)
        self.assertIn("Development proof",self.call("review-open","work","t-review",*workflow,ok=False))
        self.assertEqual(len(self.h.wakes),1)

        # A real local check report is pinned by the coordinator, not claimed by the approval.
        report=self.tmp/"check.log"
        check=subprocess.run(["git","diff","--check"],cwd=self.path,check=True,capture_output=True)
        report.write_text(f"git diff --check: exit={check.returncode}, candidate={self.sha}\n")
        v=self.s.pin_artifact("work",path=str(report),title="git-diff-check",category="code",generation=self.g)["versionId"]
        proof=self.tmp/"proof.json"
        proof.write_text(json.dumps({"candidate":self.sha,"artifact":v,"check_id":"git-diff-check",
                                     "environment":"worktree","worktree":self.path}))
        wrong=("--generation",str(self.g),"--wake","wrong")
        self.assertIn("current claimed wake",self.call("pipeline-receipt","work","development",str(proof),*wrong,ok=False))
        self.assertIn("limited to Development",self.call("pipeline-receipt","work","multica",str(proof),*workflow,ok=False))
        receipt=self.call("pipeline-receipt","work","development",str(proof),*workflow)
        revision=str(self.s.todo("work")["revision"])
        result=self.call("pipeline-enter-review","work","--receipt",receipt["ref"],"--revision",revision,*workflow)
        self.assertEqual([s["status"] for s in result["pipeline"]["stages"]],["completed","active","pending","pending","pending"])
        self.assertIn("implementation member",self.call("review-open","work","t-dev",*workflow,ok=False))
        r=self.call("review-open","work","t-review",*workflow)
        self.assertIn(self.sha,r["request"])
        self.assertEqual(self.call("review-open","work","t-review",*workflow)["id"],r["id"])
        dispatch=(*workflow,"--revision",str(self.s.todo("reviewer")["revision"]),
                  "--intent-ref","review:"+r["id"]+":"+self.sha)
        sent=self.call("send","reviewer","t-review",r["request"],*dispatch)
        self.assertEqual(sent["state"],"confirmed")
        self.assertIn("already confirmed",self.call("send","reviewer","t-review",r["request"],*dispatch,ok=False))
        forge_mode.write_text("unreadable")
        self.assertIn("fixture HTTP 502",self.call("send","reviewer","t-review",r["request"],*dispatch,ok=False))
        forge_mode.write_text("merged")
        self.assertIn("remote MR is merged",self.call("send","reviewer","t-review",r["request"],*dispatch,ok=False))
        self.assertEqual(len(self.h.wakes),2)
        forge_mode.write_text("wrong")
        self.assertIn("Development proof",self.call("review-open","work","t-review",*workflow,ok=False))
        self.assertEqual(self.gl.merges(),[])
        self.assertEqual(self.h.keys,1)

    def test_crash_after_confirmation_recovers_once_never_resends(self):
        self.h.confirm(outcome="rejected")
        with patch.object(native_approval,"_publish",side_effect=RuntimeError("simulated exit before inbox write")):
            with self.assertRaisesRegex(RuntimeError,"simulated exit"):
                native_approval.decide(self.s,self.h,"work","t-dev","r1","deny")
        self.assertEqual(self.count(),0)
        with closing(Store(self.s.root)) as restarted:
            native_approval.reconcile(restarted,self.h)
            native_approval.reconcile(restarted,self.h)
        receipt=self.local_approval("deny")
        self.assertEqual((receipt["nativeOutcome"], self.count(), self.h.keys),("rejected",1,1))

    def test_receipt_for_another_native_binding_does_not_wake_or_resend(self):
        self.h.confirm(binding="different-native-call")
        self.assertEqual(self.local_approval()["state"],"unknown")
        native_approval.reconcile(self.s,self.h)
        self.assertEqual((self.count(),self.h.keys),(0,1))
