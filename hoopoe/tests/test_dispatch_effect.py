"""Counterexamples of hoopoe/docs/superagent-delivery-driving.md on the `hoopoe.dispatch` Effect path."""
from contextlib import closing
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from chief_time import delivery, followup, handoff, native_execution, native_pipeline, pipeline, superagent_bridge
from chief_time.store import Conflict, Store
from test_delivery import FakeGitLab, HOST, IID, PROJECT
import test_native_pipeline as native


# What superagent-host/supervision.ts sends of each dispatch; dispatch.test.ts holds it to this list.
WIRE = ("operationId", "state", "receipt", "error", "authorization", "input")


def on_the_wire(effects):
    return [{**{k: e[k] for k in WIRE if k in e}, "input": {k: v for k, v in e["input"].items() if k != "text"}} for e in effects]


class DispatchEffectTest(unittest.TestCase):
    def goal(self, d, pipeline_id=pipeline.DEFAULT, **pinned):
        """A started plan whose Development turn was dispatched once and has settled on the host."""
        self.agent = native.SuperAgent(self)
        s, sha, plan = native.NativePipelineTest().fixture(d, pipeline_id)
        self.addCleanup(s.close)
        plan.update(pinned)
        self.socket, self.wire = str(Path(d)/"native.sock"), native.Wire(sha)
        for name, double in (("configured_socket", lambda: self.socket), ("local_request", lambda _, req: self.wire(req))):
            patcher = patch.object(native_execution, name, double)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.assertEqual(self.step(s, plan)["state"], "dispatch_pending")
        return s, sha, plan

    def step(self, s, plan, **options):
        return native_pipeline.step(s, "work", plan, self.wire, socket_path=self.socket, **options)

    def check(self, s, event):
        """One control event through the follow-up, as the host handles it: the intent is recorded, not yet executed."""
        self.agent.dispatching = False
        result = followup.reconcile(s, s.profile()["id"], "work", event, time.time()+60,
                                    on_the_wire(self.agent.dispatches(s, "work")))
        self.agent.record(s, result)
        return result

    def turn(self, index=-1):
        task = self.wire.sends[index]
        return task, self.wire.sessions[task]["turns"][-1]

    def settled(self, index=-1):
        task, turn = self.turn(index)
        return followup.receipt_id(task, turn["id"])

    def stages(self, s):
        return [stage["status"] for stage in pipeline.project(s, handoff.meta(s.root)["pipeline"])["stages"]]

    def test_a_replayed_settled_receipt_advances_once_and_the_next_dispatch_has_one_intent_and_one_submit(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            receipt = self.settled()
            first = self.check(s, receipt)
            self.assertEqual(first["advanced"], ["implementation"])
            self.assertEqual(first["intent"]["input"]["stage"], "verification", "the receipt itself proposes the next dispatch")
            self.assertNotIn("intent", self.check(s, receipt), "the next dispatch is already recorded")
            self.assertNotIn("intent", self.check(s, "timer:hoopoe.followup:1"))
            self.assertEqual(len(self.wire.sends), 1, "the decider itself sends nothing")
            self.agent.dispatch_effects(s, self.wire)
            self.agent.dispatch_effects(s, self.wire)
            self.assertEqual(len(self.wire.sends), 2)
            self.assertEqual([r["state"] for r in self.agent.records], ["confirmed", "confirmed"])
            self.assertEqual(len(s.rows("SELECT id FROM inbox WHERE kind='pipeline.native_verified'")), 1)
            self.assertFalse(s.rows("SELECT id FROM inbox WHERE kind=? AND json_extract(payload,'$.intent') IS NOT NULL",
                                    (followup.KIND,)), "the follow-up row keeps no copy of the dispatch")

    def test_receipts_alone_drive_every_native_stage_without_a_fallback_timer(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            first = self.check(s, self.settled())
            self.assertEqual((first["advanced"], first["intent"]["input"]["stage"]), (["implementation"], "verification"))
            self.agent.dispatch_effects(s, self.wire)
            last = self.check(s, self.settled())
            self.assertEqual((last["advanced"], "intent" in last), (["verification"], False))
            self.assertEqual(self.stages(s), ["completed", "completed", "pending"])
            self.assertEqual(self.checkpoint(s), "verified")
            self.assertEqual([e["kind"] for e in s.pending_events() if e["kind"].startswith("pipeline.")],
                             ["pipeline.native_verified"])
            self.assertEqual(len(self.wire.sends), 2)

    def test_a_restart_before_the_intent_is_recorded_proposes_the_same_dispatch_from_the_same_receipt(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            receipt, profile = self.settled(), s.profile()["id"]
            self.agent.dispatching = False
            # The host dies after Core answered: SuperAgent recorded nothing and delivers the receipt again.
            lost = followup.reconcile(s, profile, "work", receipt, time.time()+60,
                                    on_the_wire(self.agent.dispatches(s, "work")))
            with closing(Store(s.root)) as restarted:
                again = self.check(restarted, receipt)
                self.assertEqual(again["intent"], lost["intent"])
                self.assertNotIn("intent", self.check(restarted, receipt))
                for _ in range(2):
                    self.agent.dispatch_effects(restarted, self.wire)
                self.assertEqual(self.stages(restarted), ["completed", "active", "pending"])
                self.assertEqual(self.check(restarted, self.settled())["advanced"], ["verification"])
                self.assertEqual(len(restarted.rows("SELECT id FROM inbox WHERE kind='pipeline.native_verified'")), 2)
            self.assertEqual([r["state"] for r in self.agent.records], ["confirmed", "confirmed"])
            self.assertEqual(len(self.wire.sends), 2)

    def test_a_manual_profile_refuses_the_native_pipeline_instead_of_leaving_a_pending_dispatch(self):
        with TemporaryDirectory() as d:
            s, _, plan = native.NativePipelineTest().fixture(d, pipeline.DEFAULT)
            self.addCleanup(s.close)
            self.socket, self.wire = str(Path(d)/"native.sock"), native.Wire("unused")
            s.set_mode("manual")
            with self.assertRaisesRegex(Conflict, "native Pipeline runs only while the Profile is in auto mode"):
                self.step(s, plan, operator=True)
            self.assertEqual(self.wire.sends, [])

    def test_a_receipt_and_the_fallback_timer_in_one_batch_start_one_dispatch(self):
        # Whichever comes first both seals the stage and proposes the next dispatch; the other changes nothing.
        for order in (("receipt", "timer"), ("timer", "receipt")):
            with self.subTest(order=order), TemporaryDirectory() as d:
                s, _, _ = self.goal(d)
                events = {"receipt": self.settled(), "timer": "timer:hoopoe.followup:1"}
                batch = [self.check(s, events[name]) for name in order] + [self.check(s, "timer:hoopoe.followup:2")]
                self.assertEqual([r["advanced"] for r in batch], [["implementation"], [], []])
                self.assertEqual(["intent" in r for r in batch], [True, False, False])
                self.assertEqual(len(self.wire.sends), 1, "nothing is sent while the batch is handled")
                self.agent.dispatch_effects(s, self.wire)
                self.assertEqual(len(self.wire.sends), 2)
                self.assertEqual(len({r["operationId"] for r in self.agent.records}), 2)
                self.assertEqual(self.check(s, self.settled())["advanced"], ["verification"])
                self.assertEqual(len(self.wire.sends), 2)

    def checkpoint(self, s):
        return s.row("SELECT json_extract(payload,'$.checkpoint.state') AS state FROM inbox WHERE id='native-pipeline:work'")["state"]

    def test_a_late_receipt_of_an_earlier_dispatch_changes_no_stage(self):
        with TemporaryDirectory() as d:
            s, _, plan = self.goal(d)
            stale = self.settled()
            self.step(s, plan)
            self.step(s, plan)
            self.turn()[1].update(state="received", outcome=None)
            before = self.stages(s)
            late = self.check(s, stale)
            self.assertEqual((late["advanced"], late["turn"]), ([], self.turn()[1]["id"]))
            self.assertEqual(self.stages(s), before)
            self.assertEqual(before, ["completed", "active", "pending"])
            self.assertEqual((len(self.wire.sends), len(self.agent.records)), (2, 2))

    def test_a_receipt_naming_another_task_or_turn_changes_nothing(self):
        with TemporaryDirectory() as d:
            s, _, _ = self.goal(d)
            task, turn = self.turn()
            turn.update(state="received", outcome=None)
            for event in (followup.receipt_id("another-profile:another", turn["id"]), followup.receipt_id(task, "pipeline-other-review")):
                with self.subTest(event=event):
                    got = self.check(s, event)
                    self.assertEqual((got["advanced"], got["turn"]), ([], turn["id"]))
            self.assertEqual(self.stages(s), ["active", "pending", "pending"])
            self.assertFalse(s.rows("SELECT id FROM inbox WHERE kind='pipeline.native_verified'"))
            self.assertEqual((len(self.wire.sends), len(self.agent.records)), (1, 1))

    def test_a_lost_dispatch_stays_unknown_is_probed_and_is_never_resent(self):
        with TemporaryDirectory() as d:
            self.agent = native.SuperAgent(self)
            s, sha, plan = native.NativePipelineTest().fixture(d, pipeline.DEFAULT)
            self.addCleanup(s.close)
            self.socket, self.wire = str(Path(d)/"native.sock"), native.Wire(sha)

            def lost(req):
                if req["op"] == "submit":
                    raise Conflict("native command result unconfirmed; inspect before acting again")
                return self.wire(req)

            first = native_pipeline.step(s, "work", plan, lost, socket_path=self.socket)
            self.assertEqual(first["state"], "dispatch_pending")
            record, = self.agent.records
            self.assertEqual(record["state"], "unknown")
            with patch.object(native_execution, "configured_socket", lambda: self.socket), \
                    patch.object(native_execution, "local_request", lambda _, req: self.wire(req)):
                request = {"root": str(s.root), "todo": "work", "input": record["input"], "authorization": record["authorization"]}
                self.assertEqual(superagent_bridge.dispatch_status(request), {"status": "unknown"})
                for tick in range(3):
                    waiting = self.check(s, "timer:hoopoe.followup:%d" % tick)
                    self.assertEqual(waiting["reason"], "original native dispatch unconfirmed")
                    self.assertNotIn("intent", waiting)
                    self.agent.dispatch_effects(s, self.wire)
                got = self.step(s, plan)
                self.assertEqual((got["state"], got["reason"]), ("waiting_native_receipt", "original native dispatch unconfirmed"))
                self.assertEqual((self.wire.sends, len(self.agent.records), record["state"]), ([], 1, "unknown"))
                self.assertEqual(self.stages(s), ["active", "pending", "pending"])
                # Only the host showing the original turn settles the dispatch.
                session = self.wire.sessions[record["input"]["task"]]
                session["task"]["session"] = "fixture-late"
                session["turns"].append({"id": record["input"]["turn"], "state": "settled", "outcome": "succeeded", "response": "done"})
                self.assertEqual(superagent_bridge.dispatch_status(request)["receipt"]["turn"], record["input"]["turn"])
                self.agent.dispatch_effects(s, self.wire)
                self.assertEqual(record["state"], "confirmed")
                self.assertEqual(self.step(s, plan)["state"], "stage_completed")
                self.assertEqual(self.wire.sends, [])

    def test_a_review_pass_for_the_candidate_before_the_repair_certifies_nothing(self):
        with TemporaryDirectory() as d:
            s, a, plan = self.goal(d, pipeline.ROOK, repair_rounds=1)
            forge = FakeGitLab()
            original = self.step(s, plan)["pipeline"]["stages"][0]["receipt"]
            delivery.register_target(s, "work", HOST, PROJECT, IID, ["test"])
            forge.set(a)
            forge.mr_state["diff_refs"]["base_sha"] = original["base"]
            self.step(s, plan, transport=forge)
            self.turn()[1]["response"] = "Exact reproduced problem\nREVIEW-FAIL " + a
            self.assertEqual(self.step(s, plan, transport=forge)["state"], "repair_queued")
            self.step(s, plan, transport=forge)
            scope = Path(plan["worktree"])
            (scope/"repair.txt").write_text("repaired\n")
            subprocess.run(["git", "add", "repair.txt"], cwd=scope, check=True)
            subprocess.run(["git", "commit", "-m", "repair"], cwd=scope, check=True, capture_output=True)
            b = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=scope, text=True).strip()
            self.assertEqual(self.step(s, plan, transport=forge)["pipeline"]["stages"][0]["receipt"]["candidate"], b)
            forge.set(b)
            forge.mr_state["diff_refs"]["base_sha"] = original["base"]
            self.step(s, plan, transport=forge)
            self.assertEqual(self.turn()[1]["response"].splitlines()[-1], "REVIEW-PASS " + a)
            got = self.step(s, plan, transport=forge)
            self.assertEqual((got["state"], got["reason"]),
                             ("blocked", "independent Review did not return a valid verdict for this candidate"))
            self.assertNotEqual(self.stages(s)[1], "completed")
            self.assertFalse(s.rows("SELECT id FROM delivery_reviews WHERE todo_id='work' AND state='passed'"))
            self.assertEqual(len(self.wire.sends), 4)


if __name__ == "__main__":
    unittest.main()
