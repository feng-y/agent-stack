import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from chief_time import execution_choices, web_api, workflow_chat
import test_web_api

# Stands in for the installed agent-stack-bot: keeps works and notes in one file and answers with REPLY.
FAKE = """#!%s
import json, os, pathlib, sys
state = pathlib.Path(sys.argv[1]); state.mkdir(parents=True, exist_ok=True); db = state / "db.json"
s = json.loads(db.read_text()) if db.exists() else {"version": None, "works": {}, "notes": [], "turns": 0}
cmd, a = sys.argv[2], sys.argv[3:]
def fail(m): print(m, file=sys.stderr); sys.exit(1)
out = {}
if cmd == "install":
    v = json.loads(pathlib.Path(a[0]).read_text()); v = v["agent"] + ":" + v.get("launch", {}).get("model", "")
    if s["version"] not in (None, v) and a[2:] != [s["version"]]: fail("bot_version_conflict")
    s["version"] = v
elif cmd == "export": out = {"version": s["version"]}
elif cmd == "send": s["works"][a[1]] = {"input": json.loads(sys.stdin.read()), "version": s["version"], "event": {"state": "pending"}}
elif cmd == "drain":
    s["turns"] += 1; r = os.environ["REPLY"]
    s["works"][a[1]].update({"blocked": r[6:]} if r.startswith("BLOCK:") else {"waits": [{"question": r[4:]}]} if r.startswith("ASK:") else {"reply": {"text": r}})
elif cmd == "status":
    out = s["works"].get(a[1]) or fail("bot_work_not_found")
elif cmd == "remember":
    t = sys.stdin.read(); known = [n for n in s["notes"] if n["text"] == t]
    note = known[0] if known else {"id": "n%%d" %% len(s["notes"]), "text": t}
    if not known: s["notes"].append(note)
    out = {"duplicate": bool(known), "note": note}
elif cmd == "memory": out = {"notes": s["notes"]} if s["version"] else fail("bot_not_installed")
elif cmd == "forget":
    out = {"forgotten": any(n["id"] == a[1] for n in s["notes"])}; s["notes"] = [n for n in s["notes"] if n["id"] != a[1]]
db.write_text(json.dumps(s)); print(json.dumps(out))
""" % sys.executable


class WorkflowChatTest(test_web_api.WebApiTest):
    def setUp(self):
        super().setUp()
        bot = self.base / "agent-stack-bot"
        bot.write_text(FAKE)
        bot.chmod(0o755)
        os.environ["HOOPOE_BOT_CLI"] = str(bot)
        self.server.workflow.call = lambda method, path, body=None: (200, {"ops": {"a@1": {}, "w@v1": {}, "w@v2": {}}} if path == "catalog" else [{"id": "w", "default": 2, "versions": [{"n": 1}, {"n": 2}]}])
        self.installed = {"claude-code": "/bin/true", "codex": "/bin/true"}
        for mock in (patch.object(execution_choices, "_host_inventory", lambda: None),
                     patch.object(execution_choices, "executable", lambda kind, inventory=None: self.installed.get(kind))):
            mock.start()
            self.addCleanup(mock.stop)

    def say(self, request="request-1", **over):
        return self.request("workflow/chat", {"request": request, "text": "等 10 分钟", "draft": "null", "history": "[]",
                                              "choice": "", "model": "", **over})[:2]

    def state(self):
        return json.loads((self.catalog / ".workflow-bot/db.json").read_text())

    def reply(self, **value):
        os.environ["REPLY"] = json.dumps({"message": "好", "workflow": None, "remember": [], **value}, ensure_ascii=False)

    def test_a_message_gets_a_proposal_and_a_lasting_fact_once(self):
        self.assertEqual(self.say()[0], 401)
        self.login()
        self.assertEqual(self.request("workflow/memory")[:2], (200, {"notes": []}))
        self.reply(workflow={"id": "w"}, remember=["先发 X 集群"])
        first = self.say()
        self.assertEqual(first, (200, {"message": "好", "workflow": {"id": "w"}, "remembered": [{"id": "n0", "text": "先发 X 集群"}]}))
        again = self.say()  # the browser lost the answer and repeats the request
        self.assertEqual((again[0], again[1]["workflow"], again[1]["remembered"], self.state()["turns"]), (200, {"id": "w"}, [], 1))
        self.assertEqual(self.request("workflow/memory")[1], {"notes": [{"id": "n0", "text": "先发 X 集群"}]})
        self.assertEqual(self.request("workflow/memory/forget", {"note": "n0"})[:2], (200, {"forgotten": True}))
        self.assertEqual(self.request("goals")[:2], (200, []))

    def test_each_message_runs_on_the_chosen_model_and_a_missing_one_is_not_replaced(self):
        self.login()
        self.reply()
        self.assertEqual(self.say("request-1", choice="native:claude-code", model="opus")[0], 200)
        self.assertEqual(self.say("request-2")[0], 200)
        self.assertEqual([w["version"] for w in self.state()["works"].values()], ["claude:opus", "claude:"])
        self.assertEqual(self.say("request-3", choice="native:claude-code", model="gone")[0], 503)
        self.installed.pop("claude-code")
        self.assertEqual(self.say("request-4", choice="native:claude-code")[0], 503)
        self.assertEqual(self.state()["turns"], 2)

    def test_words_that_are_not_the_agreed_json_change_and_remember_nothing(self):
        self.login()
        for n, text in enumerate(["随便说说", '{"message": 1, "workflow": {}}', "ASK:哪个分支？"]):
            os.environ["REPLY"] = text
            self.assertEqual(self.say("request-%d" % n), (200, {"message": text.removeprefix("ASK:"), "workflow": None, "remembered": []}))
        os.environ["REPLY"] = "BLOCK:native_outcome_unknown"
        self.assertEqual(self.say("request-9")[0], 503)
        self.reply()
        self.assertEqual(self.say("request-10")[0], 200)  # one lost turn does not block the Chat

    def test_old_history_gives_way_to_the_size_limit_and_bad_input_is_refused(self):
        self.login()
        self.reply()
        self.assertEqual(self.say(history=json.dumps(["旧" * 3000, "新" * 3000], ensure_ascii=False), draft=json.dumps({"x": "y" * 15000}))[0], 200)
        self.assertEqual([h[0] for h in self.state()["works"]["chat-request-1"]["input"]["history"]], ["新"])
        self.assertEqual(list(self.state()["works"]["chat-request-1"]["input"]["catalog"]), ["a@1", "w@v2"])
        for bad in ({"request": "../x"}, {"draft": "[]"}, {"history": "{"}, {"text": " "}):
            self.assertEqual(self.say(**{"request": "request-2", **bad})[0], 400, bad)
        os.environ["HOOPOE_BOT_CLI"] = "/nonexistent"
        self.assertEqual(self.say("request-3")[0], 503)


for name in [n for n in dir(test_web_api.WebApiTest) if n.startswith("test_")]:
    setattr(WorkflowChatTest, name, None)  # only the fixture is shared
del test_web_api

if __name__ == "__main__":
    unittest.main()
