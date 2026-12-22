"""Named UI fixture `chief-ui-fixture-v1`: a synthetic catalog for browser acceptance (V01–V07). Never a production catalog.

  python tests/ui_fixture.py build CATALOG      # fresh catalog; refuses a non-empty directory
  python tests/ui_fixture.py settle CATALOG THREAD  # the fixture Chief reads pending events and replies once

Agent and Chief addresses are fake (t-fixture-*); nothing here reaches hc or a native runtime.
"""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from chief_time import delivery, group, handoff, web_api
from chief_time.store import Store, encode
from goal_fixture import confirm

NAME = "chief-ui-fixture-v1"
_MIDNIGHT = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
# The scripted afternoon must precede anything a reviewer does live, so before 18:00 it is yesterday's.
DAY = _MIDNIGHT - 86400 if time.localtime().tm_hour < 18 else _MIDNIGHT


@contextmanager
def at(hhmm):
    if hhmm is None:  # live: the real clock
        yield
        return
    h, m = map(int, hhmm.split(":"))
    with patch("time.time", return_value=DAY + h * 3600 + m * 60):
        yield


def say(s, body):
    return s.group_input(body, None)


def reply(s, g, text, hhmm, rid):
    """The fixture Chief claims the open wake, settles it and answers in the Chat, as the native Chief would."""
    with at(hhmm):
        wake = s.prepare_wake(g)
        if not wake:
            return None
        s.delivery(wake, "awaiting", {"started": True})
        s.claim(wake, g)
        s.settle(wake, g, text.split("\n")[0])
        s.db.execute("INSERT INTO group_native(id,member,role,address,kind,body,source,relation,created,captured)"
                     " VALUES(?,?,?,?,?,?,?,?,?,?)", (rid, "chief", "chief", "t-fixture-chief", "native_reply", text,
                                                      NAME, "chief-wake:" + wake, time.time(), time.time()))
    return wake


def post(s, todo, address, body, hhmm, pid, kind="progress"):
    """The Worker's own evidence post, through the same verified path a real Worker uses."""
    with at(hhmm):
        s.post_worker(next(m for m in group.members(s) if m["todo_id"] == todo), pid, body, kind, None)


def thread(catalog, name, project, title):
    with at("16:00"):
        root = handoff.create(catalog, name, project, title, None, ["false"])
    s = Store(root)
    with at("16:01"):
        g = s.activate({"address": "t-fixture-chief-" + name, "app": "codex"}, auto=True)["generation"]
        s.db.execute("UPDATE inbox SET settled=1 WHERE kind='chief.started'")
    return root, s, g


def build(catalog):
    catalog = Path(catalog)
    if catalog.exists() and any(catalog.iterdir()):
        raise SystemExit("refusing a non-empty catalog: " + str(catalog))
    catalog.mkdir(parents=True, exist_ok=True)
    plan = catalog.parent / "fixture-artifacts" / "watch-plan.md"
    plan.parent.mkdir(exist_ok=True)
    plan.write_text("# Watch 方案（fixture）\n\n- 目标：减轻 Agent 管理负担\n- 评审：已完成，见评审记录\n- 实施范围：Chief Web Agents 面板与内联待决\n")

    root, s, g = thread(catalog, "main", "Chief Time", "Chief 管理能力建设")
    with closing(s):
        with at("16:10"):
            s.create_todo("ship-flow", "功能实现与浏览器回测", "回测记录齐全", ["send", "launch", "worktree", "rook", "accept"], auto=True)
        with at("16:20"):
            s.create_todo("watch-impl", "Watch 方案实施", "测试、Check、Build、E2E 通过", ["send", "worktree", "accept"], auto=True)
            s.create_todo("ui-review", "管理界面复核", "浏览器复核证据", ["send", "launch", "accept"], auto=True)
            s.create_todo("mr-report", "更新 MR 与报告", "审核通过的代码与验收报告", ["send"], auto=True, depends_on=["ship-flow", "watch-impl", "ui-review"])
            s.create_todo("release", "Multica 候选发布及回测", "候选回测通过", ["send"], auto=True, depends_on=["mr-report"])
            # An overdue explicit wait: it stays visibly stalled, with the wait deadline shown as such.
            s.create_todo("backlog", "待派单的后续项", "排期后派单", ["send"], auto=True)
            s.timer("backlog-wait", "backlog", int(DAY + 16 * 3600 + 30 * 60), {"reason": "排期等待"})
            s.bind("watch-impl", {"address": "t-fixture-a", "app": "claude-code"})
            s.bind("ui-review", {"address": "t-fixture-b", "app": "claude-code"})
            # An ended record with no stored terminal address must not gain an invented identity.
            s.db.execute("INSERT INTO binding_history(id,member_id,todo_id,binding,native_session,joined_at,retired_at,reason)"
                         " VALUES('legacy-no-handle','w-legacy-no-handle','ui-review','{}',NULL,?,?,'历史记录未保存终端地址')",
                         (int(DAY + 16 * 3600), int(DAY + 16 * 3600)))
            a = s.row("SELECT worker_id FROM workers WHERE address='t-fixture-a'")["worker_id"]
            b = s.row("SELECT worker_id FROM workers WHERE address='t-fixture-b'")["worker_id"]
            for key, title, ordinal, status, acceptance in (
                    ("plan", "方案与评审", 0, "completed", "方案和评审结论已记录"),
                    ("agents", "双 Agent 独立清单", 1, "active", "两个 Agent 的当前项、清单和下一步互不串用"),
                    ("review", "独立复核", 2, "active", "独立复核通过并留下可打开的结论"),
                    ("delivery", "交付与发布", 3, "pending", "候选与报告可追溯")):
                s.upsert_phase("watch-impl", key, title, ordinal, status, acceptance, generation=g)
            s.upsert_work_item("watch-impl", a, "agents", "双 Agent 清单与切换", 0, "active", "等待独立复核", generation=g)
            s.upsert_work_item("watch-impl", a, "filters", "组合筛选", 1, "pending", "复核通过后继续", generation=g)
            s.upsert_work_item("ui-review", b, "review", "管理界面独立复核", 0, "active", "补 390 截图", generation=g)
            s.pin_artifact("watch-impl", path=str(plan), title="Watch 方案与评审报告", category="design",
                           created_by="user", pinned_by="user", source_kind="user_attach")
        # A passed independent review with the labelled fields the delivery card reads.
        with at("16:30"):
            delivery.register_target(s, "ship-flow", "gitlab.example", "group/chief-time", 458, ["verify", "build"])
            reviewer = s.row("SELECT worker_id FROM workers WHERE address='t-fixture-b'")["worker_id"]
            sha, base = "a" * 40, "b" * 40
            stamp = int(DAY + 16 * 3600 + 30 * 60)
            rid = "f" * 32
            post(s, "ui-review", "t-fixture-b",
                 "Method: browser regression plus unit tests.\nResult: verify and build passed; 12/12 tests.\n"
                 "Omissions: mobile 390 not re-run.\nRisks: none.\nRecommendation: merge.\n"
                 "[chief-review:%s sha=%s verdict=pass]" % (rid, sha),
                 "16:30", "fx-review-post", "review")
            s.db.execute("INSERT INTO delivery_reviews(id,todo_id,target,head_sha,target_branch,base_sha,contract,reviewer,state,message_id,reason,created,updated)"
                         " VALUES(?,'ship-flow',?,?,'main',?,?,?,'open',NULL,NULL,?,?)",
                         (rid, encode(delivery.target(s, "ship-flow")), sha, base, delivery.contract(s.todo("ship-flow")), reviewer,
                          stamp, stamp))
            delivery.collect_verdicts(s)
            # A failed review and a passed review whose target is no longer current: explicit states, no acceptance.
            for review_id, todo, state, mr, at_min in (("r-release", "release", "failed", 459, 15 * 60),
                                                        ("r-mr", "mr-report", "passed", 460, 15 * 60 + 5)):
                s.db.execute("INSERT INTO delivery_reviews(id,todo_id,target,head_sha,target_branch,base_sha,contract,reviewer,state,message_id,reason,created,updated)"
                             " VALUES(?,?,?,?,'main',?,?,?,?,NULL,'fixture review state',?,?)",
                             (review_id, todo, encode({"host": "gitlab.example", "project": "group/chief-time", "mr": mr, "required_checks": ["verify"]}),
                              "c" * 40, "d" * 40, "e" * 64, reviewer, state,
                              int(DAY + 16 * 3600 + at_min), int(DAY + 16 * 3600 + at_min)))
        post(s, "watch-impl", "t-fixture-a", "方案和评审证据已提交。", "16:41", "fx-post-a")
        post(s, "ui-review", "t-fixture-b", "管理界面浏览器回测完成，证据已提交。", "16:58", "fx-post-b")
        s.db.execute("UPDATE inbox SET settled=1 WHERE settled=0 AND id<>?", ("review:" + rid,))
        # A resolved merge Ask keeps the delivery checklist visible as history: per-item state,
        # candidate, evidence link, and the actual executor/verifier. The project is not Rook, so
        # the Multica gate is explicitly N/A rather than copied from Rook's rule.
        with at("16:50"):
            s.ask("ship-flow", s.todo("ship-flow")["revision"], g, "是否批准合入 ship-flow 候选 abc1234？",
                  "**交付检查（候选 abc1234）**\n\n"
                  "| 项 | 状态 | 证据 | 执行 / 验证 |\n"
                  "| --- | --- | --- | --- |\n"
                  "| 同步最新 main | 通过 | base bbbb2222 | Chief 执行 |\n"
                  "| Review | 通过 | [审核报告](https://example.invalid/review) | reviewer-2 独立验证 |\n"
                  "| 测试 | 通过 | 12/12 | ci-bot 执行 |\n"
                  "| Multica 部署回测 | N/A | 非 Rook 项目 | — |\n"
                  "| UI 截图 | N/A | 无 UI 影响 | — |",
                  ["批准合入", "暂不合入"], kind="merge")
            merge_ask = s.row("SELECT id FROM decisions WHERE todo_id='ship-flow' AND state='open'")
            s.answer("ship-flow", s.todo("ship-flow")["revision"], merge_ask["id"], "批准合入")
        with at("17:03"):
            say(s, "继续减轻 Agent 管理负担。先完成 Watch 方案评审，独立复核管理界面的实际交互。")
        reply(s, g, "ship-flow 已通过独立复核。watch-impl 已提交实施候选，ui-review 提交了浏览器复核证据。以下两位 Agent 需要你处理。",
              "17:04", "fx-reply-1")
        with at("17:05"):
            confirm(s, "ship-flow")
            s.change_todo("ship-flow", s.todo("ship-flow")["revision"], status="completed",
                          evidence=["功能验证记录 (fixture)"])
        with at("17:04"):
            plan_id = s.row("SELECT id FROM artifacts WHERE todo_id='watch-impl'")["id"]
            s.ask("watch-impl", s.todo("watch-impl")["revision"], g, "是否批准 Watch 方案进入实施？",
                  "原授权覆盖方案构建和评审，尚未覆盖实施。当前候选方案已完成评审。\n\n**Chief 建议**：批准实施。按评审后的方案推进，完成测试及交付复核。",
                  ["批准实施", "要求修改"], candidate="candidate-abc1234",
                  checklist=["测试通过", "独立复核通过"], report_ref=plan_id)
        with at("17:05"):
            s.ask("ui-review", s.todo("ui-review")["revision"], g, "复核管理界面的实际交互",
                  "确认用户批准后是否真实派发，退回是否恢复执行。", ["通过复核", "退回修复"])
        with at("17:06"):
            s.ask("watch-impl", s.todo("watch-impl")["revision"], g, "交付后是否让 watch-impl 正常退出？",
                  "实施和复核完成后会话不再需要。\n\n**Chief 建议**：正常退出，保留工作树与证据。", ["正常退出", "保留会话"])
        # A second live Agent joins the same Todo after its Asks were owned, so ownership stays with t-fixture-b.
        # Same Todo, same runtime, different terminal: only the HC handle tells them apart.
        with at("17:07"):
            s.bind("ui-review", {"address": "t-fixture-c", "app": "claude-code"})
        # A superseded Ask stays in Chat as history, never actionable. Created at 16:20, then the
        # Todo change at 16:21 cancels the open decision and publishes decision.superseded.
        with at("16:20"):
            s.create_todo("stale-ask", "旧决策：是否继续旧方案？", "不适用", ["send"], auto=True)
            s.ask("stale-ask", s.todo("stale-ask")["revision"], g, "旧的授权问题是否继续？",
                  "旧建议：继续旧方案。", ["继续"])
        with at("16:21"):
            s.change_todo("stale-ask", 2, status="cancelled")
        # User-facing judgments, not an event log: one supervision and one milestone.
        with at("17:02"):
            s.record_management_fact(
                "watch-impl", "fx-fact-supervision", "supervision", "watch-impl 提交实施候选",
                "自报候选已提交，但自报不等于验收。", "安排 ui-review 独立复核。",
                "复核进行中，尚未验收。", "worker", a, next_step="等待复核结论", agent_id=a,
                refs=[{"kind": "worker", "id": a}, {"kind": "artifact", "id": plan_id}], generation=g)
        with at("17:07"):
            s.record_management_fact(
                "ui-review", "fx-fact-milestone", "milestone", "管理界面复核完成",
                "浏览器复核证据已提交。", "记录阶段成果并保留证据。",
                "证据已登记，等待候选验收。", "worker", b, next_step="进入交付", agent_id=b,
                refs=[{"kind": "worker", "id": b}], generation=g)
        # A second report version after the Ask was written. The pinned v2 is the latest entry in
        # the list; the v1 bytes are restored so the Ask still opens the version it cited.
        with at("17:08"):
            first_bytes = plan.read_text()
            plan.write_text("# Watch 方案（fixture）第二版\n\n- 补充：复核证据与版本绑定\n")
            s.pin_artifact("watch-impl", path=str(plan), title="Watch 方案与评审报告",
                           created_by="user", pinned_by="user", source_kind="user_attach")
        # Only the second version gets an independent review from its own Todo, bound through the
        # Store artifact path; v1 stays 已登记 · 待独立验收.
        with at("17:09"):
            delivery.register_target(s, "watch-impl", "gitlab.example", "group/chief-time", 461, ["verify"])
            review_id, head = "e" * 32, "e" * 40
            post(s, "watch-impl", "t-fixture-a",
                 "Method: Chromium probe of the pinned report.\nResult: verify passed on the second version.\n"
                 "Omissions: none.\nRisks: none.\nRecommendation: follow-up.\n"
                 "[chief-review:%s sha=%s verdict=pass]" % (review_id, head),
                 "17:09", "fx-review-plan", "review")
            s.db.execute("INSERT INTO delivery_reviews(id,todo_id,target,head_sha,target_branch,base_sha,contract,"
                         "reviewer,state,created,updated)"
                         " VALUES(?, 'watch-impl', ?, ?, 'main', ?, ?, ?, 'open', ?, ?)",
                         (review_id, encode(delivery.target(s, "watch-impl")), head, "b" * 40,
                          delivery.contract(s.todo("watch-impl")), a, time.time(), time.time()))
            delivery.collect_verdicts(s)
            s.pin_artifact("watch-impl", path=str(plan), title="Watch 方案与评审报告",
                           created_by="chief", pinned_by="chief", source_kind="review_report",
                           source_id=review_id, link_kind="review", generation=g)
            # The reviewed version that stays green is registered through the real user CLI.
            evidence = catalog.parent / "fixture-artifacts" / "review-evidence.md"
            evidence.write_text("# Watch 复核证据（fixture）\n\n- 同 Todo 的独立评审已通过\n")
            subprocess.run([sys.executable, "-m", "chief_time", "--root", str(root), "artifact-pin",
                            "watch-impl", "--path", str(evidence), "--title", "Watch 复核证据",
                            "--category", "review", "--source-kind", "review_report",
                            "--source-id", review_id],
                           check=True, capture_output=True,
                           env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")})
            plan.write_text(first_bytes)
    m = handoff.meta(root)
    handoff.atomic_json(root / handoff.META, {**m,
        "summary": "把 Chat 变成用户与 Chief 的管理协作面，减少跨面板重建成本。",
        "artifacts": handoff.artifacts([{"path": str(plan), "title": "Watch 方案与评审报告"}])})
    # A Thread-level citation through the normal Web write entry: several Todos make the owner
    # ambiguous, so it stays in thread.json beside the SQLite artifacts.
    extra = catalog.parent / "fixture-artifacts" / "thread-evidence.md"
    extra.write_text("# Thread 级证据（fixture）\n\n- 同时存在 SQLite Artifact 时的引用\n")
    with closing(Store(root)) as s, at("17:10"):
        web_api.post_artifact(s, {"path": str(extra), "title": "Thread 级证据引用"})

    for name, project, title, todo, goal, hhmm in (
            ("parity", "Rook", "Runtime Skill Parity", "parity-run", "运行回归", "15:20"),
            ("oncall", "Rook", "Oncall 会话链路", "oncall-deploy", "部署回测", "15:40"),
            ("tail", "DaVinci", "在线推理长尾优化", "tail-exp", "实验推进", "14:50")):
        root, s, g = thread(catalog, name, project, title)
        with closing(s):
            with at(hhmm):
                s.create_todo(todo, goal, "回测通过", [], auto=True)
                s.bind(todo, {"address": "t-fixture-" + name, "app": "codex"})
                say(s, goal + "，有结果再同步。")
            reply(s, g, "已交给 " + todo + "，正在" + goal + "。", hhmm[:3] + "05", "fx-reply-" + name)

    root, s, g = thread(catalog, "archived", "Rook", "Spec 导入修复")
    with closing(s):
        with at("10:00"):
            s.create_todo("spec-fix", "Spec 导入修复", "导入回归通过", [], auto=True)
            confirm(s, "spec-fix")
            s.change_todo("spec-fix", 1, status="completed", evidence=["回归记录 (fixture)"])
            s.set_mode("stopped")

    root, s, g = thread(catalog, "blank", "Chief Time", "空白协作")
    s.close()

    root, s, g = thread(catalog, "paused", "Rook", "暂停中的交付")
    with closing(s):
        with at("14:00"):
            s.create_todo("paused-work", "暂停中的工作", "保持现状", ["send"], auto=True)
            s.change_todo("paused-work", 1, mode="paused")
    print(json.dumps({"fixture": NAME, "catalog": str(catalog), "threads": sorted(p.name for p in catalog.iterdir() if (p / "chief.db").exists())}))


def settle(catalog, name):
    with closing(Store(Path(catalog) / name)) as s:
        g = s.profile()["generation"]
        n = s.row("SELECT COUNT(*) n FROM group_native WHERE id LIKE 'fx-settle-%'")["n"]
        wake = reply(s, g, "已收到你的答复，按答复继续推进。", None, "fx-settle-%d" % n)
    print(json.dumps({"thread": name, "wake": wake}))


if __name__ == "__main__":
    {"build": build, "settle": settle}[sys.argv[1]](*sys.argv[2:])
