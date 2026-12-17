import os
import stat
import tempfile
import unittest
from pathlib import Path

from chief_time.web_api import publish_start_link


class ServiceBootstrapTest(unittest.TestCase):
    def test_owner_only_and_atomic_replacement(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'run' / 'start.url'
            target = Path(d) / 'unrelated'
            target.write_text('unchanged')
            path.parent.mkdir(mode=0o700)
            path.symlink_to(target)
            publish_start_link(path, 'http://127.0.0.1:8765/#cap=fixture')
            self.assertFalse(path.is_symlink())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(target.read_text(), 'unchanged')
            self.assertTrue(path.read_text().endswith('/#cap=fixture\n'))

    def test_reject_nonprivate_directory(self):
        with tempfile.TemporaryDirectory() as d:
            os.chmod(d, 0o755)
            path = Path(d) / 'start.url'
            with self.assertRaises(ValueError):
                publish_start_link(path, 'do-not-expose')
            self.assertFalse(path.exists())
