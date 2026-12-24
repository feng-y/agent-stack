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

    def test_service_session_survives_restart_and_is_bound_to_origin(self):
        from chief_time.web_session import issue, load_key, valid
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'start.url'
            a=load_key(p)
            origin='http://127.0.0.1:18769'
            cookie=issue(a,origin)
            b=load_key(p)
            self.assertEqual(a,b)
            self.assertTrue(valid(b,origin,cookie))
            self.assertFalse(valid(b,origin,cookie[:-1]+('0' if cookie[-1]!='0' else '1')))
            self.assertFalse(valid(b,'https://example.com',cookie))
            key=p.with_name(p.name+'.session-key')
            key.unlink()
            self.assertFalse(valid(load_key(p),origin,cookie))

    def test_open_local_only_uses_private_loopback_file(self):
        from chief_time.web_open import open_local
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'start.url'
            url='http://127.0.0.1:18769/#cap='+'a'*43
            publish_start_link(p,url)
            with patch('chief_time.web_open.answers',return_value=True),patch('chief_time.web_open.webbrowser.open',return_value=True) as browser:
                self.assertEqual(open_local(p),0)
                browser.assert_called_once_with(url)
            publish_start_link(p,'https://example.com/#cap='+'a'*43)
            with self.assertRaisesRegex(ValueError,'invalid local'):
                open_local(p)

    def test_open_ignores_the_link_an_old_install_left_behind(self):
        from chief_time.web_open import open_local
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            old='http://127.0.0.1:18769/#cap='+'a'*43
            new='http://127.0.0.1:8765/#cap='+'b'*43
            publish_start_link(Path(d)/'.local/share/hoopoe/run/start.url',old)
            env={k:v for k,v in os.environ.items() if k!='HOOPOE_START_FILE'}
            with patch.dict(os.environ,{**env,'HOME':d},clear=True),patch('chief_time.web_open.webbrowser.open',return_value=True) as browser:
                with patch('chief_time.web_open.answers',return_value=False),self.assertRaisesRegex(ValueError,'hoopoe-core start'):
                    open_local()
                browser.assert_not_called()
                publish_start_link(Path(d)/'.local/state/hoopoe/run/start.url',new)
                with patch('chief_time.web_open.answers',return_value=True):
                    open_local()
                browser.assert_called_once_with(new)
