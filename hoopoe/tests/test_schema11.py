"""Artifact authority, per-Agent work and management facts."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import goal_fixture
from chief_time import schema11
from chief_time.store import Conflict, Store, decode, encode


class Schema11Test(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "profile"
        self.root.mkdir()
        self.root.chmod(0o700)

    def profile(self, todos=("work",)):
        s = Store(self.root)
        for todo in todos:
            s.create_todo(todo, todo + " goal", "acceptance", ["send"], auto=True)
        s.close()

    def write_artifacts(self, entries):
        (self.root / "thread.json").write_text(json.dumps(
            {"project": "p", "title": "t", "artifacts": entries}, ensure_ascii=False))

    def file_artifact(self, name, body=b"body", request="r1"):
        path = self.root / name
        path.write_bytes(body)
        return {"title": name, "path": str(path), "sha256": hashlib.sha256(body).hexdigest(),
                "size": len(body), "request": request}

    def test_an_ask_owner_is_a_worker_of_the_same_todo(self):
        self.profile(("work", "other"))
        with closing(Store(self.root)) as s:
            s.bind("work", {"address": "t-new", "app": "claude-code"})
            s.bind("other", {"address": "t-b", "app": "claude-code"})
            g = s.activate({"address": "t-chief", "app": "codex"}, auto=True)["generation"]
            new = s.row("SELECT worker_id FROM workers WHERE address='t-new'")["worker_id"]
            s.ask("work", 1, g, "New question?", "Impact", agent_id=new)
            self.assertEqual(new, s.row("SELECT agent_id FROM decisions WHERE question='New question?'")["agent_id"])
            other = s.row("SELECT worker_id FROM workers WHERE address='t-b'")["worker_id"]
            with self.assertRaises(Conflict):
                s.ask("work", 2, g, "Cross question?", "Impact", agent_id=other)

    def test_two_workers_get_independent_work_items_and_management_facts(self):
        self.profile()
        with closing(Store(self.root)) as s:
            g = s.activate({"address": "t-chief", "app": "codex"}, auto=True)["generation"]
            s.bind("work", {"address": "t-a", "app": "claude-code"})
            s.bind("work", {"address": "t-b", "app": "claude-code"})
            a = s.row("SELECT worker_id FROM workers WHERE address='t-a'")["worker_id"]
            b = s.row("SELECT worker_id FROM workers WHERE address='t-b'")["worker_id"]
            s.ask("work", 1, g, "Thread question?", "Recommend one", ["yes", "no"])
            s.ask("work", 2, g, "A question?", "Recommend A", agent_id=a)
            s.ask("work", 3, g, "B question?", "Recommend B", agent_id=b)
            self.assertEqual([None, a, b], [r["agent_id"] for r in s.rows(
                "SELECT agent_id FROM decisions ORDER BY created,id")])

            s.upsert_work_item("work", a, "one", "A one", 0, "active", generation=g)
            s.upsert_work_item("work", a, "two", "A two", 1, "active", "do two", generation=g)
            s.upsert_work_item("work", b, "one", "B one", 0, "active", generation=g)
            a_items = s.rows("SELECT item_key,status FROM work_items WHERE agent_id=? ORDER BY item_key", (a,))
            self.assertEqual([("one", "pending"), ("two", "active")], [(r["item_key"], r["status"]) for r in a_items])
            self.assertEqual([("one", "active")], [(r["item_key"], r["status"]) for r in s.rows(
                "SELECT item_key,status FROM work_items WHERE agent_id=? ORDER BY item_key", (b,))])
            with self.assertRaises(sqlite3.IntegrityError):
                with s.tx():
                    s.db.execute("INSERT INTO work_items(id,todo_id,agent_id,item_key,ordinal,title,status,updated_by,created,updated)"
                                 " VALUES(?,?,?,?,0,'bad','active','chief',1,1)",
                                 (uuid.uuid4().hex, "work", a, "three"))

            before = (s.row("SELECT COUNT(*) n FROM inbox")["n"], s.row("SELECT COUNT(*) n FROM outbox")["n"])
            fact_a = s.record_management_fact("work", "wake:a", "supervision", "A reviewed", "reason", "action", "result",
                                              "worker", a, agent_id=a, refs=[{"kind": "worker", "id": a}], generation=g)
            fact_b = s.record_management_fact("work", "wake:b", "milestone", "B accepted", "reason", "action", "result",
                                              "worker", b, agent_id=b, generation=g)
            after = (s.row("SELECT COUNT(*) n FROM inbox")["n"], s.row("SELECT COUNT(*) n FROM outbox")["n"])
            self.assertEqual(before, after)
            self.assertEqual([a, b], [fact_a["agent_id"], fact_b["agent_id"]])
            self.assertEqual([{"kind": "worker", "id": a}], fact_a["refs"])
            same = s.record_management_fact("work", "wake:a", "supervision", "A reviewed", "reason", "action", "result",
                                            "worker", a, agent_id=a, refs=[{"kind": "worker", "id": a}], generation=g)
            self.assertEqual(fact_a["id"], same["id"])
            with self.assertRaises(Conflict):
                s.record_management_fact("work", "wake:a", "supervision", "different", "reason", "action", "result",
                                         "worker", a, generation=g)

    def test_management_fact_accepts_a_same_todo_artifact_ref(self):
        self.profile(("work", "other"))
        plan = self.root / "plan.md"
        plan.write_text("# plan")
        other_plan = self.root / "other.md"
        other_plan.write_text("# other")
        with closing(Store(self.root)) as s:
            g = s.activate({"address": "t-chief", "app": "codex"}, auto=True)["generation"]
            s.bind("work", {"address": "t-a", "app": "claude-code"})
            a = s.row("SELECT worker_id FROM workers WHERE address='t-a'")["worker_id"]
            mine = s.pin_artifact("work", path=str(plan), title="plan", created_by="user", pinned_by="user")
            theirs = s.pin_artifact("other", path=str(other_plan), title="other", created_by="user", pinned_by="user")
            fact = s.record_management_fact(
                "work", "fact:artifact", "milestone", "报告已登记", "同一 Todo 的产物。", "引用产物。",
                "已登记。", "worker", a, agent_id=a, refs=[{"kind": "artifact", "id": mine["id"]}],
                generation=g)
            self.assertEqual([{"kind": "artifact", "id": mine["id"]}], fact["refs"])
            link = s.row("SELECT version_id FROM artifact_links WHERE artifact_id=? AND link_kind='management' AND link_id=?",
                         (mine["id"], fact["id"]))
            self.assertEqual(mine["versionId"], link["version_id"])
            with self.assertRaisesRegex(Conflict, "does not belong"):
                s.record_management_fact(
                    "work", "fact:cross", "milestone", "跨 Todo", "cross", "cross", "cross",
                    "worker", a, agent_id=a, refs=[{"kind": "artifact", "id": theirs["id"]}], generation=g)
            # Retries keep the original row and its version link.
            again = s.record_management_fact(
                "work", "fact:artifact", "milestone", "报告已登记", "同一 Todo 的产物。", "引用产物。",
                "已登记。", "worker", a, agent_id=a, refs=[{"kind": "artifact", "id": mine["id"]}],
                generation=g)
            self.assertEqual(fact["id"], again["id"])

    def test_ask_keeps_the_report_version_it_was_asked_against(self):
        self.profile()
        plan = self.root / "report.md"
        plan.write_text("# v1")
        with closing(Store(self.root)) as s:
            g = s.activate({"address": "t-chief", "app": "codex"}, auto=True)["generation"]
            first = s.pin_artifact("work", path=str(plan), title="report", created_by="user", pinned_by="user")
            s.ask("work", 1, g, "Approve?", "Impact", ["yes"], report_ref=first["id"])
            decision = s.row("SELECT id FROM decisions WHERE todo_id='work'")
            bound = s.row("SELECT version_id FROM artifact_links WHERE artifact_id=? AND link_kind='decision' AND link_id=?",
                          (first["id"], decision["id"]))
            self.assertEqual(first["versionId"], bound["version_id"])
            plan.write_text("# v2")
            second = s.pin_artifact("work", path=str(plan), title="report", created_by="user", pinned_by="user")
            self.assertEqual(first["id"], second["id"])
            self.assertNotEqual(first["versionId"], second["versionId"])
            # The Ask still points at v1, and both versions stay readable.
            self.assertEqual(first["versionId"], s.row(
                "SELECT version_id FROM artifact_links WHERE artifact_id=? AND link_kind='decision' AND link_id=?",
                (first["id"], decision["id"]))["version_id"])
            old = s.artifact(first["id"], first["versionId"])
            new = s.artifact(first["id"], second["versionId"])
            self.assertNotEqual(old["sha256"], new["sha256"])
            self.assertEqual(first["versionId"], old["versionId"])

    def test_only_a_same_todo_passed_review_marks_its_bound_version(self):
        self.profile(("work", "other"))
        plan = self.root / "plan.md"
        plan.write_text("# v1")
        with closing(Store(self.root)) as s:
            g = s.activate({"address": "t-chief", "app": "codex"}, auto=True)["generation"]
            s.bind("work", {"address": "t-a", "app": "claude-code"})
            a = s.row("SELECT worker_id FROM workers WHERE address='t-a'")["worker_id"]
            review_sql = ("INSERT INTO delivery_reviews(id,todo_id,target,head_sha,target_branch,base_sha,contract,"
                          "reviewer,state,created,updated) VALUES(?,?,'{}',?,'main',?,'v',?,'passed',1000,1000)")
            first = s.pin_artifact("work", path=str(plan), title="plan", created_by="user", pinned_by="user")
            s.db.execute(review_sql, ("r-work", "work", "a" * 40, "b" * 40, a))
            s.pin_artifact("work", path=str(plan), title="plan", created_by="chief", pinned_by="chief",
                           source_kind="review_report", source_id="r-work", link_kind="review", generation=g)
            self.assertEqual("verified", s.artifact(first["id"], first["versionId"])["state"])
            plan.write_text("# v2")
            second = s.pin_artifact("work", path=str(plan), title="plan", created_by="user", pinned_by="user")
            # The new version does not inherit the review linked to v1.
            self.assertEqual("current", s.artifact(first["id"], second["versionId"])["state"])
            # A review from another Todo, or one that does not exist, cannot be bound.
            s.db.execute(review_sql, ("r-other", "other", "c" * 40, "d" * 40, a))
            for review_id in ("r-other", "missing"):
                with self.assertRaisesRegex(Conflict, "does not belong"):
                    s.pin_artifact("work", path=str(plan), title="plan", created_by="chief", pinned_by="chief",
                                   source_kind="review_report", source_id=review_id, link_kind="review",
                                   generation=g)
            # A historical cross-Todo link stays readable and diagnosable, never verified.
            s.db.execute("INSERT INTO artifact_links(artifact_id,version_id,link_kind,link_id,created)"
                         " VALUES(?,?,'review','r-other',1000)", (first["id"], second["versionId"]))
            self.assertEqual("pending", s.artifact(first["id"], second["versionId"])["state"])
            # An invalidated artifact reports invalid, not passed.
            s.db.execute("UPDATE artifact_versions SET invalidated_at=1001 WHERE id=?", (first["versionId"],))
            self.assertEqual("invalid", s.artifact(first["id"], first["versionId"])["state"])

    def test_a_stale_phase_write_is_rejected_after_the_revision_moves(self):
        self.profile()
        with closing(Store(self.root)) as s:
            g = s.activate({"address": "t-chief", "app": "codex"}, auto=True)["generation"]
            s.db.execute("INSERT INTO actions(id,todo_id,generation,revision,kind,target,intent,state,updated,sender,created)"
                         " VALUES('confirmed-one','work',1,1,'send','{}','{}','confirmed',1,'chief',1)")
            self.assertEqual(1, s.todo("work")["revision"])
            first = s.upsert_phase("work", "delivery", "交付", 0, "active", "验收通过", ["one"],
                                   generation=g, expected_revision=1)
            self.assertEqual(2, s.todo("work")["revision"])
            self.assertEqual("active", first["status"])
            counts = lambda: (s.row("SELECT COUNT(*) n FROM phases")["n"],
                              s.row("SELECT COUNT(*) n FROM outbox")["n"],
                              s.row("SELECT COUNT(*) n FROM management_facts")["n"])
            before = counts()
            with self.assertRaisesRegex(Conflict, "todo revision changed"):
                s.upsert_phase("work", "delivery", "交付", 0, "blocked", "验收通过", ["one"],
                               generation=g, expected_revision=1)
            self.assertEqual("active", s.row(
                "SELECT status FROM phases WHERE todo_id='work' AND phase_key='delivery'")["status"])
            self.assertEqual(before, counts())
            self.assertEqual("confirmed", s.row("SELECT state FROM actions WHERE id='confirmed-one'")["state"])
            # An identical retry is a read: no second write, no revision bump.
            again = s.upsert_phase("work", "delivery", "交付", 0, "active", "验收通过", ["one"],
                                   generation=g, expected_revision=1)
            self.assertEqual(first["id"], again["id"])
            self.assertEqual(2, s.todo("work")["revision"])
            # A write carrying the current revision still lands.
            moved = s.upsert_phase("work", "delivery", "交付", 0, "completed", "验收通过", ["one", "two"],
                                   generation=g, expected_revision=2)
            self.assertEqual(("completed", ["one", "two"]), (moved["status"], moved["evidence"]))
            self.assertEqual(3, s.todo("work")["revision"])

    def test_cli_artifact_pin_binds_a_review_report_to_the_reviewed_version(self):
        self.profile(("work", "other"))
        plan = self.root / "plan.md"
        plan.write_text("# v1")
        with closing(Store(self.root)) as s:
            g = s.activate({"address": "t-chief", "app": "codex"}, auto=True)["generation"]
            s.bind("work", {"address": "t-a", "app": "claude-code"})
            a = s.row("SELECT worker_id FROM workers WHERE address='t-a'")["worker_id"]
            review_sql = ("INSERT INTO delivery_reviews(id,todo_id,target,head_sha,target_branch,base_sha,contract,"
                          "reviewer,state,created,updated) VALUES(?,?,'{}',?,'main',?,'v',?,'passed',1000,1000)")
            s.db.execute(review_sql, ("r-work", "work", "a" * 40, "b" * 40, a))
            s.db.execute(review_sql, ("r-other", "other", "c" * 40, "d" * 40, a))
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}

        def pin(*extra, source="review_report"):
            return subprocess.run(
                [sys.executable, "-m", "chief_time", "--root", str(self.root), "artifact-pin", "work",
                 "--path", str(plan), "--title", "report", "--category", "review",
                 "--source-kind", source, *extra],
                capture_output=True, text=True, env=env)

        made = pin("--source-id", "r-work")
        self.assertEqual(0, made.returncode, made.stderr)
        first = json.loads(made.stdout)
        self.assertEqual("verified", first["state"])
        with closing(sqlite3.connect(self.root / "chief.db")) as db:
            link = db.execute("SELECT link_kind,link_id,version_id FROM artifact_links"
                              " WHERE artifact_id=? AND version_id=?", (first["id"], first["versionId"])).fetchone()
        self.assertEqual(("review", "r-work", first["versionId"]), link)
        # A later version pinned through the ordinary entry keeps a message link and does not inherit.
        plan.write_text("# v2")
        second = json.loads(pin(source="user_attach").stdout)
        self.assertEqual(first["id"], second["id"])
        self.assertNotEqual(first["versionId"], second["versionId"])
        self.assertEqual("current", second["state"])
        with closing(Store(self.root)) as s:
            self.assertEqual("verified", s.artifact(first["id"], first["versionId"])["state"])
        # A cross-Todo or missing review is refused by the same entry.
        for review_id in ("r-other", "missing"):
            refused = pin("--source-id", review_id)
            self.assertNotEqual(0, refused.returncode, review_id)
            self.assertIn("does not belong", refused.stderr)

    def test_ask_key_is_idempotent_and_report_ref_must_belong_to_the_todo(self):
        self.profile()
        with closing(Store(self.root)) as s:
            g = s.activate({"address": "t-chief", "app": "codex"}, auto=True)["generation"]
            s.bind("work", {"address": "t-a", "app": "claude-code"})
            a = s.row("SELECT worker_id FROM workers WHERE address='t-a'")["worker_id"]
            t = s.ask("work", 1, g, "Question?", "Impact", ["yes"], ask_key="ask-1")
            self.assertEqual(2, t["revision"])
            again = s.ask("work", 1, g, "Question?", "Impact", ["yes"], ask_key="ask-1")
            self.assertEqual(2, again["revision"])
            self.assertEqual(1, s.row("SELECT COUNT(*) n FROM decisions")["n"])
            with self.assertRaises(Conflict):
                s.ask("work", 2, g, "Different?", "Impact", ["yes"], ask_key="ask-1")
            with self.assertRaises(Conflict):
                s.ask("work", 2, g, "Question 2?", "Impact", ask_key="ask-2", agent_id="not-bound")
            with self.assertRaises(Conflict):
                s.ask("work", 2, g, "Question 3?", "Impact", ask_key="ask-3", report_ref="missing")

    def test_artifact_pin_is_idempotent_and_rejects_cross_identity_links(self):
        self.profile()
        plan = self.root / "plan.md"
        plan.write_text("# plan")
        other = self.root / "other.md"
        other.write_text("# other")
        with closing(Store(self.root)) as s:
            first = s.pin_artifact("work", path=str(plan), title="plan", created_by="user", pinned_by="user", source_id="web")
            again = s.pin_artifact("work", path=str(plan), title="plan", created_by="user", pinned_by="user", source_id="web")
            self.assertEqual((first["id"], first["versionId"]), (again["id"], again["versionId"]))
            self.assertEqual(["web"], s.artifact("0")["requests"])
            self.assertEqual(first["id"], s.artifact("index:0")["id"])
            second = s.pin_artifact("work", path=str(other), title="other", created_by="user", pinned_by="user")
            self.assertNotEqual(first["id"], second["id"])
            self.assertEqual(2, s.row("SELECT COUNT(*) n FROM artifacts")["n"])
            with self.assertRaises(sqlite3.IntegrityError):
                with s.tx():
                    s.db.execute("INSERT INTO artifact_versions(id,artifact_id,version_key,kind,path,sha256,size,source_kind,pinned_by,created)"
                                 " VALUES(?,?,?,'file',?,?,1,'user_attach','user',1)",
                                 (uuid.uuid4().hex, first["id"], "x" * 64, str(other), "a" * 64))
            with self.assertRaises(sqlite3.IntegrityError):
                with s.tx():
                    s.db.execute("INSERT INTO artifact_links(artifact_id,version_id,link_kind,link_id,created)"
                                 " VALUES(?,?,'message','bad',1)", (first["id"], second["versionId"]))
            with self.assertRaises(sqlite3.IntegrityError):
                with s.tx():
                    s.db.execute("UPDATE artifacts SET source_key='file:/changed' WHERE id=?", (first["id"],))

    def test_cache_failure_keeps_sqlite_and_rebuild_repairs_json(self):
        self.profile()
        plan = self.root / "plan.md"
        plan.write_text("# plan")
        with closing(Store(self.root)) as s:
            s.pin_artifact("work", path=str(plan), title="plan", created_by="user", pinned_by="user", source_id="web")
            (self.root / "thread.json").unlink()
            with patch.object(schema11, "write_meta", side_effect=OSError("cache down")):
                with self.assertRaises(OSError):
                    s.rebuild_artifact_cache()
            self.assertEqual(1, s.row("SELECT COUNT(*) n FROM artifacts")["n"])
            with patch.object(schema11, "write_meta", side_effect=OSError("cache down")):
                with closing(Store(self.root)) as reopened:
                    self.assertEqual(1, reopened.row("SELECT COUNT(*) n FROM artifacts")["n"])
                    self.assertIn("cache down", reopened.cache_error or "")
            s.rebuild_artifact_cache()
            cache = json.loads((self.root / "thread.json").read_text())["artifacts"]
            self.assertEqual(1, len(cache))
            self.assertTrue(cache[0]["artifact_id"])
            self.assertEqual("web", cache[0]["requests"][0])

    def test_new_bytes_create_a_new_version_under_the_same_artifact(self):
        self.profile()
        plan = self.root / "plan.md"
        plan.write_text("# v1")
        with closing(Store(self.root)) as s:
            first = s.pin_artifact("work", path=str(plan), title="plan", created_by="user", pinned_by="user")
            plan.write_text("# v2")
            second = s.pin_artifact("work", path=str(plan), title="plan", created_by="user", pinned_by="user")
            self.assertEqual(first["id"], second["id"])
            self.assertNotEqual(first["versionId"], second["versionId"])
            self.assertEqual(2, s.row("SELECT COUNT(*) n FROM artifact_versions")["n"])
            self.assertEqual(second["versionId"], s.artifact("0")["versionId"])


if __name__ == "__main__":
    unittest.main()
