import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from chief_time import __version__
from chief_time.resources import skill_path
from chief_time.skill_install import install_skill,FILES,MARKER


class SkillInstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.home=Path(self.tmp.name)
        self.dst=self.home/".agents/skills/chief-time"
        self.claude=self.home/".claude/skills/chief-time"

    def tearDown(self):self.tmp.cleanup()

    def test_native_install_and_idempotency(self):
        r=install_skill(self.home)
        self.assertFalse(r["activated"])
        self.assertEqual(self.dst,self.claude.resolve())
        for f in FILES:self.assertEqual((skill_path()/f).read_bytes(),(self.dst/f).read_bytes())
        self.assertFalse((self.dst/"src").exists())
        self.assertFalse((self.dst/"scripts").exists())
        self.assertEqual(__version__,json.loads((self.dst/MARKER).read_text())["version"])
        times=[(self.dst/f).stat().st_mtime_ns for f in FILES]
        install_skill(self.home)
        self.assertEqual(times,[(self.dst/f).stat().st_mtime_ns for f in FILES])

    def test_install_bot_skill_alone_and_preserve_existing_chief(self):
        install_skill(self.home)
        original=(self.dst/"SKILL.md").read_bytes()
        r=install_skill(self.home,bot=True)
        self.assertFalse(r["activated"])
        self.assertEqual(original,(self.dst/"SKILL.md").read_bytes())
        self.assertEqual(Path(r["codex"]),Path(r["claude-code"]).resolve())
        self.assertIn("hoopoe-cli bot guide",(Path(r["codex"])/"SKILL.md").read_text())

    def test_adopt_existing_native_copy_preserve_unrelated_files(self):
        for f in FILES:
            p=self.dst/f;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes((skill_path()/f).read_bytes())
        self.claude.parent.mkdir(parents=True)
        self.claude.symlink_to(self.dst)
        extra=self.dst/"local.md";extra.write_text("keep")
        install_skill(self.home)
        self.assertEqual("keep",extra.read_text())

    def test_local_edits_not_overwritten_and_explicit_replace(self):
        install_skill(self.home)
        p=self.dst/"SKILL.md";p.write_text("user edited")
        with self.assertRaises(ValueError):install_skill(self.home)
        self.assertEqual("user edited",p.read_text())
        install_skill(self.home,replace=True)
        self.assertEqual((skill_path()/"SKILL.md").read_bytes(),p.read_bytes())

    def test_foreign_claude_link_rejected_before_any_write(self):
        self.claude.parent.mkdir(parents=True)
        foreign=self.home/"other";foreign.mkdir()
        self.claude.symlink_to(foreign)
        with self.assertRaises(ValueError):install_skill(self.home)
        self.assertFalse(self.dst.exists())
        self.assertEqual(foreign,self.claude.resolve())

if __name__=="__main__":unittest.main()
