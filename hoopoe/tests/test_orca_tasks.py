from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from chief_time import handoff, orca_tasks
from chief_time.store import Conflict, Store


FIXTURE = Path(__file__).parent / "fixtures" / "orca-task-list-v1.json"


class OrcaTaskImportTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.catalog = Path(tmp.name) / "goals"
        self.fixture = json.loads(FIXTURE.read_text())
        self.primary, self.dependent = self.fixture["result"]["tasks"]

    def ingest(self, payload=None, *, scope="develop", source="trial"):
        return orca_tasks.import_definitions(self.catalog, source, "fixture", payload or self.fixture, scope=scope)

    def test_real_orca_export_keeps_exact_spec_ids_and_dependency_gate(self):
        data = deepcopy(self.fixture)
        data["result"]["tasks"].reverse()
        data["result"]["tasks"][0]["parent_id"] = self.primary["id"]
        first = self.ingest(data)
        self.assertTrue(first["created"])
        self.assertFalse(first["started"])
        self.assertEqual([t["id"] for t in first["tasks"]], [self.primary["id"], self.dependent["id"]])
        self.assertEqual(first["tasks"][0]["spec"], self.primary["spec"])
        self.assertTrue(first["tasks"][0]["spec"].endswith("\n"))
        self.assertTrue(first["tasks"][0]["schedulable"])
        self.assertFalse(first["tasks"][1]["schedulable"])
        self.assertEqual(first["tasks"][1]["unmetDependencies"], [self.primary["id"]])
        root = self.catalog / first["thread"]
        self.assertEqual(handoff.meta(root)["orcaTasks"][1]["parent_id"], self.primary["id"])
        with closing(Store(root)) as s:
            a, b = self.primary["id"], self.dependent["id"]
            self.assertEqual(s.todo(a)["goal"], self.primary["spec"])
            self.assertEqual(s.todo(b)["authority"], ["worktree", "launch", "send"])
            self.assertFalse(s.profile()["binding"])
            self.assertFalse(s.rows("SELECT id FROM actions"))
            with self.assertRaisesRegex(Conflict, "dependencies"):
                s.change_todo(b, 1, status="completed", evidence=["too early"])
            s.change_todo(a, 1, status="completed", evidence=["local verification"])
            self.assertTrue(s.ready(s.todo(b)))
        data["result"]["tasks"].reverse()
        again = self.ingest(data)
        self.assertFalse(again["created"])
        self.assertEqual(again["thread"], first["thread"])
        self.assertEqual(again["tasks"][0]["status"], "completed")
        self.assertTrue(again["tasks"][1]["schedulable"])

    def test_foreign_completion_and_terminal_are_not_imported_as_local_authority(self):
        self.primary.update(status="completed", result="unverified foreign result",
                            created_by_terminal_handle="foreign-terminal")
        first = self.ingest(scope="observe")
        root = self.catalog / first["thread"]
        with closing(Store(root)) as s:
            a, b = self.primary["id"], self.dependent["id"]
            self.assertEqual(s.todo(a)["status"], "pending")
            self.assertEqual(s.todo(a)["authority"], [])
            self.assertFalse(s.ready(s.todo(a)))
            self.assertEqual(s.todo(b)["unmet_dependencies"], [a])
            self.assertNotIn("foreign-terminal", json.dumps(handoff.meta(root)))
            self.assertNotIn("foreign-terminal", json.dumps(first))
        with self.assertRaisesRegex(Conflict, "already imported"):
            self.ingest(scope="develop")
        self.primary["spec"] += "modified"
        with self.assertRaisesRegex(Conflict, "already imported"):
            self.ingest(scope="observe")

    def test_rejects_incomplete_and_cyclic_graph_before_registration(self):
        with self.assertRaisesRegex(Conflict, "all related Orca Tasks"):
            self.ingest([self.dependent])
        self.primary["deps"] = [self.dependent["id"]]
        with self.assertRaisesRegex(Conflict, "cyclic.*dependencies"):
            self.ingest()
        self.primary["deps"] = []
        self.primary["parent_id"] = self.dependent["id"]
        self.dependent["parent_id"] = self.primary["id"]
        with self.assertRaisesRegex(Conflict, "cyclic.*parents"):
            self.ingest()
        self.assertFalse(self.catalog.exists())

    def test_accepts_real_single_task_envelope(self):
        r = self.ingest({"ok": True, "result": {"task": self.primary}})
        self.assertEqual(r["tasks"][0]["id"], self.primary["id"])
        self.assertEqual(r["tasks"][0]["spec"], self.primary["spec"])


if __name__ == "__main__":
    unittest.main()
