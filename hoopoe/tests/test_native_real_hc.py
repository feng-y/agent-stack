"""Opt-in read-only check against a real, isolated hc terminal.

The fixture browser suite can only produce the unavailable path. Run this test with
`CHIEF_REAL_HC_TERMINAL` set to a disposable terminal that prints
`CHIEF_REAL_HC_READY` and stays alive. The test never writes to the terminal.
"""
from contextlib import closing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from chief_time import handoff, web_api
from chief_time.bridge import HC
from chief_time.store import Store


@unittest.skipUnless(os.environ.get("CHIEF_REAL_HC_TERMINAL"), "set CHIEF_REAL_HC_TERMINAL to a disposable hc terminal")
class RealHCReadOnlyTest(unittest.TestCase):
    def test_native_snapshot_reads_the_real_screen(self):
        address = os.environ["CHIEF_REAL_HC_TERMINAL"]
        with TemporaryDirectory() as temp:
            catalog = Path(temp) / "goals"
            root = handoff.create(catalog, "real-hc", "Chief Time", "real HC")
            with closing(Store(root)) as s:
                s.create_todo("work", "read the real screen", "read-only", [], auto=True)
                h = HC()
                s.bind("work", h.identify(address))
                worker = s.row("SELECT worker_id FROM workers WHERE address=?", (address,))
                snap = web_api.native_snapshot(s, worker["worker_id"])
                direct = h.screen(address)
        self.assertEqual(address, snap["address"])
        self.assertEqual(direct["text"], snap["text"])
        self.assertGreater(len(snap["text"]), 0)
        self.assertLessEqual(len(snap["text"]), 12000)


if __name__ == "__main__":
    unittest.main()
