from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

from chief_time import core_peer, runtime_catalog, web_api
from chief_time.store import Store


class WorkbenchTaskAdmissionTests(unittest.TestCase):
    def test_scope_idempotence_configure_then_start(self):
        with TemporaryDirectory() as d:
            catalog=Path(d)/"goals"
            request={"requestId":"f"*32,"title":"Fixture task","project":"Rook","goal":"isolate UI test",
                     "acceptance":"verify desktop and mobile","pipeline":"rook-delivery@1","scope":"develop"}
            with patch("chief_time.handoff.ensure_chief") as start:
                create=core_peer.local_call(catalog,"task-create",request)
                self.assertEqual(create["status"],200)
                self.assertFalse(create["data"]["started"])
                self.assertEqual(core_peer.local_call(catalog,"task-create",request),create)
                self.assertEqual(core_peer.local_call(catalog,"task-create",{**request,"title":"changed"})["status"],409)
                start.assert_not_called()
            task=create["data"]["thread"]
            root=catalog/task
            with closing(Store(root)) as store:
                state=web_api.get_state(store,"")
                self.assertEqual(state["thread"]["pipeline"]["id"],"rook-delivery@1")
                self.assertEqual(len(state["todos"]),1)
                self.assertEqual(set(state["todos"][0]["authority"]),{"worktree","launch","send"})
                p=state["served"]["profileId"]
            with patch("chief_time.handoff.ensure_chief",return_value={"state":"waiting_for_native_readiness"}) as start:
                self.assertEqual(core_peer.local_call(catalog,"task-start",{"goal":task,"profile":p})["status"],409)
                self.assertEqual(core_peer.local_call(catalog,"task-start",{"goal":task,"profile":"other"})["status"],409)
                start.assert_not_called()
                exe=Path(d)/"wrapper"
                exe.write_text("#!/bin/sh\nexit 0\n");exe.chmod(0o700)
                selected=runtime_catalog.register(catalog,"fake","claude-code",str(exe),[])
                runtime_catalog.pin(root,"chief",selected["ref"])
                ok=core_peer.local_call(catalog,"task-start",{"goal":task,"profile":p})
                self.assertEqual(ok["data"]["state"],"waiting_for_native_readiness")
                start.assert_called_once()

    def test_observation_task_no_implicit_launch_permissions(self):
        with TemporaryDirectory() as d:
            cat=Path(d)
            r={"requestId":"e"*32,"title":"History only","project":"Test","goal":"watch","acceptance":"none",
               "pipeline":"standard-delivery@1","scope":"observe"}
            bad=core_peer.local_call(cat,"task-create",{**r,"scope":"merge"})
            self.assertEqual(bad["status"],400)
            result=core_peer.local_call(cat,"task-create",r)
            with closing(Store(cat/result["data"]["thread"])) as s:
                self.assertEqual(s.todo("work")["authority"],[])
                self.assertEqual(s.profile()["mode"],"stopped")
