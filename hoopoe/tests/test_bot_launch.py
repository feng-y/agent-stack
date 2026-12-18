import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from chief_time.store import Store,decode,ENGINE
from chief_time.bridge import HC,HCError
from chief_time import cli,lifecycle
from test_lifecycle import make_repo

BOT_CLI=Path(__file__).resolve().parents[2]/"bot"/"dist"/"cli.js"
SESSION="claude:id:0f0e0d0c-0b0a-4908-8706-050403020100"


class FakeHC:
    """Refuses a run the way hc 0.1.23 does: a bad name, a label without key=value, or an unknown flag."""
    launch=HC.launch
    runs=[]
    terminals={}
    def call(self,*args,timeout=20,**kw):
        if args[0]!="run":raise HCError("unsupported in fake","unavailable")
        args=list(args[1:]);flags={"labels":{}}
        while args[0]!="--":
            flag=args.pop(0)
            if flag in ("--json","--bg","--no-parent","--outlive-parent","--keep","--no-notify"):flags[flag]=True
            elif flag in ("--name","--cwd","--on"):flags[flag]=args.pop(0)
            elif flag=="--label":
                k,sep,v=args.pop(0).partition("=")
                if not sep or not k:raise HCError("label must be key=value","usage")
                flags["labels"][k]=v
            else:raise HCError(flag+": spawn failed","spawn_failed")
        argv=args[1:]
        if not argv:raise HCError("missing command","usage")
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,31}",flags["--name"]) or re.fullmatch(r"t[0-9a-z]{1,6}",flags["--name"]):
            raise HCError("invalid name","invalid_params")
        address="t%d"%(len(self.runs)+90)
        FakeHC.runs.append({**flags,"argv":argv})
        FakeHC.terminals[address]={"state":"live","address":address,"cwd":flags["--cwd"],"labels":flags["labels"],"status":{"state":"idle"},
                                   "binding":{"address":address,"core":"isolated","created_ms":1,"pid":7,"foreground_pid":7,"app":"claude-code","session":SESSION}}
        return {"address":address}
    def read(self,address):return FakeHC.terminals[address]
    def identify(self,address,t=None):return dict((t or self.read(address))["binding"])


@unittest.skipUnless(BOT_CLI.exists() and shutil.which("node"),"needs the built bot component")
class BotLaunchTests(unittest.TestCase):
    def setUp(self):
        env=patch.dict(os.environ);env.start();self.addCleanup(env.stop);os.environ.pop("HC_TERMINAL_ID",None)
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);t=Path(self.tmp.name)
        exe=t/"agent-stack-bot";exe.write_text("#!/bin/sh\nexec %s %s \"$@\"\n"%(shutil.which("node"),BOT_CLI));exe.chmod(0o700)
        os.environ.update(HOOPOE_BOT_CLI=str(exe),XDG_STATE_HOME=str(t/"xdg"))
        patcher=patch.object(cli,"STATE",t/"xdg"/"chief");patcher.start();self.addCleanup(patcher.stop)
        home=t/"home";(home/"memory").mkdir(parents=True)
        self.files={"SOUL.md":"Role line that must stay out of argv\n","MEMORY.md":"Memory line that must stay out of argv\n","memory/extra.md":"note\n"}
        for name,body in self.files.items():(home/name).write_text(body)
        (t/"bot.json").write_text(json.dumps({"id":"bot-1","name":"Dev","agent":"codex","folder":"dev","avatar":None,"paused":False,"launch":{"options":{}}}))
        self.bot(["install",str(t/"bot.json"),str(home)])
        self.s=Store(t/"profile");self.addCleanup(self.s.close)
        self.s.save_launch_profile("cc",["claude","--model","sonnet"],"claude")
        self.s.save_launch_profile("cx",["codex","--no-daemon"],"codex")
        self.s.save_launch_profile("legacy",["/opt/bin/iscc"])
        self.repo,self.base=make_repo(t)
        self.s.create_todo("fix","fix it","proof",["launch","send"],auto=True)
        self.s.create_todo("other","other","proof",["launch"],auto=True)
        self.wt=self.worktree("fix","w1");self.other_wt=self.worktree("other","w2")
        FakeHC.runs=[];FakeHC.terminals={}

    def bot(self,args):
        return json.loads(subprocess.run([os.environ["HOOPOE_BOT_CLI"],str(cli.STATE/"bots"),*args],check=True,capture_output=True,text=True).stdout)

    def worktree(self,todo,name):
        return lifecycle.create_worktree(self.s,todo,str(self.repo),self.base,name,authorization="person asked")["path"]

    def ct(self,*args):
        out,err=io.StringIO(),io.StringIO()
        with patch.object(cli,"HC",FakeHC),patch.object(sys,"argv",["chief-time","--root",str(self.s.root),*args]),\
             contextlib.redirect_stdout(out),contextlib.redirect_stderr(err):
            code=cli.main()
        return code,json.loads(out.getvalue()) if code==0 else err.getvalue()

    def launch(self,*extra,todo="fix",cwd=None,profile="cc"):
        return self.ct("launch",todo,"--cwd",cwd or self.wt,*(["--profile",profile] if profile else []),"--bot","bot-1",*extra)

    def intent(self,key):
        return decode(self.s.row("SELECT intent FROM actions WHERE id=?",(key,))["intent"])

    def test_claude_profile_loads_every_bot_file_from_a_private_file_and_pins_the_version(self):
        code,out=self.launch()
        self.assertEqual((0,"confirmed"),(code,out["state"]))
        run=FakeHC.runs[0]
        path=run["argv"][-1]
        self.assertEqual(["claude","--model","sonnet","--append-system-prompt-file",path],run["argv"])
        self.assertEqual(str(self.s.root/"bot-instructions"),str(Path(path).parent))
        text=Path(path).read_text()
        bot=self.intent(out["action"])["bot"]
        version=self.bot(["export","bot-1"])["version"]
        self.assertEqual({"id":"bot-1","version":version,"preference":{"runtime":"codex","model":None,"effort":None},
                          "effective":{"runtime":"claude","profile":"cc"},
                          "instructions":{"sha256":hashlib.sha256(text.encode()).hexdigest(),"bytes":len(text.encode()),"argv":"file path","omitted":[]}},bot)
        ledger=json.dumps([dict(r) for r in self.s.rows("SELECT * FROM actions")])
        for body in self.files.values():
            self.assertIn(body,text)
            self.assertNotIn(body.strip(),json.dumps(run))
            self.assertNotIn(body.strip(),ledger)
        self.assertTrue(run["--keep"])

    def test_the_same_bot_version_launches_once_and_a_new_version_launches_again(self):
        first=self.launch()[1]
        code,again=self.launch()
        self.assertEqual((0,True,first["action"],1),(code,again["duplicate"],again["action"],len(FakeHC.runs)))
        self.bot(["set","bot-1","--model","gpt-x"])
        code,second=self.launch()
        self.assertEqual(0,code)
        self.assertNotEqual(first["action"],second["action"])
        self.assertEqual(2,len(FakeHC.runs))
        self.assertEqual({"runtime":"codex","model":"gpt-x","effort":None},self.intent(second["action"])["bot"]["preference"])
        self.assertEqual(["claude","--model","sonnet"],FakeHC.runs[1]["argv"][:3])

    def test_codex_profile_carries_only_the_role_on_its_command_line(self):
        code,out=self.launch(profile="cx")
        self.assertEqual(0,code)
        argv=FakeHC.runs[0]["argv"]
        self.assertEqual(["codex","--no-daemon","-c"],argv[:3])
        self.assertTrue(argv[3].startswith("developer_instructions="))
        self.assertIn(self.files["SOUL.md"].strip(),argv[3])
        self.assertNotIn(self.files["MEMORY.md"].strip(),argv[3])
        self.assertEqual(["MEMORY.md","memory/extra.md"],self.intent(out["action"])["bot"]["instructions"]["omitted"])

    def test_herdr_place_of_the_thread_becomes_worker_labels(self):
        (self.s.root/"thread.json").write_text(json.dumps({"herdr":{"space":"s7","tab":"tab3"}}))
        self.assertEqual(0,self.launch()[0])
        self.assertEqual(("s7","tab3"),(FakeHC.runs[0]["labels"]["herdr.space"],FakeHC.runs[0]["labels"]["herdr.tab"]))

    def test_a_person_launch_runs_only_for_a_ready_todo_in_its_own_worktree(self):
        manual=self.s.todo("other")
        self.s.create_todo("nolaunch","x","proof",["send"],auto=True)
        refusals={
            "another Todo's worktree":dict(cwd=self.other_wt),
            "a path Hoopoe did not create":dict(cwd=str(self.repo)),
            "a profile without a Runtime":dict(profile="legacy"),
            "no launch profile":dict(profile=None),
            "a Todo without launch authority":dict(todo="nolaunch",cwd=self.wt),
            "another machine":dict(extra=("--on","mac")),
        }
        for name,kw in refusals.items():
            with self.subTest(name):
                extra=kw.pop("extra",())
                code,err=self.launch(*extra,**kw)
                self.assertEqual(2,code,err)
        self.s.change_todo("fix",self.s.todo("fix")["revision"],mode="manual")
        with self.subTest("a manual Todo"):self.assertEqual(2,self.launch()[0])
        self.assertIn("profile-add legacy",self.launch(profile="legacy")[1])
        self.assertEqual([],FakeHC.runs)
        self.assertEqual(0,self.s.row("SELECT count(*) n FROM actions WHERE kind='launch'")["n"])
        self.assertEqual("auto",manual["mode"])

    def test_superagent_fence_still_refuses_the_chief_launch(self):
        (self.s.root/ENGINE).write_text(json.dumps({"engine":"superagent"}))
        code,err=self.launch("--generation",str(self.s.profile()["generation"]),"--revision","1")
        self.assertEqual(2,code)
        self.assertIn("fenced",err)
        self.assertEqual(0,self.launch()[0])
        self.assertEqual(1,len(FakeHC.runs))

    def test_bot_workers_are_found_by_todo_worker_and_native_session(self):
        out=self.launch()[1]
        rows=self.ct("bot-workers","--todo","fix")[1]
        self.assertEqual(1,len(rows))
        row=rows[0]
        self.assertEqual((out["action"],"t90",SESSION,self.wt,"bot-1","claude"),
                         (row["action"],row["address"],row["session"],row["worktree"],row["bot"]["id"],row["bot"]["effective"]["runtime"]))
        self.assertEqual(rows,self.ct("bot-workers","--worker",row["worker"])[1])
        self.assertEqual(rows,self.ct("bot-workers","--session",SESSION.rsplit(":",1)[1])[1])
        self.assertEqual([],self.ct("bot-workers","--todo","other")[1])


if __name__=="__main__":
    unittest.main()
