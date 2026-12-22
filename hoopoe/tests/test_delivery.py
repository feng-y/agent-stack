import contextlib
import copy
import io
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import goal_fixture
from chief_time.store import Store, Conflict, now, encode
from chief_time import delivery as d
from chief_time import cli
from chief_time import group as g
from chief_time import acceptance
from goal_fixture import accept

HOST, PROJECT, IID = "gitlab.example.test", "team/app", 7
A, B = "a" * 40, "b" * 40


def binding(address, pid, session=None):
    return {"address": address, "core": "core-test", "created_ms": 1, "pid": pid,
            "foreground_pid": pid, "app": "claude-code", "session": session}


class FakeGitLab:
    """In-memory GitLab MR/pipeline/merge semantics; records every call."""

    def __init__(self):
        self.calls = []
        self.merge_error = None
        self.dates = {}
        self.set(A)

    def set(self, sha, status="success", jobs=("test", "lint")):
        self.mr_state = {"iid": IID, "state": "opened", "sha": sha, "target_branch": "main",
                         "web_url": f"https://{HOST}/{PROJECT}/-/merge_requests/{IID}",
                         "diff_refs": {"base_sha": "c" * 40, "head_sha": sha, "start_sha": "c" * 40},
                         "detailed_merge_status": "mergeable", "head_pipeline": {"id": 50, "sha": sha},
                         "merge_commit_sha": None}
        self.job_list = [{"id": 900 + i, "name": n, "status": status, "pipeline": {"id": 50}, "commit": {"id": sha}}
                         for i, n in enumerate(jobs)]

    def mr(self, host, project, iid):
        self.calls.append(("mr", host, project, iid))
        return copy.deepcopy(self.mr_state)

    def committed(self, host, project, sha):
        """A head no test dated was committed just now."""
        return datetime.fromtimestamp(self.dates.get(sha, time.time() + 1), timezone.utc).isoformat().replace("+00:00", "Z")

    def jobs(self, host, project, pipeline_id):
        self.calls.append(("jobs", pipeline_id))
        return copy.deepcopy(self.job_list)

    def merge(self, host, project, iid, sha):
        self.calls.append(("merge", host, project, iid, sha))
        if self.merge_error:
            raise self.merge_error
        if sha != self.mr_state["sha"]:
            return 409, {"message": "SHA does not match HEAD of source branch"}
        self.mr_state.update(state="merged", merge_commit_sha="d" * 40)
        return 200, copy.deepcopy(self.mr_state)

    def merges(self):
        return [c for c in self.calls if c[0] == "merge"]


class DeliveryCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = Store(self.tmp.name)
        self.s.db.executescript(d.DDL)
        self.g = self.s.activate(binding("t1", 100), auto=True)["generation"]
        self.s.create_todo("impl", "ship feature", "tests pass", ["send", "launch"], auto=True)
        self.s.create_todo("rev", "review deliveries", "independent verdicts", ["send"], auto=True)
        self.grant_merge()
        self.s.bind("impl", binding("t2", 200))
        self.s.bind("rev", binding("t3", 300))
        self.impl = self.worker("t2")
        self.reviewer = self.worker("t3")

    def tearDown(self):
        self.s.close()
        self.tmp.cleanup()

    def grant_merge(self, authority=("send", "launch", "merge")):
        # Main's CLI grants the separate "merge" scope; stand in for it here.
        goal_fixture.grant(self.s, "impl", authority)

    def worker(self, address):
        return self.s.row("SELECT worker_id FROM workers WHERE address=?", (address,))["worker_id"]

    def post(self, address, body, kind="native_reply"):
        m = next(m for m in g.members(self.s) if m["address"] == address)
        mid = uuid.uuid4().hex
        self.s.capture_group(m, [{"id": mid, "kind": kind, "body": body, "created": now(), "source": "fixture"}])
        return mid

    def verdict(self, review, sha, word):
        return f"checked it\n[chief-review:{review['id']} sha={sha} verdict={word}]"

    def passed(self):
        r = d.open_review(self.s, self.gl, "impl", self.reviewer)
        mid = self.post("t3", self.verdict(r, A, "pass"))
        self.assertEqual([{"review": r["id"], "state": "passed", "message_id": mid}], d.collect_verdicts(self.s))
        return r

    def action(self, key):
        return self.s.row("SELECT * FROM actions WHERE id=?", (key,))


class DeliveryTests(DeliveryCase):
    def setUp(self):
        super().setUp()
        self.gl = FakeGitLab()
        d.register_target(self.s, "impl", HOST, PROJECT, IID, ["test", "lint"])

    def test_target_must_be_exact_and_user_registered(self):
        for host, project, mr in (("https://gitlab.example.test", PROJECT, 1), ("gitlab.example.test:8443", PROJECT, 1),
                                  (HOST, "app", 1), (HOST, "team/../x", 1), (HOST, PROJECT, 0), (HOST, PROJECT, "7")):
            with self.assertRaises(Conflict):
                d.register_target(self.s, "rev", host, project, mr, ["test"])
        with self.assertRaises(Conflict):
            d.register_target(self.s, "rev", HOST, PROJECT, IID, ["test"])  # MR belongs to impl
        with self.assertRaises(Conflict):
            d.register_target(self.s, "rev", HOST, PROJECT, 8, [])
        with self.assertRaisesRegex(Conflict, "no user-registered"):
            d.open_review(self.s, self.gl, "rev", self.impl)
        self.gl.mr_state["web_url"] = f"https://{HOST}/other/app/-/merge_requests/{IID}"
        with self.assertRaisesRegex(Conflict, "not the registered"):
            d.open_review(self.s, self.gl, "impl", self.reviewer)

    def test_reviewer_must_be_bound_and_independent(self):
        for who in (self.impl, "w-unknown"):
            with self.assertRaises(Conflict):
                d.open_review(self.s, self.gl, "impl", who)
        # The implementation process released and rebound under a new Worker id is still the implementer.
        self.s.unbind("impl", "t2")
        self.s.bind("rev", binding("t2", 200))
        with self.assertRaisesRegex(Conflict, "implementation member"):
            d.open_review(self.s, self.gl, "impl", self.worker("t2"))
        self.assertEqual(0, self.s.row("SELECT count(*) n FROM delivery_reviews")["n"])

    def test_verdict_only_from_reviewer_message_with_exact_review_and_sha(self):
        r = d.open_review(self.s, self.gl, "impl", self.reviewer)
        self.assertIn(f"sha={A} verdict=<pass|fail>", r["request"])
        self.post("t2", self.verdict(r, A, "pass"))  # implementer cannot self-approve
        self.post("t3", self.verdict(r, B, "pass"))  # stale/other SHA
        self.post("t3", self.verdict({"id": "f" * 32}, A, "pass"))  # other review
        self.post("t3", self.verdict(r, A, "pass") + "\n" + self.verdict(r, A, "fail"))  # ambiguous
        self.post("t3", self.verdict(r, A, "pass") + "\n" + self.verdict(r, A, "pass"))
        self.post("t3", "Quoted inline: " + self.verdict(r, A, "pass").splitlines()[-1])
        self.post("t3", r["request"])  # echoing the template is not a verdict
        self.assertEqual([], d.collect_verdicts(self.s))
        mid = self.post("t3", self.verdict(r, A, "pass") + "\nFollow-up remarks.", kind="worker_post")
        self.assertEqual([{"review": r["id"], "state": "passed", "message_id": mid}], d.collect_verdicts(self.s))
        self.assertEqual(1, self.s.row("SELECT count(*) n FROM inbox WHERE kind='review.verdict'")["n"])

    def test_failed_review_blocks_merge_and_same_candidate_reshopping(self):
        r = d.open_review(self.s, self.gl, "impl", self.reviewer)
        self.post("t3", self.verdict(r, A, "fail"))
        self.assertEqual("failed", d.collect_verdicts(self.s)[0]["state"])
        with self.assertRaisesRegex(Conflict, "no passed independent review"):
            d.merge(self.s, self.gl, self.g, "impl")
        with self.assertRaisesRegex(Conflict, "failed independent review"):
            d.open_review(self.s, self.gl, "impl", self.reviewer)
        self.gl.set(B)  # a new head may be reviewed again
        self.assertEqual(B, d.open_review(self.s, self.gl, "impl", self.reviewer)["head_sha"])
        self.assertEqual([], self.gl.merges())

    def test_head_target_contract_or_registration_change_invalidates(self):
        r = self.passed()
        self.gl.set(B)
        with self.assertRaisesRegex(Conflict, "no passed"):
            d.merge(self.s, self.gl, self.g, "impl")
        self.assertEqual("invalidated", self.s.row("SELECT state FROM delivery_reviews WHERE id=?", (r["id"],))["state"])
        self.gl.set(A)
        self.passed()
        self.gl.mr_state["target_branch"] = "release"
        d.refresh(self.s, self.gl, "impl")
        self.assertIsNone(self.s.row("SELECT id FROM delivery_reviews WHERE state='passed'"))
        self.gl.set(A)
        r = d.open_review(self.s, self.gl, "impl", self.reviewer)
        t = self.s.todo("impl")
        self.s.change_todo("impl", t["revision"], acceptance="tests and docs pass")
        self.post("t3", self.verdict(r, A, "pass"))
        self.assertEqual([], d.collect_verdicts(self.s))
        self.assertEqual("invalidated", self.s.row("SELECT state FROM delivery_reviews WHERE id=?", (r["id"],))["state"])
        self.passed()
        d.register_target(self.s, "impl", HOST, PROJECT, IID, ["test"])
        self.assertIsNone(self.s.row("SELECT id FROM delivery_reviews WHERE state='passed'"))
        self.assertEqual([], self.gl.merges())

    def test_candidate_change_supersedes_the_stale_merge_ask(self):
        r = self.passed()
        t = self.s.todo("impl")
        asked = self.s.ask("impl", t["revision"], self.g, "Merge candidate A?", "checklist: review A passed", ["Merge"], kind="merge")
        self.gl.set(B)
        d.refresh(self.s, self.gl, "impl")
        self.assertEqual("invalidated", self.s.row("SELECT state FROM delivery_reviews WHERE id=?", (r["id"],))["state"])
        self.assertEqual("superseded", self.s.row("SELECT state FROM decisions WHERE id=?", (asked["decision_id"],))["state"])
        self.assertEqual([], self.s.open_decisions("impl"))
        todo = self.s.todo("impl")
        self.assertIsNone(todo["decision"])
        self.assertIsNone(todo["decision_id"])
        self.assertNotEqual("blocked", todo["status"])
        self.assertEqual(1, self.s.row("SELECT count(*) n FROM outbox WHERE kind='decision.superseded'")["n"])
        self.assertEqual(B, d.open_review(self.s, self.gl, "impl", self.reviewer)["head_sha"])

    def test_candidate_change_keeps_a_product_scope_ask(self):
        # A candidate change voids the merge authorization, not the user's product decision.
        r = self.passed()
        t = self.s.todo("impl")
        merge = self.s.ask("impl", t["revision"], self.g, "Merge candidate A?",
                           "checklist: review A passed", ["Merge"], kind="merge")
        t = self.s.todo("impl")
        self.s.ask("impl", t["revision"], self.g, "Should this merge keep the old export format?",
                   "The user owns this scope decision.", ["Yes", "No"])
        scope_id = self.s.row("SELECT id FROM decisions WHERE question=? AND state='open'",
                              ("Should this merge keep the old export format?",))["id"]
        self.gl.set(B)
        d.refresh(self.s, self.gl, "impl")
        self.assertEqual("invalidated", self.s.row("SELECT state FROM delivery_reviews WHERE id=?", (r["id"],))["state"])
        self.assertEqual("superseded", self.s.row("SELECT state FROM decisions WHERE id=?", (merge["decision_id"],))["state"])
        self.assertEqual("open", self.s.row("SELECT state FROM decisions WHERE id=?", (scope_id,))["state"])
        todo = self.s.todo("impl")
        self.assertEqual(scope_id, todo["decision_id"])
        self.assertEqual("blocked", todo["status"])
        self.assertEqual([scope_id], [x["id"] for x in self.s.open_decisions("impl")])
        self.assertEqual(B, d.open_review(self.s, self.gl, "impl", self.reviewer)["head_sha"])

    def test_candidate_change_supersedes_a_legacy_unmarked_merge_ask(self):
        r = self.passed()
        t = self.s.todo("impl")
        asked = self.s.ask("impl", t["revision"], self.g, "Merge candidate A?", "checklist: review A passed", ["Merge"], kind="merge")
        self.s.db.execute("UPDATE decisions SET basis=? WHERE id=?", ("checklist: review A passed", asked["decision_id"]))
        self.gl.set(B)
        d.refresh(self.s, self.gl, "impl")
        self.assertEqual("invalidated", self.s.row("SELECT state FROM delivery_reviews WHERE id=?", (r["id"],))["state"])
        self.assertEqual("superseded", self.s.row("SELECT state FROM decisions WHERE id=?", (asked["decision_id"],))["state"])
        self.assertEqual([], self.s.open_decisions("impl"))

    def test_legacy_fallback_keeps_a_marked_merge_worded_product_ask(self):
        self.passed()
        self.s.ask("impl", self.s.todo("impl")["revision"], self.g,
                   "Should this merge keep the old export format?", "user decides", ["Yes"])
        product_id = self.s.row("SELECT id FROM decisions WHERE question=?",
                                ("Should this merge keep the old export format?",))["id"]
        t = self.s.todo("impl")
        self.s.ask("impl", t["revision"], self.g, "Merge candidate A?", "ready", ["Merge"], kind="merge")
        legacy_id = self.s.row("SELECT id FROM decisions WHERE question=?",
                               ("Merge candidate A?",))["id"]
        self.s.db.execute("UPDATE decisions SET basis='ready' WHERE id=?", (legacy_id,))
        self.gl.set(B)
        d.refresh(self.s, self.gl, "impl")
        self.assertEqual("open", self.s.row("SELECT state FROM decisions WHERE id=?", (product_id,))["state"])
        self.assertEqual("superseded", self.s.row("SELECT state FROM decisions WHERE id=?", (legacy_id,))["state"])
        self.assertEqual(product_id, self.s.todo("impl")["decision_id"])

    def test_update_supersedes_only_the_merge_ask_in_one_transaction(self):
        self.passed()
        t = self.s.todo("impl")
        merge = self.s.ask("impl", t["revision"], self.g, "Merge candidate A?", "ready", kind="merge")
        t = self.s.todo("impl")
        self.s.ask("impl", t["revision"], self.g, "Should the product scope expand?", "user decides", ["Yes"])
        scope_id = self.s.row("SELECT id FROM decisions WHERE question=? AND state='open'",
                              ("Should the product scope expand?",))["id"]
        t = self.s.todo("impl")
        self.s.change_todo("impl", t["revision"], next_action="recheck candidate",
                           supersede_decision=True, decision_kind="merge", decision_reason="merge Ask is stale")
        self.assertEqual("superseded", self.s.row("SELECT state FROM decisions WHERE id=?", (merge["decision_id"],))["state"])
        self.assertEqual("open", self.s.row("SELECT state FROM decisions WHERE id=?", (scope_id,))["state"])
        self.assertEqual(scope_id, self.s.todo("impl")["decision_id"])
        self.assertEqual("recheck candidate", self.s.todo("impl")["next_action"])

    def test_unreadable_checks_keep_the_merge_ask(self):
        # A transport failure is not a failed gate; do not turn it into a lost user decision.
        self.passed()
        ask = self.s.ask("impl", self.s.todo("impl")["revision"], self.g, "Merge candidate A?", "ready", kind="merge")
        self.gl.jobs = mock.Mock(side_effect=d.TransportError("HTTP 502"))
        with self.assertRaisesRegex(Conflict, "cannot read required checks"):
            d.merge(self.s, self.gl, self.g, "impl")
        self.assertEqual("open", self.s.row("SELECT state FROM decisions WHERE id=?", (ask["decision_id"],))["state"])

    def test_update_cli_supersedes_only_the_merge_ask(self):
        self.passed()
        t = self.s.todo("impl")
        merge = self.s.ask("impl", t["revision"], self.g, "Merge candidate A?", "ready", kind="merge")
        t = self.s.todo("impl")
        self.s.ask("impl", t["revision"], self.g, "Should the product scope expand?", "user decides", ["Yes"])
        scope_id = self.s.row("SELECT id FROM decisions WHERE question=? AND state='open'",
                              ("Should the product scope expand?",))["id"]
        rev = self.s.todo("impl")["revision"]
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
        p = subprocess.run([sys.executable, "-m", "chief_time", "--root", self.tmp.name,
                            "update", "impl", "--revision", str(rev), "--supersede-decision",
                            "--decision-kind", "merge", "--decision-reason", "merge Ask is stale"],
                           capture_output=True, text=True, env=env)
        self.assertEqual(0, p.returncode, p.stderr)
        self.assertEqual("superseded", self.s.row("SELECT state FROM decisions WHERE id=?", (merge["decision_id"],))["state"])
        self.assertEqual("open", self.s.row("SELECT state FROM decisions WHERE id=?", (scope_id,))["state"])
        self.assertEqual(scope_id, self.s.todo("impl")["decision_id"])

    def test_failed_required_checks_supersede_the_merge_ask(self):
        self.passed()
        self.s.ask("impl", self.s.todo("impl")["revision"], self.g, "Merge candidate A?", "All gates checked on A.", kind="merge")
        self.assertEqual(len(self.s.open_decisions("impl")), 1)
        self.gl.set(A, status="failed")
        with self.assertRaisesRegex(Conflict, "required check"):
            d.merge(self.s, self.gl, self.g, "impl")
        self.assertEqual(self.s.open_decisions("impl"), [])
        self.assertIsNone(self.s.todo("impl")["decision"])
        self.assertTrue(self.s.row("SELECT 1 FROM outbox WHERE id LIKE 'superseded:%'"))

    def test_dependent_mr_cannot_merge_before_its_prerequisite(self):
        # Real !463/!466 shape: green local checks do not excuse an open prerequisite.
        self.s.create_todo("prereq", "schema prerequisite", "merged", ["send"], auto=True)
        self.s.db.execute("UPDATE todos SET depends_on=? WHERE id='impl'", (encode(["prereq"]),))
        self.passed()
        with self.assertRaises(Conflict):
            d.merge(self.s, self.gl, self.g, "impl")
        self.assertEqual([], self.gl.merges())
        self.assertEqual("pending", self.s.todo("impl")["status"])

    def test_covered_mr_closes_without_a_new_ask_or_merge(self):
        # Real !448/!462 shape: the value is already in main; close the Todo, do not re-ask.
        self.s.create_todo("covered", "covered by main", "no remaining diff", ["send"], auto=True)
        self.s.ask("covered", self.s.todo("covered")["revision"], self.g,
                   "Merge covered MR?", "The old candidate may still need merging.", ["merge"], kind="merge")
        self.s.change_todo("covered", self.s.todo("covered")["revision"], generation=self.g,
                           status="completed", evidence=["already merged in main; no remaining diff"],
                           supersede_decision=True, decision_kind="merge",
                           decision_reason="already merged in main")
        accept(self.s, "covered")
        self.assertEqual("completed", self.s.todo("covered")["status"])
        self.assertEqual([], self.s.open_decisions("covered"))
        self.assertEqual([], self.s.rows("SELECT * FROM actions WHERE todo_id='covered' AND kind='merge'"))
        self.assertTrue(self.s.row("SELECT 1 FROM outbox WHERE id LIKE 'superseded:%'"))

    def test_each_forge_reads_when_a_commit_was_made(self):
        answers = {"projects/g%2Fp/repository/commits/" + A: {"committed_date": "2026-12-22T10:00:00.000+08:00"},
                   "repos/o/r/commits/" + A: {"commit": {"committer": {"date": "2026-12-22T02:00:00Z"}}}}
        with mock.patch.object(d.GlabTransport, "_get", lambda _, host, path, *extra: answers[path]):
            self.assertEqual("2026-12-22T10:00:00.000+08:00", d.Transport().committed("gitlab.example.com", "g/p", A))
            self.assertEqual("2026-12-22T02:00:00Z", d.Transport().committed(d.GITHUB, "o/r", A))
        with mock.patch.object(d.Transport, "committed", lambda _, host, project, sha: answers[
                "projects/g%2Fp/repository/commits/" + A]["committed_date"] if host == HOST else answers["repos/o/r/commits/" + A]["commit"]["committer"]["date"]), \
                mock.patch("chief_time.pipeline_observed.goal_start", return_value=1.0):
            times = {d._dated(self.s, "impl", d.Transport(), {"host": host, "project": "x/y"}, {"sha": A})["committed"] for host in (HOST, d.GITHUB)}
        self.assertEqual(1, len(times), "the same moment in both notations")

    def test_a_passed_review_still_proves_the_head_that_was_merged(self):
        self.passed()
        result = lambda: [r["result"] for r in self.s.todo("impl")["criterion_evidence"]]
        self.assertEqual({"passed"}, set(result()))
        self.gl.mr_state.update(state="merged", merge_commit_sha="d" * 40)
        d.refresh(self.s, self.gl, "impl")
        self.assertEqual("invalidated", self.s.row("SELECT state FROM delivery_reviews")["state"])
        self.assertEqual({"passed"}, set(result()))
        self.assertNotIn("注意", "".join(acceptance.checklist(self.s.todo("impl")["criterion_evidence"])))

    def test_a_merged_head_the_review_did_not_see_is_not_proven(self):
        self.passed()
        self.gl.set(B)
        self.gl.mr_state.update(state="merged", merge_commit_sha="d" * 40)
        d.refresh(self.s, self.gl, "impl")
        self.assertEqual({None}, {r["result"] for r in self.s.todo("impl")["criterion_evidence"]})

    def test_merged_remote_mr_supersedes_review_and_old_ask(self):
        self.passed()
        self.s.ask("impl", self.s.todo("impl")["revision"], self.g,
                   "Merge the reviewed candidate?", "The candidate is ready.", kind="merge")
        self.gl.mr_state.update(state="merged", merge_commit_sha="d" * 40)
        d.refresh(self.s, self.gl, "impl")
        self.assertEqual([], self.s.open_decisions("impl"))
        self.assertEqual("invalidated", self.s.row("SELECT state FROM delivery_reviews WHERE todo_id='impl' ORDER BY created DESC")["state"])
        self.assertTrue(self.s.row("SELECT 1 FROM outbox WHERE id LIKE 'superseded:%'"))

    def test_merge_needs_separate_authority(self):
        self.passed()
        self.grant_merge(("send", "launch"))
        with self.assertRaisesRegex(Conflict, "not authorized"):
            d.merge(self.s, self.gl, self.g, "impl")
        self.assertEqual([], self.gl.merges())

    def test_required_checks_must_be_verified_on_remote(self):
        self.passed()
        cases = [lambda: self.gl.set(A, status="failed"), lambda: self.gl.set(A, jobs=("test",)),
                 lambda: self.gl.set(A, jobs=("test", "lint", "lint")),
                 lambda: self.gl.mr_state.update(head_pipeline=None),
                 lambda: self.gl.mr_state.update(head_pipeline={"id": 50, "sha": "e" * 40}),
                 lambda: self.gl.mr_state.update(detailed_merge_status="checking"),
                 lambda: setattr(self.gl, "jobs", mock.Mock(side_effect=d.TransportError("HTTP 502")))]
        for make in cases:
            self.gl.set(A)
            make()
            with self.assertRaisesRegex(Conflict, "blocked"):
                d.merge(self.s, self.gl, self.g, "impl")
        self.assertEqual([], self.gl.merges())
        self.assertIsNone(self.s.row("SELECT id FROM actions WHERE kind='merge'"))

    def test_automatic_completion_requires_matching_merge_receipt(self):
        self.passed()
        rev=self.s.todo("impl")["revision"]
        with self.assertRaisesRegex(Conflict,"merge receipt"):
            self.s.change_todo("impl",rev,generation=self.g,status="completed",evidence=["claimed"])
        d.merge(self.s,self.gl,self.g,"impl")
        self.s.change_todo("impl",rev,generation=self.g,status="completed",evidence=["confirmed exact merge"])
        accept(self.s,"impl")
        self.assertEqual("completed",self.s.todo("impl")["status"])

    def confirm(self, body):
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": ""}):
            mid = g.say(self.s, None, "@chief", body)["message_id"]
        wake = self.s.prepare_wake(self.g)
        self.s.claim(wake, self.g)
        return mid

    def release_fact(self, todo, mid, version="24340e9",
                     url="https://github.com/feng-y/skill/pull/211", result=None):
        art = self.s.pin_artifact(todo, url=url, version=version, title="PR #211", category="report",
                                  created_by="chief", pinned_by="chief", source_kind="chief_cite",
                                  generation=self.g, expected_revision=self.s.todo(todo)["revision"])
        fact = self.s.record_management_fact(
            todo, "release-" + todo, "milestone", "PR #211 merged",
            "Read the merged PR and the deployed version back from the repository",
            "merge", result or ("PR #211 MERGED, deployed version " + version),
            "message", mid,
            refs=[{"kind": "artifact", "id": art["id"]}, {"kind": "message", "id": mid}],
            generation=self.g, expected_revision=self.s.todo(todo)["revision"])
        return "fact:" + fact["id"] + "@" + version

    def test_unregistered_delivery_needs_this_todos_evidence_and_matching_user_confirmation(self):
        # PR #211 shape: merge scope but no registered GitLab MR. Arbitrary text is not a credential.
        self.s.create_todo("pr", "GitHub delivery", "merged and deployed", ["send", "merge"], auto=True)
        rev = self.s.todo("pr")["revision"]
        with self.assertRaisesRegex(Conflict, "delivery evidence"):
            self.s.change_todo("pr", rev, generation=self.g, status="completed", evidence=["PR #211 merged"])
        with self.assertRaisesRegex(Conflict, "delivery evidence"):
            self.s.change_todo("pr", rev, generation=self.g, status="completed", evidence=["PR #211 merged"],
                               delivery_evidence="PR #211 merged at 24340e9", confirmed_by="a" * 32)
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": ""}):
            mid = g.say(self.s, None, "@chief", "第一版已完成，可以结案。")["message_id"]
            unrelated = g.say(self.s, None, "@chief", "另一条无关消息。")["message_id"]
        wake = self.s.prepare_wake(self.g)
        self.s.claim(wake, self.g)
        art = self.s.pin_artifact("pr", url="https://github.com/feng-y/skill/pull/211", version="24340e9",
                                  title="PR #211", category="report", created_by="chief", pinned_by="chief",
                                  source_kind="chief_cite", generation=self.g,
                                  expected_revision=self.s.todo("pr")["revision"])
        with self.assertRaisesRegex(Conflict, "must be fact"):
            self.s.change_todo("pr", rev, generation=self.g, status="completed", evidence=["merged"],
                               delivery_evidence="artifact:" + art["id"], confirmed_by=mid)
        # A fact without the version, or without the repository/PR artifact at that version, is not evidence.
        bare = self.s.record_management_fact(
            "pr", "bare", "milestone", "PR merged", "read back", "merge", "PR #211 merged",
            "message", mid, refs=[{"kind": "message", "id": mid}],
            generation=self.g, expected_revision=self.s.todo("pr")["revision"])
        with self.assertRaisesRegex(Conflict, "read-back version"):
            self.s.change_todo("pr", rev, generation=self.g, status="completed", evidence=["merged"],
                               delivery_evidence="fact:" + bare["id"] + "@24340e9", confirmed_by=mid)
        noart = self.s.record_management_fact(
            "pr", "noart", "milestone", "PR merged", "read back", "merge", "PR #211 MERGED at 24340e9",
            "message", mid, refs=[{"kind": "message", "id": mid}],
            generation=self.g, expected_revision=self.s.todo("pr")["revision"])
        with self.assertRaisesRegex(Conflict, "repository/PR artifact"):
            self.s.change_todo("pr", rev, generation=self.g, status="completed", evidence=["merged"],
                               delivery_evidence="fact:" + noart["id"] + "@24340e9", confirmed_by=mid)
        # An action-sourced fact is read back only when that action is actually confirmed;
        # a prepared ledger row is not native delivery.
        with self.s.tx():
            self.s.db.execute("INSERT INTO actions(id,todo_id,generation,revision,kind,target,state,sender,intent,created,updated)"
                              " VALUES('prep','pr',?,1,'send','{}','prepared','chief','{}',1,1)", (self.g,))
        prep = self.s.record_management_fact(
            "pr", "prep-fact", "milestone", "PR merged", "read back", "merge", "PR #211 MERGED at 24340e9",
            "action", "prep", refs=[{"kind": "artifact", "id": art["id"]}, {"kind": "message", "id": mid}],
            generation=self.g, expected_revision=self.s.todo("pr")["revision"])
        with self.assertRaisesRegex(Conflict, "confirmed read-back action"):
            self.s.change_todo("pr", rev, generation=self.g, status="completed", evidence=["merged"],
                               delivery_evidence="fact:" + prep["id"] + "@24340e9", confirmed_by=mid,
                               confirmed=True, confirmation_basis="可以结案")
        ref = self.release_fact("pr", mid)
        # The exact version, not merely a stable artifact with any pinned version, is the evidence.
        with self.assertRaisesRegex(Conflict, "read-back version"):
            self.s.change_todo("pr", rev, generation=self.g, status="completed", evidence=["merged"],
                               delivery_evidence=ref.replace("24340e9", "deadbee"), confirmed_by=mid)
        # A confirmation the fact does not cite cannot close it.
        with self.assertRaisesRegex(Conflict, "must cite this user"):
            self.s.change_todo("pr", rev, generation=self.g, status="completed", evidence=["merged"],
                               delivery_evidence=ref, confirmed_by=unrelated, confirmed=True)
        self.s.change_todo("pr", rev, generation=self.g, status="completed", evidence=["merged"],
                           delivery_evidence=ref, confirmed_by=mid, confirmed=True,
                           confirmation_basis="可以结案")
        accept(self.s, "pr")
        self.assertEqual("completed", self.s.todo("pr")["status"])
        receipt = json.loads(self.s.row("SELECT payload FROM inbox WHERE id=?", ("confirm:" + mid,))["payload"])
        self.assertEqual((ref, "24340e9", "第一版已完成，可以结案。"),
                         (receipt["evidence"], receipt["version"], receipt["body"]))
        with self.assertRaises(Conflict):
            self.s.change_todo("pr", self.s.todo("pr")["revision"], generation=self.g, status="completed",
                               evidence=["merged"], delivery_evidence=ref, confirmed_by=mid)

    def test_a_message_that_does_not_confirm_the_closure_cannot_close_it(self):
        # The Chief's judgment is the gate, not the message id or a hand-written marker.
        self.s.create_todo("pr", "GitHub delivery", "merged and deployed", ["send", "merge"], auto=True)
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": ""}):
            mid = g.say(self.s, None, "@chief",
                        "PR 还在等 CI，先不要结案，只报告一下进度。")["message_id"]
        wake = self.s.prepare_wake(self.g)
        self.s.claim(wake, self.g)
        ref = self.release_fact("pr", mid)
        rev = self.s.todo("pr")["revision"]
        for kwargs in ({"confirmed": False, "confirmation_basis": "先不要结案"},
                       {"confirmation_basis": "先不要结案"},
                       {"confirmed": True},
                       {"confirmed": True, "confirmation_basis": "先不要结案"},
                       {"confirmed": True, "confirmation_basis": "已确认结案"}):
            with self.assertRaisesRegex(Conflict, "confirm|basis|refuses closure"):
                self.s.change_todo("pr", rev, generation=self.g, status="completed",
                                   evidence=["merged"], delivery_evidence=ref,
                                   confirmed_by=mid, **kwargs)
        self.assertNotEqual("completed", self.s.todo("pr")["status"])

    def test_a_later_appended_artifact_version_cannot_stand_in_for_the_bound_version(self):
        self.s.create_todo("pr", "GitHub delivery", "merged and deployed", ["send", "merge"], auto=True)
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": ""}):
            mid = g.say(self.s, None, "@chief", "PR #211 已合入 24340e9，已确认，可以结案。")["message_id"]
        wake = self.s.prepare_wake(self.g)
        self.s.claim(wake, self.g)
        ref = self.release_fact("pr", mid)
        rev = self.s.todo("pr")["revision"]
        # The same artifact gains a newer version after the fact was written.
        self.s.pin_artifact("pr", url="https://github.com/feng-y/skill/pull/211", version="deadbee",
                            title="PR #211", category="report", created_by="chief", pinned_by="chief",
                            source_kind="chief_cite", generation=self.g,
                            expected_revision=self.s.todo("pr")["revision"])
        with self.assertRaisesRegex(Conflict, "read-back version"):
            self.s.change_todo("pr", rev, generation=self.g, status="completed", evidence=["merged"],
                               delivery_evidence=ref.replace("24340e9", "deadbee"), confirmed_by=mid,
                               confirmed=True, confirmation_basis="可以结案")
        # A fact written after that append binds the newer version; the older one is not what it read.
        late = self.s.record_management_fact(
            "pr", "late", "milestone", "PR merged", "read back", "merge", "PR #211 MERGED at 24340e9",
            "message", mid, refs=[{"kind": "artifact",
                                   "id": self.s.row("SELECT id FROM artifacts WHERE todo_id='pr' AND source_key LIKE 'url:%'")["id"]},
                                  {"kind": "message", "id": mid}],
            generation=self.g, expected_revision=self.s.todo("pr")["revision"])
        with self.assertRaisesRegex(Conflict, "version it saw"):
            self.s.change_todo("pr", rev, generation=self.g, status="completed", evidence=["merged"],
                               delivery_evidence="fact:" + late["id"] + "@24340e9", confirmed_by=mid,
                               confirmed=True, confirmation_basis="可以结案")
        # The version the original fact bound still closes.
        self.s.change_todo("pr", rev, generation=self.g, status="completed", evidence=["merged"],
                           delivery_evidence=ref, confirmed_by=mid, confirmed=True,
                           confirmation_basis="可以结案")
        accept(self.s, "pr")
        self.assertEqual("completed", self.s.todo("pr")["status"])

    def test_the_cli_refuses_to_close_on_the_users_own_refusal_words(self):
        self.s.create_todo("pr", "GitHub delivery", "merged and deployed", ["send", "merge"], auto=True)
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": ""}):
            mid = g.say(self.s, None, "@chief", "PR 还在等 CI，先不要结案，只报告进度。")["message_id"]
        wake = self.s.prepare_wake(self.g)
        self.s.claim(wake, self.g)
        ref = self.release_fact("pr", mid)
        rev = self.s.todo("pr")["revision"]
        pid = self.s.profile()["id"]

        class FakeHC:
            def checked(self, b):
                return {"turn": 1, "labels": {"chief.profile": pid, "chief.role": "controller", "chief.member": pid}}

        argv = ["chief-time", "--root", self.tmp.name, "update", "pr", "--revision", str(rev),
                "--generation", str(self.g), "--status", "completed", "--evidence", "merged",
                "--delivery-evidence", ref, "--confirmed-by", mid, "--confirmed",
                "--confirmation-basis", "先不要结案"]
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t1"}), mock.patch.object(cli, "HC", FakeHC), \
             mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()), \
             contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(2, cli.main())
        self.assertNotEqual("completed", self.s.todo("pr")["status"])

    def test_one_confirmation_closes_and_registers_its_follow_up_once(self):
        self.s.create_todo("release", "first release", "merged and deployed", ["send", "merge"], auto=True)
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": ""}):
            mid = g.say(self.s, None, "@chief",
                        "Hoopoe 第一版已完成并确认，PR #211 合入 24340e9。结案后请登记下一项 follow-up 并继续。")["message_id"]
        wake = self.s.prepare_wake(self.g)
        self.s.claim(wake, self.g)
        ref = self.release_fact("release", mid)
        auth = g.authorize_add(self.s, self.g, wake, mid, "next", "/code/b/skill", ["send"], ["send"],
                               basis="结案后请登记")
        self.s.create_todo("next", "follow-up", "next proof", ["send"], auto=True,
                           project="/code/b/skill", authorization=auth)
        self.s.change_todo("release", self.s.todo("release")["revision"], generation=self.g, status="completed",
                           evidence=["merged"], delivery_evidence=ref, confirmed_by=mid, confirmed=True,
                           confirmation_basis="已完成并确认")
        t = self.s.todo("release")
        self.assertEqual("accept", t["decision_kind"], "a message is not the user's acceptance")
        self.s.answer("release", t["revision"], t["decision_id"], "暂不通过")
        self.s.change_todo("release", self.s.todo("release")["revision"], generation=self.g, status="completed",
                           evidence=["merged"], delivery_evidence=ref, confirmed_by=mid, confirmed=True,
                           confirmation_basis="已完成并确认")
        accept(self.s, "release")
        self.s.settle(wake, self.g, "first release closed; follow-up registered")
        self.assertEqual(1, self.s.row("SELECT count(*) n FROM outbox WHERE kind='wake' AND body=?",
                                       ("first release closed; follow-up registered",))["n"])
        self.assertEqual(1, self.s.row("SELECT count(*) n FROM inbox WHERE id=?", ("delegate:" + mid,))["n"])
        self.assertEqual(1, self.s.row("SELECT count(*) n FROM inbox WHERE id=?", ("confirm:" + mid,))["n"])
        with self.assertRaisesRegex(Conflict, "already used"):
            self.s.create_todo("next", "follow-up", "next proof", ["send"], auto=True,
                               project="/code/b/skill", authorization=auth)
        with self.assertRaises(Conflict):
            self.s.change_todo("release", self.s.todo("release")["revision"], generation=self.g, status="completed",
                               evidence=["merged"], delivery_evidence=ref, confirmed_by=mid)

    def test_natural_language_first_release_drives_the_cli_and_repeats_safely(self):
        self.s.create_todo("release", "first release", "merged and deployed", ["send", "merge"], auto=True)
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": ""}):
            mid = g.say(self.s, None, "@chief",
                        "Hoopoe 第一版已完成并确认，PR #211 合入 24340e9。结案后请登记 next 并继续。")["message_id"]
        wake = self.s.prepare_wake(self.g)
        self.s.claim(wake, self.g)
        ref = self.release_fact("release", mid)
        rev = self.s.todo("release")["revision"]
        pid = self.s.profile()["id"]

        class FakeHC:
            def checked(self, b):
                return {"turn": 1, "labels": {"chief.profile": pid, "chief.role": "controller", "chief.member": pid}}

        def run(argv):
            with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t1"}), mock.patch.object(cli, "HC", FakeHC), \
                 mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()), \
                 contextlib.redirect_stderr(io.StringIO()):
                return cli.main()

        closing = ["chief-time", "--root", self.tmp.name, "update", "release", "--revision", str(rev),
                   "--generation", str(self.g), "--status", "completed", "--evidence", "PR #211 merged",
                   "--delivery-evidence", ref, "--confirmed-by", mid, "--confirmed",
                   "--confirmation-basis", "已完成并确认"]
        self.assertEqual(0, run(closing))
        accept(self.s, "release")
        self.assertEqual("completed", self.s.todo("release")["status"])
        follow = ["chief-time", "--root", self.tmp.name, "add", "next", "follow-up", "--acceptance", "proof",
                  "--auto", "--allow", "send", "--delegated-allow", "send", "--project", "/code/b/skill",
                  "--delegation-basis", "登记 next", "--generation", str(self.g), "--wake", wake,
                  "--authorized-by", mid]
        self.assertEqual(0, run(follow))
        self.assertEqual("auto", self.s.todo("next")["mode"])
        n = {"address": "t-next", "core": "fixture", "created_ms": 1, "pid": 3, "foreground_pid": 3,
             "app": "claude-code", "session": None}
        n = self.s.bind("next", n)
        self.s.prepare_action(self.g, "next", self.s.todo("next")["revision"], "n1", "send", n,
                              {"message": "read-only evidence request"}, wake_id=wake)
        self.s.begin_action("n1", self.g)
        self.assertEqual("send", self.s.row("SELECT kind FROM actions WHERE id='n1'")["kind"])
        # Replaying the same natural-language handling changes nothing.
        self.assertEqual(2, run(follow))
        self.assertEqual(2, run(closing))
        self.assertEqual(1, self.s.row("SELECT count(*) n FROM inbox WHERE id=?", ("delegate:" + mid,))["n"])
        self.assertEqual(1, self.s.row("SELECT count(*) n FROM inbox WHERE id=?", ("confirm:" + mid,))["n"])

    def test_one_scope_ask_is_superseded_without_voiding_its_same_kind_sibling(self):
        s = self.s
        s.ask("impl", s.todo("impl")["revision"], self.g,
              "请提供四台主机的 SSH 入口。", "读取入口缺失,需要用户提供。", kind="scope")
        stale = s.row("SELECT id FROM decisions WHERE todo_id='impl' AND state='open'")["id"]
        s.ask("impl", s.todo("impl")["revision"], self.g,
              "是否授予 staging 环境权限?", "这是另一个环境,确需用户授权。", kind="scope")
        self.assertEqual(2, len(s.open_decisions("impl")))
        wake = s.prepare_wake(self.g)
        s.claim(wake, self.g)
        target = json.loads(s.row("SELECT binding FROM workers WHERE address='t2'")["binding"])
        with self.assertRaisesRegex(Conflict, "not automatically managed"):
            s.prepare_action(self.g, "impl", s.todo("impl")["revision"], "x1", "send", target,
                             {"message": "read"}, wake_id=wake)
        # Only the Ask whose own basis is gone is voided; the same-kind authorization Ask survives.
        s.change_todo("impl", s.todo("impl")["revision"], generation=self.g, supersede_decision_id=stale,
                      next_action="use the authorized read path", decision_reason="authorized RDR path exists; this Ask is invalid")
        left = s.open_decisions("impl")
        self.assertEqual(["是否授予 staging 环境权限?"], [d["question"] for d in left])
        self.assertEqual(("blocked", left[0]["id"]), (s.todo("impl")["status"], s.todo("impl")["decision_id"]))
        self.assertEqual("superseded", s.row("SELECT state FROM decisions WHERE id=?", (stale,))["state"])
        self.assertEqual(2, len(s.rows("SELECT id FROM decisions WHERE todo_id='impl'")))
        # The remaining Ask still gates the action ledger.
        with self.assertRaisesRegex(Conflict, "not automatically managed"):
            s.prepare_action(self.g, "impl", s.todo("impl")["revision"], "x2", "send", target,
                             {"message": "read"}, wake_id=wake)
        # The user can still answer the surviving Ask.
        s.answer("impl", s.todo("impl")["revision"], left[0]["id"], "granted for staging only")
        self.assertEqual("active", s.todo("impl")["status"])
        # The existing by-kind batch semantics still void every same-kind Ask.
        s.ask("impl", s.todo("impl")["revision"], self.g, "SSH again?", "missing", kind="scope")
        s.ask("impl", s.todo("impl")["revision"], self.g, "Staging again?", "different env", kind="scope")
        self.assertEqual(2, len(s.open_decisions("impl")))
        s.change_todo("impl", s.todo("impl")["revision"], generation=self.g,
                      supersede_decision=True, decision_kind="scope", decision_reason="context changed")
        self.assertEqual([], s.open_decisions("impl"))
        self.assertEqual("active", s.todo("impl")["status"])

    def test_conditional_merge_uses_exact_sha_and_ledger(self):
        r = self.passed()
        out = d.merge(self.s, self.gl, self.g, "impl")
        self.assertEqual([("merge", HOST, PROJECT, IID, A)], self.gl.merges())
        self.assertEqual("confirmed", out["state"])
        a = self.action(out["action"])
        self.assertEqual(("merge", "confirmed", {"sha": A, "review": r["id"]}),
                         (a["kind"], a["state"], json.loads(a["intent"])))
        self.assertEqual("d" * 40, json.loads(a["receipt"])["merge_commit_sha"])
        self.gl.mr_state["state"] = "opened"
        with self.assertRaisesRegex(Conflict, "already confirmed"):
            d.merge(self.s, self.gl, self.g, "impl")
        self.assertEqual(1, len(self.gl.merges()))

    def test_head_moving_after_checks_is_rejected_by_gitlab(self):
        self.passed()
        orig = self.gl.jobs

        def jobs_then_push(*a):
            res = orig(*a)
            self.gl.mr_state["sha"] = B  # pushed between check and merge
            return res
        self.gl.jobs = jobs_then_push
        with self.assertRaisesRegex(Conflict,"recheck review"):
            d.merge(self.s,self.gl,self.g,"impl")
        self.assertEqual([],self.gl.merges())
        self.assertEqual("absent",self.s.row("SELECT state FROM actions WHERE kind='merge'")["state"])
        self.assertEqual("opened",self.gl.mr_state["state"])

    def test_unknown_outcome_stays_unknown_until_remote_evidence(self):
        self.passed()
        self.gl.merge_error = TimeoutError("timed out")
        out = d.merge(self.s, self.gl, self.g, "impl")
        key = out["action"]
        self.assertEqual("unknown", self.action(key)["state"])
        with self.assertRaisesRegex(Conflict, "already recorded: unknown"):
            d.merge(self.s, self.gl, self.g, "impl")
        self.assertEqual(1, len(self.gl.merges()))
        self.assertEqual("unknown", d.reconcile_merge(self.s, self.gl, key)["state"])
        self.assertEqual("unknown", self.action(key)["state"])
        self.gl.mr = mock.Mock(side_effect=d.TransportError("HTTP 503"))
        with self.assertRaises(Conflict):
            d.reconcile_merge(self.s, self.gl, key)
        self.assertEqual("unknown", self.action(key)["state"])
        del self.gl.mr
        self.gl.mr_state.update(state="merged", merge_commit_sha="d" * 40)
        res = d.reconcile_merge(self.s, self.gl, key)
        self.assertEqual(("confirmed", "d" * 40), (res["state"], res["receipt"]["merge_commit_sha"]))
        self.assertEqual("confirmed", self.action(key)["state"])

    def test_unknown_reconciles_absent_when_remote_moved_or_closed(self):
        for change in ({"sha": B}, {"state": "closed"}):
            self.tearDown()
            self.setUp()
            self.passed()
            self.gl.merge_error = ConnectionResetError("reset")
            key = d.merge(self.s, self.gl, self.g, "impl")["action"]
            self.gl.mr_state.update(change)
            self.assertEqual("absent", d.reconcile_merge(self.s, self.gl, key)["state"])


GH, REPO, PR = "github.com", "acme/app", 5
URL, MC, BASE = f"https://github.com/{REPO}/pull/{PR}", "d" * 40, "c" * 40
FAKE_GH = '''
import json, pathlib, sys
d = pathlib.Path(sys.argv[0]).resolve().parent
args = sys.argv[1:]
with open(d / "argv.jsonl", "a") as f:
    f.write(json.dumps(args) + "\\n")
state = json.loads((d / "state.json").read_text())
path = next(a for a in args[3:] if "/" in a and not a.startswith(("-", "sha=")))
r = state["routes"][path]
if isinstance(r, list):
    r = r.pop(0) if len(r) > 1 else r[0]
if "-i" in args:
    state["routes"].update(state.pop("after_put", {}))
    head = "".join(f"{k}: {v}\\n" for k, v in r.get("headers", {}).items())
    print(f"HTTP/2.0 {r['status']} X\\nContent-Type: application/json\\n{head}\\n{json.dumps(r['body'])}", end="")
(d / "state.json").write_text(json.dumps(state))
if "-i" in args:
    sys.exit(1 if r["status"] >= 400 else 0)
if isinstance(r, dict) and "__error__" in r:
    sys.exit(print(r["__error__"], file=sys.stderr) or 1)
print(json.dumps(r))
'''


def gh_pr(sha=A, **kw):
    pr = {"number": PR, "state": "open", "draft": False, "mergeable": True, "mergeable_state": "clean",
          "merged_at": None, "merge_commit_sha": "e" * 40, "html_url": URL,
          "head": {"sha": sha, "ref": "feature"}, "base": {"ref": "main", "repo": {"full_name": REPO}}}
    pr.update(kw)
    return pr


def merged_pr(sha=A):
    return gh_pr(sha, state="closed", mergeable=None, mergeable_state="unknown",
                 merged_at="2026-12-12T10:00:00Z", merge_commit_sha=MC)


def run(name, id, conclusion="success", sha=A):
    return {"id": id, "name": name, "status": "completed", "conclusion": conclusion, "head_sha": sha}


class GitHubDeliveryTests(DeliveryCase):
    """Drive the real GhTransport argv and `-i` parsing against a fake gh executable."""

    def setUp(self):
        super().setUp()
        self.dir = Path(self.tmp.name, "gh")
        self.dir.mkdir()
        exe = self.dir / "gh"
        exe.write_text(f"#!{sys.executable}\n" + FAKE_GH)
        exe.chmod(0o755)
        self.sleeps = []
        self.gl = d.GhTransport(executable=str(exe), sleep=self.sleeps.append)
        self.serve()
        d.register_target(self.s, "impl", GH, REPO, PR, ["test", "lint"])

    def serve(self, pr=None, runs=None, statuses=None, put=None, after_put=None):
        api = f"repos/{REPO}"
        routes = {f"{api}/pulls/{PR}": pr or gh_pr(),
                  f"{api}/compare/main...{A}": {"sha": BASE}, f"{api}/compare/main...{B}": {"sha": BASE},
                  f"{api}/commits/{A}/check-runs?per_page=100": [[{"total_count": 1, "check_runs": runs or [run("test", 11)]}]],
                  f"{api}/commits/{A}/status?per_page=100": [[{"state": "pending", "sha": A, "statuses":
                                                                statuses or [{"id": 22, "context": "lint", "state": "success"}]}]],
                  f"{api}/pulls/{PR}/merge": put or {"status": 200, "body": {"merged": True, "sha": MC, "message": "Pull Request successfully merged"}}}
        state = {"routes": routes, "after_put": {f"{api}/pulls/{PR}": merged_pr()} if after_put is None else after_put}
        (self.dir / "state.json").write_text(json.dumps(state))
        (self.dir / "argv.jsonl").unlink(missing_ok=True)

    def argv(self):
        p = self.dir / "argv.jsonl"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def puts(self):
        return [a for a in self.argv() if "-i" in a]

    def test_github_target_is_owner_repo_and_normalized(self):
        with self.assertRaisesRegex(Conflict, "exactly owner/repo"):
            d.register_target(self.s, "rev", GH, "acme/app/sub", 6, ["test"])
        self.assertEqual({"host": HOST, "project": "team/sub/app", "mr": 6, "required_checks": ["test"]},
                         d.register_target(self.s, "rev", HOST, "team/sub/app", 6, ["test"]))
        self.assertEqual({"iid": PR, "state": "opened", "sha": A, "target_branch": "main", "web_url": URL,
                          "diff_refs": {"base_sha": BASE}, "detailed_merge_status": "mergeable",
                          "head_pipeline": {"id": A, "sha": A}, "merge_commit_sha": None, "merged_at": None},
                         self.gl.mr(GH, REPO, PR))
        self.assertEqual([["api", "--hostname", GH, f"repos/{REPO}/pulls/{PR}"],
                          ["api", "--hostname", GH, f"repos/{REPO}/compare/main...{A}", "--jq", ".merge_base_commit"]],
                         self.argv())
        self.serve(pr=gh_pr(base={"ref": "main", "repo": {"full_name": "fork/app"}}))
        with self.assertRaisesRegex(Conflict, "cannot read remote MR: pull request base repository is not acme/app"):
            d.open_review(self.s, self.gl, "impl", self.reviewer)
        self.serve(pr=gh_pr(html_url=f"https://github.com/{REPO}/pull/6"))
        with self.assertRaisesRegex(Conflict, "not the registered"):
            d.open_review(self.s, self.gl, "impl", self.reviewer)

    def test_github_review_binds_head_and_merge_base(self):
        r = self.passed()
        row = self.s.row("SELECT head_sha,target_branch,base_sha,state FROM delivery_reviews WHERE id=?", (r["id"],))
        self.assertEqual({"head_sha": A, "target_branch": "main", "base_sha": BASE, "state": "passed"}, dict(row))
        self.assertIn(f"MR: {URL}\nCandidate SHA: {A} -> main (base {BASE})", r["request"])

    def test_github_mergeability_is_reread_while_null(self):
        pending = gh_pr(mergeable=None, mergeable_state="unknown")
        self.serve(pr=[pending, pending, gh_pr(mergeable_state="unstable")])
        self.assertEqual("mergeable", self.gl.mr(GH, REPO, PR)["detailed_merge_status"])
        self.assertEqual([2, 2], self.sleeps)
        self.serve(pr=[pending])
        self.assertEqual("unknown", self.gl.mr(GH, REPO, PR)["detailed_merge_status"])
        self.assertEqual([2, 2, 2, 2, 2], self.sleeps)
        self.assertEqual(4, sum(a[3] == f"repos/{REPO}/pulls/{PR}" for a in self.argv()))
        self.serve(pr=merged_pr())
        self.assertEqual(("merged", MC), (self.gl.mr(GH, REPO, PR)["state"], self.gl.mr(GH, REPO, PR)["merge_commit_sha"]))
        self.assertEqual([2, 2, 2, 2, 2], self.sleeps)

    def test_github_merge_gates_block_before_the_put(self):
        self.passed()
        cases = [({"runs": [run("test", 11, "failure")]}, "'test' is failure"),
                 ({"statuses": [{"id": 22, "context": "lint", "state": "pending"}]}, "'lint' is pending"),
                 ({"runs": [run("build", 11)]}, "'test' is missing or ambiguous"),
                 ({"runs": [run("test", 11), run("lint", 12)]}, "'lint' is missing or ambiguous"),
                 ({"runs": [run("test", 11, sha=B)]}, "'test' is success for the candidate"),
                 ({"pr": gh_pr(draft=True)}, "status is draft"),
                 ({"pr": gh_pr(mergeable=False, mergeable_state="dirty")}, "status is dirty"),
                 ({"pr": gh_pr(mergeable_state="blocked")}, "status is blocked")]
        for kw, msg in cases:
            self.serve(**kw)
            with self.assertRaisesRegex(Conflict, "blocked: .*" + re.escape(msg)):
                d.merge(self.s, self.gl, self.g, "impl")
            self.assertEqual([], self.puts())
        self.assertIsNone(self.s.row("SELECT id FROM actions WHERE kind='merge'"))

    def test_github_merge_confirms_only_by_read_back(self):
        r = self.passed()
        out = d.merge(self.s, self.gl, self.g, "impl")
        self.assertEqual([["api", "--hostname", GH, "-i", "-X", "PUT", f"repos/{REPO}/pulls/{PR}/merge", "-f", "sha=" + A]],
                         self.puts())
        self.assertEqual(("confirmed", {"remote": "merge response", "sha": A, "merge_commit_sha": MC, "web_url": URL,
                                        "checks": {"pipeline": A, "jobs": {"test": 11, "lint": 22}}}),
                         (out["state"], out["receipt"]))
        a = self.action(out["action"])
        self.assertEqual(("confirmed", {"host": GH, "project": REPO, "mr": PR}, {"sha": A, "review": r["id"]}),
                         (a["state"], json.loads(a["target"]), json.loads(a["intent"])))

    def test_github_rejections_are_absent_with_the_permission_hint(self):
        cases = [({"status": 409, "body": {"message": "Head branch was modified. Review and try the merge again."}},
                  {"remote": "merge rejected", "status": 409, "message": "Head branch was modified. Review and try the merge again."}),
                 ({"status": 403, "headers": {"X-Accepted-Github-Permissions": "contents=write; pull_requests=write"},
                   "body": {"message": "Resource not accessible by personal access token"}},
                  {"remote": "merge rejected", "status": 403, "message": "Resource not accessible by personal access token",
                   "reason": "insufficient permission", "accepted_permissions": "contents=write; pull_requests=write"}),
                 ({"status": 404, "body": {"message": "Not Found"}},
                  {"remote": "merge rejected", "status": 404, "message": "Not Found", "reason": "not found or insufficient permission"})]
        for put, receipt in cases:
            self.tearDown()
            self.setUp()
            self.passed()
            self.serve(put=put, after_put={})
            out = d.merge(self.s, self.gl, self.g, "impl")
            self.assertEqual(("absent", receipt), (out["state"], out["receipt"]))
            self.assertEqual("absent", self.action(out["action"])["state"])

    def test_github_unconfirmed_read_back_is_unknown_until_reconciled(self):
        api = f"repos/{REPO}/pulls/{PR}"
        for after_put, merged_head, final in (({api: gh_pr()}, A, "confirmed"),
                                               ({api: dict(merged_pr(), merge_commit_sha="f" * 40)}, A, "confirmed"),
                                               ({api: {"__error__": "gh: Bad Gateway (HTTP 502)"}}, B, "absent")):
            self.tearDown()
            self.setUp()
            self.passed()
            self.serve(after_put=after_put)
            out = d.merge(self.s, self.gl, self.g, "impl")
            self.assertEqual(("unknown", None, "reconcile_merge"),
                             (out["state"], out["receipt"]["status"], out["receipt"]["reconcile"]))
            self.assertEqual({"merged": True, "sha": MC, "message": "Pull Request successfully merged"},
                             out["receipt"]["response"]["merge"])
            self.serve(pr=merged_pr(merged_head))
            res = d.reconcile_merge(self.s, self.gl, out["action"])
            self.assertEqual((final, {"remote": "MR state", "state": "merged", "sha": merged_head, "merge_commit_sha": MC,
                                      "merged_at": "2026-12-12T10:00:00Z"}), (res["state"], res["receipt"]))
            self.assertEqual(final, self.action(out["action"])["state"])
        self.assertEqual("read-back failed: gh: Bad Gateway (HTTP 502)", out["receipt"]["response"]["error"])

    def test_router_sends_github_to_gh_and_other_hosts_to_glab(self):
        t = d.Transport()
        self.assertIsInstance(t._for(GH), d.GhTransport)
        self.assertEqual(d.GlabTransport, type(t._for(HOST)))


class Fixture(http.server.BaseHTTPRequestHandler):
    seen = []

    def _reply(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode()
        Fixture.seen.append((self.command, self.path, body, self.headers.get("PRIVATE-TOKEN") == "fixture-token"))
        code, out = 200, {"iid": IID, "sha": A}
        if self.path.endswith("/jobs?per_page=100"):
            out = [{"id": 1, "name": "test"}]
        if self.command == "POST":
            return  # The forge received the request, then closed without a response.
        if "/merge_requests?" in self.path:
            out = [{"iid": IID, "sha": A}]
        if self.command == "PUT":
            code, out = {A: (200, {"state": "merged", "sha": A}), B: (409, {"message": "SHA mismatch"})}.get(
                json.loads(body)["sha"], (502, {"message": "bad gateway"}))
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(out).encode())

    do_GET = do_PUT = do_POST = _reply

    def log_message(self, *a):
        pass


@unittest.skipUnless(shutil.which("glab"), "glab not installed")
class GlabTransportTests(unittest.TestCase):
    def test_real_glab_against_local_fixture(self):
        srv = http.server.HTTPServer(("127.0.0.1", 0), Fixture)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        with tempfile.TemporaryDirectory() as cfg:
            Path(cfg, "config.yml").write_text(
                f"check_update: false\nhosts:\n  {HOST}:\n    token: fixture-token\n"
                f"    api_protocol: http\n    api_host: 127.0.0.1:{srv.server_port}\n")
            os.chmod(Path(cfg, "config.yml"), 0o600)
            env = {k: v for k, v in os.environ.items() if not k.startswith(("GITLAB_", "GLAB_", "OAUTH_", "CI_"))}
            env.update(GLAB_CONFIG_DIR=cfg, HOME=cfg, XDG_CONFIG_HOME=cfg)
            with mock.patch.dict(os.environ, env, clear=True):
                t = d.GlabTransport()
                self.assertEqual({"iid": IID, "sha": A}, t.mr(HOST, PROJECT, IID))
                self.assertEqual([{"id": 1, "name": "test"}], t.jobs(HOST, PROJECT, 50))
                self.assertEqual((200, {"state": "merged", "sha": A}), t.merge(HOST, PROJECT, IID, A))
                self.assertEqual((409, {"message": "SHA mismatch"}), t.merge(HOST, PROJECT, IID, B))
                self.assertEqual(502, t.merge(HOST, PROJECT, IID, "e" * 40)[0])
                with self.assertRaises(d.TransportError):
                    t.create_mr(HOST, PROJECT, "chief/local", "Ship the reviewed candidate")
                self.assertEqual([{"iid": IID, "sha": A}], t.mrs(HOST, PROJECT, "chief/local"))
        srv.shutdown()
        srv.server_close()
        method, path, body, _ = Fixture.seen[2]
        self.assertEqual(("PUT", "/api/v4/projects/team%2Fapp/merge_requests/7/merge", {"sha": A}),
                         (method, path, json.loads(body)))
        posts = [(path, json.loads(body)) for method, path, body, _ in Fixture.seen if method == "POST"]
        self.assertEqual(posts, [("/api/v4/projects/team%2Fapp/merge_requests",
                                  {"source_branch": "chief/local", "target_branch": "main",
                                   "title": "Ship the reviewed candidate"})])
        self.assertTrue(all(s[3] for s in Fixture.seen), "only the fixture token may reach the fixture server")


if __name__ == "__main__":
    unittest.main()
