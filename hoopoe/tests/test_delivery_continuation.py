from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import select
import shutil
import sqlite3
from socketserver import StreamRequestHandler, UnixStreamServer
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Thread
import time
import unittest
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from chief_time import handoff, pipeline
from chief_time.store import Store, decode
from goal_fixture import accept
from test_lifecycle import binding, make_repo, run
import test_native_pipeline as native


def cli_process(env):
    installed = os.environ.get("HOOPOE_TEST_CLI")
    if installed:
        return [installed], {**env, "PYTHONPATH": ""}
    return [sys.executable, "-m", "chief_time.cli"], {
        **env, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}


def invoke(*args, env, timeout=30, **kwargs):
    cli, env = cli_process(env)
    try:
        return subprocess.run([*cli, *args], env=env, text=True, capture_output=True, timeout=timeout, **kwargs)
    except subprocess.CalledProcessError as exc:
        raise AssertionError(f"{args} exited {exc.returncode}: {exc.stderr or exc.stdout}") from exc


@contextmanager
def native_socket(path, wire):
    class Handler(StreamRequestHandler):
        def handle(self):
            request = json.loads(self.rfile.readline())
            data = wire(request)
            if request["op"] == "state":
                data = {**data, "instance": "original-native-host"}
            self.wfile.write(json.dumps({"id": request["id"], "ok": True, "data": data}).encode() + b"\n")

    with UnixStreamServer(str(path), Handler) as server:
        path.chmod(0o600)
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            yield
        finally:
            server.shutdown()
            worker.join()


@contextmanager
def installed_core(env):
    cli, env = cli_process(env)
    if os.environ.get("HOOPOE_TEST_CORE"):
        cli = [os.environ["HOOPOE_TEST_CORE"]]
    with TemporaryFile(mode="w+") as errors, subprocess.Popen(
        [*cli, "serve", "--port", "0"], env=env, text=True, stdout=subprocess.PIPE, stderr=errors
    ) as core:
        try:
            ready, _, _ = select.select([core.stdout], [], [], 10)
            launch = core.stdout.readline().strip() if ready else ""
            url = urlsplit(launch)
            capability = url.fragment.removeprefix("cap=")
            if url.scheme not in ("http", "https") or not url.netloc or not url.fragment.startswith("cap=") or not capability:
                errors.seek(0)
                detail = errors.read().strip()
                raise RuntimeError("isolated Core did not report a valid bootstrap link"
                                   + (f": {detail}" if detail else ""))
            origin = f"{url.scheme}://{url.netloc}"
            with urlopen(Request(origin + "/api/chief/v1/session", data=json.dumps({
                "capability": capability}).encode(),
                headers={"Origin": origin, "Content-Type": "application/json"}), timeout=5) as session:
                cookie = session.headers["Set-Cookie"].split(";", 1)[0]

            def state(resource="state", body=None, *, goal="task"):
                with urlopen(Request(f"{origin}/api/chief/v1/machines/local/goals/{goal}/{resource}",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Cookie":cookie,"Origin":origin,"Content-Type":"application/json"}),
                             timeout=5) as response:
                    return json.load(response)

            yield launch, state
        finally:
            core.terminate()
            core.wait(timeout=5)


def register_fixture_peer(core, env, ssh, catalog, label="Fixture Core", *, register=True):
    owner_env = {**env, "CHIEF_TIME_CATALOG": str(catalog)}
    node = invoke("core-peer-id", env=owner_env, check=True).stdout.strip()
    ssh.write_text("#!/usr/bin/python3\nimport os, sys\n"
                   f"assert sys.argv[-3:] == ['fixture-ssh', {core!r}, 'peer']\n"
                   f"os.environ['CHIEF_TIME_CATALOG'] = {str(catalog)!r}\n"
                   f"os.execv({core!r}, [{core!r}, 'peer'])\n")
    ssh.chmod(0o700)
    if register:
        subprocess.run([core, "add", "fixture-host", label, "fixture-ssh", node, core],
                       env=env, check=True, capture_output=True)
    return node


def eventually(read, predicate, timeout=16):
    deadline = time.monotonic()+timeout
    while True:
        value = read()
        if predicate(value):
            return value
        if time.monotonic() >= deadline:
            raise AssertionError(f"expected readback did not arrive: {value!r}")
        time.sleep(0.1)


@contextmanager
def installed_native_host(path, socket, fixture="claude-followup.py"):
    core = os.environ.get("HOOPOE_TEST_CORE")
    source = Path(__file__).resolve().parents[1]/"core/dist/peer-cli.js"
    if not core and not source.is_file():
        raise unittest.SkipTest("build Hoopoe Core or set HOOPOE_TEST_CORE to its installed entry")
    entry = [core] if core else ["node", str(source)]
    program = {"executable": sys.executable,
               "args": [str(Path(__file__).with_name("fixtures")/fixture), str(path)]}
    config = path/"runtime.json"
    config.write_text(json.dumps({"claude": program, "codex": program}))
    config.chmod(0o600)
    db = path/"runtime.db"
    with subprocess.Popen([*entry, "native-host", str(db), str(config), str(socket)]) as host:
        try:
            eventually(socket.exists, bool)
            yield db
        finally:
            host.terminate()
            host.wait(timeout=5)


class DeliveryContinuationTest(unittest.TestCase):
    def test_native_chief_cannot_complete_the_pipeline_owner_early(self):
        with TemporaryDirectory() as d:
            path = Path(d)
            root = handoff.create(path / "goals", "task", "Fixture", "Delivery",
                pipeline_id=pipeline.ROOK, owner_todo_id="work",
                initial_todo={"goal": "repair", "acceptance": "delivery", "authority": ["send"]})
            chief = binding("t-chief", 1)
            with closing(Store(root)) as s:
                owner = s.profile()["id"]
                generation = s.activate(chief, auto=True)["generation"]
                todo = s.change_todo("work", 1, status="reviewing")
                s.event("worker-result", "work", "worker.reply", {"result": "awaiting processing"})
                s.timer("followup", "work", 10**10, {"reason": "delivery followup"})
            terminal = {"state": "live", "reported": True, "address": chief["address"],
                        "created_ms": chief["created_ms"], "pid": chief["pid"],
                        "foreground": {"pid": chief["foreground_pid"]}, "status": {"app": chief["app"]},
                        "labels": {"chief.profile": owner, "chief.member": owner, "chief.role": "controller"}}
            hc = path / "hc"
            hc.write_text(f"#!{sys.executable}\n"
                          "import sys\n"
                          f"answers = { {('get', 't-chief'): json.dumps(terminal), ('server', 'status'): json.dumps({'core': {'id': chief['core']}})}!r}\n"
                          "print(answers[tuple(sys.argv[1:])])\n")
            hc.chmod(0o700)
            env = {**os.environ, "CHIEF_HC": str(hc), "HC_TERMINAL_ID": "t-chief"}
            result = invoke("--root", str(root), "update", "work",
                "--generation", str(generation), "--revision", str(todo["revision"]),
                "--status", "completed", "--evidence", "Independent local review passed",
                env=env)
            self.assertEqual(result.returncode, 2, result.stdout or result.stderr)
            self.assertIn("Pipeline", json.loads(result.stderr)["error"])
            with closing(Store(root)) as s:
                self.assertEqual(s.todo("work"), todo)
                self.assertEqual(s.row("SELECT settled FROM inbox WHERE id='worker-result'")["settled"], 0)
                self.assertEqual(s.row("SELECT cancelled FROM timers WHERE id='followup'")["cancelled"], 0)

    def test_formal_acceptance_and_cancellation_keep_existing_cleanup(self):
        with TemporaryDirectory() as d:
            for template, name, status in ((pipeline.DEFAULT, "complete", "completed"),
                                           (pipeline.ROOK, "cancel", "cancelled")):
                with self.subTest(status=status):
                    root = handoff.create(Path(d), name, "Fixture", "Delivery", pipeline_id=template,
                        owner_todo_id="work", initial_todo={
                            "goal": "repair", "acceptance": "delivery", "authority": ["send"]})
                    with closing(Store(root)) as s:
                        generation = s.activate(binding("t-chief", 1), auto=True)["generation"]
                        s.create_todo("ordinary", "ordinary", "local test", ["send"], auto=True)
                        for todo in ("work", "ordinary"):
                            s.event("event:"+todo, todo, "worker.reply", {})
                            s.timer("timer:"+todo, todo, 10**10, {})
                        s.change_todo("ordinary", 1, generation=generation, status="completed", evidence=["ordinary check"])
                        accept(s, "ordinary")
                        if status == "completed":
                            report = root/"evidence.txt"
                            report.write_text("Recorded formal delivery")
                            version = s.pin_artifact("work", path=str(report), created_by="user", pinned_by="user",
                                                     source_kind="user_attach")["versionId"]
                            bound = handoff.meta(root)["pipeline"]
                            for stage in bound["stages"]:
                                pipeline.record(s, bound, "work", stage["id"], status,
                                                ["artifact:"+version], generation, s.todo("work")["revision"])
                            s.change_todo("work", s.todo("work")["revision"], generation=generation,
                                          status=status, evidence=["formal delivery"])
                            accept(s, "work")
                        else:
                            args = ("--root", str(root), "update", "work", "--revision", "1", "--status", status)
                            self.assertEqual(invoke(*args, env={**os.environ, "HC_TERMINAL_ID": "t-chief"}).returncode, 2)
                            env = {k:v for k,v in os.environ.items() if k != "HC_TERMINAL_ID"}
                            result = invoke(*args, env=env)
                            self.assertEqual(result.returncode, 0, result.stderr)
                        for todo, terminal in (("ordinary", "completed"), ("work", status)):
                            self.assertEqual(s.todo(todo)["status"], terminal)
                            self.assertEqual(s.row("SELECT cancelled FROM timers WHERE id=?", ("timer:"+todo,))["cancelled"], 1)
                            self.assertEqual(s.row("SELECT disposition FROM inbox WHERE id=?", ("event:"+todo,))["disposition"],
                                             "todo terminal: "+terminal)

    def test_core_restarts_after_lost_gitlab_response_and_advances_only_exact_mr(self):
        with TemporaryDirectory() as d:
            path = Path(d)
            peer_core = os.environ.get("HOOPOE_TEST_CORE")
            browser_script = Path(__file__).resolve().parents[1]/"web/tests/delivery-continuation-acceptance.mjs"
            catalog = path/"goals"
            socket = path/"native.sock"
            env = {**os.environ, "PATH": str(path)+os.pathsep+os.environ["PATH"],
                   "CHIEF_TIME_CATALOG": str(catalog), "HOOPOE_NATIVE_RUNTIME_SOCKET": str(socket),
                   "HOOPOE_PEERS": str(path/"peers.json"), "CHIEF_HC": str(path/"no-hc")}
            env.pop("HC_TERMINAL_ID", None)
            for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
                env[name] = str(path/name)
            admission = None
            browser_task = []
            if peer_core and os.environ.get("HOOPOE_TEST_BROWSER"):
                observer = path/"observer"
                observer.mkdir(mode=0o700)
                register_fixture_peer(peer_core, env, path/"ssh", observer, label="Observer Core")
                repo, base = make_repo(d)
                run(repo, "update-ref", "refs/remotes/origin/main", base)
                trees = path/"linked-worktrees"
                trees.mkdir()
                with installed_core(env) as (launch, state):
                    run_browser = subprocess.run(
                        ["node", str(browser_script), "--admit", str(repo), str(trees)], input=launch,
                        text=True, capture_output=True, timeout=45)
                    self.assertEqual(run_browser.returncode, 0, run_browser.stderr)
                    admission = json.loads(run_browser.stdout)
                    created = state(goal=admission["task"])
                    self.assertEqual(created["served"]["profileId"], admission["profile"])
                    self.assertEqual(created["thread"]["pipeline"]["id"], pipeline.ROOK)
                    self.assertEqual(created["todos"][0]["authority"], ["worktree", "launch", "send"])
                root = catalog/admission["task"]
                browser_task = ["--task", root.name, "--channel", "fixture", "--feedback", admission["feedback"]]
                worktree = json.loads(invoke("--root", str(root), "worktree-create", "work", str(repo),
                                             base, "isolated", env=env, check=True).stdout)["path"]
                run(worktree, "commit", "--allow-empty", "-m", "exact candidate")
                candidate = run(worktree, "rev-parse", "HEAD")
                plan = {"worktree": worktree, "development": {"runtime": "codex"},
                        "review": {"runtime": "claude"}, "checks": [["git", "diff", "--check"]]}
                s = Store(root)
            else:
                s, candidate, plan = native.NativePipelineTest().fixture(d, pipeline.ROOK)
            with closing(s):
                root = s.root
                s.change_todo("work", 1, status="active")
                owned = s.row("SELECT * FROM worktrees WHERE todo_id='work'")
                s.event("unprocessed-worker", "work", "worker.reply", {})
            bare = path/"forge.git"
            run(path, "init", "--bare", str(bare))
            remote = "https://gitlab.example.test/team/repo.git"
            run(owned["repo"], "remote", "add", "origin", remote)
            forge = {"iid": 7, "web_url": "https://gitlab.example.test/team/repo/-/merge_requests/7",
                     "state": "opened", "source_branch": owned["branch"], "target_branch": "main",
                     "source_project_id": 5, "target_project_id": 5, "sha": candidate,
                     "diff_refs": {"base_sha": owned["base"], "head_sha": candidate}}
            gate = Path(__file__).with_name("fixtures") / "gitlab-continuation.py"
            for name in ("git", "glab"):
                executable = path/name
                executable.write_text(f"#!{sys.executable}\n" + gate.read_text())
                executable.chmod(0o700)
            (path/"forge.json").write_text(json.dumps({"mr": forge, "real_git": shutil.which("git"),
                                                       "remote": remote, "bare": str(bare)}))
            config = path/"plan.json"
            argv = ("--root", str(root), "native-pipeline", "work", str(config))
            wire = native.Wire(candidate)

            def checkpoint():
                with closing(Store(root)) as store:
                    return decode(store.row("SELECT payload FROM inbox WHERE id='native-pipeline:work'")["payload"])["checkpoint"]

            def wait_for(field, value):
                deadline = time.monotonic()+50
                while time.monotonic()<deadline:
                    if checkpoint().get(field, "").startswith(value):
                        return
                    time.sleep(0.1)
                with closing(Store(root)) as store:
                    checked = store.row("SELECT payload FROM inbox WHERE kind='pipeline.followup_checked' ORDER BY created DESC LIMIT 1")
                self.fail(f"checkpoint never reported {value!r}: {checkpoint()}, last follow-up: {checked}")

            with native_socket(socket, wire):
                config.write_text(json.dumps(plan))
                # The plan only decides; the Runner's follow-up sends each dispatch.
                with installed_core(env):
                    local = json.loads(invoke(*argv, "--wait", "50", env=env, timeout=65, check=True).stdout)
                self.assertEqual(local["state"], "awaiting_forge_review")
                self.assertFalse((path/"forge.log").exists())
                self.assertEqual(len(wire.sends), 2)
                local_receipt = local["pipeline"]["localReview"]
                self.assertEqual(local_receipt["candidate"], candidate)
                config.write_text(json.dumps({**plan, "open_mr": {
                    "host": "gitlab.example.test", "project": "team/repo", "required_checks": ["test"]}}))
                (path/"mode").write_text("pending")
                denied = invoke(*argv, env={**env, "HC_TERMINAL_ID": "t-chief"})
                self.assertEqual(denied.returncode, 2, denied.stdout)
                self.assertIn("local operator", denied.stderr)
                self.assertFalse((path/"forge.log").exists())
                created = json.loads(invoke(*argv, env=env, check=True).stdout)
                self.assertIn("MR to appear", created["reason"])
                self.assertEqual(created["pipeline"]["observed"]["blockedReason"], created["reason"])
                self.assertEqual(run(bare, "rev-parse", "refs/heads/"+owned["branch"]), candidate)
                for mode, reason in (("ambiguous", "ambiguous"), ("pending", "waiting for the known"),
                                     ("wrong", "GitLab MR head differs"), ("wrong-base", "GitLab MR base differs")):
                    (path/"mode").write_text(mode)
                    with installed_core(env) as (launch, state):
                        wait_for("reason", reason)
                        web = state(goal=root.name)
                        cli = json.loads(invoke("--root", str(root), "inspect", "work", env=env, check=True).stdout)
                        self.assertEqual(cli["pipeline"], web["thread"]["pipeline"])
                        self.assertEqual(cli["todo"]["status"], web["todos"][0]["status"])
                        self.assertTrue(cli["eligible"])
                        self.assertEqual(cli["pipeline"]["localReview"], local_receipt)
                        self.assertEqual(cli["pipeline"]["stages"][1]["status"], "pending")
                        self.assertIsNone(cli["delivery_target"])
                        self.assertEqual(len(wire.sends), 2)
                        with closing(Store(root)) as s:
                            action = s.row("SELECT state,receipt FROM actions WHERE kind='push'")
                            self.assertEqual(action["state"], "unknown")
                            self.assertEqual(decode(action["receipt"])["mr"], None if mode == "ambiguous" else 7)
                        if mode == "pending" and (os.environ.get("HOOPOE_TEST_CORE")
                                                  or os.environ.get("HOOPOE_TEST_BROWSER")):
                            # Hold the real readback after SuperAgent advances its durable timer.
                            hold = path/"hold-diff-refs"
                            hold.touch()
                            try:
                                eventually((path/"diff-refs-held").exists, bool)
                                profile = web["profile"]["id"]
                                database = root/"superagent/superagent.db"
                                with closing(sqlite3.connect(database.as_uri()+"?mode=ro", uri=True)) as conn:
                                    row, = conn.execute(
                                        "SELECT content FROM superagent_document_v1 "
                                        "WHERE document_scope='superagent-timer' AND owner_id=? "
                                        "AND json_extract(content,'$.\"hoopoe.followup\".workRef')='work'", (profile,))
                                timer = decode(row[0])["hoopoe.followup"]
                                self.assertFalse(timer["paused"])
                                due = timer["dueAt"]
                                eventually(time.time, lambda checked: checked >= due/1000)
                                projected = state(goal=root.name)
                                self.assertEqual(projected["profile"]["id"], profile)
                                supervision = projected["thread"]["supervision"]
                                self.assertEqual(supervision["state"], "waiting")
                                self.assertEqual(supervision.get("nextCheckAt"), due/1000)
                                self.assertTrue(supervision.get("nextCheckDue"))
                                read_cli = invoke("--root", str(root), "inspect", "work", env=env, check=True)
                                self.assertEqual(json.loads(read_cli.stdout)["supervision"], supervision)
                                if os.environ.get("HOOPOE_TEST_BROWSER"):
                                    subprocess.run(["node", str(browser_script), str(due), profile, *browser_task],
                                                   input=launch, text=True, check=True, timeout=20)
                                print(f"MR_TIMER task={root.name} profile={profile} todo=work iid=7 "
                                      f"persistedDueMs={due} nextCheckAt={due/1000} due=true paused=false")
                            finally:
                                hold.unlink()
                (path/"mode").write_text("exact")
                with installed_core(env) as (launch, state):
                    wait_for("state", "verified")
                    remote_pipeline = state(goal=root.name)["thread"]["pipeline"]
                    self.assertEqual([stage["status"] for stage in remote_pipeline["stages"]],
                                     ["completed", "completed", "pending", "pending", "pending"])
                    self.assertEqual(remote_pipeline["stages"][1]["receipt"]["candidate"], candidate)
                    if os.environ.get("HOOPOE_TEST_BROWSER"):
                        subprocess.run(["node", str(browser_script), "--verified", *browser_task],
                                       input=launch, text=True, check=True, timeout=20)
                self.assertEqual(len(set(wire.sends)), 3)
                self.assertEqual(len(wire.sends), 3)
                calls = [json.loads(line) for line in (path/"forge.log").read_text().splitlines()]
                self.assertEqual(sum("POST" in call for call in calls), 1)
                with closing(Store(root)) as s:
                    action = s.row("SELECT state,receipt FROM actions WHERE kind='push'")
                    self.assertEqual((action["state"], decode(action["receipt"])["mr"]), ("confirmed", 7))
                    self.assertEqual(s.row("SELECT mr FROM delivery_targets")["mr"], 7)
                    self.assertEqual(s.row("SELECT settled FROM inbox WHERE id='unprocessed-worker'")["settled"], 0)
                    self.assertEqual(len(s.rows("SELECT 1 FROM delivery_reviews WHERE state='passed'")), 1)
                    self.assertEqual(s.row("SELECT settled FROM inbox WHERE kind='pipeline.native_verified' "
                                           "AND id LIKE '%:review'")["settled"], 0)
                    self.assertFalse(s.rows("SELECT id FROM actions WHERE kind IN ('merge','deploy','release')"))
                if admission:
                    print("WORKFLOW " + json.dumps({
                        **admission, "candidate": candidate, "mr": 7, "nativeTurns": len(wire.sends),
                        "forgeCreates": 1, "mergeReleaseActions": 0,
                    }), flush=True)

    def test_a_long_check_survives_a_core_restart_and_its_end_moves_the_plan_at_once(self):
        """The fallback looks every 60 seconds; only the end of the check itself can be this quick."""
        import time
        with TemporaryDirectory() as d:
            path = Path(d)
            store, candidate, plan = native.NativePipelineTest().fixture(d, pipeline.DEFAULT)
            go, ran, socket, config = path/"go", path/"ran", path/"runtime.sock", path/"plan.json"
            plan["checks"] = [["sh", "-c", 'echo x >> "$1"; until [ -e "$2" ]; do sleep 0.05; done', "sh", str(ran), str(go)]]
            config.write_text(json.dumps(plan))
            root, wire = store.root, native.Wire(candidate)
            store.close()
            env = {**os.environ, "CHIEF_TIME_CATALOG": str(root.parent), "HOOPOE_NATIVE_RUNTIME_SOCKET": str(socket), "HOOPOE_PEERS": str(path/"peers.json")}
            env.pop("HC_TERMINAL_ID", None)

            def request(req):
                if req["op"] == "wait":  # nothing of a native turn is news while the check runs
                    time.sleep(min(req["timeoutMs"], 300)/1000)
                    return {"settled": None}
                return wire(req)

            def checkpoint():
                with closing(Store(root)) as s:
                    return decode(s.row("SELECT payload FROM inbox WHERE id='native-pipeline:work'")["payload"]).get("checkpoint", {})

            def until(look, seconds):
                deadline = time.monotonic() + seconds
                while time.monotonic() < deadline:
                    if look():
                        return
                    time.sleep(0.1)
                self.fail("still " + json.dumps(checkpoint()))
            path.chmod(0o700)
            with native_socket(socket, request):
                invoked = invoke("--root", str(root), "native-pipeline", "work", str(config), env=env)
                self.assertEqual(json.loads(invoked.stdout)["state"], "dispatch_pending", invoked.stderr)
                with installed_core(env):
                    until(lambda: checkpoint().get("state") == "checking", 40)
                self.assertEqual("x\n", ran.read_text(), "the check outlives the Core that started it")
                with installed_core(env):
                    time.sleep(4)
                    self.assertEqual("checking", checkpoint()["state"])
                    begin = time.monotonic()
                    go.touch()
                    until(lambda: checkpoint().get("stage") == "verification", 20)
                    took = time.monotonic() - begin
            self.assertEqual("x\n", ran.read_text().splitlines(True)[0])
            print("LONG CHECK next stage after %.1f s" % took)

    def test_superagent_recovers_review_receipt_without_notification_after_core_restart(self):
        from chief_time.followup import KIND
        with TemporaryDirectory() as d:
            path = Path(d)
            store, candidate, plan = native.NativePipelineTest().fixture(d, pipeline.ROOK)
            chief, reviewer = binding("t-chief", 1), binding("t-review", 2)
            with closing(store):
                root = store.root
                activated = store.activate(chief, auto=True)
                profile, generation = activated["id"], activated["generation"]
                store.change_todo("work", 1, status="active")
                store.create_todo("reviewer", "Independently review the candidate", "Report the exact SHA", ["send"])
                store.bind("reviewer", reviewer)
                worker = store.workers()[0]["worker_id"]
                owned = store.row("SELECT * FROM worktrees WHERE todo_id='work'")
            terminal = {"state": "live", "reported": True, "address": reviewer["address"],
                        "created_ms": reviewer["created_ms"], "pid": reviewer["pid"],
                        "foreground": {"pid": reviewer["foreground_pid"]}, "status": {"app": reviewer["app"]},
                        "labels": {"chief.profile": profile, "chief.member": worker, "chief.role": "worker",
                                   "chief.todo": "reviewer"}}
            hc = path/"hc"
            hc.write_text(f"#!{sys.executable}\n"
                          "import sys\n"
                          f"answers = { {('get', 't-review'): terminal, ('server', 'status'): {'core': {'id': reviewer['core']}}}!r}\n"
                          "import json\nprint(json.dumps(answers[tuple(sys.argv[1:])]))\n")
            hc.chmod(0o700)
            forge = path/"glab"
            gate = Path(__file__).with_name("fixtures")/"gitlab-continuation.py"
            forge.write_text(f"#!{sys.executable}\n" + gate.read_text())
            forge.chmod(0o700)
            (path/"mode").write_text("exact")
            (path/"forge.json").write_text(json.dumps({"mr": {
                "iid": 7, "web_url": "https://gitlab.example.test/team/repo/-/merge_requests/7",
                "state": "opened", "source_branch": owned["branch"], "target_branch": "main",
                "source_project_id": 5, "target_project_id": 5, "sha": candidate,
                "diff_refs": {"base_sha": owned["base"], "head_sha": candidate}}}))
            socket, config = path/"runtime.sock", path/"plan.json"
            plan["development"] = {"runtime": "claude"}
            config.write_text(json.dumps(plan))
            env = {**os.environ, "PATH": str(path)+os.pathsep+os.environ["PATH"],
                   "CHIEF_TIME_CATALOG": str(root.parent), "HOOPOE_NATIVE_RUNTIME_SOCKET": str(socket),
                   "CHIEF_HC": str(hc), "HOOPOE_PEERS": str(path/"peers.json")}
            env.pop("HC_TERMINAL_ID", None)
            base = ("--root", str(root))
            db = root/"superagent/superagent.db"

            def checks():
                with closing(Store(root)) as store:
                    return [decode(row["payload"]) for row in store.rows(
                        "SELECT payload FROM inbox WHERE kind=? ORDER BY created", (KIND,))]

            def acked(event_id):
                with closing(sqlite3.connect(db)) as conn:
                    return conn.execute("SELECT 1 FROM superagent_document_v1 WHERE "
                                        "json_extract(content,'$.eventId')=? "
                                        "AND json_extract(content,'$.state')='done'", (event_id,)).fetchone()

            with installed_native_host(path, socket) as runtime:
                def turns():
                    with closing(sqlite3.connect(runtime)) as conn:
                        return conn.execute("SELECT id,state,outcome FROM runtime_turn ORDER BY rowid").fetchall()

                invoke(*base, "delivery-target", "work", "gitlab.example.test", "team/repo", "7", "--check", "test",
                       env=env, check=True)
                invoked = invoke(*base, "native-pipeline", "work", str(config), env=env)
                self.assertEqual(invoked.returncode, 0, invoked.stderr)
                self.assertEqual(json.loads(invoked.stdout)["state"], "dispatch_pending")
                with closing(Store(root)) as store:
                    store.change_todo("work", store.todo("work")["revision"], status="blocked")
                    wake = store.prepare_wake(generation)
                    store.claim(wake,generation)
                    store.settle(wake,generation,"Recorded original Development Dispatch")
                    store.timer("quiet","work",0,{"reason":"wait for Development receipt"})
                    self.assertEqual(store.fire_timers(), 1)
                    wake = store.prepare_wake(generation)
                    store.claim(wake,generation)
                    store.settle(wake,generation,"No evidence yet",quiet=True)
                    self.assertTrue(store.waiting_after_quiet_patrol(store.todo("work")))
                    self.assertEqual(store.ensure_followups(), [])
                self.assertIsNone(json.loads(invoke(*base, "inspect", "work", env=env, check=True).stdout)
                                  ["supervision"].get("nextCheckAt"))
                with installed_core(env) as (_, state):
                    runtime_turns = eventually(turns, lambda rows: len(rows) == 2 and rows[-1][1] == "received")
                    self.assertEqual(runtime_turns[0][1:], ("settled", "succeeded"))
                    review_turn = runtime_turns[-1][0]
                    pending = eventually(checks, lambda rows: rows and rows[-1].get("turn") == review_turn)[-1]
                    eventually(lambda: acked(pending["event"]), bool)
                    missing = state()
                    self.assertEqual(missing["thread"]["pipeline"]["stages"][1]["status"], "active")
                    self.assertNotEqual(next(t for t in missing["todos"] if t["id"] == "work")["status"], "completed")
                # The original Review completes while Core is down. Only the Runtime receipt is released.
                (path/"release-review").touch()
                eventually(turns, lambda rows: rows[-1] == (review_turn, "settled", "succeeded"))
                with installed_core(env) as (launch, state):
                    recovered = eventually(state, lambda value:
                                           value["thread"]["pipeline"]["stages"][1]["status"] == "completed")
                    recovered_receipt = recovered["thread"]["pipeline"]["stages"][1]["receipt"]
                    self.assertEqual(recovered_receipt["candidate"], candidate)
                    advanced = eventually(checks, lambda rows: any("review" in row["advanced"] for row in rows))
                    advanced = [row for row in advanced if "review" in row["advanced"]]
                    self.assertEqual(len(advanced), 1)
                    self.assertEqual(advanced[0]["turn"], review_turn)
                    eventually(lambda: acked(advanced[0]["event"]), bool)
                    late = invoke(*base, "post", "@chief", "Review finished for " + candidate, "--kind", "review",
                                  "--message-id", "1"*32, env={**env, "HC_TERMINAL_ID": "t-review"}, check=True)
                    self.assertEqual(json.loads(late.stdout)["state"], "queued")
                    eventually(checks, lambda rows: rows[-1]["lastCheckedAt"] > advanced[0]["lastCheckedAt"])
                    after = state()["thread"]
                    cli = json.loads(invoke(*base, "inspect", "work", env=env, check=True).stdout)
                    self.assertEqual(cli["supervision"]["lastCheckedAt"], after["supervision"]["lastCheckedAt"])
                    self.assertEqual(after["pipeline"]["stages"][1]["receipt"], recovered_receipt)
                    self.assertEqual([stage["status"] for stage in after["pipeline"]["stages"]][2:], ["pending"]*3)
                    invoke(*base, "stop", env=env, check=True)
                    paused = state()["thread"]["supervision"]
                    self.assertEqual(paused["state"], "paused")
                    self.assertNotIn("nextCheckAt", paused)
                    self.assertIn("lastCheckedAt", paused)
                    if os.environ.get("HOOPOE_TEST_BROWSER"):
                        subprocess.run(["node", str(Path(__file__).resolve().parents[1] /
                                       "web/tests/delivery-continuation-acceptance.mjs"), "--paused"],
                                       input=launch, text=True, check=True, timeout=30)
                self.assertEqual(len(turns()), 2)
                dispatches = [json.loads(line) for line in (path/"runtime.log").read_text().splitlines()]
                development, review = dispatches
                self.assertEqual((development["role"], development["cwd"]), ("development", plan["worktree"]))
                self.assertEqual(review["role"], "review")
                self.assertNotEqual(review["cwd"], development["cwd"])
                self.assertNotEqual(review["session"], development["session"])
                self.assertEqual(sum("review" in row["advanced"] for row in checks()), 1)
                with closing(Store(root)) as store:
                    self.assertEqual(len(store.rows("SELECT id FROM delivery_reviews WHERE state='passed'")), 1)
                    self.assertEqual(store.rows("SELECT kind FROM actions"), [{"kind": "worktree"}])
                    self.assertEqual(store.row("SELECT settled FROM inbox WHERE kind='worker.post'")["settled"], 0)
                self.assertNotIn("-X", (path/"forge.log").read_text())
                print(f"FOLLOWUP candidate={candidate} event={advanced[0]['event']} turn={advanced[0]['turn']} "
                      "dispatches=2 review_advances=1 forge_writes=0")
