import datetime as dt
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import tarfile
import unittest
from unittest.mock import patch

P = Path(__file__).resolve().parents[1] / "src/chief_time/backup.py"
spec = importlib.util.spec_from_file_location("backup", P)
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = backup.private_root(Path(self.tmp.name) / "backup")
        self.day = dt.date(2026, 12, 14)

    def tearDown(self):
        self.tmp.cleanup()

    def sample(self, day, value=b"one"):
        return backup.pack({"memory/notes.json": value}, day.isoformat(), {})

    def put(self, day):
        return backup.publish(self.root, day.isoformat(), self.sample(day))

    def test_seven_calendar_days_and_unrelated_directories(self):
        for delta in range(10):
            self.put(self.day - dt.timedelta(days=delta))
        legacy = self.put(self.day - dt.timedelta(days=10))
        legacy.rename(self.root / (legacy.name + "-abc1234"))
        (self.root / "unrelated").mkdir()
        old = self.root / "2026-01-01"
        old.mkdir(mode=0o700)
        (old / "not-a-backup").write_text("keep")
        symlink = self.root / "2026-01-02"
        symlink.symlink_to(self.root / "unrelated")
        report = backup.prune(self.root, self.day)
        self.assertEqual(len(report["removed"]), 4)
        self.assertEqual({(self.day - dt.timedelta(days=i)).isoformat() for i in range(7)},
                         {p.name for p in self.root.iterdir()
                          if p.name >= "2026-12-01" and p.name.startswith("2026")})
        self.assertTrue((old / "not-a-backup").is_file())
        self.assertTrue(symlink.is_symlink())
        self.assertTrue((self.root / "unrelated").is_dir())

    def test_publish_is_verified_idempotent_and_restore_is_separate(self):
        day = self.day.isoformat()
        data = self.sample(self.day)
        dest = backup.publish(self.root, day, data)
        self.assertEqual(dest, backup.publish(self.root, day, data))
        with self.assertRaises(ValueError):
            backup.publish(self.root, day, self.sample(self.day, b"changed"))
        with self.assertRaises(ValueError):
            backup.publish(self.root, day, data, "0" * 64)
        output = Path(self.tmp.name) / "review"
        backup.restore(dest / backup.ARCHIVE, output)
        self.assertEqual(b"one", (output / "memory/notes.json").read_bytes())
        with self.assertRaises(ValueError):
            backup.restore(dest / backup.ARCHIVE, output)
        self.assertEqual(data, backup.load_dir(dest, day))

    def test_manifest_and_traversal_rejected(self):
        with self.assertRaises(ValueError):
            backup.pack({"../outside": b"x"}, self.day.isoformat(), {})
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w:gz") as t:
            m = tarfile.TarInfo("bad-link")
            m.type = tarfile.SYMTYPE
            m.linkname = "/etc/passwd"
            t.addfile(m)
        with self.assertRaises(ValueError):
            backup.verify(output.getvalue())

    def test_failed_remote_preserves_old_valid_backup(self):
        old_day = backup.today() - dt.timedelta(days=8)
        old = self.put(old_day)
        cfg = {"root": str(self.root), "targets": {"a": {}, "b": {}}}
        with patch.object(backup, "snapshot", side_effect=lambda c, d: self.sample(dt.date.fromisoformat(d))), \
             patch.object(backup, "send", side_effect=RuntimeError("unavailable")):
            self.assertEqual(1, backup.run(cfg, False))
        self.assertTrue(old.exists())
        with patch.object(backup, "send", side_effect=lambda t, day, data: {
                "status": "PASS", "day": day, "sha256": backup.sha(data)}):
            self.assertEqual(0, backup.run(cfg, False))
        self.assertFalse(old.exists())
        self.assertEqual("PASS", backup.read_status(self.root)["status"])


if __name__ == "__main__":
    unittest.main()
