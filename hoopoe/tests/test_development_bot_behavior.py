from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from chief_time.development_bot import snapshot, bootstrap
from chief_time.store import Conflict

class DevelopmentBotBehaviorTest(unittest.TestCase):
    def test_defaults_shared_and_edit_versioned(self):
        with TemporaryDirectory() as a, TemporaryDirectory() as b:
            a,b=Path(a),Path(b)
            first=snapshot(a)
            self.assertEqual(first,snapshot(b))
            note=a/"development-bot.md"
            note.write_text("Report the UI evidence as a link.",encoding="utf-8")
            note.chmod(0o600)
            changed=snapshot(a)
            self.assertEqual(first["id"],changed["id"])
            self.assertNotEqual(first["version"],changed["version"])
            self.assertIn(first["job"],changed["job"])
            self.assertIn("UI evidence",changed["job"])
            self.assertEqual(first,snapshot(b))
            note.chmod(0o644)
            with self.assertRaises(Conflict):snapshot(a)

    def test_selected_native_runtime_not_replaced(self):
        for argv in (["codex","--no-daemon"],["claude"]):
            self.assertEqual(bootstrap({"source":"native","argv":argv})[:-1],argv)
        self.assertEqual(bootstrap({"source":"custom","argv":["iscc"]}),["iscc"])
