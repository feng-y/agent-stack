from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest

from chief_time import core_peer, handoff
from chief_time.store import Store
from test_delivery import binding
from test_delivery_continuation import installed_core, invoke, register_fixture_peer
from test_execution_choices import fake_gateway


def sample_skill(repo):
    claude = repo / ".claude/skills/fixture-claude"
    claude.mkdir(parents=True)
    (claude / "SKILL.md").write_text("---\nname: fixture-claude\ndescription: Review fixture\n---\nPrivate instructions")
    skill = repo / ".agents/skills/fixture-audit"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: fixture-audit\ndescription: Check fixture evidence\n---\nPrivate instructions")


class WorkbenchTest(unittest.TestCase):
    def test_workbench_decision_and_output_keep_exact_owner_receipts(self):
        with TemporaryDirectory() as directory:
            catalog = Path(directory)
            root = handoff.create(catalog, "one", "fixture", "Decision fixture", owner_todo_id="work",
                                  initial_todo={"goal": "Inspect", "acceptance": "Read back", "authority": ["send"]})
            output = catalog / "result.txt"
            output.write_text("Pinned result")
            with closing(Store(root)) as store:
                generation = store.activate(binding("t-chief", 10), auto=True)["generation"]
                ask = store.ask("work", store.todo("work")["revision"], generation, "Continue?", "Dry-run only", ["Hold"])
                pinned = store.pin_artifact("work", path=str(output), title="Result",
                                            created_by="user", pinned_by="user", source_kind="user_attach")
                identity = store.profile()["id"]
            base = {"goal": "one", "profile": identity}
            decision = {**base, "todoId": "work", "decisionId": ask["decision_id"],
                        "expectedRevision": str(ask["revision"]), "answer": "Hold"}
            self.assertEqual(core_peer.local_call(catalog, "decision", {**decision, "profile": "wrong"})["status"], 409)
            self.assertEqual(core_peer.local_call(catalog, "decision", {**decision, "expectedRevision": "0"})["status"], 409)
            for _ in range(2):
                self.assertEqual(core_peer.local_call(catalog, "decision", decision)["status"], 200)
            self.assertEqual(core_peer.local_call(catalog, "decision", {**decision, "answer": "Go"})["status"], 409)
            state = core_peer.local_call(catalog, "state", {"goal": "one"})["data"]
            self.assertEqual(state["thread"]["asks"], [])
            receipts = [message for message in state["messages"] if message["id"] == "outbox:answer:" + ask["decision_id"]]
            self.assertEqual([receipt["body"] for receipt in receipts], ["Hold"])
            with closing(Store(root)) as store:
                self.assertEqual(store.rows("SELECT id FROM actions"), [])
                self.assertEqual(len(store.rows("SELECT id FROM inbox WHERE id=?", ("answer:" + ask["decision_id"],))), 1)
            artifact = {**base, "artifact": pinned["id"], "version": pinned["versionId"]}
            self.assertEqual(core_peer.local_call(catalog, "artifact", {**artifact, "version": "wrong"})["status"], 404)
            self.assertEqual(core_peer.local_call(catalog, "artifact", artifact)["data"]["content"], "Pinned result")
            output.write_text("Changed result")
            readback = core_peer.local_call(catalog, "artifact", artifact)["data"]
            self.assertFalse(readback["current"])
            self.assertIsNone(readback["content"])

    @unittest.skipUnless(os.environ.get("HOOPOE_TEST_BROWSER"), "opt-in installed Web acceptance")
    def test_empty_workspace_to_task_thread(self):
        with TemporaryDirectory() as directory, fake_gateway(False) as port:
            path = Path(directory)
            catalog, repo, worktrees = (path/name for name in ("catalog", "repo", "worktrees"))
            for folder in (catalog, repo, worktrees):
                folder.mkdir(mode=0o700)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            sample_skill(repo)
            private_bot = catalog/"development-bot.md"
            private_bot.write_text("Only include evidence from the fixture.")
            private_bot.chmod(0o600)
            env = {**os.environ, "CHIEF_TIME_CATALOG":str(catalog), "HOOPOE_PEERS":str(path/"peers.json"),
                   "HOOPOE_NATIVE_RUNTIME_SOCKET":str(path/"runtime.sock"), "CHIEF_HC":"/usr/bin/false",
                   "CODEX_HOME":str(path/"codex"), "CLAUDE_CONFIG_DIR":str(path/"claude")}
            env.pop("HC_TERMINAL_ID", None)
            tools = path/"tools"
            tools.mkdir()
            for name in ("codex", "claude"):
                (tools/name).write_text("#!/bin/sh\nexit 90\n")
                (tools/name).chmod(0o700)
            env["PATH"] = str(tools) + os.pathsep + env["PATH"]
            Path(env["CODEX_HOME"]).mkdir()
            (path/"codex/models_cache.json").write_text(json.dumps({"models":[
                {"slug":"sample-model","supported_reasoning_levels":[{"effort":"high"}]},
                {"slug":"simple-model"}]}))
            peer_id = invoke("core-peer-id", env=env, check=True).stdout.strip()

            def core(op, args):
                request = {"v":"hoopoe-core.v1", "id":"f"*32, "node":peer_id, "op":op, "args":args}
                reply = json.loads(invoke("core-peer", env=env, check=True, input=json.dumps(request)).stdout)
                self.assertEqual(reply["status"], 200, reply)
                return reply["data"]

            core("magpie-connect", {"action":"save", "port":str(port), "expect":"0"})
            options = core("task-options", {})
            self.assertNotIn(private_bot.read_text(), json.dumps(options))
            script = Path(__file__).resolve().parents[1]/"web/tests/workbench-acceptance.mjs"
            with installed_core(env) as (launch, read):
                run = subprocess.run(["node", str(script), str(repo), str(worktrees)], input=launch,
                                     text=True, timeout=105, capture_output=True)
                self.assertEqual(run.returncode, 0, run.stderr)
                browser = json.loads(run.stdout)
                goal = browser["created"]["thread"]
                self.assertEqual(browser["bot"], options["developmentBot"])
                self.assertEqual(read(goal=goal)["served"]["profileId"], browser["profile"])
            self.assertEqual(core("channels", {}), [{"name":"fixture","repo":str(repo),"worktreeRoot":str(worktrees)}])
            self.assertEqual([(t["thread"], t["channel"]) for t in core("goals", {})], [(goal, "fixture")])
            root = catalog/goal
            inspected = invoke("--root", str(root), "inspect", "work", env=env, check=True)
            detail = json.loads(inspected.stdout)
            self.assertEqual(detail["pipeline"]["id"], browser["pipeline"])
            self.assertEqual([c["text"] for c in detail["todo"]["criteria"]],
                             ["Keep the acceptance record", "Show the current commit"])
            self.assertEqual(detail["todo"]["authority"], [])
            self.assertEqual(detail["worktrees"], [])
            with closing(sqlite3.connect(f"file:{root/'chief.db'}?mode=ro", uri=True)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM actions").fetchone(), (0,))
            print("Workbench evidence " + json.dumps({**browser, "actions":0, "authority":[], "worktrees":0}), flush=True)

    @unittest.skipUnless(os.environ.get("HOOPOE_TEST_BROWSER") and os.environ.get("HOOPOE_TEST_CORE"),
                         "opt-in installed Web acceptance")
    def test_enroll_workspace_from_browser_pins_identity(self):
        core = os.environ["HOOPOE_TEST_CORE"]
        with TemporaryDirectory() as directory:
            p = Path(directory)
            local, remote, helpers, repo = [p/n for n in ("local","remote","bin","repo")]
            for folder in [local, remote, helpers, repo]:
                folder.mkdir(mode=0o700)
            subprocess.run(["git","init","-q",str(repo)],check=True)
            peers = p/"peers.json"
            env = {**os.environ, "CHIEF_TIME_CATALOG":str(local), "HOOPOE_PEERS":str(peers), "HOME":str(p), "TMPDIR":str(helpers),
                   "PATH":str(helpers)+os.pathsep+os.environ["PATH"]}
            node = register_fixture_peer(core, env, helpers/"ssh", remote, register=False)
            # Discovery sends one fixed shell command; run it for real against a Core that was never initialized.
            fresh = p/"fresh"
            fresh.mkdir(mode=0o700)
            ssh = helpers/"ssh"
            head, rest = ssh.read_text().split("\n", 1)
            ssh.write_text(head + f"""
import os, sys
if sys.argv[-1].startswith("sh -c "):
    if sys.argv[-2] != "fresh-ssh":
        sys.stderr.write("Permission denied (publickey).")
        sys.exit(255)
    os.environ.update(CHIEF_TIME_CATALOG={str(fresh)!r}, PATH={str(Path(core).parent)!r} + ":" + os.environ["PATH"])
    os.execv("/bin/sh", ["sh", "-c", sys.argv[-1]])
if sys.argv[-3] == "fresh-ssh":
    os.environ["CHIEF_TIME_CATALOG"] = {str(fresh)!r}
    os.execv({core!r}, [{core!r}, "peer"])
""" + rest)
            (p/".ssh").mkdir(mode=0o700)
            (p/".ssh/config").write_text("Host fresh-ssh\n  HostName 192.0.2.1\nHost closed-ssh\nHost *\n")
            (p/".claude.json").write_text(json.dumps({"projects":{str(repo):{}}}))
            script = Path(__file__).resolve().parents[1]/"web/tests/workspace-enrollment-acceptance.mjs"
            with installed_core(env) as (launch, _):
                run = subprocess.run(["node",str(script),node,core],input=launch,text=True,
                                     timeout=55,capture_output=True)
                self.assertEqual(run.returncode,0,run.stderr)
            fresh_node = (fresh/".core-peer-id").read_text().strip()
            self.assertEqual(json.loads(peers.read_text()), [{"key":"fresh-ssh","label":"fresh-ssh",
                             "ssh":"fresh-ssh","node":fresh_node,"cli":core}, {"key":"fixture-host","label":"Fixture Core",
                             "ssh":"fixture-ssh","node":node,"cli":core}])
            self.assertFalse(list(local.glob("task-*")))
            tasks = list(remote.glob("task-*"))
            self.assertEqual(len(tasks),1)
            self.assertEqual(handoff.meta(tasks[0])["channel"],
                             {"name":"repo","repo":str(repo),"worktreeRoot":str(p/"worktrees/repo")})
            with closing(sqlite3.connect(f"file:{tasks[0]/'chief.db'}?mode=ro", uri=True)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM actions").fetchone(), (0,))
            print(run.stdout.strip())

    @unittest.skipUnless(os.environ.get("HOOPOE_TEST_BROWSER") and os.environ.get("HOOPOE_TEST_CORE"),
                         "opt-in installed Web acceptance")
    def test_updating_an_old_workspace_connects_it_to_the_hoopoe_its_machine_runs_now(self):
        core = os.environ["HOOPOE_TEST_CORE"]
        with TemporaryDirectory() as directory:
            p = Path(directory)
            local, old, new, helpers, repo = [p/n for n in ("local","old","new","bin","repo")]
            for folder in (local, old, new, helpers, repo):
                folder.mkdir(mode=0o700)
            subprocess.run(["git","init","-q",str(repo)],check=True)
            (p/"release.json").write_text(json.dumps({"version":"v9.0.0","commit":"a"*40,"files":dict.fromkeys(("hoopoe-workbench.tar.gz","install-hoopoe-workbench.py"),"a"*64)}))
            env = {**os.environ, "CHIEF_TIME_CATALOG":str(local), "HOOPOE_PEERS":str(p/"peers.json"), "HOME":str(p),
                   "HOOPOE_RELEASE_URL":"file://"+str(p), "PATH":str(helpers)+os.pathsep+os.environ["PATH"]}
            nodes = {}
            for folder, title in ((old,"Task of the old one"), (new,"Task of the new one")):
                own = {**env, "CHIEF_TIME_CATALOG":str(folder)}
                (folder/"trees").mkdir(mode=0o700)
                node = nodes[folder] = invoke("core-peer-id", env=own, check=True).stdout.strip()
                for op, args in (("channel-link", {"name":"repo","repo":str(repo),"worktreeRoot":str(folder/"trees")}),
                                 ("task-create", {"requestId":"a"*32,"project":"repo","channel":"repo","scope":"observe","title":title,
                                                  "goal":"Look","acceptance":"Seen","pipeline":"rook-delivery@1"})):
                    reply = json.loads(invoke("core-peer", env=own, check=True, input=json.dumps(
                        {"v":"hoopoe-core.v1","id":"f"*32,"node":node,"op":op,"args":args})).stdout)
                    self.assertEqual(reply["status"], 200, reply)
            # One machine: the saved path answers as 0.1.0rc8, its `hoopoe-core` command is the newer one. Anything else, such as an installer, fails.
            ssh = helpers/"ssh"
            ssh.write_text(f"""#!/usr/bin/python3
import json, os, subprocess, sys
if sys.argv[1] == "-G": sys.exit(1)
if sys.argv[-2:] == ["/old/bin/hoopoe-core", "peer"]:
    os.environ["CHIEF_TIME_CATALOG"] = {str(old)!r}
    reply = json.loads(subprocess.run([{core!r}, "peer"], stdin=sys.stdin, stdout=subprocess.PIPE).stdout)
    if os.path.exists({str(p/"gone")!r}): sys.exit(127)
    if "version" in (reply.get("data") or {{}}): reply["data"]["version"] = "0.1.0rc8"
    print(json.dumps(reply))
elif sys.argv[-2:] == [{core!r}, "peer"] or sys.argv[-1].startswith("sh -c "):
    os.environ.update(CHIEF_TIME_CATALOG={str(new)!r}, PATH={str(Path(core).parent)!r} + ":" + os.environ["PATH"])
    if sys.argv[-1] != "peer": os.execv("/bin/sh", ["sh", "-c", sys.argv[-1]])
    reply = json.loads(subprocess.run([{core!r}, "peer"], stdin=sys.stdin, stdout=subprocess.PIPE).stdout)
    if "version" in (reply.get("data") or {{}}): reply["data"]["version"] = "v9.0.0"
    print(json.dumps(reply))
else:
    open({str(p/"unexpected")!r}, "a").write(repr(sys.argv))
    sys.exit(9)
""")
            ssh.chmod(0o700)
            saved = {"key":"dev","label":"Dev","ssh":"dev","node":nodes[old],"cli":"/old/bin/hoopoe-core"}
            script = Path(__file__).resolve().parents[1]/"web/tests/workspace-update-acceptance.mjs"
            for gone in (False, True):
                (p/"peers.json").write_text(json.dumps([saved]))
                if gone:
                    (p/"gone").touch()  # the old one was removed: there is nothing to update, only to reconnect
                with installed_core(env) as (launch, _):
                    run = subprocess.run(["node",str(script),"gone" if gone else "old",str(p/"release.json")],input=launch,text=True,timeout=55,capture_output=True)
                self.assertEqual(run.returncode,0,run.stderr)
                self.assertFalse((p/"unexpected").exists())
                self.assertEqual(json.loads((p/"peers.json").read_text()), [{**saved,"node":nodes[new],"cli":core}])
            self.assertEqual([len(list(folder.glob("task-*"))) for folder in (old,new)], [1,1])

    @unittest.skipUnless(os.environ.get("HOOPOE_TEST_BROWSER") and os.environ.get("HOOPOE_TEST_CORE"),
                         "opt-in installed Web acceptance")
    def test_settings_persist_and_snapshot_on_the_owning_core(self):
        core = os.environ["HOOPOE_TEST_CORE"]
        with TemporaryDirectory() as directory, fake_gateway(False) as port:
            path = Path(directory)
            local, remote, bin_dir, repo, other, trees, new_trees = [
                path/name for name in ("local","owner","bin","repo","other","trees","new-trees")]
            for folder in (local,remote,bin_dir,repo,other,trees,new_trees):
                folder.mkdir(mode=0o700)
            for folder in (repo,other):
                subprocess.run(["git","init","-q",str(folder)],check=True)
            env = {**os.environ, "CHIEF_TIME_CATALOG":str(local), "HOOPOE_PEERS":str(path/"peers.json"),
                   "HOOPOE_NATIVE_RUNTIME_SOCKET":str(path/"runtime.sock"), "CHIEF_HC":"/usr/bin/false",
                   "CODEX_HOME":str(path/"codex"), "CLAUDE_CONFIG_DIR":str(path/"claude"),
                   "PATH":str(bin_dir)+os.pathsep+os.environ["PATH"]}
            env.pop("HC_TERMINAL_ID", None)
            for name in ("claude","codex"):
                stub = bin_dir/name
                stub.write_text("#!/bin/sh\nexit 1\n")
                stub.chmod(0o700)
            # Only the SSH transport is a fixture. The pinned peer protocol and all
            # owner reads/writes run through a second catalog and the installed Core.
            owner_env = {**env, "CHIEF_TIME_CATALOG": str(remote)}
            node = register_fixture_peer(core, env, bin_dir/"ssh", remote)

            def call(op, args):
                run = subprocess.run([core,"call","fixture-host",op],env=env,text=True,
                                     input=json.dumps(args),capture_output=True,check=True,timeout=18)
                reply = json.loads(run.stdout)
                self.assertEqual(reply["status"],200,reply)
                return reply["data"]

            def channel(name, source):
                return {"name":name,"repo":str(source),"worktreeRoot":str(trees)}

            def create(ident, name):
                return call("task-create", {"requestId":ident*32,"project":name,"channel":name,"scope":"observe",
                                            "title":"Control task","goal":"Observe the sample",
                                            "acceptance":"Record the evidence",
                                            "pipeline":call("task-options",{})["defaultPipeline"]})["thread"]

            call("channel-link",channel("fixture",repo))
            call("channel-link",channel("other",other))
            sample_skill(repo)
            previous = create("a","fixture")
            script = Path(__file__).resolve().parents[1]/"web/tests/workspace-settings-acceptance.mjs"
            with installed_core(env) as (launch, _):
                run = subprocess.run(["node",str(script),str(new_trees),str(port),previous],input=launch,text=True,
                                     timeout=125,capture_output=True)
                self.assertEqual(run.returncode,0,run.stderr)
                browser = json.loads(run.stdout)
            self.assertEqual(browser["navigation"]["task"], previous)
            self.assertEqual(call("state", {"goal": previous})["served"]["profileId"], browser["navigation"]["profile"])
            self.assertFalse(list(local.glob("task-*")))
            self.assertEqual(call("task-options",{})["defaultPipeline"],browser["pipeline"])
            self.assertNotIn(browser["project"],json.dumps(call("task-options",{})))
            self.assertEqual(call("channels",{})[0],browser["channel"])
            task_root = remote/browser["task"]
            metadata = json.loads((task_root/"thread.json").read_text())
            self.assertEqual(metadata["channel"],browser["channel"])
            self.assertEqual(metadata["developmentBot"]["version"],browser["bot"]["version"])
            for name in ("role","common","project"):
                self.assertIn(browser[name],metadata["developmentBot"]["job"])

            def inspect(root):
                return json.loads(invoke("--root", str(root), "inspect", "work", env=owner_env, check=True).stdout)

            actual = inspect(task_root)
            self.assertEqual(actual["todo"]["authority"],[])
            self.assertEqual({n["body"] for n in actual["learning"]["notes"]},{browser["common"],browser["project"]})
            old = inspect(remote/previous)
            self.assertEqual(old["pipeline"]["id"],"standard-delivery@1")
            self.assertEqual(old["learning"]["notes"],[])
            self.assertEqual(json.loads((remote/previous/"thread.json").read_text())["channel"],channel("fixture",repo))
            other_task = inspect(remote/create("b","other"))
            self.assertEqual([n["body"] for n in other_task["learning"]["notes"]],[browser["common"]])
            self.assertFalse((remote/previous/".runtime-bindings.json").exists())
            authorized = browser["startup"]["task"]
            startup = call("state", {"goal": authorized})
            self.assertEqual(startup["thread"]["runtimeBindings"]["chief"], browser["runtime"]["chief"])
            self.assertEqual(startup["thread"]["chiefStart"]["reason"], browser["startup"]["receipt"]["reason"])
            execution = inspect(remote/authorized)
            self.assertEqual(set(execution["todo"]["authority"]), {"worktree", "launch", "send"})
            self.assertEqual(execution["worktrees"], [])
            with closing(sqlite3.connect(f"file:{remote/authorized/'chief.db'}?mode=ro", uri=True)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM actions").fetchone(), (0,))
            with closing(sqlite3.connect(f"file:{task_root/'chief.db'}?mode=ro",uri=True)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM actions").fetchone(),(0,))
            print("Workspace settings evidence " + json.dumps({
                **browser,"actions":0,"previousTaskUnchanged":previous,"peer":node,"projectMemoryIsolated":True,
            }),flush=True)
