"""Chief Time's Rook task port against the real Rook Kanban API and the real rook-chat script.

Isolated: a Rook checkout's own server code on a disposable rook_test_ MySQL database.
Run with CHIEF_ROOK_CHECKOUT=<rook checkout> ROOK_TEST_MYSQL_SOCKET=... ROOK_TEST_MYSQL_DATABASE=rook_test_...
This is not the production Multica host; host access is proven separately.
"""
import json
import hashlib
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from chief_time.store import Store, Conflict
from chief_time import rook, delivery
from chief_time import group
from chief_time.bridge import action_key
from goal_fixture import accept

CHECKOUT = os.environ.get("CHIEF_ROOK_CHECKOUT", "")
CONFIGURED = bool(CHECKOUT and os.environ.get("ROOK_TEST_MYSQL_SOCKET") and os.environ.get("ROOK_TEST_MYSQL_DATABASE"))


def binding(address, pid):
    return {"address": address, "core": "core-test", "created_ms": 1, "pid": pid, "foreground_pid": pid,
            "app": "claude-code", "session": None}


@unittest.skipUnless(CONFIGURED, "needs a Rook checkout and a disposable rook_test_ MySQL")
class RookRealApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        suffix = uuid.uuid4().hex[:8]
        cls.chief, cls.worker, cls.other = "chief" + suffix, "worker" + suffix, "other" + suffix
        cls.server = subprocess.Popen(["node", "--import", "tsx", str(Path(__file__).with_name("rook_real_api.mts")),
                                       cls.chief, cls.worker, cls.other],
                                      cwd=CHECKOUT, stdout=subprocess.PIPE, text=True)
        cls.ready = json.loads(cls.server.stdout.readline())
        cls.homes = {}
        for user in (cls.chief, cls.worker, cls.other, "expired"):
            home = tempfile.mkdtemp(prefix="chief-rook-home-")
            (Path(home) / ".clawsec").mkdir()
            token = "session-expired" if user == "expired" else user
            name = cls.chief if user == "expired" else user
            (Path(home) / ".clawsec" / ".env").write_text(f"SSO_USERNAME={name}\nSSO_ACCESS_TOKEN={token}\n")
            cls.homes[user] = home

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate()
        cls.server.wait(10)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.chmod(self.tmp.name, 0o700)
        self.s = Store(self.tmp.name)
        self.g = self.s.activate(binding("t1", 100), auto=True)["generation"]
        self.script = str(Path(CHECKOUT) / "skills/rook-chat/scripts/rook-chat.mjs")
        with self.as_user(self.chief):
            rook.configure(self.s, self.chief, self.script, scopes=["send", "launch", "accept"])
        self.tr = rook.transport(self.s)
        self.project = self.ready["projectId"]

    def tearDown(self):
        self.s.close()
        self.tmp.cleanup()

    @contextmanager
    def as_user(self, user, fault=""):
        env = {"HOME": self.homes[user], "NODE_OPTIONS": "--import=" + Path(self.ready["preload"]).as_uri(), "CHIEF_ROOK_FAULT": fault}
        with mock.patch.dict(os.environ, env):
            yield

    def call(self, user, action, **fields):
        with self.as_user(user):
            return rook.RookChat({"username": user, "script": self.script, "node": self.s.row("SELECT node FROM rook_account")["node"],
                                  "machine": ""})(action, **fields)

    def spec(self, title, words="用户原话：完成这个目标", **details):
        message = self.s.group_input(words)
        return {"message": message, "title": title, "description": "用户原话\n第二行", "projectId": self.project,
                "authority": ["send", "launch", "accept"],
                "details": {"criteria": [" 读回同一 RK-ID "], "plan": "计划", "priority": "high", "relatedUrl": "",
                            "evidence": [{"label": "来源", "value": "Chief Time"}], **details}}

    def delegate(self, title, words="用户原话：完成这个目标"):
        with self.as_user(self.chief):
            done = rook.create(self.s, self.g, self.spec(title, words=words), self.tr)
        self.assertEqual("ready", done["state"], done)
        return done["todo"], int(done["todo"].split("-")[1])

    def launch(self, todo_id):
        t = self.s.todo(todo_id)
        key = uuid.uuid4().hex
        self.s.prepare_action(self.g, todo_id, t["revision"], key, "launch", {"cwd": "/tmp", "machine": None}, {"argv": ["codex"], "k": key})
        return key

    def launch_gate(self, todo_id):
        self.s.cancel_action(self.launch(todo_id), "gate probe only")

    def events(self, kind):
        return [json.loads(r["payload"]) for r in self.s.rows("SELECT payload FROM inbox WHERE kind=? ORDER BY created,id", (kind,))]

    def titled(self, title):
        return [x for x in self.call(self.chief, "listTasks", q=title, mine=True)["items"] if x["title"] == title]

    def edit_plan(self, task, plan):
        current = self.call(self.chief, "getTaskDetails", taskId=task)
        edited = self.call(self.chief, "updateTaskDetails", taskId=task, revision=current["revision"],
                           **{**{k: current["details"][k] for k in rook.DETAIL_KEYS}, "plan": plan})
        self.assertEqual("updated", edited["outcome"])
        return edited["revision"]

    def edit_criteria(self, task, criteria):
        current = self.call(self.chief, "getTaskDetails", taskId=task)
        edited = self.call(self.chief, "updateTaskDetails", taskId=task, revision=current["revision"],
                           **{**{k: current["details"][k] for k in rook.DETAIL_KEYS}, "criteria": criteria})
        self.assertEqual("updated", edited["outcome"])
        return edited["revision"]

    def test_delegated_goal_becomes_rook_todo_only_after_rk_id_and_survives_crash(self):
        title = "Chief 委托 " + uuid.uuid4().hex[:6]
        spec = self.spec(title, words="用户原话：把导出做成增量")
        with self.assertRaisesRegex(Conflict, "exceed the user's delegation grant"):
            rook.create(self.s, self.g, {**spec, "authority": ["merge"]}, self.tr)
        with self.as_user(self.chief, "lose-after:POST"):
            first = rook.create(self.s, self.g, spec, self.tr)
        self.assertEqual("unknown", first["state"])
        self.assertEqual([], [r["id"] for r in self.s.rows("SELECT id FROM todos")], "no Todo before the RK-ID")
        # Chief process dies here; the reopened profile still has the full desired Spec and the same requestId.
        self.s.close()
        self.s = Store(self.tmp.name)
        intent = self.s.row("SELECT * FROM rook_intents WHERE id=?", (first["intent"],))
        self.assertEqual(("unknown", "计划", "用户原话：把导出做成增量"),
                         (intent["state"], json.loads(intent["desired"])["details"]["plan"], json.loads(intent["desired"])["source"]))
        with self.as_user(self.chief, "dns"):
            self.assertEqual("unknown", rook.advance(self.s, self.g, first["intent"], self.tr)["state"])
        with self.as_user(self.chief):
            done = rook.advance(self.s, self.g, first["intent"], self.tr)
            self.assertEqual("ready", done["state"], done)
            self.assertEqual(1, len(self.titled(title)), "the replay reused the original request")
            again = rook.create(self.s, self.g, spec, self.tr)
        self.assertEqual((done["todo"], "ready"), (again["todo"], again["state"]))
        t = self.s.todo(done["todo"])
        self.assertEqual(("用户原话：把导出做成增量", ["accept", "launch", "rook", "send"]), (t["goal"], sorted(t["authority"])))
        self.assertEqual(("todo", True), (t["rook"]["status"], t["rook"]["spec_confirmed"]))
        self.assertEqual(["读回同一 RK-ID"], rook.show(self.s, done["todo"])["spec"]["criteria"])
        self.launch_gate(done["todo"])

    def test_details_patch_lost_between_create_and_plan_resumes_from_persisted_spec(self):
        title = "Chief 建卡后崩溃 " + uuid.uuid4().hex[:6]
        with self.as_user(self.chief, "lose-before:PATCH"):
            first = rook.create(self.s, self.g, self.spec(title), self.tr)
        todo_id = first["todo"]
        self.assertEqual("unknown", first["step"]["state"])
        self.assertEqual("planning", rook.link(self.s, todo_id)["status"])
        with self.assertRaisesRegex(Conflict, "plan is not confirmed"):
            self.launch_gate(todo_id)
        with self.as_user(self.chief):
            self.assertIn("reconcile Rook action", rook.advance(self.s, self.g, first["intent"], self.tr)["blocked"])
            read = rook.reconcile(self.s, first["step"]["action"], self.tr)
            self.assertEqual(("unknown", "not observed; may still land"), (read["state"], read["observed"]["readback"]))
        self.s.action_result(first["step"]["action"], "absent", {"evidence": "readback: revision unchanged, details empty"})
        with self.as_user(self.chief):
            done = rook.advance(self.s, self.g, first["intent"], self.tr)
        self.assertEqual("ready", done["state"], done)
        self.assertEqual("计划", done["link"]["spec"]["plan"])
        self.launch_gate(todo_id)

    def test_long_spec_is_rejected_without_truncation_or_effect(self):
        with self.assertRaisesRegex(Conflict, "plan is 2001 chars; limit 2000; the text is not truncated"):
            rook.create(self.s, self.g, self.spec("Chief 长 Spec", plan="长" * 2001), self.tr)
        self.assertEqual([], self.s.rows("SELECT id FROM rook_intents"))
        self.assertEqual([], self.s.rows("SELECT id FROM actions"))

    def test_automatic_chief_cannot_confirm_its_own_spec_change(self):
        todo_id, task = self.delegate("Chief 权限 " + uuid.uuid4().hex[:6])
        version = rook.show(self.s, todo_id)["spec_version"]
        before = self.call(self.chief, "getTask", taskId=task)["task"]["revision"]
        actions = self.s.row("SELECT COUNT(*) n FROM actions")["n"]
        with self.as_user(self.chief), self.assertRaisesRegex(Conflict, "cannot change the user's Rook Spec fields"):
            rook.update(self.s, self.g, todo_id, {"criteria": ["放宽：只要能编译"]}, self.tr)
        self.assertEqual(actions, self.s.row("SELECT COUNT(*) n FROM actions")["n"], "a refused Spec edit writes nothing")
        self.assertEqual(before, self.call(self.chief, "getTask", taskId=task)["task"]["revision"])
        self.assertEqual(version, rook.show(self.s, todo_id)["spec_version"])
        with self.as_user(self.chief):
            progress = rook.update(self.s, self.g, todo_id, {"plan": "Chief 新计划"}, self.tr)
        self.assertEqual("confirmed", progress["state"])
        shown = rook.show(self.s, todo_id)
        self.assertEqual(("Chief 新计划", version, True), (shown["spec"]["plan"], shown["spec_version"], shown["spec_confirmed"]),
                         "the Chief's plan is progress, not a user Spec change")

    def test_user_delegation_is_mirrored_verbatim_into_rook_once(self):
        title = "Chief 原话 " + uuid.uuid4().hex[:6]
        words = "用户原话：把导出做成增量，旧格式仍可读"
        todo_id, task = self.delegate(title, words=words)

        def mirrored():
            return [x for x in self.call(self.chief, "getTaskActivity", taskId=task, after=0)["items"]
                    if x["kind"] == "message" and x.get("text") == words]

        self.assertEqual(1, len(mirrored()), "the Rook Task carries the user's words")
        source = json.loads(self.s.row("SELECT receipt FROM rook_intents")["receipt"])["source"]
        self.assertEqual((mirrored()[0]["id"], hashlib.sha256(words.encode()).hexdigest()), (source["activity"], source["sha256"]))
        intent = self.s.row("SELECT id FROM rook_intents")["id"]
        with self.as_user(self.chief):
            again = rook.advance(self.s, self.g, intent, self.tr)
        self.assertEqual("ready", again["state"])
        self.assertEqual(1, len(mirrored()), "a rerun never posts the words twice")

    def test_user_edit_before_the_provenance_message_blocks_the_spec_patch(self):
        title = "Chief 并发 " + uuid.uuid4().hex[:6]
        real = self.tr

        def tr(action, **fields):
            if action == "messageTask":
                return {"error": "multica_dns_unavailable"}
            return real(action, **fields)

        with self.as_user(self.chief):
            first = rook.create(self.s, self.g, self.spec(title, words="用户原话：别覆盖我的修改"), tr)
        self.assertEqual("created", first["state"], first)
        task = int(first["todo"].split("-")[1])
        self.edit_criteria(task, ["读回同一 RK-ID", "用户先改验收"])
        self.assertEqual([], self.events("rook.spec_changed"))
        with self.as_user(self.chief):
            done = rook.advance(self.s, self.g, first["intent"], self.tr)
        self.assertEqual(("blocked", "the Rook Task changed after creation; read it and confirm or update it explicitly"),
                         (done["state"], done["reason"]))
        self.assertIn("用户先改验收", rook.show(self.s, first["todo"])["spec"]["criteria"], "the user's edit stands")
        with self.as_user(self.chief):
            before = len(self.events("rook.spec_changed"))
            self.edit_criteria(task, ["读回同一 RK-ID", "用户又改验收"])
            rook.update(self.s, self.g, first["todo"], {"plan": "Chief 的进度"}, self.tr)
            self.assertEqual(before + 1, len(self.events("rook.spec_changed")), "a progress write does not hide the user's edit")
            self.assertEqual("blocked", rook.advance(self.s, self.g, first["intent"], self.tr)["state"], "writing progress is not reading the Spec")
            before = len(self.events("rook.spec_changed"))
            self.edit_criteria(task, ["读回同一 RK-ID", "用户再改验收"])
            rook.poll(self.s, self.tr, force=True)
            self.assertEqual(before + 1, len(self.events("rook.spec_changed")), "a blocked creation still hears of the user's edit")
            rook.confirm_spec(self.s, self.g, first["todo"], rook.show(self.s, first["todo"])["spec_version"])
            self.assertEqual("ready", rook.advance(self.s, self.g, first["intent"], self.tr)["state"])

    def test_creation_confirms_the_revision_a_concurrent_poll_already_saw(self):
        real, seen = rook._observe, []

        def raced(s, todo_id, d, **options):
            if options.get("confirm") and not seen:
                seen.append(1)
                real(s, todo_id, {**d, "revision": d["revision"] + 1})
                said = self.call(self.chief, "messageTask", taskId=int(todo_id.split("-")[1]), revision=d["revision"],
                                 text="同时留言", requestId=str(uuid.uuid4()))
                self.assertNotIn("error", said)
            return real(s, todo_id, d, **options)

        with mock.patch.object(rook, "_observe", raced):
            todo_id, _ = self.delegate("Chief 竞态 " + uuid.uuid4().hex[:6])
        self.assertTrue(rook.show(self.s, todo_id)["spec_confirmed"])

    def test_a_title_the_user_changed_during_creation_is_read_first(self):
        renamed, real = [], self.tr

        def tr(action, **fields):
            got = real(action, **fields)
            if action == "confirmTaskPlan":
                renamed.append(1)  # the user renames the Task right after the plan was confirmed
            if renamed and action == "getTaskDetails" and "task" in got:
                got = {**got, "task": {**got["task"], "title": "用户改名"}, "revision": got["revision"] + 1}
            return got

        with self.as_user(self.chief):
            done = rook.create(self.s, self.g, self.spec("Chief 改名 " + uuid.uuid4().hex[:6]), tr)
        self.assertEqual("blocked", done["state"], done)
        self.assertFalse(rook.show(self.s, done["todo"])["spec_confirmed"])

    def test_over_long_delegation_is_rejected_before_any_rook_effect(self):
        with self.assertRaisesRegex(Conflict, "delegation is 2001 chars; a Rook activity message is limited to 2000"):
            rook.create(self.s, self.g, self.spec("Chief 长原话", words="长" * 2001), self.tr)
        self.assertEqual([], self.s.rows("SELECT id FROM rook_intents"))
        self.assertEqual([], self.s.rows("SELECT id FROM actions"))
        self.assertEqual([], self.titled("Chief 长原话"))

    def test_spec_versions_bind_dispatch_and_reviews(self):
        todo_id, task = self.delegate("Chief Spec 变更 " + uuid.uuid4().hex[:6])
        v1 = rook.show(self.s, todo_id)["spec_version"]
        contract1 = delivery.contract(self.s.todo(todo_id))
        prepared = self.launch(todo_id)
        # The user edits the Spec criteria in Rook directly, outside the Chief ledger.
        rev_b = self.edit_criteria(task, ["读回同一 RK-ID", "用户追加验收"])
        with self.as_user(self.chief):
            rook.poll(self.s, self.tr, force=True)
            rook.poll(self.s, self.tr, force=True)
        self.assertEqual([rev_b], [e["revision"] for e in self.events("rook.spec_changed")], "one event per Spec revision")
        with self.assertRaisesRegex(Conflict, "Spec changed or is unconfirmed"):
            self.s.begin_action(prepared, self.g)
        with self.assertRaisesRegex(Conflict, "read it again"):
            rook.confirm_spec(self.s, self.g, todo_id, v1)
        v2 = rook.show(self.s, todo_id)["spec_version"]
        self.assertEqual(1, self.s.todo(todo_id)["work_revision"])
        rook.confirm_spec(self.s, self.g, todo_id, v2)
        self.assertEqual(2, self.s.todo(todo_id)["work_revision"], "the Spec the Chief read replaces the Goal in force")
        self.assertEqual("cancelled", self.s.row("SELECT state FROM actions WHERE id=?", (prepared,))["state"],
                         "a launch prepared against the old Spec never starts")
        # A -> B -> A: the same content at a later revision is a new version, so old reviews and confirmations stay void.
        rev_a = self.edit_criteria(task, ["读回同一 RK-ID"])
        with self.as_user(self.chief):
            rook.poll(self.s, self.tr, force=True)
        v3 = rook.show(self.s, todo_id)["spec_version"]
        self.assertEqual((v1.split("@")[0], [rev_b, rev_a]), (v3.split("@")[0], [e["revision"] for e in self.events("rook.spec_changed")]))
        self.assertNotEqual(v1, v3)
        self.assertNotEqual(contract1, delivery.contract(self.s.todo(todo_id)))
        with self.assertRaisesRegex(Conflict, "Spec changed or is unconfirmed"):
            self.launch_gate(todo_id)
        rook.confirm_spec(self.s, self.g, todo_id, v3)
        self.launch_gate(todo_id)

    def test_spec_change_rejects_queued_reply_and_binds_human_composer_to_its_version(self):
        todo_id, task = self.delegate("Chief 旧答复 " + uuid.uuid4().hex[:6])
        self.s.bind(todo_id, binding("t2", 200))
        member = next(m for m in group.members(self.s) if m["address"] == "t2")
        post = self.s.post_worker(member, uuid.uuid4().hex, "选 A 还是 B？", "help", None)
        wake = self.s.prepare_wake(self.g)
        self.s.claim(wake, self.g)
        t = self.s.todo(todo_id)
        intent = {"message": "按 Spec 选 A", "reply_to": post}
        key = action_key(todo_id, t["revision"], "send", {"member_id": member["member_id"]}, intent)
        with self.as_user(self.chief):
            rook.refresh(self.s, todo_id, self.tr)
        self.s.prepare_action(self.g, todo_id, t["revision"], key, "send", member["binding"], intent, wake, reply_to=post)
        self.edit_criteria(task, ["读回同一 RK-ID", "用户改了验收：选 B"])
        with self.as_user(self.chief):
            rook.poll(self.s, self.tr, force=True)
        self.assertIsNone(self.s.admit_reply(key), "a reply written against the old Spec is not delivered")
        self.assertEqual("cancelled", self.s.row("SELECT state FROM actions WHERE id=?", (key,))["state"])
        rook.confirm_spec(self.s, self.g, todo_id, rook.show(self.s, todo_id)["spec_version"])
        self.assertIsNone(self.s.admit_reply(key), "confirming the new Spec does not revive it")
        self.s.settle(wake, self.g, "observed")
        # The user's own composer message is not a Chief dispatch: an unavailable Rook does not block it.
        with self.as_user(self.chief, "dns"):
            rook.poll(self.s, self.tr, force=True)
        rev = self.s.todo(todo_id)["revision"]
        sent = self.s.queue_human_send(todo_id, member["binding"], rev, "人工：先停一下")
        self.assertEqual(sent, self.s.admit_human_send(sent)["id"])
        self.s.action_result(sent, "confirmed", {"started": True})
        # But it stays bound to the Spec version it was written against.
        rev = self.s.todo(todo_id)["revision"]
        stale = self.s.queue_human_send(todo_id, member["binding"], rev, "人工：按旧计划做")
        self.edit_criteria(task, ["读回同一 RK-ID", "用户改了验收：选 B", "用户再次修改验收"])
        with self.as_user(self.chief):
            rook.poll(self.s, self.tr, force=True)
        self.assertFalse(self.s.admit_human_send(stale))
        self.assertEqual(["人工：按旧计划做"], [json.loads(self.s.row("SELECT intent FROM actions WHERE id=?", (e["action"],))["intent"])["message"]
                                           for e in self.events("human.send_cancelled")])
        with self.assertRaisesRegex(Conflict, "Spec changed or is unconfirmed"):
            rook.gate(self.s, self.s.todo(todo_id), "send")

    def test_details_patch_readback_distinguishes_not_landed_applied_and_superseded(self):
        todo_id, task = self.delegate("Chief PATCH 读回 " + uuid.uuid4().hex[:6])
        before = self.call(self.chief, "getTask", taskId=task)["task"]["revision"]
        with self.as_user(self.chief, "lose-before:PATCH"):
            lost = rook.update(self.s, self.g, todo_id, {"plan": "未发出的计划", "evidence": [{"label": "进度", "value": "已读现状"}]}, self.tr)
        self.assertEqual("unknown", lost["state"])
        with self.as_user(self.chief):
            self.assertEqual("unknown", rook.reconcile(self.s, lost["action"], self.tr)["state"])
        self.assertEqual(before, self.call(self.chief, "getTask", taskId=task)["task"]["revision"], "never resent")
        with self.assertRaisesRegex(Conflict, "unresolved"):
            self.launch_gate(todo_id)
        # Someone else writes after our lost PATCH: the readback says superseded, not applied and not "never sent".
        self.edit_plan(task, "别人写的计划")
        with self.as_user(self.chief):
            judged = rook.reconcile(self.s, lost["action"], self.tr)
        self.assertEqual(("absent", "superseded; whether this write applied first is indeterminate", False),
                         (judged["state"], judged["receipt"]["readback"], judged["receipt"]["resent"]))
        with self.as_user(self.chief, "lose-after:PATCH"):
            observed = rook.update(self.s, self.g, todo_id, {"plan": "回执丢失的计划", "evidence": [{"label": " 证据 ", "value": " v "}]}, self.tr)
        self.assertEqual(("confirmed", "target_observed"), (observed["state"], observed["receipt"]["outcome"]))
        shown = rook.show(self.s, todo_id)
        self.assertEqual(([{"label": "证据", "value": "v"}], True), (shown["spec"]["evidence"], shown["spec_confirmed"]))

    def test_native_collaboration_wakes_on_human_activity_and_completion_needs_rook_done(self):
        todo_id, task = self.delegate("Chief 协作 " + uuid.uuid4().hex[:6])
        with self.as_user(self.chief):
            self.assertEqual("confirmed", rook.act(self.s, self.g, todo_id, "message", self.tr, text="Chief 自己的留言")["state"])
            rook.poll(self.s, self.tr, force=True)
            baseline = self.s.row("SELECT COUNT(*) n FROM inbox")["n"]
            rook.poll(self.s, self.tr, force=True)
            self.assertEqual(baseline, self.s.row("SELECT COUNT(*) n FROM inbox")["n"], "unchanged Rook writes no event")
            self.assertEqual([], self.events("rook.activity"), "the Chief's own ledgered write does not wake it")
        # The human uses the same SSO account directly in Rook; that is not the Chief's own write.
        rev = self.call(self.chief, "getTask", taskId=task)["task"]["revision"]
        human = self.call(self.chief, "messageTask", taskId=task, revision=rev, requestId=str(uuid.uuid4()), text="人直接留言")
        self.assertNotIn("error", human)
        with self.as_user(self.chief):
            rook.poll(self.s, self.tr, force=True)
        self.assertEqual(["人直接留言"], [e["text"] for e in self.events("rook.activity")])

        def worker(action, **fields):
            revision = self.call(self.worker, "getTask", taskId=task)["task"]["revision"]
            result = self.call(self.worker, action, taskId=task, revision=revision, requestId=str(uuid.uuid4()), **fields)
            self.assertNotIn("error", result, result)
            return result

        worker("claimTask")
        question = worker("questionTask", text="接口要兼容旧版本吗？")
        with self.as_user(self.chief):
            rook.poll(self.s, self.tr, force=True)
            self.assertEqual("question", self.events("rook.activity")[-1]["kind"])
            self.assertEqual("confirmed", rook.act(self.s, self.g, todo_id, "reply", self.tr, text="需要兼容", reply_to=question["eventId"])["state"])
        first = worker("deliverTask", text="v1", link="https://example.com/v1")
        with self.as_user(self.chief):
            rook.poll(self.s, self.tr, force=True)
            self.assertEqual(("delivery", True), (self.events("rook.activity")[-1]["kind"], self.events("rook.activity")[-1]["awaitingReview"]))
            self.assertEqual("confirmed", rook.act(self.s, self.g, todo_id, "return", self.tr, text="补测试", reply_to=first["eventId"])["state"])
            rev = self.s.todo(todo_id)["revision"]
            with self.assertRaisesRegex(Conflict, "observation of RK-%s as done" % task):
                self.s.change_todo(todo_id, rev, generation=self.g, status="completed", evidence=["v1"])
        second = worker("deliverTask", text="v2", link="https://example.com/v2")
        with self.as_user(self.chief):
            accepted = rook.act(self.s, self.g, todo_id, "accept", self.tr, reply_to=second["eventId"])
            self.assertEqual(("confirmed", "done"), (accepted["state"], rook.link(self.s, todo_id)["status"]))
            again = rook.act(self.s, self.g, todo_id, "accept", self.tr, reply_to=second["eventId"])
            self.assertEqual("absent", again["state"], "a second accept on a done Task is a definite Rook rejection")
        with self.assertRaisesRegex(Conflict, "is done; no new dispatch"):
            self.launch_gate(todo_id)
        self.s.change_todo(todo_id, rev, generation=self.g, status="completed", evidence=["RK accept " + accepted["action"]])
        self.assertEqual("completed", accept(self.s, todo_id)["status"])

    def test_rook_activity_wakes_only_its_own_topic_and_reply_links_to_the_question(self):
        a, task_a = self.delegate("Topic A " + uuid.uuid4().hex[:6])
        b, task_b = self.delegate("Topic B " + uuid.uuid4().hex[:6])
        w = self.s.prepare_wake(self.g)
        self.s.claim(w, self.g)
        self.s.settle(w, self.g, "delegations handled", quiet=True)
        self.call(self.worker, "claimTask", taskId=task_a,
                  revision=self.call(self.worker, "getTask", taskId=task_a)["task"]["revision"], requestId=str(uuid.uuid4()))
        asked = self.call(self.worker, "questionTask", taskId=task_a,
                          revision=self.call(self.worker, "getTask", taskId=task_a)["task"]["revision"],
                          requestId=str(uuid.uuid4()), text="范围包含旧接口吗？")
        self.assertNotIn("error", asked, asked)
        with self.as_user(self.chief):
            rook.poll(self.s, self.tr, force=True)
        rows = self.s.rows("SELECT todo_id,payload FROM inbox WHERE kind='rook.activity' ORDER BY created,id")
        self.assertEqual([a], [r["todo_id"] for r in rows], "only the question's own Topic gets an event")
        self.assertEqual("RK-%s" % task_a, json.loads(rows[0]["payload"])["task"])
        wake = self.s.prepare_wake(self.g)
        self.assertEqual([a], [r["todo_id"] for r in self.s.claim(wake, self.g) if r["kind"] == "rook.activity"])
        with self.as_user(self.chief):
            self.assertEqual("confirmed", rook.act(self.s, self.g, a, "reply", self.tr, wake_id=wake, text="包含", reply_to=asked["eventId"])["state"])
        reply = [x for x in self.call(self.chief, "getTaskActivity", taskId=task_a, after=asked["eventId"])["items"]
                 if x["kind"] == "reply"][-1]
        self.assertEqual(asked["eventId"], reply["replyTo"])
        self.assertEqual([], self.s.rows("SELECT id FROM inbox WHERE todo_id=? AND kind='rook.activity'", (b,)),
                         "the other Topic's board never produced an event")

    def test_blocked_wait_is_released_by_a_real_rook_question_not_by_an_unchanged_poll(self):
        todo, task = self.delegate("Waits " + uuid.uuid4().hex[:6])
        w = self.s.prepare_wake(self.g)
        self.s.claim(w, self.g)
        self.s.settle(w, self.g, "delegation handled", quiet=True)
        t = self.s.todo(todo)
        with self.as_user(self.chief):
            self.s.change_todo(todo, t["revision"], generation=self.g, status="blocked",
                               next_action="waiting for the Worker's Rook question")
        with self.as_user(self.chief):
            rook.poll(self.s, self.tr, force=True)
        self.assertEqual([], self.s.rows("SELECT id FROM inbox WHERE todo_id=? AND kind='rook.activity'", (todo,)),
                         "an unchanged Rook board does not wake a waiting goal")
        self.assertIsNone(self.s.prepare_wake(self.g))
        self.call(self.worker, "claimTask", taskId=task,
                  revision=self.call(self.worker, "getTask", taskId=task)["task"]["revision"], requestId=str(uuid.uuid4()))
        asked = self.call(self.worker, "questionTask", taskId=task,
                          revision=self.call(self.worker, "getTask", taskId=task)["task"]["revision"],
                          requestId=str(uuid.uuid4()), text="先做哪一半？")
        self.assertNotIn("error", asked, asked)
        with self.as_user(self.chief):
            rook.poll(self.s, self.tr, force=True)
        wake = self.s.prepare_wake(self.g)
        self.assertIsNotNone(wake, "a real Rook question releases the blocked wait")
        self.assertEqual([todo], [r["todo_id"] for r in self.s.claim(wake, self.g)])

    def test_dns_and_sso_failures_mark_unavailable_never_missing_or_created(self):
        todo_id, _ = self.delegate("Chief 失联 " + uuid.uuid4().hex[:6])
        for fault, home in (("dns", self.chief), ("", "expired")):
            with self.as_user(home, fault):
                rook.poll(self.s, self.tr, force=True)
                rook.poll(self.s, self.tr, force=True)
            r = rook.link(self.s, todo_id)
            self.assertIsNotNone(r, "a failed read never removes the link")
            self.assertRegex(r["error"], "multica_dns_unavailable" if fault else "401")
            with self.assertRaisesRegex(Conflict, "is unavailable"):
                self.launch_gate(todo_id)
            with self.as_user(self.chief):
                rook.poll(self.s, self.tr, force=True)
            self.assertIsNone(rook.link(self.s, todo_id)["error"])
            self.launch_gate(todo_id)
        self.assertEqual(2, len(self.events("rook.unavailable")), "one event per outage, not per poll")
        with self.as_user(self.chief, "dns"):
            res = rook.create(self.s, self.g, self.spec("Chief DNS 创建"), self.tr)
        self.assertEqual(("absent", "multica_dns_unavailable"), (res["state"], res["receipt"]["error"]))
        self.assertEqual(1, self.s.row("SELECT COUNT(*) n FROM todos")["n"], "no Todo without an RK-ID")

    def test_unknown_writes_never_replay_under_another_account_or_lost_authority(self):
        todo_id, task = self.delegate("Chief 账号边界 " + uuid.uuid4().hex[:6])
        with self.as_user(self.chief, "lose-before:POST"):
            lost = rook.act(self.s, self.g, todo_id, "message", self.tr, text="丢失的留言")
        self.assertEqual("unknown", lost["state"])
        with self.as_user(self.chief), self.assertRaisesRegex(Conflict, "unresolved Rook writes belong to " + self.chief):
            rook.configure(self.s, self.other, self.script, scopes=["send"])
        self.s.db.execute("UPDATE rook_account SET username=?", (self.other,))
        with self.as_user(self.other), self.assertRaisesRegex(Conflict, "never replayed under another account"):
            rook.reconcile(self.s, lost["action"], self.tr)
        self.s.db.execute("UPDATE rook_account SET username=?", (self.chief,))
        t = self.s.todo(todo_id)
        self.s.change_todo(todo_id, t["revision"], authority=["send", "launch", "accept"])
        with self.as_user(self.chief), self.assertRaisesRegex(Conflict, "no longer authorizes"):
            rook.reconcile(self.s, lost["action"], self.tr)
        self.assertEqual("unknown", self.s.row("SELECT state FROM actions WHERE id=?", (lost["action"],))["state"])

    def test_schema_v7_fences_rc6_and_survives_export_import(self):
        todo_id, _ = self.delegate("Chief 迁移 " + uuid.uuid4().hex[:6])
        db = sqlite3.connect(Path(self.tmp.name) / "chief.db")
        self.assertGreaterEqual(db.execute("PRAGMA user_version").fetchone()[0], 7)
        db.close()
        from chief_time import deployment
        base = Path(tempfile.mkdtemp(prefix="chief-rook-move-"))
        self.s.set_mode("stopped")
        deployment.export_profile(self.s, base / "profile.zip")
        imported = deployment.import_profile(base / "target", base / "profile.zip")
        moved = Store(base / "target")
        try:
            r = rook.link(moved, todo_id)
            self.assertEqual("profile transfer; rook-show --refresh on this host", r["error"])
            self.assertEqual(1, moved.row("SELECT cancelled FROM timers WHERE id='rook.poll'")["cancelled"])
        finally:
            moved.close()
        self.assertTrue(imported)


if __name__ == "__main__":
    unittest.main()
