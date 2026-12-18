import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from chief_time.store import Store,Conflict,decode
from chief_time import bot_worker,lifecycle

# A stand-in for agent-stack-bot: durable events per work, one native session per work.
FAKE_BOT = r'''#!/usr/bin/env python3
import json, sys, uuid
from pathlib import Path
state, cmd, *args = sys.argv[1:]
db = Path(state) / "fake.json"
data = json.loads(db.read_text()) if db.exists() else {"events": {}, "blocked": [], "agent": "codex", "version": 1}
def save(): Path(state).mkdir(parents=True, exist_ok=True); db.write_text(json.dumps(data))
def log(row):
    Path(state).mkdir(parents=True, exist_ok=True)
    with open(Path(state) / "calls.jsonl", "a") as f: f.write(json.dumps(row) + "\n")
if cmd == "export":
    print(json.dumps({"version": "v%d" % data["version"], "bundle": {"bot": {"id": args[0], "agent": data["agent"]}}}))
elif cmd == "set":
    data["agent"] = args[2]; data["version"] += 1; save(); print(json.dumps({"agent": data["agent"]}))
elif cmd in ("send", "resume"):
    bot, work, event, text, *flags = args
    if event.startswith(("dispatch:", "source:", "deferred-answer:")): sys.exit("invalid_bot_event_id")
    if cmd == "resume" and work not in data["blocked"]: sys.exit("bot_resume_requires_unknown_native_session")
    if cmd == "resume": data["blocked"].remove(work)
    log({"cmd": cmd, "work": work, "event": event, "flags": flags})
    data["events"][work + "/" + event] = {"state": "pending", "flags": flags}; save()
    print(json.dumps({"eventId": event, "state": "pending", "duplicate": False}))
elif cmd == "drain":
    for key, e in data["events"].items():
        if key.startswith(args[1] + "/") and e["state"] == "pending":
            log({"cmd": "turn", "work": args[1]})
            e["state"] = "done"
    save(); print(json.dumps({"runs": 1}))
elif cmd == "status":
    bot, work, event = args
    e = data["events"].get(work + "/" + event)
    if not e: sys.exit("bot_work_not_found")
    print(json.dumps({"thread": str(uuid.uuid5(uuid.NAMESPACE_URL, work)), "event": {"state": e["state"], "updatedAt": 1}, "waits": [],
                      "reply": {"text": "fixed"} if e["state"] == "done" else None,
                      **({"blocked": "native_outcome_unknown"} if work in data["blocked"] else {})}))
'''


def git(cwd,*args):
    return subprocess.run(["git","-C",str(cwd),"-c","user.email=t@t","-c","user.name=t",*args],check=True,capture_output=True,text=True).stdout.strip()


class BotWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();root=Path(self.tmp.name)
        self.s=Store(root/"state");self.bots=root/"bots"
        repo=root/"repo";repo.mkdir();git(repo,"init","-q");(repo/"a.txt").write_text("a\n");git(repo,"add",".");git(repo,"commit","-qm","init")
        self.s.create_todo("t","fix the bug","tests pass",["launch"])
        self.worktree=lifecycle.create_worktree(self.s,"t",str(repo),git(repo,"rev-parse","HEAD"),"w1",authorization="user")["path"]
        fake=root/"agent-stack-bot";fake.write_text(FAKE_BOT);fake.chmod(0o700)
        self.native=root/"claude"
        self.env=patch.dict(os.environ,{"HOOPOE_BOT_CLI":str(fake),"CLAUDE_CONFIG_DIR":str(self.native)});self.env.start()
    def tearDown(self):self.env.stop();self.s.close();self.tmp.cleanup()

    def calls(self):
        path=self.bots/"calls.jsonl"
        return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []

    def dispatch(self,**host):
        return bot_worker.dispatch(self.s,self.bots,"t","b1",self.worktree,**host)

    def switch(self,agent):
        bot_worker.call(self.bots,"set","b1","--agent",agent)

    def test_dispatch_runs_only_in_a_worktree_hoopoe_created_for_the_todo(self):
        with self.assertRaisesRegex(Conflict,"worktree Hoopoe created"):
            bot_worker.dispatch(self.s,self.bots,"t","b1",self.tmp.name)
        self.assertEqual([],self.calls())

    def test_same_dispatch_is_one_receipt_and_one_turn(self):
        first=self.dispatch()
        again=self.dispatch()
        self.assertEqual(["send","turn"],[c["cmd"] for c in self.calls()])
        self.assertTrue(again["duplicate"])
        self.assertEqual((first["action"],"confirmed",1,"codex","done","fixed"),
                         (again["action"],again["dispatch"],again["attempt"],again["runtime"],again["run"],again["reply"]))
        self.assertEqual(["--cwd",self.worktree],self.calls()[0]["flags"])
        by_session=bot_worker.status(self.s,self.bots,session=first["nativeSession"])
        self.assertEqual([first["action"]],[r["action"] for r in by_session])
        self.assertEqual([first["action"]],[r["action"] for r in bot_worker.status(self.s,self.bots,worker=first["worker"])])

    def test_switching_the_bot_runtime_makes_a_new_attempt_with_its_own_session(self):
        (self.s.root/"bot-models.json").write_text(json.dumps({"claude":"profile-claude-model"}))
        codex=self.dispatch()
        self.switch("claude")
        claude=self.dispatch()
        self.assertEqual((1,2,"codex","claude"),(codex["attempt"],claude["attempt"],codex["runtime"],claude["runtime"]))
        self.assertNotEqual(codex["worker"],claude["worker"])
        self.assertNotEqual(codex["nativeSession"],claude["nativeSession"])
        self.assertEqual(["--cwd",self.worktree,"--model","profile-claude-model"],self.calls()[2]["flags"])
        rows=bot_worker.status(self.s,self.bots,todo="t")
        self.assertEqual([codex["nativeSession"],claude["nativeSession"]],[r["nativeSession"] for r in rows])
        self.assertEqual(["codex","claude"],[r["runtime"] for r in rows])

    def test_crash_before_the_bot_receipt_leaves_unknown_and_never_resends(self):
        real=bot_worker.call
        def crash(state,*args):
            if args[0]=="send":raise KeyboardInterrupt("host killed")
            return real(state,*args)
        with patch.object(bot_worker,"call",crash),self.assertRaises(KeyboardInterrupt):self.dispatch()
        again=self.dispatch()
        self.assertEqual(("unknown",True),(again["dispatch"],again["duplicate"]))
        self.assertEqual([],self.calls())
        self.switch("claude")
        with self.assertRaisesRegex(Conflict,"reconcile unresolved"):self.dispatch()

    def test_crash_after_the_bot_receipt_is_confirmed_from_bot_evidence(self):
        real=bot_worker.call
        def crash(state,*args):
            result=real(state,*args)
            if args[0]=="send":raise KeyboardInterrupt("host killed after the Bot accepted")
            return result
        with patch.object(bot_worker,"call",crash),self.assertRaises(KeyboardInterrupt):self.dispatch()
        row=bot_worker.status(self.s,self.bots,todo="t")[0]
        self.assertEqual(("confirmed","pending"),(row["dispatch"],row["run"]))
        self.assertEqual("Bot event exists",decode(self.s.row("SELECT receipt FROM actions WHERE id=?",(row["action"],))["receipt"])["recovered"])
        self.assertEqual(["send"],[c["cmd"] for c in self.calls()])

    def test_resume_continues_the_same_worker_after_an_unknown_turn(self):
        first=self.dispatch()
        with self.assertRaisesRegex(Conflict,"resume not accepted"):bot_worker.resume(self.s,self.bots,first["worker"],None)
        data=json.loads((self.bots/"fake.json").read_text());data["blocked"].append(first["worker"])
        (self.bots/"fake.json").write_text(json.dumps(data))
        blocked=bot_worker.status(self.s,self.bots,todo="t")[0]
        self.assertEqual("native_outcome_unknown",blocked["pending"][0]["blocked"])
        resumed=bot_worker.resume(self.s,self.bots,first["worker"],"carry on")
        self.assertEqual((first["worker"],first["nativeSession"],"done",[]),
                         (resumed["worker"],resumed["nativeSession"],resumed["run"],resumed["pending"]))
        self.assertTrue(resumed["event"].startswith("resume:"))
        self.assertEqual(["send","turn","resume","turn"],[c["cmd"] for c in self.calls()])

    def test_hc_hosts_the_same_bot_drain_and_dispatch(self):
        class HC:
            calls=[]
            def launch(self,*args,extra=()):self.calls.append((args,list(extra)));return {"address":"t9"}
        hc=HC()
        row=self.dispatch(hc=hc,labels=["herdr.space=s1","herdr.tab=t1"])
        (todo,key,cwd,argv),extra=hc.calls[0]
        self.assertEqual(("t",row["action"],self.worktree),(todo,key,cwd))
        self.assertEqual([os.environ["HOOPOE_BOT_CLI"],str(self.bots),"drain","b1",row["worker"]],argv)
        self.assertEqual(["--keep","--label","herdr.space=s1","--label","herdr.tab=t1"],extra)
        self.assertEqual((["send"],"pending",{"kind":"hc","address":"t9","labels":["herdr.space=s1","herdr.tab=t1"]}),
                         ([c["cmd"] for c in self.calls()],row["run"],row["host"]))
        self.assertTrue(self.dispatch(hc=hc)["duplicate"])
        self.assertEqual(1,len(hc.calls))

    def test_scene_reads_the_native_record_by_cursor_and_shows_gaps(self):
        self.switch("claude")
        row=self.dispatch()
        self.assertEqual("native session record not found",row["scene"]["gap"])
        path=self.native/"projects"/"-wt"/(row["nativeSession"]+".jsonl");path.parent.mkdir(parents=True)
        def record(content,typ="assistant",stamp="2026-12-18T10:00:00Z"):
            return json.dumps({"type":typ,"timestamp":stamp,"sessionId":row["nativeSession"],"uuid":"u",
                               "message":{"role":typ,"model":"claude-x" if typ=="assistant" else None,"content":content}})+"\n"
        path.write_text(record([{"type":"tool_use","id":"c1","name":"Bash"}])+record([{"type":"tool_use","id":"c2","name":"AskUserQuestion"}]))
        running=bot_worker.status(self.s,self.bots,todo="t")[0]
        self.assertEqual(("claude-x",{"tool":"AskUserQuestion","call":"c2","state":"running"},None),
                         (running["scene"]["model"],running["scene"]["step"],running["scene"]["gap"]))
        self.assertEqual([{"ask":"AskUserQuestion","call":"c2","source":"native record"}],running["pending"])
        with path.open("a") as f:f.write(record([{"type":"tool_result","tool_use_id":"c2"}],"user","2026-12-18T10:01:00Z"))
        answered=bot_worker.status(self.s,self.bots,todo="t")[0]
        self.assertEqual(("returned",[]),(answered["scene"]["step"]["state"],answered["pending"]))
        self.assertEqual(1797588060.0,answered["scene"]["lastActivity"])
        path.unlink();path.write_text(record([]))
        replaced=bot_worker.status(self.s,self.bots,todo="t")[0]
        self.assertRegex(replaced["scene"]["gap"],"replaced or truncated")
        self.assertEqual("claude-x",replaced["scene"]["model"])


if __name__=="__main__":
    unittest.main()
