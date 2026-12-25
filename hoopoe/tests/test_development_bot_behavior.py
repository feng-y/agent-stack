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
            self.assertEqual((400,"一段职责或记忆最多 128 KB：SOUL.md"),(refused["status"],refused["error"]))
            empty=call("bot-settings",channel="")["data"]["fields"]["soul"]["version"]
            self.assertEqual(200,call("bot-save",channel="",field="soul",text=role,expect=empty)["status"])
            self.assertIn("128 KB",call("bot-save",channel="",field="memory",text=role*2,expect=empty)["error"])
            job=workspace_bots.pin(catalog,"workspace-bot-long@1")
            text=development_bot._responsibility(s,"w",job)
            path=Path(text.rsplit(": ",1)[1])
            self.assertLess(len(text.encode()),1000)
            self.assertEqual((role,0o600),(path.read_text(encoding="utf-8"),path.stat().st_mode&0o777))
            self.assertEqual("short",development_bot._responsibility(s,"w",{**job,"job":"short"}))

    def test_a_bot_carries_its_files_and_the_agent_reads_a_note_when_it_needs_it(self):
        with TemporaryDirectory() as d:
            catalog=Path(d)/"goals"
            root=catalog/"g"
            Store(root).close()
            core_peer.identity(catalog,create=True)
            write=lambda **body:core_peer.local_call(catalog,"bot-template-write",{"payload":json.dumps(body,ensure_ascii=False)})
            draft=lambda files,expect=0:write(action="draft",slug="files",expect=expect,definition={"name":"Files","job":"Review the storage layer.","files":files})
            for files,why in (({},"记忆文件无效"),({"notes.md":"x"},"MEMORY.md 或 memory"),({"memory/../../x.md":"x"},"MEMORY.md 或 memory"),
                              ({"memory/.x.md":"x"},"MEMORY.md 或 memory"),({"memory/a.md":" "},"memory/a.md 不能为空"),
                              ({"memory/A.md":"x","memory/a.md":"y"},"大小写"),({"MEMORY.md":"ok\nbad\x07"},"MEMORY.md 第 2 行")):
                refused=draft(files)
                self.assertEqual(400,refused["status"],files)
                self.assertIn(why,refused["error"])
            index="\n".join(f"- fact {n}" for n in range(1,204))
            files={"MEMORY.md":index,"memory/表结构.md":"The orders table is split by month."}
            self.assertEqual(200,draft(files)["status"])
            self.assertEqual(200,write(action="publish",slug="files",expect=1)["status"])
            bot=workspace_bots.pin(catalog,"workspace-bot-files@1")
            self.assertEqual(files,development_bot._validated(json.loads(json.dumps(bot)))["files"])
            with self.assertRaises(Conflict):
                development_bot._validated({**bot,"files":{**files,"MEMORY.md":"changed"}})
            text=development_bot.guidance(root,bot)
            home=root/"development-bots"/bot["version"]
            self.assertTrue(text.startswith("Review the storage layer."))
            self.assertIn("- fact 200\n(3 more lines in "+str(home/"MEMORY.md"),text)
            self.assertNotIn("- fact 201",text)
            self.assertIn(str(home/"memory")+": 表结构.md",text)
            self.assertNotIn("split by month",text)
            self.assertEqual("The orders table is split by month.",(home/"memory/表结构.md").read_text(encoding="utf-8"))
            self.assertEqual(index,(home/"MEMORY.md").read_text(encoding="utf-8"))
            away=development_bot.guidance(root,bot,here=False)
            self.assertIn("split by month",away)
            self.assertNotIn(str(home),away)

    def test_selected_native_runtime_not_replaced(self):
        for argv in (["codex","--no-daemon"],["claude"]):
            self.assertEqual(bootstrap({"source":"native","argv":argv})[:-1],argv)
        self.assertEqual(bootstrap({"source":"custom","argv":["iscc"]}),["iscc"])
