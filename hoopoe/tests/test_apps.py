from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import time
import unittest
from unittest.mock import patch

from chief_time import execution_choices
import test_web_api
from chief_time.store import Store

ENTRY = Path(__file__).resolve().parents[1] / "superagent-host/apps.ts"
FLOW = {"id": "demo", "title": "演示", "description": "确认后结束", "entry": "ok", "inputs": {}, "outputs": {},
        "nodes": [{"id": "ok", "call": "control.confirm@1", "title": "确认", "config": {"timeout": "1h"}}, {"id": "end", "call": "tool.report@1", "title": "结束"}],
        "edges": [{"from": "ok", "to": "end", "when": "next"}]}


# A Claude Code that proposes one Task, and says a line when it is given a report.
FAKE_CLAUDE = """#!/usr/bin/env node
const { readFileSync } = require('node:fs'), args = process.argv.slice(2);
if (args[0] === '--help') { console.log('--restricted --safe-mode --strict-mcp-config --session-id --resume --tools --json-schema --setting-sources --output-format'); process.exit(0); }
const id = args[args.indexOf(args.includes('--resume') ? '--resume' : '--session-id') + 1], input = readFileSync(0, 'utf8');
const say = input.includes('\\\\"report\\\\":{') ? { message: '结果收到了' } : { message: '我派一个', task: { channel: 'shop', title: '查超时', goal: '找出结算超时的原因', acceptance: '说明原因和证据' } };
const emit = row => console.log(JSON.stringify({ session_id: id, ...row }));
emit({ type: 'system', subtype: 'init', tools: ['StructuredOutput'], mcp_servers: [] });
emit({ type: 'result', subtype: 'success', is_error: false, permission_denials: [], structured_output: { kind: 'reply', text: JSON.stringify(say) } });
"""


@unittest.skipUnless((ENTRY.parent / "node_modules/@feng-y/workflow/dist/index.js").is_file() and shutil.which("node"), "build bot/ and workflow/, then npm ci in superagent-host/")
class AppsTest(test_web_api.WebApiTest):
    def setUp(self):
        super().setUp()
        os.environ["HOOPOE_APPS_HOST"] = str(ENTRY)
        for mock in (patch.object(execution_choices, "_host_inventory", lambda: None),
                     patch.object(execution_choices, "executable", lambda kind, inventory=None: "/bin/false" if kind == "codex" else None)):
            mock.start()
            self.addCleanup(mock.stop)

    def api(self, path, body=None):
        return self.request("apps/" + path, body)[:2]

    def test_a_signed_in_person_publishes_runs_and_approves_and_a_new_process_goes_on(self):
        self.assertEqual(self.api("workflow/catalog")[0], 401)
        self.login()
        self.assertEqual(self.api("workflow/definitions", {"definition": FLOW, "expect": 0})[1]["revision"], 1)
        self.assertEqual(self.api("workflow/definitions", {"definition": {**FLOW, "title": "x"}, "expect": 0})[0], 409)
        self.assertEqual(self.api("workflow/definitions/demo/publish", {"expect": 1})[1]["versions"][0]["by"], "Hoopoe 用户")
        run = self.api("workflow/runs", {"workflow": "demo@v1", "mode": "real", "key": "browser-key-1", "by": "someone else"})[1]
        self.assertEqual((run["by"], run["nodes"]["ok"]["waits"]), ("Hoopoe 用户", "approval"))
        first = self.server.apps.child
        first.kill()  # the process dies; the next request brings it back with the run
        first.wait()
        self.assertEqual(self.api("workflow/runs/" + run["id"])[1]["nodes"]["ok"]["waits"], "approval")
        self.api("workflow/runs/%s/decide" % run["id"], {"node": "ok", "attempt": 1, "decision": "approve"})
        for _ in range(100):
            value = self.api("workflow/runs/" + run["id"])[1]
            if value["status"] == "succeeded":
                break
            time.sleep(0.05)
        self.assertEqual(value["note"], "全部节点完成", json.dumps(value, ensure_ascii=False))
        child = self.server.apps.child
        self.server.apps.close()
        self.assertEqual(child.returncode, 0)

    def test_a_bot_hands_a_task_down_only_by_the_click_and_hears_once_how_it_ended(self):
        import subprocess
        from chief_time import channels, handoff, web_api
        claude, repo = self.base / "claude", self.base / "repo"
        claude.write_text(FAKE_CLAUDE)
        claude.chmod(0o700)
        repo.mkdir()
        (self.base / "wt").mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        channels.link(self.catalog, "shop", str(repo), str(self.base / "wt"))
        patch.object(execution_choices, "executable", lambda kind, inventory=None: str(claude) if kind == "claude-code" else None).start()
        self.login()
        bot = self.api("bots", {"name": "排查", "job": "查问题", "duty": "帮我查问题", "choice": "native:claude-code", "zone": "Asia/Shanghai"})[1]["id"]
        def settled():
            for _ in range(200):
                talk = self.api("bots/%s/talk" % bot)[1]
                if not talk["busy"]:
                    return talk["entries"]
                time.sleep(0.05)
            self.fail("the Bot is still busy")
        tasks = lambda: sorted(p.name for p in self.catalog.glob("task-*"))
        self.api("bots/%s/say" % bot, {"request": "request-1", "text": "查一下结算超时"})
        card = settled()[-1]
        self.assertEqual((card["task"]["state"], card["task"]["channel"]), ("open", "shop"), json.dumps(card, ensure_ascii=False))
        self.server.bot_tasks.tick()
        self.assertEqual(tasks(), [], "a card alone makes no Task")
        self.assertEqual([self.api("bot-tasks")[0], self.api("bot-tasks/made", {"request": "x", "thread": "task-x"})[0]], [404, 404], "the page cannot speak for the Core")
        self.assertEqual(self.api("bots/%s/task" % bot, {"entry": card["id"], "act": "send"})[1]["entries"][-1]["task"]["state"], "sent")

        # The Core dies after making the Task and before the Bot hears of it: the next round makes no second one.
        own = self.server.bot_tasks._own
        with patch.object(self.server.bot_tasks, "_own", lambda method, path, body=None: (_ for _ in ()).throw(RuntimeError("died")) if path.endswith("made") else own(method, path, body)):
            self.assertRaises(RuntimeError, self.server.bot_tasks.tick)
        self.server.bot_tasks.tick()
        self.server.bot_tasks.tick()
        made = next(e for e in settled() if e["id"] == card["id"])["task"]
        stuck = settled()[-1]
        self.assertEqual((stuck["from"], stuck["report"]["state"]), ("task", "not_started"), "this Core has no Chief Runtime: the Task is there, and the Bot's talk says why it does not run")
        self.assertEqual((tasks(), made["state"]), ([made["thread"]], "made"))
        meta = handoff.meta(self.catalog / made["thread"])
        self.assertEqual((meta["source"].startswith("bot:%s:" % bot), meta["channel"]["name"], meta["title"]), (True, "shop", "查超时"))

        # Only the end of a Task a Bot made is told, once, as data the Bot then speaks about.
        self.create("mine")
        ended = lambda root: {"ended": True, "conclusion": "原因是连接池太小", "chiefConclusion": ""}
        with patch.object(web_api, "thread_summary", lambda root: {"ended": False}):
            self.server.bot_tasks.tick()
        self.assertEqual([e["from"] for e in settled()], ["bot", "me", "bot", "task"])
        self.server.bot_tasks.tick()
        self.assertEqual(len(settled()), 4, "work that is still open is no end")
        # Cancelled work is the end, also while its Chief was never stopped.
        with closing(Store(self.catalog / made["thread"])) as s:
            s.set_mode("manual")
            s.change_todo("work", s.todo("work")["revision"], status="cancelled")
        now = web_api.thread_summary(self.catalog / made["thread"])
        self.assertEqual((now["ended"], now["workStatus"] == "completed"), (False, False))
        self.server.bot_tasks.tick()
        with patch.object(web_api, "thread_summary", ended):
            self.server.bot_tasks.tick()
            (self.catalog / ".bot-tasks.json").unlink()  # the Core forgot what it told; the Bots process still takes it once
            self.server.bot_tasks.tick()
        entries = settled()
        self.assertEqual([(e["from"], e["text"]) for e in entries[4:]], [("task", "Task 已结束，没有完成（被取消或停掉了）。"), ("bot", "结果收到了")])
        self.assertEqual(entries[4]["report"], {"thread": made["thread"], "state": "ended"})

    def test_registered_plan_is_pinned_without_starting_or_granting_development(self):
        from chief_time import bot_tasks, channels, web_api
        for name in ("repo", "wt"):
            (self.base / name).mkdir()
        import subprocess
        subprocess.run(["git", "init", "-q", str(self.base / "repo")], check=True)
        channels.link(self.catalog, "shop", str(self.base / "repo"), str(self.base / "wt"))
        plan = "验收原文" * 1500 + "末尾：不得发布"
        request = dict(request="d"*32, bot="chief", channel="shop", title="排查", goal="找到原因",
                       acceptance="复现实验", material=plan, scope="observe")
        tasks = bot_tasks.BotTasks(self.catalog, None)
        with patch.object(tasks, "_own") as reply, patch.object(web_api, "start_chief") as start:
            tasks._make(request)
            tasks._make(request)
            start.assert_not_called()
            root = self.catalog / ("task-" + request["request"])
            with closing(Store(root)) as store:
                todo = store.todo("work")
                self.assertEqual(todo["authority"], [])
                self.assertTrue(todo["goal"].endswith(plan))
            self.assertEqual(web_api.thread_summary(root)["goal"], request["goal"])
            tasks._make({**request, "material": "替换全文"})
            self.assertIn("error", reply.call_args.args[2])

    def test_a_published_workspace_bot_is_talked_to_and_follows_its_versions(self):
        from chief_time import workspace_bots
        claude = self.base / "claude"
        claude.write_text(FAKE_CLAUDE)
        claude.chmod(0o700)
        patch.object(execution_choices, "executable", lambda kind, inventory=None: str(claude) if kind == "claude-code" else None).start()
        self.login()
        write = lambda action, expect, **more: workspace_bots.update(self.catalog, {"action": action, "slug": "hermes", "expect": expect, **more})
        listed = lambda: [b["name"] for b in self.api("bots")[1] if b["id"].startswith("own-")]
        definition = {"name": "hermes", "job": "# hermes\n\n负责特征需求。", "files": {"memory/表结构.md": "按月分表。"}}
        write("draft", 0, definition=definition)
        self.assertEqual(listed(), [])  # brings the Bots process up
        self.server.bot_tasks.tick()
        self.assertEqual(listed(), [], "a draft is nobody yet")
        write("publish", 1)
        self.server.bot_tasks.tick()
        self.assertEqual((listed(), self.api("bots/own-hermes")[1]["job"]), (["hermes"], "负责特征需求。"))
        self.api("bots/own-hermes/say", {"request": "request-1", "text": "在吗", "zone": "Asia/Shanghai"})
        for _ in range(200):
            talk = self.api("bots/own-hermes/talk")[1]
            if not talk["busy"]:
                break
            time.sleep(0.05)
        self.assertEqual([e["from"] for e in talk["entries"]], ["bot", "me", "bot"], talk)
        write("draft", 2, definition={**definition, "job": "# hermes\n\n第二版。"})
        write("publish", 3)
        with patch.object(self.server.bot_tasks, "_own", wraps=self.server.bot_tasks._own) as asked:
            self.server.bot_tasks.tick()
            self.server.bot_tasks.tick()
        self.assertEqual([c.args[1] for c in asked.call_args_list if "/bot" in c.args[1]].count("bot-tasks/bot"), 1, "given once per change")
        self.assertIn("第二版", self.api("bots/own-hermes")[1]["duty"])
        self.assertEqual(self.api("bot-tasks/bot", {"id": "x", "name": "x", "files": {"SOUL.md": "x"}})[0], 404, "the page cannot give one")
        self.server.apps.child.kill()  # another process is given them again
        self.server.apps.child.wait()
        self.assertEqual(listed(), ["hermes"])
        write("retire", 4, version=1)
        write("retire", 5, version=2)
        self.server.bot_tasks.tick()
        self.assertEqual(listed(), [])

    def test_a_bot_uses_the_selected_provider_and_keeps_the_key_out_of_its_store(self):
        directory = self.catalog/".providers"/"demo"
        directory.mkdir(parents=True)
        (directory/"config.json").write_text(json.dumps({"kind":"claude-code","url":"https://example.invalid","models":["org/example"]}))
        key = directory/"token"
        key.write_text("private-fixture")
        key.chmod(0o600)
        cli = self.base/"claude"
        cli.write_text(FAKE_CLAUDE.replace("const id =", """
if (process.env.ANTHROPIC_API_KEY !== 'private-fixture' || process.env.ANTHROPIC_BASE_URL !== 'https://example.invalid' ||
    !args.includes('org/example') || args.includes('private-fixture')) process.exit(2);
const id ="""))
        cli.chmod(0o700)
        with patch.object(execution_choices,"executable",lambda kind,inventory=None: str(cli) if kind=="claude-code" else None):
            self.login()
            bot = self.api("bots",{"name":"示例","job":"答疑","duty":"回答问题","choice":"direct-demo","model":"org/example"})[1]["id"]
            self.api("bots/%s/say"%bot,{"request":"request-demo","text":"你好"})
            for _ in range(150):
                talk = self.api("bots/%s/talk"%bot)[1]
                if not talk["busy"]:
                    break
                time.sleep(.05)
            self.assertIn("我派一个",json.dumps(talk,ensure_ascii=False))
            self.assertNotIn("private-fixture",json.dumps(talk))
            for file in (self.catalog.parent/"bots").glob("bot.sqlite*"):
                self.assertNotIn(b"private-fixture",file.read_bytes())

    def test_bots_see_only_the_runtimes_of_this_machine(self):
        self.login()
        ask = {"name": "写作", "job": "改稿", "duty": "帮我改稿", "choice": "native:codex", "zone": "Asia/Shanghai"}
        made = self.api("bots", ask)
        self.assertEqual((made[0], made[1]["agent"]), (200, "codex"))
        self.assertEqual([b["name"] for b in self.api("bots")[1] if not b.get("dormant")], ["总管", "写作", "Workflow Bot"])
        self.assertEqual(self.api("bots", {**ask, "choice": "native:claude-code", "runtimes": [{"id": "native:claude-code", "agent": "claude", "program": "/bin/true", "models": []}]})[0], 503)
        talk = "bots/%s/talk" % made[1]["id"]
        self.assertEqual(self.api("bots/%s/say" % made[1]["id"], {"request": "request-1", "text": "你好"})[1]["entries"][-1]["text"], "你好")
        for _ in range(100):
            if not self.api(talk)[1]["busy"]:
                break
            time.sleep(0.05)
        self.assertEqual([e["from"] for e in self.api(talk)[1]["entries"]], ["bot", "me", "error"])  # /bin/false is no Codex
        first = self.server.apps.child
        first.kill()
        first.wait()
        self.assertEqual(len(self.api(talk)[1]["entries"]), 3)  # the conversation is on disk
        self.assertEqual(self.api("bots/none")[0], 404)
        self.assertEqual(self.request("goals")[1], [])

    def test_a_long_data_path_still_has_a_socket(self):
        from chief_time.apps import Apps
        catalog = self.base / ("long-" * 30) / "goals"
        catalog.mkdir(parents=True)
        apps = Apps(catalog)
        self.addCleanup(apps.close)
        self.assertEqual(apps.call("GET", "bots")[0], 200)
        Path(apps.socket).unlink()  # a cleaner of temporary files took it
        self.assertEqual(apps.call("GET", "bots")[0], 200)

    def test_another_workspace_asks_the_running_core_and_never_starts_one(self):
        from chief_time.core_peer import local_call
        ask = lambda path, body=None, method=None: local_call(self.catalog, "app", {
            "method": method or ("GET" if body is None else "POST"), "path": path, "body": "" if body is None else json.dumps(body)})
        self.assertEqual((ask("bots")["status"], self.server.apps.child), (503, None))
        self.login()
        self.assertEqual(self.api("workflow/definitions")[0], 200)
        self.assertEqual(ask("workflow/definitions", {"definition": FLOW, "expect": 0})["data"]["revision"], 1)
        self.assertEqual(ask("workflow/definitions", {"definition": {**FLOW, "title": "x"}, "expect": 0})["status"], 409)
        self.assertEqual([d["id"] for d in self.api("workflow/definitions")[1]], ["demo"])
        self.assertEqual([ask("workflow/../bots")["status"], ask("nope")["status"], ask("bots", method="DELETE")["status"]], [404, 404, 404])
        self.assertEqual(local_call(self.catalog, "app", {"method": "POST", "path": "bots", "body": "{"})["status"], 400)
        self.server.apps.close()
        self.assertEqual(ask("bots")["status"], 503)

    def test_other_paths_do_not_start_anything(self):
        self.login()
        for path in ("nope", "workflow/../bots", "bots/a%20b"):
            self.assertEqual(self.api(path)[0], 404, path)
        self.assertIsNone(self.server.apps.child)
        os.environ["HOOPOE_APPS_HOST"] = str(self.base / "apps.ts")
        self.assertEqual(self.api("bots")[0], 503)


for name in [n for n in dir(test_web_api.WebApiTest) if n.startswith("test_")]:
    setattr(AppsTest, name, None)  # only the fixture is shared
del test_web_api

if __name__ == "__main__":
    unittest.main()


class BotTasksStartTest(unittest.TestCase):
    def test_a_start_that_is_refused_without_an_error_is_told_to_the_bot(self):
        from chief_time import bot_tasks, channels, web_api
        told = []
        class Host:
            def own(self, method, path, body=None):
                told.append((path, body))
                return 200, [{"request": "a" * 32, "bot": "b", "channel": "shop", "title": "t", "goal": "g", "acceptance": "a"}] if method == "GET" else {}
        with patch.object(channels, "find", lambda catalog, name: {"name": name}), patch.object(web_api, "register_workbench_task", lambda *a, **k: None), \
                patch.object(web_api, "start_chief", lambda catalog, name: {"state": "blocked", "reason": "Runtime is changed"}), \
                patch.object(bot_tasks.BotTasks, "_report", lambda self: None), patch.object(bot_tasks.BotTasks, "_give", lambda self: None):
            bot_tasks.BotTasks("/nowhere", Host()).tick()
        self.assertEqual(told[1:], [("bot-tasks/made", {"request": "a" * 32, "thread": "task-" + "a" * 32}),
                                    ("bot-tasks/report", {"thread": "task-" + "a" * 32, "state": "not_started", "text": "Task 已登记，但没有启动：Runtime is changed"})])

    def test_accepted_work_is_told_while_its_chief_is_still_there(self):
        from chief_time import bot_tasks, handoff, views, web_api
        told = []
        class Host:
            def own(self, method, path, body=None):
                told.append((path, body))
                return 200, [] if method == "GET" else {}
        with patch.object(views, "goal_roots", lambda catalog: [Path("/nowhere/task-x")]), patch.object(handoff, "meta", lambda root: {"source": "bot:b:x"}), \
                patch.object(web_api, "thread_summary", lambda root: {"ended": False, "workStatus": "completed", "conclusion": "", "chiefConclusion": "原因是连接池太小"}), \
                patch.object(bot_tasks.BotTasks, "_give", lambda self: None), patch.object(bot_tasks, "atomic_json", lambda *a: None, create=True), patch("chief_time.deployment.atomic_json", lambda *a: None):
            bot_tasks.BotTasks("/nowhere", Host()).tick()
        self.assertEqual(told[1:], [("bot-tasks/report", {"thread": "task-x", "state": "ended", "text": "Task 已完成，验收已通过。\n主控在这之前写下的结论：原因是连接池太小", "wake": True})])
