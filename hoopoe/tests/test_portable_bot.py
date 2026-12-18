import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from chief_time import portable_bot, development_bot
from chief_time.store import Conflict

class PortableBotTest(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.file=self.root/"export.json"
        self.bundle=dict(bot=dict(id="orca-x",name="Orca x",agent="claude",paused=False),
                         files={"SOUL.md":"role\n", "MEMORY.md":"memory\n"},
                         dependencies={"required":["skill:delivery"],"inactiveAutomations":[]},
                         skillSnapshot={"names":["delivery"],"files":{"skills/delivery/SKILL.md":"scope and evidence\n"}})

    def write(self):
        self.file.write_text(json.dumps({"version":portable_bot._version(self.bundle),"bundle":self.bundle}))
        self.file.chmod(0o600)

    def test_preserves_text_and_checks_version(self):
        self.write()
        r=portable_bot.snapshot(self.file)
        self.assertEqual(r["sourceVersion"],portable_bot._version(self.bundle))
        self.assertIn("scope and evidence\n",r["job"])
        self.assertIn("role\n",r["job"])
        self.file.write_text(self.file.read_text().replace("scope and evidence","changed"))
        with self.assertRaisesRegex(Conflict,"pinned revision"):
            portable_bot.snapshot(self.file)

    def test_definition_has_no_runtime_and_ignores_foreign_launch_metadata(self):
        self.bundle["bot"].pop("agent")
        self.write()
        baseline = portable_bot.snapshot(self.file)
        self.bundle["bot"].update(agent="foreign-agent", launch={
            "model": "foreign-model", "options": ["--foreign-runtime-arg"]})
        self.write()
        result = portable_bot.snapshot(self.file)
        self.assertNotEqual(result["sourceVersion"], baseline["sourceVersion"])
        self.assertEqual({k:v for k,v in result.items() if k not in ("sourceVersion", "version")},
                         {k:v for k,v in baseline.items() if k not in ("sourceVersion", "version")})
        self.assertNotIn("foreign", result["job"])

    def test_missing_bot_capabilities_still_refuse(self):
        self.bundle["dependencies"]["required"].append("tool:absent")
        self.write()
        with self.assertRaisesRegex(Conflict,"capabilities"):
            portable_bot.snapshot(self.file)

    def test_receipt_is_used_by_existing_first_send(self):
        self.write()
        record=portable_bot.snapshot(self.file)
        class Store:
            def rows(self,*args):return [{"intent":json.dumps({"bot":record})}]
            def todo(self,*args):return dict(goal="implementation goal",acceptance="coverage result")
        prompt=development_bot.instruction(Store(),"one","worker","do the work")
        for content in ("Orca x","scope and evidence","implementation goal","coverage result"):
            self.assertIn(content,prompt)

    def test_outbound_home_pins_role_without_any_local_state_or_overwrite(self):
        folder=self.root/"hoopoe-development"
        result=portable_bot.export_development_home(folder)
        self.assertEqual(set(x.name for x in folder.iterdir()),{"bot.json","SOUL.md","MEMORY.md"})
        self.assertNotIn("agent",json.loads((folder/"bot.json").read_text()))
        target=self.root/"orca-target"
        tagged=portable_bot.export_development_home(target,"codex")
        self.assertEqual(json.loads((target/"bot.json").read_text())["agent"],"codex")
        self.assertEqual(result["version"],tagged["version"])
        self.assertEqual((folder/"SOUL.md").read_bytes(),(target/"SOUL.md").read_bytes())
        self.assertEqual((folder/"SOUL.md").read_text(),development_bot.snapshot()["job"]+"\n")
        self.assertEqual(result["version"],development_bot.snapshot()["version"])
        with self.assertRaises(FileExistsError):
            portable_bot.export_development_home(folder,"claude")
