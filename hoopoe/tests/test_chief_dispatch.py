"""The Chief's own `hoopoe.dispatch` against a native host double and real Git repositories.

superagent-host/native-dispatch.test.ts runs the same path with real processes and kills them.
"""
from contextlib import closing
import io
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from chief_time import chief_dispatch, core_peer, handoff, lifecycle, native_execution, native_pipeline, pipeline, superagent_bridge
from chief_time.store import Conflict, Store
from test_lifecycle import FakeHC, configure_author, make_repo, run
from test_native_pipeline import Wire
from test_state import binding

TODO = "work"
CHECK = ["python3", "-c", "print('ok')"]


class Host(Wire):
    """A native host whose turns stay in flight until `settle`."""
    instance = "host-1"

    def __init__(self):
        super().__init__("unused")
        self.settle, self.requests, self.old, self.lost, self.before_submit = "succeeded", [], False, False, None

    def __call__(self, req):
        op = req["op"]
        self.requests.append(op)
        if op == "instance":
            if self.old:
                raise Conflict("native_unknown_operation")
            return self.instance
        if op == "submit":
            if self.before_submit:
                self.before_submit()
            self.texts = [*getattr(self, "texts", []), req["text"]]
        out = super().__call__(req)
        if op == "submit" and self.lost:
            raise Conflict("native command result unconfirmed; inspect before acting again")
        if op != "state":
            return out
        return {"queue": [], "selection": None, "requests": [], "events": [], "writer": None, **out, "instance": self.instance,
                "turns": [{"body": "", **t} for t in out["turns"]]}

    def lane(self, task):
        return self.sessions[task]


class CriterionTests(unittest.TestCase):
    def test_independent_lines(self):
        from chief_time.chief_review import criterion_lines
        criteria = [{"id": "c1"}, {"id": "c2"}, {"id": "c3", "check": CHECK}]
        first = "CRITERION c1 PASS decoy unchanged"
        both = first + "\nCRITERION c2 PASS target HEAD matches"
        self.assertEqual(criterion_lines(criteria, both), {"c1": 1, "c2": 2})
        for report in ("", first, both + "\n" + first, first + "\nCRITERION c2 FAIL wrong HEAD",
                       both + "\nCRITERION c2 FAIL", both + "\nCRITERION c3 PASS untrusted"):
            with self.subTest(report=report), self.assertRaises(Conflict):
                criterion_lines(criteria, report + "\nREVIEW-PASS " + "a" * 40)


class ChiefDispatchTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.origin, _ = make_repo(self.dir)
        self.repo = self.dir/"clone"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.repo)], check=True)
        configure_author(self.repo)
        self.catalog = self.dir/"goals"
        self.machine = core_peer.identity(self.catalog, create=True)
        self.defaults(kind="claude-code", model="model-a")
        self.root = handoff.create(self.catalog, "task", "sample", "Title", pipeline_id=pipeline.DEFAULT, owner_todo_id=TODO,
                                   initial_todo={"goal": "Say hello", "acceptance": "A greeting exists", "authority": ["launch", "send", "worktree"]},
                                   metadata={"channel": {"repo": str(self.repo)}})
        (self.root/".runtime-bindings.json").unlink()  # the copy every new Task gets of the Core defaults
        (self.root/"engine.json").write_text(json.dumps({"engine": "superagent"}))
        self.s = Store(self.root)
        self.addCleanup(self.s.close)
        self.s.engage_superagent()
        self.s.set_mode("auto")
        self.host, self.socket = Host(), self.dir/"native.sock"
        self.socket.touch()
        for name, double in (("configured_socket", lambda: str(self.socket) if self.socket else None),
                             ("local_request", lambda path, req: self.host(req))):
            patcher = patch.object(native_execution, name, double)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.task = self.s.profile()["id"] + ":" + TODO
        self.path = str(self.root/"worktrees"/(TODO + "-" + self.s.profile()["id"][:8]))
        self.count = 0

    def defaults(self, **pick):
        value = {"development": {"ref": "runtime@" + "a"*16, "machine": self.machine, "source": "native", **pick}} if pick else {}
        (self.catalog/".runtime-defaults.json").write_text(json.dumps(value))

    def bridge(self, op, **req):
        out = io.StringIO()
        with patch("sys.stdin", io.StringIO(json.dumps({"op": op, "root": str(self.root), **req}))), patch("sys.stdout", out):
            code = superagent_bridge.main()
        return code, json.loads(out.getvalue())

    def decide(self, text="Do it"):
        """What chief.ts records for one `dispatch` action."""
        self.count += 1
        operation = "hoopoe:work:%d:0:dispatch" % self.count
        code, basis = self.bridge("dispatch_basis", todo=TODO, goal_revision=self.todo()["goal_revision"], operationId=operation)
        self.assertEqual(code, 0)
        return {"kind": "hoopoe.dispatch", "todo": TODO, "target": TODO, "operationId": operation,
                "authorization": {"todo": TODO, "revision": 1, "run": "run-1"}, "input": {**basis, "text": text}}

    def authorize(self, effect):
        return self.bridge("authorize", **effect)[1]["decision"]

    def send(self, effect):
        return self.bridge("dispatch", **effect)

    def refused(self):
        return self.decide()["input"].get("refused")

    def todo(self):
        return self.s.todo(TODO)

    def advance(self, name="later"):
        (self.origin/name).write_text(name)
        run(self.origin, "add", name)
        run(self.origin, "commit", "-qm", name)
        return run(self.origin, "rev-parse", "HEAD")

    def assertNothingSent(self, effect, reason):
        code, reply = self.send(effect)
        self.assertEqual(code, 2, reply)
        self.assertIn(reason, reply["message"])
        self.assertEqual(self.host.sends, [])

    # ---- the decision

    def test_the_first_decision_pins_every_fact_and_creates_nothing(self):
        got = self.decide()["input"]
        self.assertRegex(got.pop("turn"), "^chief-[0-9a-f]{32}$")
        self.assertEqual(got, {
            "socket": str(self.socket), "task": self.task, "work_revision": self.todo()["work_revision"], "answered": "", "instance": "host-1",
            "epoch": 1, "runtime": "claude", "model": "model-a", "permissionMode": "auto", "text": "Do it",
            "facts": {"work_revision": self.todo()["work_revision"], "answered": "", "message": "", "turn": None},
            "worktree": {"repo": str(self.repo), "name": Path(self.path).name}})
        self.assertEqual((self.s.rows("SELECT * FROM worktrees"), self.host.sessions), ([], {}))

    def test_a_task_binding_comes_before_the_core_default_and_codex_keeps_its_own_permissions(self):
        (self.root/".runtime-bindings.json").write_text(json.dumps({"development": {
            "ref": "codex@" + "b"*16, "machine": self.machine, "source": "native", "kind": "codex", "model": "model-c"}}))
        (self.catalog/".runtimes.json").write_text(json.dumps({"codex@" + "b"*16: {"effort": "high"}}))
        got = self.decide()["input"]
        self.assertEqual(got["effort"], "high")
        self.assertEqual((got["runtime"], got["model"], got["permissionMode"]), ("codex", "model-c", None))

    def test_a_todo_id_that_is_no_directory_name_gets_a_fixed_one(self):
        self.s.create_todo("目标 1", "goal", "acceptance", ["launch", "send", "worktree"], auto=True)
        name = self.bridge("dispatch_basis", todo="目标 1", goal_revision=self.s.todo("目标 1")["goal_revision"], operationId="x")[1]["worktree"]["name"]
        self.assertRegex(name, "^[0-9a-f]{16}-" + self.s.profile()["id"][:8] + "$")

    def test_every_missing_prerequisite_is_a_refusal_with_its_reason(self):
        meta = self.root/handoff.META
        saved = json.loads(meta.read_text())

        def channel(value):
            meta.write_text(json.dumps({**saved, "channel": value}))

        def pick(**value):
            return lambda: self.defaults(**value)

        def old():
            self.host.old = True

        def no_socket():
            self.socket = None

        cases = (
            (lambda: channel(None), "没有 worktree，也没有 Channel"),
            (lambda: channel({"repo": str(self.origin)}), "没有 origin/main"),
            (lambda: self.defaults(), "没有配置开发用的 Runtime"),
            (pick(kind="pi"), "只能运行 Claude Code 和 Codex"),
            (pick(kind="codex", machine="f"*32), "别的机器"),
            (old, "native host 需要升级"),
            (no_socket, "没有 native host"),
        )
        for change, reason in cases:
            with self.subTest(reason):
                change()
                effect = self.decide()
                self.assertIn(reason, effect["input"]["refused"])
                self.assertEqual(set(effect["input"]["facts"]), {"work_revision", "answered", "message", "turn"})
                self.assertEqual(self.authorize(effect), "allow", "the dispatch itself reports the reason")
                self.assertNothingSent(effect, reason)
                self.assertEqual(self.bridge("dispatch_status", **effect), (0, {"status": "absent"}))
                meta.write_text(json.dumps(saved))
                self.defaults(kind="claude-code")
                self.host.old, self.socket = False, self.dir/"native.sock"
                self.assertIsNone(self.refused())

    def test_a_silent_host_is_a_refusal(self):
        def silent(req):
            raise Conflict("native host is not running on this Workspace")
        self.host = silent
        self.assertIn("连不上 native host", self.refused())

    def test_an_imported_or_bound_worker_is_refused_and_an_unbound_one_is_not(self):
        self.s.bind(TODO, binding("w", 2))
        self.assertIn("绑定了 HC Worker", self.refused())
        self.s.db.execute("UPDATE workers SET route_state='detached'")
        self.assertIn("先绑定或解绑导入的 Worker", self.refused())
        self.s.unbind(TODO, binding("w", 2)["address"])
        self.assertIsNone(self.refused())

    def test_core_runs_the_worker_of_a_rook_or_native_pipeline(self):
        self.s._event("native-pipeline:" + TODO, TODO, "pipeline.native_plan", {})
        self.assertIn("由 Core 的 Pipeline 派发", self.refused())
        self.assertEqual(chief_dispatch.lanes(self.s), [])
        self.assertEqual(self.bridge("brief", todo=TODO)[1]["native"], {"runBy": "core"})

    # ---- the execution

    def test_a_dispatch_creates_the_worktree_the_session_and_one_turn(self):
        effect = self.decide()
        self.assertEqual(self.authorize(effect), "allow")
        code, reply = self.send(effect)
        pinned = effect["input"]
        self.assertEqual((code, reply), (0, {"status": "confirmed", "receipt": {
            "instance": "host-1", "task": self.task, "turn": pinned["turn"], "epoch": 1}}))
        lane = self.host.lane(self.task)
        self.assertEqual((lane["task"]["cwd"], lane["task"]["runtime"], lane["task"]["permissionMode"]), (self.path, "claude", "auto"))
        self.assertEqual(run(self.path, "rev-parse", "HEAD"), run(self.origin, "rev-parse", "HEAD"))
        self.assertEqual(self.bridge("dispatch_status", **effect)[1]["status"], "confirmed")

        again = self.decide("More")
        self.assertEqual(again["input"]["worktree"], self.path)
        self.assertEqual(again["input"]["facts"]["turn"], [pinned["turn"], "settled"])
        self.assertEqual(self.send(again)[0], 0)
        self.assertEqual(self.host.texts[1], "More", "the session already knows the rest")
        self.assertEqual(len(self.s.rows("SELECT * FROM worktrees")), 1)

    def test_an_empty_session_is_told_the_goal_the_checks_and_the_role(self):
        t = self.todo()
        self.s.change_todo(TODO, t["revision"], acceptance=[{"text": "It greets", "check": CHECK}])
        self.assertEqual(self.send(self.decide("Start with the README"))[0], 0)
        text = self.host.texts[0]
        self.assertIn("Do not delegate", text)
        for part in ("Say hello", "It greets", "Core runs these checks on your commit:\n- It greets: `python3 -c", "Commit to the current branch. Do not push."):
            self.assertIn(part, text)
        self.assertTrue(text.endswith("\n\nStart with the README"))
        self.host.lane(self.task)["task"]["session"] = None
        self.assertEqual(self.send(self.decide("Again"))[0], 0)
        self.assertIn("Say hello", self.host.texts[1], "a cleared session knows nothing")

    def test_a_lost_answer_is_unknown_and_the_host_settles_it(self):
        self.host.lost = True
        sent = self.decide()
        self.assertEqual(self.send(sent)[0], 3)
        self.assertEqual(self.bridge("dispatch_status", **sent)[1]["status"], "confirmed")

    def test_a_withdrawn_turn_is_refused_when_it_arrives_late(self):
        self.assertEqual(self.send(self.decide())[0], 0)
        late = self.decide("Late")
        self.assertEqual(self.bridge("dispatch_status", **late)[1]["status"], "absent")
        self.assertEqual(self.send(late)[0], 3)
        self.assertEqual(self.bridge("dispatch_status", **late)[1]["status"], "absent")
        self.assertEqual(len(self.host.sends), 1)

    def test_a_changed_goal_invalidates_the_chiefs_brief(self):
        before = self.todo()
        self.s.change_todo(TODO, before["revision"], goal="Different work")
        for op in ("dispatch_basis", "open_mr_basis"):
            code, reply = self.bridge(op, todo=TODO, goal_revision=before["goal_revision"], operationId="old")
            self.assertEqual(code, 0)
            self.assertIn("Goal 已变更", reply.get("refused", ""))

    def test_the_goal_changing_after_the_decision_fails_it_before_anything_is_created(self):
        effect = self.decide()
        self.s.change_todo(TODO, self.todo()["revision"], goal="Say goodbye")
        self.assertEqual(self.authorize(effect), "allow")
        self.assertNothingSent(effect, "Goal 在决定派发之后改了")
        self.assertEqual(self.s.rows("SELECT * FROM worktrees"), [])

    def ask(self, **about):
        code, reply = self.bridge("ask", todo=TODO, revision=self.todo()["revision"], question="Which?", basis="It matters", operationId="ask-1", **about)
        self.assertEqual(code, 0, reply)
        return self.todo()["decision_id"]

    def test_a_question_fails_the_dispatch_even_when_it_was_answered_in_between(self):
        effect = self.decide()
        self.ask()
        self.assertNothingSent(effect, "没回答的问题")
        t = self.todo()
        self.s.answer(TODO, t["revision"], t["decision_id"], "This one")
        self.assertEqual(self.authorize(effect), "allow")
        self.assertNothingSent(effect, "用户在决定派发之后回答了问题")
        self.assertIsNone(self.refused())
        self.assertEqual(self.decide()["input"]["facts"]["answered"], t["decision_id"])

    def test_each_loss_of_permission_fails_the_dispatch(self):
        def end():
            self.s.change_todo(TODO, self.todo()["revision"], status="cancelled")

        def authority(*names):
            # The user's edit also changes work_revision; only the authority is under test here.
            self.s.db.execute("DROP TRIGGER IF EXISTS goal_revision_is_immutable")
            self.s.db.execute("UPDATE goal_revisions SET authority=?", (json.dumps(names),))

        def core():
            self.s._event("native-pipeline:" + TODO, TODO, "pipeline.native_plan", {})

        cases = (("没有授权: worktree", lambda: authority("launch", "send")), ("没有授权: launch", lambda: authority("send", "worktree")),
                 ("Task 已经转移", lambda: self.s.db.execute("UPDATE chief SET transfer_id='x'")),
                 ("由 Core 的 Pipeline 派发", core), ("已经结束", end))
        for reason, change in cases:
            with self.subTest(reason):
                self.doCleanups()
                self.setUp()
                effect = self.decide()
                change()
                self.assertEqual(self.authorize(effect), "allow")
                self.assertNothingSent(effect, reason)

    def rook(self, status):
        self.s.db.execute("DELETE FROM rook_tasks")
        columns = {r["name"]: r for r in self.s.rows("PRAGMA table_info(rook_tasks)")}
        row = {name: 0 if c["type"] in ("INTEGER", "REAL") else "x" for name, c in columns.items() if c["notnull"] and c["dflt_value"] is None}
        row.update(todo_id=TODO, status=status, observed=time.time())
        self.s.db.execute("INSERT INTO rook_tasks(%s) VALUES(%s)" % (",".join(row), ",".join("?"*len(row))), tuple(row.values()))

    def test_rook_holds_a_dispatch_until_its_plan_is_confirmed_and_ends_it_once_done(self):
        effect = self.decide()
        self.rook("planning")
        self.assertEqual(self.authorize(effect), "defer")
        self.rook("done")
        self.assertEqual(self.authorize(effect), "allow")
        self.assertNothingSent(effect, "Rook Task 已经完成")

    def test_a_paused_profile_defers_the_dispatch_and_sends_it_once_on_resume(self):
        effect = self.decide()
        self.s.set_mode("manual")
        self.assertEqual(self.authorize(effect), "defer")
        self.assertEqual(self.send(effect), (0, {"status": "deferred"}))
        self.assertEqual((self.host.sends, self.s.rows("SELECT * FROM worktrees")), ([], []))
        self.s.set_mode("auto")
        self.assertEqual((self.authorize(effect), self.send(effect)[0]), ("allow", 0))
        self.assertEqual(self.host.sends, [self.task])

    def test_a_pause_while_the_worktree_is_created_still_sends_nothing(self):
        effect, ensure = self.decide(), lifecycle.ensure_worktree

        def slow(*args, **kw):
            row = ensure(*args, **kw)
            self.s.set_mode("manual")
            return row
        with patch.object(lifecycle, "ensure_worktree", slow):
            self.assertEqual(self.send(effect), (0, {"status": "deferred"}))
        self.assertEqual(self.host.sends, [])

    def test_a_busy_worktree_defers_and_the_worktree_it_finishes_is_used(self):
        effect = self.decide()
        with lifecycle.worktree_lock(self.s, self.path):
            self.assertEqual(self.authorize(effect), "defer")
            self.assertEqual(self.send(effect), (0, {"status": "deferred"}))
        lifecycle.ensure_worktree(self.s, TODO, str(self.repo), Path(self.path).name,
                                  generation=self.s.profile()["generation"], revision=self.todo()["revision"])
        self.assertEqual((self.authorize(effect), self.send(effect)[0]), ("allow", 0))
        self.assertEqual(len(self.s.rows("SELECT id FROM actions")), 1)

    def cleanup(self):
        return lifecycle.cleanup_worktree(self.s, FakeHC(), self.path, "origin/main", authorization="ok")

    def test_a_cleanup_while_the_turn_is_sent_is_refused_and_the_directory_stays(self):
        self.assertEqual(self.send(self.decide())[0], 0)
        refused = []

        def cleanup():
            with self.assertRaises(lifecycle.Busy) as raised:
                self.cleanup()
            refused.append(raised.exception)
        self.host.before_submit = cleanup
        for first in (False, True):
            with self.subTest(creates_the_worktree=first):
                if first:
                    self.host.before_submit = None
                    self.cleanup()
                    self.host.before_submit = cleanup
                self.assertEqual(self.send(self.decide("More"))[0], 0)
                self.assertTrue(Path(self.path).is_dir())
        self.assertEqual(len(refused), 2)

    def test_a_worktree_cleaned_after_the_decision_fails_the_dispatch_and_one_being_cleaned_defers_it(self):
        self.assertEqual(self.send(self.decide())[0], 0)
        effect = self.decide("More")
        with lifecycle.worktree_lock(self.s, self.path):
            self.assertEqual(self.send(effect), (0, {"status": "deferred"}))
        self.cleanup()
        code, reply = self.send(effect)
        self.assertEqual((code, len(self.host.sends), Path(self.path).exists()), (2, 1, False))
        self.assertIn("requires the Todo's owned worktree", reply["message"])

    def test_a_fetch_that_fails_or_never_ends_sends_nothing(self):
        run(self.repo, "remote", "set-url", "origin", str(self.dir/"missing"))
        self.assertNothingSent(self.decide(), "git fetch origin failed")
        with patch.object(lifecycle, "ensure_worktree", side_effect=subprocess.TimeoutExpired("git", 60)):
            self.assertNothingSent(self.decide(), "派发前的准备没有完成")

    def test_what_the_user_selected_on_the_lane_is_used_next_and_fails_what_was_decided_before(self):
        self.assertEqual(self.send(self.decide())[0], 0)
        lane = self.host.lane(self.task)["task"]
        for change in ({"model": "model-b"}, {"runtime": "codex", "model": None, "permissionMode": None, "epoch": 2, "session": None}):
            with self.subTest(change):
                earlier, before = self.decide(), len(self.host.sends)
                # The host keeps a registered lane as it is, whatever a later register names.
                lane.update(change)
                code, reply = self.send(earlier)
                self.assertEqual((code, len(self.host.sends)), (2, before))
                self.assertIn("在决定派发之后变了", reply["message"])
                later = self.decide()
                self.assertEqual({k: later["input"][k] for k in change if k != "session"}, {k: v for k, v in change.items() if k != "session"})
                self.assertEqual(self.send(later)[0], 0)

    def test_a_replaced_host_database_fails_what_was_decided_before(self):
        effect = self.decide()
        self.host.instance = "host-2"
        self.assertNothingSent(effect, "在决定派发之后变了")

    def test_work_that_occupies_the_session_is_refused_and_fails_a_dispatch_decided_before_it(self):
        self.assertEqual(self.send(self.decide())[0], 0)
        lane = self.host.lane(self.task)
        for key, value, reason in (("pending", [{"id": "turn"}], "会话里有在途回合"), ("queue", [{"id": "q"}], "用户排队的消息还没处理"),
                                   ("selection", {"runtime": "codex"}, "用户换 Runtime 或模型的操作还没生效")):
            with self.subTest(key):
                effect, idle = self.decide(), lane.get(key)
                lane[key] = value
                self.assertIn(reason, self.refused())
                code, reply = self.send(effect)
                self.assertEqual((code, len(self.host.sends)), (2, 1), "never unknown: nothing was sent")
                self.assertIn(reason, reply["message"])
                if idle is None:
                    del lane[key]
                else:
                    lane[key] = idle

    # ---- cleanup and rebuild

    def test_a_cleaned_worktree_is_rebuilt_for_the_same_session_and_the_worker_is_told(self):
        self.assertEqual(self.send(self.decide())[0], 0)
        for main_moves in (False, True):
            with self.subTest(main_moves=main_moves):
                base = self.advance() if main_moves else run(self.origin, "rev-parse", "HEAD")
                run(self.repo, "fetch", "-q")
                lifecycle.cleanup_worktree(self.s, FakeHC(), self.path, "origin/main", authorization="ok")
                self.assertEqual(self.send(self.decide("Continue"))[0], 0)
                self.assertEqual(self.host.texts[-1], "This worktree was removed and created again from commit " + base + ".\n\nContinue")
                self.assertEqual(run(self.path, "rev-parse", "HEAD"), base)
        self.host.lane(self.task)["turns"][-1]["body"] = self.host.texts[-1]
        self.assertEqual(self.send(self.decide("Next"))[0], 0)
        self.assertEqual(self.host.texts[-1], "Next", "said once per rebuild")
        self.host.lane(self.task)["turns"][-1]["body"] = self.host.lane(self.task)["turns"][-2]["body"] = ""
        run(self.path, "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "work", "--allow-empty")
        self.assertEqual(self.send(self.decide("Go on"))[0], 0)
        self.assertEqual(self.host.texts[-1], "Go on", "the Worker has committed there since, although its old turns are gone")

    def test_commits_that_main_lacks_stop_the_rebuild_and_survive(self):
        self.assertEqual(self.send(self.decide())[0], 0)
        lifecycle.cleanup_worktree(self.s, FakeHC(), self.path, "origin/main", authorization="ok")
        branch = "chief/" + Path(self.path).name
        kept = run(self.repo, "commit-tree", "-p", "origin/main", "-m", "kept", "origin/main^{tree}")
        run(self.repo, "update-ref", "refs/heads/" + branch, kept)
        code, reply = self.send(self.decide())
        self.assertEqual((code, len(self.host.sends)), (2, 1))
        self.assertIn("分支上有没合入的提交", reply["message"])
        self.assertEqual(run(self.repo, "rev-parse", branch), kept)

    # ---- what the Host and the Chief read

    def record(self, state, kind="hoopoe.dispatch"):
        """One Effect as SuperAgent stores it."""
        import sqlite3
        path = self.root/"superagent"/"superagent.db"
        path.parent.mkdir(exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS superagent_document_v1(document_scope,owner_id,content)")
            db.execute("DELETE FROM superagent_document_v1")
            db.execute("INSERT INTO superagent_document_v1 VALUES('superagent-effect',?,?)", (self.s.profile()["id"], json.dumps(
                {"kind": kind, "state": state, "scope": {"module": "hoopoe", "owner": self.s.profile()["id"], "workRef": TODO}})))

    def test_an_unsettled_dispatch_keeps_a_paused_or_ended_todo_in_the_poll(self):
        self.assertEqual(self.send(self.decide())[0], 0)
        lane = {"todo": TODO, "task": self.task, "socket": str(self.socket), "asks": []}
        self.record("unknown")
        self.s.set_mode("manual")
        polled = self.bridge("poll")[1]
        self.assertEqual((polled["todos"], polled["settling"], polled["lanes"]), ([], [TODO], [lane]))
        self.s.change_todo(TODO, self.todo()["revision"], status="cancelled")
        polled = self.bridge("poll")[1]
        self.assertEqual((polled["settling"], polled["lanes"]), ([TODO], [lane]))
        self.record("confirmed")
        polled = self.bridge("poll")[1]
        self.assertEqual((polled["settling"], polled["lanes"]), ([], []))

    def test_the_lane_rows_are_acknowledged_without_waking_the_chief(self):
        self.assertEqual(self.send(self.decide())[0], 0)
        self.assertNotIn("worker.direct_runtime_selected", [e["kind"] for e in self.bridge("poll")[1]["events"]])
        self.assertEqual(self.s.row("SELECT settled FROM inbox WHERE id=?", ("direct-runtime:" + TODO,))["settled"], 1)

    def test_an_absent_host_is_told_apart_from_no_lanes(self):
        self.assertEqual(self.bridge("poll")[1]["lanes"], [])
        self.socket.unlink()
        self.assertIsNone(self.bridge("poll")[1]["lanes"])

    def test_a_question_about_a_native_event_is_named_and_withdrawn_once(self):
        self.assertEqual(self.send(self.decide())[0], 0)
        decision = self.ask(about="native-request:r1")
        self.assertEqual(self.bridge("poll")[1]["lanes"][0]["asks"], [{"id": decision, "about": "native-request:r1"}])
        self.assertIn("没回答的问题", chief_dispatch.blocked(self.s, TODO, {**self.decide()["input"]}))
        for _ in range(2):
            self.assertEqual(self.bridge("withdraw_question", todo=TODO, decision=decision)[0], 0)
        self.assertEqual((self.todo()["decision"], self.bridge("poll")[1]["lanes"][0]["asks"]), (None, []))
        self.assertEqual(self.send(self.decide())[0], 0)

    def test_an_ordinary_question_is_never_offered_for_withdrawal(self):
        self.assertEqual(self.send(self.decide())[0], 0)
        self.ask()
        self.assertEqual(self.bridge("poll")[1]["lanes"][0]["asks"], [])

    def test_the_brief_shows_the_worker_and_what_it_committed_since_the_base(self):
        self.assertEqual(self.bridge("brief", todo=TODO)[1]["native"], {"runBy": "chief"})
        self.assertEqual(self.send(self.decide())[0], 0)
        base = run(self.path, "rev-parse", "HEAD")
        (Path(self.path)/"hello.txt").write_text("hello\n")
        run(self.path, "add", ".")
        run(self.path, "commit", "-qm", "greet")
        brief = self.bridge("brief", todo=TODO)[1]
        self.assertEqual({k: brief["native"][k] for k in ("runBy", "runtime", "model", "pending", "requests")},
                         {"runBy": "chief", "runtime": "claude", "model": "model-a", "pending": [], "requests": []})
        self.assertEqual(len(brief["native"]["turns"]), 1)
        self.assertEqual([(w["path"], w["base"]) for w in brief["workspaces"]], [(self.path, base)])
        self.assertIn("+hello", json.dumps(brief["workspaces"][0]["diff"]))

    def review_effect(self):
        self.assertEqual(self.send(self.decide())[0], 0)
        (Path(self.path)/".gitignore").write_text("__pycache__/\n")
        (Path(self.path)/"test_greet.py").write_text("import unittest\nclass Greeting(unittest.TestCase):\n    def test_ok(self): pass\n")
        run(self.path, "add", ".")
        run(self.path, "commit", "-qm", "greet")
        self.host.sha = run(self.path, "rev-parse", "HEAD")
        effect = self.decide("Review this")
        def prepare():
            return self.bridge("dispatch_basis", todo=TODO, operationId=effect["operationId"],
                               goal_revision=self.todo()["goal_revision"], review=True)[1]
        self.assertIn("passing Core test", prepare()["refused"])
        self.bridge("check", todo=TODO, target=self.path, operationId="help", argv=["python3", "-m", "unittest", "--help"])
        self.assertIn("passing Core test", prepare()["refused"])
        code, check = self.bridge("check", todo=TODO, target=self.path, operationId="test",
                                  argv=["python3", "-B", "-m", "unittest", "discover"])
        self.assertEqual((code, check["receipt"]["exit"]), (0, 0), check)
        effect["input"] = prepare()
        self.assertNotIn("refused", effect["input"])
        return effect

    def test_local_review_requires_a_fresh_read_only_session_and_user_acceptance(self):
        from chief_time import chief_review
        effect = self.review_effect()
        code, receipt = self.send(effect)
        self.assertEqual(code, 0, receipt)
        review = effect["input"]
        self.assertNotEqual(review["task"], self.task)
        self.assertEqual(self.host.lane(review["task"])["task"]["readOnly"], 1)
        latest = patch.object(chief_review, "latest", return_value=review)
        latest.start()
        self.addCleanup(latest.stop)
        with self.subTest("settlement"):
            self.assertEqual(len(chief_dispatch.lanes(self.s)), 2)
            result = self.bridge("brief", todo=TODO)[1]["localReview"]
            self.assertEqual(result["verdict"], "passed", result)
            self.assertEqual(self.bridge("brief", todo=TODO)[1]["localReview"], result)
            self.assertEqual(len(chief_dispatch.lanes(self.s)), 1)
        code, done = self.bridge("update", todo=TODO, revision=self.todo()["revision"], status="completed",
                                 evidence=["local candidate"], operationId="finish")
        self.assertEqual(done.get("receipt", {}).get("acceptance"), "asked", done)
        self.assertEqual(self.todo()["decision_kind"], "accept")
        bound = handoff.meta(self.root)["pipeline"]
        self.assertEqual(pipeline.project(self.s, bound)["currentId"], "delivery")
        self.s.answer(TODO, self.todo()["revision"], self.todo()["decision_id"], "验收通过")
        self.assertEqual(self.todo()["status"], "completed")

    def test_local_review_rejects_same_session_wrong_commit_and_missing_read_only(self):
        from chief_time import chief_review
        effect = self.review_effect()
        self.assertEqual(self.send(effect)[0], 0)
        review = effect["input"]
        lane = self.host.lane(review["task"])
        with patch.object(chief_review, "latest", return_value=review):
            for target, invalid in ((lane["task"], {"session": review["developmentSession"]}),
                                    (lane["task"], {"readOnly": 0}),
                                    (lane["turns"][0], {"response": "ok\nREVIEW-PASS " + "a" * 40})):
                with self.subTest(invalid=invalid), patch.dict(target, invalid):
                    self.assertIn("error", self.bridge("brief", todo=TODO)[1]["localReview"])
                    self.assertIsNone(self.todo()["criterion_evidence"][0]["result"])

    def test_local_review_rejects_replaced_head_and_never_reuses_a_pass(self):
        from chief_time import chief_review
        effect = self.review_effect()
        self.assertEqual(self.send(effect)[0], 0)
        run(self.path, "commit", "--allow-empty", "-qm", "new head")
        with patch.object(chief_review, "latest", return_value=effect["input"]):
            self.assertIn("error", self.bridge("brief", todo=TODO)[1]["localReview"])
        self.assertIsNone(self.todo()["criterion_evidence"][0]["result"])

    def test_a_lane_of_the_chief_blocks_a_native_pipeline(self):
        self.assertEqual(self.send(self.decide())[0], 0)
        with self.assertRaisesRegex(Conflict, "existing native interactive lane must be reconciled first"):
            native_pipeline.step(self.s, TODO, {"worktree": self.path, "development": {"runtime": "codex"}, "review": {"runtime": "claude"},
                                                "checks": [CHECK]}, self.host, socket_path=str(self.socket))


if __name__ == "__main__":
    unittest.main()
