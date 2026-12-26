from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import patch

import goal_fixture
from chief_time import core_peer, deployment, handoff, runtime_catalog as rt, web_api
from chief_time.store import Conflict, Store


class RuntimeCatalogTests(unittest.TestCase):
    def setUp(self):
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.catalog = self.root/"goals"
        self.task = handoff.create(self.catalog,"work","test","Test")
        self.wrapper = self.root/"direct-wrapper"
        self.wrapper.write_text("#!/bin/sh\nexit 0\n")
        self.wrapper.chmod(0o700)

    def register(self, name="iscc", args=None):
        return rt.register(self.catalog,name,"claude-code",str(self.wrapper),args or [])

    def test_registration_public_state_pin_and_nonoverwriting_updates(self):
        first = self.register()
        self.assertEqual(first,self.register())
        self.assertEqual(first["entryStatus"],"entry-verified")
        self.assertEqual(first["nativeStartup"],"not-tested")
        rt.pin(self.task,"development",first["ref"])
        second = self.register(args=["--mock"])
        self.assertNotEqual(first["ref"],second["ref"])
        self.assertEqual(rt.select(self.task,"development")["argv"],[str(self.wrapper)])
        self.assertEqual(len(rt.list_runtimes(self.catalog)),2)
        rows=core_peer.local_call(self.catalog,"runtimes",{})["data"]
        self.assertNotIn(str(self.wrapper),json.dumps(rows))
        self.assertNotIn("--mock",json.dumps(rows))
        with closing(Store(self.task)) as s:
            wire=web_api.get_state(s,"")["thread"]["runtimeBindings"]
        self.assertEqual(wire,{"development":{"ref":first["ref"],"kind":"claude-code"}})
        with self.assertRaises(Conflict):
            rt.select(self.task,"review")
        self.wrapper.write_text("#!/bin/sh\nexit 1\n")
        self.assertEqual(rt.list_runtimes(self.catalog)[0]["entryStatus"],"changed")
        with self.assertRaisesRegex(Conflict,"changed"):
            rt.select(self.task,"development")
        with self.assertRaisesRegex(Conflict,"verified executable"):
            rt.pin(self.task,"review",first["ref"])

    def test_old_defaults_do_not_leak_into_new_tasks_or_replace_existing_bindings(self):
        entry = self.register("legacy")
        for role in rt.DEFAULT_ROLES:
            rt.pin(self.task, role, entry["ref"])
        old = rt.bindings(self.task)
        (self.catalog/rt.DEFAULTS_FILE).write_text(json.dumps(old))
        self.assertEqual(rt.defaults(self.catalog), {})
        self.assertEqual(rt.bindings(handoff.create(self.catalog, "next", "test", "Next")), {})
        self.assertEqual(rt.select(self.task, "chief")["argv"], [str(self.wrapper)])
        self.assertEqual(rt.bindings(self.task), old)
        with self.assertRaises(Conflict):
            rt.set_default(self.catalog, "chief", entry["ref"], "")

    def test_never_translate_shell_alias_or_store_tokens(self):
        with patch("chief_time.runtime_catalog.shutil.which",return_value=None):
            with self.assertRaisesRegex(Conflict,"absolute executable wrapper"):
                rt.register(self.catalog,"iscc","claude-code","iscc",[])
        with self.assertRaisesRegex(Conflict,"not a shell"):
            rt.register(self.catalog,"iscc","claude-code","/bin/sh",["-c","claude"])
        with self.assertRaisesRegex(Conflict,"credentials"):
            self.register(args=["--api-key=mock"])
        with self.assertRaisesRegex(Conflict,"--no-daemon"):
            rt.register(self.catalog,"codex","codex",str(self.wrapper),[])
        with closing(Store(self.task)) as s:
            self.assertEqual(web_api.get_state(s,"")["thread"]["runtimeBindings"],{})

    def test_pins_survive_transfer_without_implicit_machine_fallback(self):
        runtime = self.register()
        rt.pin(self.task,"chief",runtime["ref"])
        with closing(Store(self.task)) as s:
            s.activate({"address":"t1","app":"claude-code"},False)
            other=self.register("mscc")
            with self.assertRaisesRegex(Conflict,"existing Chief"):
                rt.pin(self.task,"chief",other["ref"])
            s.set_mode("stopped")
            archive=self.root/"archive.zip"
            deployment.export_profile(s,archive)
        dest=self.root/"other-machine"/"work"
        deployment.import_profile(dest,archive)
        self.assertEqual(rt.bindings(dest)["chief"]["ref"],runtime["ref"])
        core_peer.identity(dest.parent,create=True)
        with self.assertRaisesRegex(Conflict,"different Core or is missing"):
            rt.select(dest,"chief")
        other=rt.register(dest.parent,"iscc","claude-code",str(self.wrapper),[])
        rt.pin(dest,"chief",other["ref"])
        self.assertEqual(rt.select(dest,"chief")["ref"],other["ref"])

    def test_core_peer_runtime_list_validates_owner_and_shape(self):
        a=self.register()
        s=core_peer.identity(self.catalog)
        req={"id":"a"*32,"node":s,"v":core_peer.VERSION,"op":"runtimes","args":{}}
        self.assertEqual(core_peer.execute(self.catalog,req)["data"],[a])
        self.assertEqual(core_peer.execute(self.catalog,{**req,"node":"b"*32})["status"],409)
        self.assertEqual(core_peer.execute(self.catalog,{**req,"args":{"argv":"all"}})["status"],400)
