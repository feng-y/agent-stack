import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from chief_time import core_peer, development_bot, workspace_bots
from chief_time.development_bot import snapshot, bootstrap
from chief_time.store import Conflict, Store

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

    def test_a_long_role_is_saved_whole_and_reaches_the_agent_as_a_file(self):
        with TemporaryDirectory() as d:
            root=Path(d)
            s=Store(root/"goals/g")
            self.addCleanup(s.close)
            catalog=root/"goals"
            core_peer.identity(catalog,create=True)
            call=lambda op,**args:core_peer.local_call(catalog,op,args)
            write=lambda **body:call("bot-template-write",payload=json.dumps(body,ensure_ascii=False))
            role="规则：先读完再动手。\n"*3000  # about 90 KB
            self.assertEqual(200,write(action="draft",slug="long",expect=0,definition={"name":"Long","job":role})["status"])
            self.assertEqual(200,write(action="publish",slug="long",expect=1)["status"])
            self.assertEqual(role,call("bot-templates")["data"]["templates"][0]["versions"][0]["job"])
            refused=write(action="draft",slug="long",expect=2,definition={"name":"Long","job":role*2})
            self.assertEqual((400,"一段职责或记忆最多 128 KB"),(refused["status"],refused["error"]))
            empty=call("bot-settings",channel="")["data"]["fields"]["soul"]["version"]
            self.assertEqual(200,call("bot-save",channel="",field="soul",text=role,expect=empty)["status"])
            self.assertIn("128 KB",call("bot-save",channel="",field="memory",text=role*2,expect=empty)["error"])
            job=workspace_bots.pin(catalog,"workspace-bot-long@1")
            text=development_bot._responsibility(s,"w",job)
            path=Path(text.rsplit(": ",1)[1])
            self.assertLess(len(text.encode()),1000)
            self.assertEqual((role,0o600),(path.read_text(encoding="utf-8"),path.stat().st_mode&0o777))
            self.assertEqual("short",development_bot._responsibility(s,"w",{**job,"job":"short"}))

    def test_selected_native_runtime_not_replaced(self):
        for argv in (["codex","--no-daemon"],["claude"]):
            self.assertEqual(bootstrap({"source":"native","argv":argv})[:-1],argv)
        self.assertEqual(bootstrap({"source":"custom","argv":["iscc"]}),["iscc"])
