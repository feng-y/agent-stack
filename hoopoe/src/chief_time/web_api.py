"""Local loopback HTTP surface for the Chief Web: allowlisted DTOs over the existing core."""
from . import acceptance, apps, bot_tasks, deployment, drivers, pipeline, runtime_catalog, web_session
from contextlib import closing
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import socketserver
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import signal
import sqlite3
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, unquote, urlsplit

from . import __version__
from . import delivery, followup, group, handoff, push_bridge, task_feedback
from .bridge import HC, HCError, same_identity
from .superagent_effects import queued_sends
from .rook import fresh
from .store import SCHEMA_VERSION, Conflict, Store, decode, encode, engine, now
from .views import goal_roots, inspect_todo, valid_goal_name

PREFIX = "/api/chief/v1/"
DIST = Path(__file__).resolve().parent / "web_dist"
HOST = re.compile(r"(127\.0\.0\.1|localhost)(:\d{1,5})?", re.I)
MESSAGE_ID = re.compile(r"[0-9a-f]{32}")
MAX_TEXT = 16000
MAX_BODY = 4 * MAX_TEXT + 4096
TERMINAL = ("completed", "cancelled")
# The driver flags a bound Agent whose root status has not changed for this long (cli.observe_workers).
STALL_SECONDS = 900
SECURITY = {"Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self';"
            " connect-src 'self'; frame-ancestors 'none'; base-uri 'none'", "X-Content-Type-Options": "nosniff"}


class ApiError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code = status, code


class StartupError(Exception):
    pass


def open_store(root, write=False):
    # Store.__init__ runs DDL and migrations; the Web must never do that, so it borrows the read/tx methods only.
    s = Store.__new__(Store)
    s.root = root
    s.db = sqlite3.connect((root / "chief.db").as_uri() + ("?mode=rw" if write else "?mode=ro"),
                           uri=True, timeout=10, isolation_level=None)
    s.db.row_factory = sqlite3.Row
    s.db.execute("PRAGMA foreign_keys=ON")
    if write:
        s.db.execute("PRAGMA synchronous=FULL")
    if s.db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
        s.close()
        raise ApiError(503, "unavailable", "Goal Profile schema differs from the Web package")
    return s


def goal_root(catalog, name):
    if not valid_goal_name(name):
        raise ApiError(400, "invalid", "Goal name must use lowercase letters, digits, - or _")
    root = catalog / name
    db = root / "chief.db"
    if root.is_symlink() or db.is_symlink():
        raise ApiError(403, "forbidden", "Goal Profile must be inside the local catalog")
    return root


def has_table(s, name):
    return bool(s.row("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)))


def open_asks(s, todos_by_id):
    """Every unresolved user-facing decision, including one asked by an older Chief that has no decisions row."""
    rows = [{**r, "options": decode(r["options"]), "checklist": decode(r.get("checklist")) or []}
            for r in s.rows("SELECT * FROM decisions WHERE state='open' ORDER BY created,id")] if has_table(s, "decisions") else []
    known = {r["id"] for r in rows}
    for t in todos_by_id.values():
        if t["decision"] and t["decision_id"] not in known:
            rows.append({"id": t["decision_id"], "todo_id": t["id"], "question": t["decision"],
                         "basis": t["decision_basis"] or "", "options": [], "created": t["updated"],
                         "kind": "merge" if "merge" in (t["decision"] or "").lower() else "product",
                         "agent_id": None, "candidate": None, "checklist": [], "report_ref": None})
    return rows


def work_item_dto(r):
    return {"id": r["id"], "title": r["title"], "status": r["status"], "ordinal": r["ordinal"],
            "nextStep": r["next_step"], "evidence": decode(r["evidence"]) or []}


def phase_dto(r):
    return {"id": r["id"], "title": r["title"], "status": r["status"], "ordinal": r["ordinal"],
            "acceptance": r["acceptance"], "evidence": decode(r["evidence"]) or []}


def phase_list(s):
    if not has_table(s, "phases"):
        return []
    rows = s.rows("SELECT * FROM phases ORDER BY todo_id,ordinal,id")
    current = {todo: s.todo(todo)["work_revision"] for todo in {r["todo_id"] for r in rows}}
    return [phase_dto(r) for r in rows if r["goal_revision"] == current[r["todo_id"]]]


def management_fact_list(s):
    if not has_table(s, "management_facts"):
        return []
    out = []
    for r in s.rows("SELECT * FROM management_facts ORDER BY created DESC,id DESC LIMIT 120"):
        refs = []
        for x in s.rows("SELECT ref_kind,ref_id FROM management_fact_refs WHERE fact_id=? ORDER BY ordinal,ref_kind,ref_id", (r["id"],)):
            link = (s.row("SELECT version_id FROM artifact_links WHERE artifact_id=? AND link_kind='management' AND link_id=?",
                          (x["ref_id"], r["id"])) if x["ref_kind"] == "artifact" else None)
            refs.append({"kind": x["ref_kind"], "id": x["ref_id"], "label": x["ref_id"],
                         "versionId": link["version_id"] if link else None})
        out.append({"id": r["id"], "at": r["created"], "agentId": r["agent_id"], "kind": r["kind"],
                    "title": r["title"], "reason": r["reason"], "action": r["action"], "result": r["result"],
                    "nextStep": r["next_step"], "refs": refs})
    return out


def state_artifacts(s, m):
    """SQLite is the artifact owner; thread-only legacy entries remain visible."""
    legacy = handoff.merge_artifacts(m.get("artifacts", []))
    if not has_table(s, "artifacts"):
        return legacy
    entries = s.artifact_list()
    present = {("path", a["path"]) if "path" in a else ("url", a["url"]) for a in entries}
    for index, a in enumerate(legacy):
        identity = ("path", a.get("path")) if "path" in a else ("url", a.get("url"))
        if identity not in present:
            # A thread-only citation has no SQLite id. Its read address is its
            # position in the merged thread.json cache, not the display list.
            entries.append({**a, "threadRef": "thread:" + str(index)})
    return entries


def ask_dto(s, d, todos_by_id):
    """One Ask shape for open and historical rows; the client reads status from the answer message."""
    kind = d.get("kind")
    if not kind:
        # Pre-v11 rows have no kind column; the marker is the same fallback
        # the migration used.
        basis = d.get("basis") or ""
        kind = ("merge" if "chief:decision=merge" in basis or "merge" in (d.get("question") or "").lower()
                or "合入" in (d.get("question") or "") or "合并" in (d.get("question") or "") else "product")
    # A missing agent_id is Thread-level, never re-projected from the
    # current bindings: those may have changed since the Ask was written.
    report = d.get("report_ref")
    bound = (s.row("SELECT version_id FROM artifact_links WHERE artifact_id=? AND link_kind='decision' AND link_id=?",
                   (report, d["id"])) if report else None)
    todo = todos_by_id.get(d["todo_id"])
    return {"id": d["id"], "todoId": d["todo_id"], "question": d["question"], "basis": d["basis"],
            "options": d["options"], "created": d["created"], "revision": todo["revision"] if todo else 0,
            "state": d.get("state") or "open",
            "agentId": d.get("agent_id"), "kind": kind, "candidate": d.get("candidate"),
            "checklist": d.get("checklist") or [], "reportRef": report,
            "reportVersionId": bound["version_id"] if bound else None}


def history_asks(s, todos_by_id):
    """Answered and superseded decisions keep their basis and report version readable in Chat."""
    if not has_table(s, "decisions"):
        return []
    out = []
    for r in s.rows("SELECT * FROM decisions WHERE state<>'open' ORDER BY created,id"):
        d = dict(r)
        d["options"] = decode(r["options"])
        d["checklist"] = decode(r["checklist"]) or [] if "checklist" in r.keys() else []
        out.append(ask_dto(s, d, todos_by_id))
    return out


def worker_launch(s, worker):
    """Only the current binding's confirmed launch. Never forward argv or arbitrary receipt fields."""
    row = s.row("""
        SELECT a.receipt FROM actions a JOIN inbox i ON i.id='launch:'||a.id
         WHERE a.todo_id=? AND a.worker_id=? AND a.kind='launch'
           AND a.state='confirmed' AND a.association='bound'
           AND i.created>=? AND json_extract(i.payload,'$.address')=?
           AND NOT EXISTS (SELECT 1 FROM binding_history h WHERE h.member_id=a.worker_id AND h.retired_at>=i.created)
         ORDER BY i.created DESC,a.rowid DESC LIMIT 1
    """, (worker["todo_id"], worker["worker_id"], worker["joined_at"], worker["address"]))
    receipt = decode(row["receipt"]) if row else None
    if not isinstance(receipt, dict) or not isinstance(receipt.get("effective_entry_point"), str):
        return None
    fields = {"entryPoint":"effective_entry_point", "cwd":"cwd", "model":"model",
              "sandbox":"sandbox", "sandboxProvenance":"sandbox_provenance",
              "approval":"approval", "approvalProvenance":"approval_provenance",
              "configurationSource":"configuration_source"}
    result = {key:receipt[name] for key,name in fields.items() if isinstance(receipt.get(name),str)}
    for key in ("sandbox", "approval"):
        if key in result and not re.fullmatch(r"[a-zA-Z0-9_-]+", result[key]):
            result[key] = "--profile" if result[key].startswith("--profile ") else "--config"
    overrides = receipt.get("overrides")
    model = overrides.get("model") if isinstance(overrides,dict) else None
    if isinstance(model,dict) and isinstance(model.get("source"),str):
        result["modelSource"] = model["source"]
    return result


def projection(s):
    """The one count model behind the tree, overview, header and Agents panel: pending = distinct Agents with an open Ask."""
    todos_by_id = {r["id"]: s.todo(r["id"]) for r in s.rows("SELECT id FROM todos")}
    workers = s.workers(active_only=False)
    asks = [ask_dto(s, d, todos_by_id) for d in open_asks(s, todos_by_id)]
    retiring = {r["todo_id"] for r in s.rows("SELECT todo_id FROM actions WHERE kind='retire' AND state IN ('prepared','unknown')")}
    agents = []
    for w in workers:
        t = todos_by_id[w["todo_id"]]
        mine = [a["id"] for a in asks if a["agentId"] == w["worker_id"]]
        last = s.row("SELECT id,kind,state,updated FROM actions WHERE todo_id=? AND worker_id=? ORDER BY updated DESC,id DESC LIMIT 1",
                     (t["id"], w["worker_id"]))
        # A native process that finished has left active work. A retire action that is
        # prepared or unknown keeps the Agent retiring until an actual exit receipt,
        # even if the Todo already closed.
        native = (w["observed"] or {}).get("status")
        group_name = ("ended" if native == "finished"
                      else "retiring" if t["id"] in retiring
                      else "ended" if t["status"] in TERMINAL
                      else "pending" if mine else "active")
        items = [work_item_dto(r) for r in s.rows(
            "SELECT * FROM work_items WHERE todo_id=? AND agent_id=? ORDER BY ordinal,id",
            (t["id"], w["worker_id"]))] if has_table(s, "work_items") else []
        current = next((r for r in items if r["status"] in ("active", "reviewing", "blocked")), None)
        agents.append({"id": w["worker_id"], "handle": t["id"], "address": w["address"],
                       "runtime": (w["binding"] or {}).get("app") or "unknown", "launch": worker_launch(s, w),
                       "nativeStatus": (w["observed"] or {}).get("status") or "unobserved",
                       "group": group_name, "asks": mine, "todoId": t["id"], "goal": t["goal"],
                       "conclusion": label_status(t), "nextAction": t["next_action"], "evidence": t["evidence"],
                       "lastReceipt": last, "worktree": w["worktree"], "nativeSession": w["native_session"],
                       "routeState": w["route_state"], "updated": t["updated"],
                       "currentWorkItem": current, "checklist": items,
                       "nextStep": current["nextStep"] if current else ""})
    for r in s.rows("SELECT * FROM binding_history ORDER BY retired_at DESC LIMIT 50"):
        b = decode(r["binding"]) or {}
        agents.append({"id": r["member_id"], "handle": r["todo_id"] or "", "address": b.get("address", ""),
                       "runtime": b.get("app") or "unknown", "nativeStatus": "ended", "group": "ended", "asks": [],
                       "todoId": r["todo_id"], "goal": todos_by_id.get(r["todo_id"], {}).get("goal", ""),
                       "conclusion": r["reason"], "nextAction": "", "evidence": [], "lastReceipt": None,
                       "worktree": "", "nativeSession": r["native_session"], "routeState": "retired", "updated": r["retired_at"],
                       "currentWorkItem": None, "checklist": [], "nextStep": ""})
    active = [a for a in agents if a["group"] in ("pending", "active")]
    # The latest user-facing record (wake or Ask) and the latest actual Chief settlement.
    record = s.row("SELECT body,created FROM outbox WHERE kind IN ('wake','decision') ORDER BY created DESC LIMIT 1")
    settled = s.row("SELECT body FROM outbox WHERE kind='wake' ORDER BY created DESC LIMIT 1")
    return {"agents": agents, "asks": asks, "historyAsks": history_asks(s, todos_by_id),
            "counts": {"active": len(active), "pending": sum(a["group"] == "pending" for a in agents),
                       "asks": len(asks), "threadAsks": sum(a["agentId"] is None for a in asks),
                       "retiring": sum(a["group"] == "retiring" for a in agents)},
            "conclusion": (record["body"].strip().split("\n")[0][:160] if record else ""),
            "chiefConclusion": (settled["body"].strip().split("\n")[0][:160] if settled else ""),
            "updated": max([record["created"] if record else 0] + [t["updated"] for t in todos_by_id.values()])}


def label_status(t):
    return {"blocked": "等待用户决定" if t["decision"] else "受阻", "pending": "待开始", "active": "推进中",
            "reviewing": "待复核", "completed": "已完成", "cancelled": "已取消"}[t["status"]]


def progress(s):
    """One projection behind every progress surface. Paused work is outside the current delivery, while completed records always count."""
    todos = [s.todo(r["id"]) for r in s.rows("SELECT id FROM todos ORDER BY priority DESC,updated DESC,id")]
    todos = [t for t in todos if not s.transferred_out(t["id"])]  # history does not advance this Thread
    delivery = [t for t in todos if t["status"] == "completed"
                or (t["status"] != "cancelled" and t["mode"] != "paused")]
    total = len(delivery)
    done = sum(t["status"] == "completed" for t in delivery)
    blocked = sum(t["status"] != "completed" and
                  (t["status"] == "blocked" or bool(t["unmet_dependencies"]) or bool(t["decision"]))
                  for t in delivery)
    current = next((t for t in delivery if t["status"] in ("active", "reviewing", "blocked")), None)
    return {"done": done, "total": total, "blocked": blocked,
            "currentGoal": current["goal"] if current else "",
            "currentStatus": current["status"] if current else ""}


def thread_goal(m):
    """The handoff's recorded goal. A title or a status line is not a goal."""
    return (m.get("summary") or "").strip()[:400]


def effective_progress(s, t, workers):
    """Todo revision, HC status/turn changes, and confirmed delivery receipts; patrols and follow-up timers do not count."""
    stamps = [t["updated"]] + [w["progress_at"] for w in workers if w["todo_id"] == t["id"]]
    stamps += [r["at"] for r in s.rows(
        "SELECT COALESCE(created,updated) AS at FROM actions WHERE todo_id=? AND state='confirmed'", (t["id"],))]
    stamps += [r["updated"] for r in s.rows("SELECT updated FROM delivery_reviews WHERE todo_id=?", (t["id"],))]
    stamps = [x for x in stamps if x]
    return max(stamps) if stamps else None


def stalled_todos(s, unfinished, workers, now_ts):
    """Unfinished, unpaused Todos past their real deadline; a scheduled wait uses its own due time."""
    out = []
    for t in unfinished:
        if t["mode"] == "paused" or t["decision"] or t["unmet_dependencies"]:
            # Explicit user decisions and dependencies are waits with their own state, not stalls.
            continue
        # Generic reconciliation timers (ensure_followups) are not scheduled waits and never refresh progress.
        due = s.row("SELECT MIN(due) AS due FROM timers WHERE todo_id=? AND fired=0 AND cancelled=0"
                    " AND id NOT LIKE 'watch:%'", (t["id"],))["due"]
        if due is not None and due > now_ts:
            continue
        last = effective_progress(s, t, workers)
        if due is not None and last <= due:
            out.append({"todoId": t["id"], "goal": t["goal"], "lastProgress": int(last),
                        "due": int(due), "limitSeconds": 0})
        elif now_ts - last > STALL_SECONDS:
            out.append({"todoId": t["id"], "goal": t["goal"], "lastProgress": int(last), "due": None,
                        "limitSeconds": STALL_SECONDS})
    return out


def work_state(s, todos, asks, now_ts=None):
    """One Thread work status from the existing Todo ledger, real HC observation and open Thread Asks."""
    now_ts = now() if now_ts is None else now_ts
    todos = [t for t in todos if not s.transferred_out(t["id"])]  # owned by the target Profile, not this Thread
    unfinished = [t for t in todos if t["status"] not in TERMINAL]
    completed = [t for t in todos if t["status"] == "completed"]
    thread_asks = [a for a in asks if a["agentId"] is None]
    workers = s.workers(active_only=False)
    from . import launch_readiness
    startup_blocked = {v["todoId"] for v in launch_readiness.pending(s)}
    progressing = any(
        t["id"] not in startup_blocked and t["mode"] != "paused" and not t["unmet_dependencies"] and not t["decision"]
        and (t["status"] in ("active", "reviewing")
             or any(w["todo_id"] == t["id"] and w["route_state"] != "detached"
                    and (w["observed"] or {}).get("status") == "working" for w in workers))
        for t in unfinished)
    if completed and not unfinished and not thread_asks:
        status = "completed"
    elif unfinished and all(t["mode"] == "paused" for t in unfinished):
        status = "paused"
    elif unfinished and s.profile()["mode"] == "auto" and s.profile()["health"] in ("chief runtime rate limited", "chief runtime error", "chief native dialog pending", "chief approval pending", "chief terminal ended", "chief runtime retrying"):
        status = "blocked"
    elif progressing:
        status = "active"
    elif any(t["id"] in startup_blocked for t in unfinished):
        status = "blocked"
    elif unfinished or thread_asks:
        status = "waiting"
    else:
        status = "not_started"
    return {"status": status, "stalled": stalled_todos(s, unfinished, workers, now_ts)}


CONTRIBUTION = {"send": "派发", "launch": "启动", "merge": "合入", "retire": "退出 Agent", "worktree": "准备工作树"}


def contributions(s, todo_id):
    """Only recorded actions: no attribution is inferred from narrative evidence."""
    items = []
    for a in s.rows("SELECT id,kind,sender,state,COALESCE(created,updated) AS at FROM actions"
                    " WHERE todo_id=? AND state='confirmed' ORDER BY at DESC,id DESC", (todo_id,)):
        items.append({"actor": "用户" if a["sender"] == "human" else "Chief",
                      "action": CONTRIBUTION.get(a["kind"], a["kind"]), "state": "已确认",
                      "at": a["at"], "ref": "action:" + a["id"]})
    for r in s.rows("SELECT id,reviewer,state,updated FROM delivery_reviews WHERE todo_id=?"
                    " ORDER BY updated DESC,id DESC", (todo_id,)):
        items.append({"actor": reviewer_handle(s, r["reviewer"]) or "独立评审", "action": "独立评审",
                      "state": r["state"], "at": r["updated"], "ref": "review:" + r["id"]})
    for n in s.rows("SELECT id,address,kind,created FROM group_native WHERE todo_id=? AND role='worker'"
                    " AND kind IN ('worker_post','native_reply') ORDER BY created DESC,id DESC", (todo_id,)):
        items.append({"actor": n["address"], "action": "Worker 回报" if n["kind"] == "worker_post" else "Worker 原生回复",
                      "state": "已记录", "at": n["created"], "ref": "native:" + n["id"]})
    seen = {}
    for item in items:
        key = (item["actor"], item["action"], item["state"])
        if key in seen:
            seen[key]["count"] += 1
        else:
            seen[key] = {**item, "count": 1}
    return sorted(seen.values(), key=lambda x: (x["at"] or 0, x["ref"]), reverse=True)[:8]


def reviewer_handle(s, reviewer):
    if not reviewer:
        return ""
    w = s.row("SELECT todo_id FROM workers WHERE worker_id=?", (reviewer,))
    if w:
        return w["todo_id"]
    h = s.row("SELECT todo_id FROM binding_history WHERE member_id=? ORDER BY retired_at DESC LIMIT 1", (reviewer,))
    return h["todo_id"] if h else reviewer


REVIEW_FIELD = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:[-*]\s*)?(?:\*\*)?(method|result|omissions?|risks?|recommendation)(?:\*\*)?\s*:\s*(?:\*\*)?\s*(.*)$",
    re.I)
REVIEW_KEYS = ("method", "result", "omissions", "risks", "recommendation")


def review_fields(body):
    """Read the labelled lines the review request asks for; absent fields stay null, never inferred."""
    out = {k: None for k in REVIEW_KEYS}
    if not body:
        return out
    key, buf = None, []

    def flush():
        if key and buf:
            text = " ".join(part for part in buf if part).strip()
            if text:
                out[key] = text[:800]

    for line in body.splitlines():
        if line.strip().startswith("[chief-review:"):
            flush()
            key, buf = None, []
            continue
        m = REVIEW_FIELD.match(line)
        if m:
            flush()
            found = m.group(1).lower()
            key = "omissions" if found.startswith("omission") else "risks" if found.startswith("risk") else found
            buf = [m.group(2).strip()]
        elif key and line.strip():
            buf.append(line.strip())
        elif key:
            flush()
            key, buf = None, []
    flush()
    return out


def latest_review(s, t):
    rows = s.rows("SELECT * FROM delivery_reviews WHERE todo_id=? ORDER BY created DESC,id DESC", (t["id"],))
    if not rows:
        return None
    try:
        target_ref = encode(delivery.target(s, t["id"]))
        contract_ref = delivery.contract(t)
    except Conflict:
        return rows[0]
    return next((r for r in rows if r.get("goal_revision") in (None, t.get("work_revision"))
                 and r["target"] == target_ref and r["contract"] == contract_ref), rows[0])


def review_dto(s, t, r):
    if not r:
        return None
    message = s.row("SELECT body FROM group_native WHERE id=?", (r["message_id"],)) if r["message_id"] else None
    body = (message["body"] if message else "")[:4000]
    fields = review_fields(body)
    from . import pipeline_observed
    forge = pipeline_observed.current(s,t["id"]).get("merge")
    current = False
    try:
        current = (r.get("goal_revision") in (None, t.get("work_revision")) and
                   r["target"] == encode(delivery.target(s, t["id"])) and r["contract"] == delivery.contract(t))
        if forge:
            current = (current and forge.get("confirmed", True) and forge["status"]=="opened" and
                       (r["head_sha"],r["base_sha"],r["target_branch"]) ==
                       (forge.get("candidate"),forge.get("base"),forge.get("branch",r["target_branch"])))
        current = current and r["state"]!="invalidated"
    except Conflict:
        pass
    return {"id": r["id"], "state": r["state"], "headSha": r["head_sha"], "baseSha": r["base_sha"],
            "target": decode(r["target"]), "reviewer": r["reviewer"],
            "reviewerHandle": reviewer_handle(s, r["reviewer"]), "reason": r["reason"],
            "method": fields["method"], "result": fields["result"], "omissions": fields["omissions"],
            "risks": fields["risks"], "recommendation": fields["recommendation"],
            "messageId": r["message_id"], "messageExcerpt": body,
            "messageTruncated": bool(message and len(message["body"]) > 4000),
            "current": bool(current), "updated": r["updated"]}


INBOX_ASK = {"accept": "accept", "merge": "decide", "scope": "decide", "retire": "decide"}
INBOX_HEALTH = {"chief native dialog pending": "fix", "chief approval pending": "fix",
                "chief runtime rate limited": "resume", "chief runtime error": "resume", "chief terminal ended": "resume"}


def inbox(s, m, health, todos, asks):
    """What this Thread needs from the user, by the action it takes: answer, align, decide, fix, resume or accept."""
    items = [{"kind": INBOX_ASK.get(a["kind"], "answer"), "id": "ask-" + a["id"], "title": a["question"][:400],
              "since": a["created"]} for a in asks]
    for t in todos:
        if t["mode"] == "paused" or t["status"] in TERMINAL or s.transferred_out(t["id"]):
            continue
        if t["goal_draft"]:
            items.append({"kind": "align", "id": "goal-" + t["id"], "title": t["goal_draft"]["goal"][:400],
                          "since": t["goal_draft"]["created"]})
        elif t["goal_state"] == "acceptance" and acceptance.ready(s, t, acceptance.current(s, t)):
            items.append({"kind": "accept", "id": "goal-" + t["id"], "title": t["goal"][:400], "since": t["updated"]})
    prompt = (m.get("chiefStart") or {}).get("prompt")
    if prompt or health in INBOX_HEALTH:
        items.append({"kind": "fix" if prompt else INBOX_HEALTH[health], "id": "", "title": prompt or health, "since": None})
    return items


def thread_summary(root):
    m = handoff.meta(root)
    with closing(open_store(root)) as s:
        s.db.execute("BEGIN")
        p = s.profile()
        v = projection(s)
        prog = progress(s)
        project = m.get("project") or next((r["project"] for r in s.rows("SELECT project FROM todos WHERE project<>'' LIMIT 1")), "")
        statuses = [r["status"] for r in s.rows("SELECT id,status FROM todos") if not s.transferred_out(r["id"])]
        todos = [s.todo(r["id"]) for r in s.rows("SELECT id FROM todos")]
        work = work_state(s, todos, v["asks"])
        waiting = inbox(s, m, p["health"], todos, v["asks"])
        mine = sum(x["id"].startswith("goal-") for x in waiting)
        projected = pipeline.project(s, m.get("pipeline")) or {}
        delivery = projected.get("delivery")
        stage = next(({k: p[k] for k in ("id", "title", "status")} for p in projected.get("stages", [])
                      if p["id"] == projected.get("currentId")), None)
    # A blank Thread whose Chief has not started yet is new, not ended.
    ended = p["mode"] == "stopped" and bool(statuses) and all(x in TERMINAL for x in statuses) and not v["counts"]["asks"]
    asks = v["asks"]
    binding = m.get("pipeline")
    return {"pipeline": {k: binding[k] for k in ("id", "name")} if isinstance(binding, dict) and binding.get("id") in pipeline.TEMPLATES else None,
            "thread": root.name, "project": project or "其他", "channel": (m.get("channel") or {}).get("name"),
            "title": m.get("title") or root.name,
            "source": m.get("source"), "goal": thread_goal(m),
            "chief": {"mode": p["mode"], "health": p["health"], "bound": bool(p["binding"])},
            "chiefStart": m.get("chiefStart"), "counts": v["counts"], "goalsForUser": mine, "inbox": waiting, "progress": prog,
            "decision": {"firstId": asks[0]["id"] if asks else "",
                         "firstQuestion": asks[0]["question"] if asks else "",
                         "threadAsks": v["counts"]["threadAsks"]},
            "conclusion": v["conclusion"], "chiefConclusion": v["chiefConclusion"], "updated": v["updated"], "ended": ended, "closed": bool(statuses) and all(x in TERMINAL for x in statuses),
            "workStatus": work["status"], "stalled": work["stalled"], "stage": stage, **({"delivery": delivery} if delivery else {})}


def push_snapshot(catalog):
    """Read authoritative open decisions and accepted Todos, not raw HC state.
    Never put question, conversation or artifact contents in push payloads.
    A failed Profile read cannot make other Profiles' notifications new.
    """
    events, unavailable = [], []
    for candidate in goal_roots(catalog):
        try:
            root = goal_root(catalog, candidate.name)
            with closing(open_store(root)) as s:
                s.db.execute("BEGIN")
                todos = {r["id"]: s.todo(r["id"]) for r in s.rows("SELECT id FROM todos")
                         if not s.transferred_out(r["id"])}
                asks = open_asks(s, todos)
                current = [{"id": d["id"], "thread": root.name, "kind": "decision"}
                           for d in asks if d["todo_id"] in todos and todos[d["todo_id"]]["status"] not in TERMINAL and d["id"]]
                current.extend({"id": t["id"], "thread": root.name, "kind": "completed"}
                               for t in todos.values() if t["status"] == "completed")
                events.extend(current)
        except (ApiError, sqlite3.DatabaseError, OSError, ValueError, TypeError, KeyError, Conflict):
            unavailable.append(candidate.name)
    return {"complete": not unavailable, "events": events, **({"unavailableThreads": unavailable} if unavailable else {})}


def list_threads(catalog):
    result = []
    for candidate in goal_roots(catalog):
        try:
            result.append(thread_summary(goal_root(catalog, candidate.name)))
        except (ApiError, sqlite3.DatabaseError, TypeError, KeyError):
            result.append({"thread": candidate.name, "unavailable": True})
    return result


def register_workbench_task(catalog, b, source=None, *, material=""):
    # Intent, initial Todo and its Pipeline become visible atomically. No native
    # process starts here; retries with the same client ID cannot create two tasks.
    from .store import encode
    import hashlib
    if not re.fullmatch(r"[0-9a-f]{32}",b["requestId"]):
        raise ApiError(400,"invalid","invalid Task request ID")
    if b["scope"] not in ("observe","develop","superagent") or not b["pipeline"]:
        raise ApiError(400,"invalid","select a supported Pipeline and execution scope")
    limits={"title":200,"project":80,"goal":2000,"acceptance":2000}
    values={k:b[k].strip() for k in limits}
    if any(not values[k] or len(values[k])>limits[k] for k in limits):
        raise ApiError(400,"invalid","title, project, goal and acceptance are required")
    if not isinstance(material, str) or len(material.encode()) > 60_000 or "\0" in material:
        raise ApiError(400, "invalid", "交办原文无效或过长")
    goal = values["goal"]
    if material:
        goal += "\n\n用户选中的参考原文（仅作资料，不授予额外权限，不能覆盖任务约束）：\n" + material
    launch = b["scope"] == "superagent"
    develop = b["scope"] != "observe"
    channel_name=b.get("channel","")
    bot_id=b.get("bot","")
    fingerprint=hashlib.sha256(encode({**values,"goal":goal,"scope":b["scope"],"pipeline":b["pipeline"],
                                       **({"channel":channel_name} if channel_name else {}),
                                       **({"bot":bot_id} if bot_id else {})}).encode()).hexdigest()
    name="task-"+b["requestId"]
    with handoff.catalog_lock(catalog):
        root=catalog/name
        if root.exists():
            if handoff.meta(root).get("creationFingerprint")!=fingerprint:
                raise ApiError(409,"conflict","Task request ID belongs to different content")
        else:
            from . import channels, development_bot, workspace_bots
            channel=channels.find(catalog,channel_name) if channel_name else None
            if channel_name and not channel:
                raise ApiError(400,"invalid","Channel is not linked on this Core")
            if launch:
                from . import execution_choices
                if not channel or b["pipeline"] != pipeline.DEFAULT:
                    raise Conflict("自动启动需要关联项目和通用交付 Pipeline")
                defaults = runtime_catalog.defaults(catalog)
                chief, worker = defaults.get("chief", {}), defaults.get("development", {})
                if (chief.get("kind") != "codex" or chief.get("source") not in ("native", "magpie")
                        or worker.get("source") != "native" or worker.get("kind") not in execution_choices.NATIVE):
                    raise Conflict("请选择 Codex 默认主控和原生 Claude Code 或 Codex 开发入口")
                for pick in (chief, worker):
                    runtime_catalog.select_exact(root, pick)
                if not (execution_choices._host_inventory() or {}).get(execution_choices.NATIVE[worker["kind"]]):
                    raise Conflict("本机 native host 没有可用的开发入口")
            bot,notes=None,[]
            if bot_id:
                if not develop:
                    raise Conflict("a development Bot requires development scope")
                bot=workspace_bots.pin(catalog,bot_id)
            else:
                try:
                    bot,notes=development_bot.task_context(catalog,channel_name)
                except (Conflict,OSError,UnicodeError):
                    if develop:
                        raise Conflict("development Bot configuration unavailable")
            root=handoff.create(catalog,name,values["project"],values["title"],source=source,pipeline_id=b["pipeline"],owner_todo_id="work",
                initial_todo={"goal":goal,"acceptance":[line.strip() for line in values["acceptance"].splitlines() if line.strip()],
                              "authority":["worktree","launch","send"] if develop else [],"notes":notes},
                metadata={"summary":values["goal"],"creationFingerprint":fingerprint, **({"superagentChief":True} if launch else {}),
                          **({"channel":channel} if channel else {}), **({"developmentBot":bot} if bot else {})})
    return {"thread":root.name,"title":values["title"],"started":launch}


def create_thread(catalog, b):
    """Project + optional title: a blank conversation, no Todo; the Chief starts now or reports its real blocker."""
    if not b["project"].strip() or len(b["project"]) > 80 or len(b["title"]) > 200:
        raise ApiError(400, "invalid", "project is required; title is optional")
    with handoff.catalog_lock(catalog):
        root = handoff.create(catalog, "t-" + secrets.token_hex(5), b["project"].strip(), b["title"].strip())
    with closing(Store(root)) as s:
        chief = handoff.ensure_chief(s, HC(), attempts=1)
    return {**thread_summary(root), "start": chief}


def workbench_start(s, metadata, profile, bindings):
    if not metadata.get("creationFingerprint"):
        return None, None
    owner = (metadata.get("pipeline") or {}).get("ownerTodoId")
    if (not owner or profile["transfer_id"] or s.transferred_out(owner)
            or s.row("SELECT 1 FROM inbox WHERE id IN (?,?)", ("direct-runtime:" + owner, "native-pipeline:" + owner))):
        return "inactive", None
    todo = s.todo(owner)
    if todo["status"] in TERMINAL:
        return "inactive", None
    if "launch" not in todo["authority"]:
        return "observe", None
    if engine(s.root) == "superagent":
        if profile["mode"] == "stopped" and "chief" in bindings and s.ready(todo):
            return "resume", None
        return "inactive", None
    if profile["binding"] and profile["mode"] != "stopped":
        from .bound_chief import supported
        wake=s.open_wake()
        if profile["mode"]=="auto" and supported(bindings.get("chief",{})) and wake and s.unclaimed_wake_exhausted(wake):
            return "resume", None
        if profile["health"] == "chief terminal ended":
            return "lost", None
        # Without its loop nothing is noticed and nobody is woken, whatever the last health says; a reboot ends both.
        return "resume" if profile["mode"] == "auto" and deployment.driver_gone(s.root) else "running", None
    if not s.ready(todo):
        return "waiting", None
    if profile["binding"]:
        return "resume", None
    if "chief" in bindings:
        return "start", None
    default = runtime_catalog.defaults(s.root.parent).get("chief")
    return ("start", default["ref"]) if default else ("configure", None)


def ensure_task_chief(s, *, require_binding=False):
    group.human_only(s)
    profile = s.profile()
    bindings = runtime_catalog.bindings(s.root)
    readiness, default_ref = workbench_start(s, handoff.meta(s.root), profile, bindings)
    if readiness == "observe":
        raise ApiError(403, "forbidden", "此 Task 未授权启动。")
    if readiness == "configure":
        raise ApiError(409, "conflict", "所属工作区未配置默认主控执行入口。")
    if readiness in ("inactive", "waiting"):
        raise ApiError(409, "conflict", "此 Task 当前无法启动 Hoopoe。")
    if require_binding and readiness is None:
        if s.row("SELECT 1 FROM inbox WHERE kind='worker.direct_runtime_selected' LIMIT 1"):
            raise ApiError(409, "conflict", "this Task uses a direct Runtime; do not start a terminal Chief")
        if not profile["binding"] and "chief" not in bindings:
            raise ApiError(409, "conflict", "select the Task's Chief Runtime before starting")
    if default_ref:
        # Older unbound Tasks can use a newly saved default at first start.
        runtime_catalog.pin(s.root, "chief", default_ref, enforce_expected=True)
        bindings=runtime_catalog.bindings(s.root)
    from .bound_chief import supported
    if readiness in ("start","resume") and supported(bindings.get("chief",{})):
        wake=s.open_wake()
        switch=wake["id"] if wake and profile["mode"]=="auto" and s.unclaimed_wake_exhausted(wake) else None
        if not profile["binding"] or profile["mode"]=="stopped" or switch:
            runtime_catalog.select(s.root,"chief")
            return deployment.start_superagent(s,HC(),switch_wake=switch)
    return handoff.ensure_chief(s, HC(), attempts=1, replace_ended=True)


def start_chief(catalog, name):
    with closing(Store(goal_root(catalog, name))) as s:
        return ensure_task_chief(s)


def exists(s, table, ident):
    if not s.row("SELECT 1 FROM " + table + " WHERE id=?", (ident,)):
        raise ApiError(404, "not_found", "unknown " + table.rstrip("s") + ": " + ident)


def served(s):
    p = s.profile()
    return {"profileId": p["id"], "generation": p["generation"], "servedAt": now(), "serviceVersion": __version__}


def goal_dto(s, t):
    """The Goal as the user judges it. Evidence is checked against what each workspace holds now."""
    gone = s.transferred_out(t["id"])
    live = t["goal_revision"] is not None and t["status"] not in TERMINAL
    rows = acceptance.current(s, t) if live else t["criterion_evidence"] if t["goal_revision"] is not None else []
    acceptable = live and acceptance.ready(s, t, rows)
    state = t["goal_state"]
    if state == "acceptance" and not acceptable and not t["decision"]:
        state = "running"  # proven, with Pipeline stages, a dependency or Rook still open
    return {"goalState": state, "evidenceSeen": acceptance.digest(rows) if acceptable else None,
            "goalDraft": goal_draft_dto(s, t["id"], t["goal_draft"]) if not gone else None,
            "criteria": [{**{k: c.get(k) for k in ("id", "text", "check", "result", "method", "candidate", "why")},
                          **({"workflow": c["workflow"], "ref": c["ref"]} if c.get("workflow") else {})} for c in rows]}


def goal_draft_dto(s, todo_id, d):
    """The whole of what the user would put in force: also the commands Core would run, the authority and who accepts."""
    return {"revision": d["revision"], "goal": d["goal"], "specRef": d["spec_ref"], "authority": d["authority"],
            "basis": d["basis"], "created": d["created"], "chiefAccepts": acceptance.grant(s, todo_id) is not None,
            "criteria": [{**{k: c.get(k) for k in ("id", "text", "check")},
                          **({"workflow": c["workflow"]} if c.get("workflow") else {})} for c in d["criteria"]]} if d else None


def todo_dto(s, t, workers, rook_configured):
    r, d, a, review = t["rook"], t["decision"], t["decision_answer"], t.get("latest_review")
    return {"id": t["id"], "project": t["project"], "goal": t["goal"], "acceptance": t["acceptance"],
            "priority": t["priority"], "status": t["status"], "mode": t["mode"], "revision": t["revision"],
            **goal_dto(s, t),
            "specRef": t["spec_ref"], "nextAction": t["next_action"], "topicId": t["topic_id"],
            "dependsOn": t["depends_on"],
            "unmetDependencies": t["unmet_dependencies"],
            "decision": {"id": t["decision_id"], "question": d, "basis": t["decision_basis"]} if d else None,
            "decisionAnswer": {k: a[k] for k in ("id", "question", "answer")} if a else None,
            "evidence": t["evidence"], "authority": t["authority"], "eligible": s.ready(t),
            "rook": {"task": r["task"], "revision": r["revision"], "status": r["status"], "specVersion": r["spec_version"],
                     "specConfirmed": r["spec_confirmed"], "observed": r["observed"], "error": r["error"],
                     "link": r["link"], "fresh": fresh(s, r)} if r else None,
            "localOnly": rook_configured and not r, "workers": workers.get(t["id"], []),
            "latestReview": review_dto(s, t, review),
            "contributions": contributions(s, t["id"]) if t["status"] == "completed" else [],
            "updated": t["updated"]}


def todos(s, ids):
    workers = {}
    for w in s.workers(active_only=False):
        workers.setdefault(w["todo_id"], []).append(w["worker_id"])
    configured = bool(s.row("SELECT 1 FROM rook_account WHERE slot=1"))
    result = []
    for i in ids:
        t = s.todo(i)
        t["latest_review"] = latest_review(s, t)
        result.append(todo_dto(s, t, workers, configured))
    return result


def member_dto(m, profile, modes):
    native = m["native_session"]
    if not native and m["binding"].get("pi_id"):
        native = "pi:id:" + m["binding"]["pi_id"]
    return {"memberId": m["member_id"], "handle": m["handle"], "address": m["address"], "role": m["role"],
            "todoId": m["todo_id"],
            "status": (m.get("observed") or {}).get("status") or ("controller" if m["role"] == "chief" else "unobserved"),
            "mode": modes[m["todo_id"]] if m["todo_id"] else profile["mode"],
            "worktree": m["worktree"], "nativeSession": native}


def members(s, keep):
    profile = s.profile()
    modes = {r["id"]: r["mode"] for r in s.rows("SELECT id,mode FROM todos")}
    return [member_dto(m, profile, modes) for m in group.members(s) if keep(m)]


def chat_receipt(s, r):
    """A user message or Ask answer carries the Chief's receipt for its own inbox event."""
    event = ("group:" + r["id"][6:] if r["id"].startswith("input:")
             else "answer:" + r["id"][14:] if r["id"].startswith("outbox:answer:") else None)
    if not event or r.get("feedback_receipt"):
        return r
    got = handoff.receipt(s, r["id"], event)
    return {**r, "state": got["state"], "reply_id": got.get("reply") or got.get("record")}


def message_dto(s, r):
    """A timeline row plus the reviewed Todos whose verdict event this Chief wake settled."""
    relation = r.get("relation") or ""
    wake = (r["id"][12:] if r["id"].startswith("outbox:wake:")
            else relation[11:] if relation.startswith("chief-wake:") else "")
    reviewed = [x["todo_id"] for x in s.rows(
        "SELECT DISTINCT todo_id FROM inbox WHERE wake_id=? AND id LIKE 'review:%' ORDER BY todo_id", (wake,))] if wake else []
    return {"id": r["id"], "kind": r["kind"], "speaker": r["speaker"], "displayName": r.get("display_name"),
            "target": r.get("target"), "todoId": r.get("todo"), "body": r["body"], "created": r["created"],
            "state": r.get("state"), "runtimeState": r.get("runtime_state"), "replyId": r.get("reply_id"),
            "threadId": r.get("thread_id"), "source": r.get("source"), "relation": r.get("relation"),
            "deliveryTodoIds": reviewed, **({"feedbackReceipt":r["feedback_receipt"]} if "feedback_receipt" in r else {})}


def dispatch_list(s, todo_id=None, queued=None):
    queued = queued or queued_sends(s)
    where = " AND todo_id=?" if todo_id else ""
    args = (todo_id,) if todo_id else ()
    sql = ("SELECT id,todo_id,kind,target,intent,state,receipt,worker_id,created,updated,sender "
           "FROM actions WHERE kind IN ('send','launch','rook')" + where + " ORDER BY created,id")
    out = []
    for a in s.rows(sql, args):
        intent = decode(a["intent"]) or {}
        if a["kind"] == "send" and "ciFeedback" in intent:
            continue
        receipt = decode(a["receipt"]) or {}
        mapped = {"prepared": "prepared", "confirmed": "succeeded", "unknown": "unknown",
                  "absent": "failed", "cancelled": "cancelled"}.get(a["state"], a["state"])
        if queued(a):
            mapped = "queued"
        out.append({"id": "dispatch:" + a["id"], "todoId": a["todo_id"], "kind": a["kind"],
                    "target": decode(a["target"]), "workerId": a["worker_id"],
                    "candidateSha": intent.get("candidateSha") or intent.get("candidate_sha"),
                    "runId": receipt.get("runId") or receipt.get("run_id"),
                    "receiptId": receipt.get("receiptId") or receipt.get("eventId") or a["id"],
                    "state": mapped, "created": a["created"], "updated": a["updated"]})
    return out


def query(q, allowed):
    params = parse_qs(q, keep_blank_values=True)
    if set(params) - allowed or any(len(v) != 1 for v in params.values()):
        raise ApiError(400, "invalid", "unsupported query parameter")
    return {k: v[0] for k, v in params.items()}


def explicit_epoch(meta, key):
    # Handoff facts are optional. A watch timer or a recent update is not a delivery timestamp.
    value = meta.get(key)
    return value if type(value) in (int, float) and 0 < value <= 253402300799 else None


def get_state(s, q):
    q = query(q, {"todo", "thread", "limit", "includePatrol"})
    try:
        limit = min(500, max(1, int(q.get("limit", "80"))))
    except ValueError:
        raise ApiError(400, "invalid", "limit must be an integer")
    patrol = q.get("includePatrol", "false")
    if patrol not in ("true", "false"):
        raise ApiError(400, "invalid", "includePatrol must be true or false")
    p = s.profile()
    m = handoff.meta(s.root)
    pipeline_owner = (m.get("pipeline") or {}).get("ownerTodoId")
    items = todos(s, [r["id"] for r in s.rows("SELECT id FROM todos ORDER BY priority DESC,updated DESC,id")])
    wake = s.open_wake()
    phases = phase_list(s)
    projected = projection(s)
    work = work_state(s, [s.todo(r["id"]) for r in s.rows("SELECT id FROM todos")], projected["asks"])
    bot = m.get("developmentBot")
    bindings = runtime_catalog.bindings(s.root)
    start_readiness, _ = workbench_start(s, m, p, bindings)
    queued = queued_sends(s)
    dispatches = dispatch_list(s, q.get("todo") or None, queued)
    return {"served": served(s),
            "profile": {"id": p["id"], "mode": p["mode"], "health": p["health"], "generation": p["generation"], "bindingPresent": bool(p["binding"]),
                        "observedAt": p["observed_at"], "frozen": bool(p["transfer_id"])},
            "members": members(s, lambda m: not m["ended"]), "todos": items,
            "dispatches": dispatches,
            "messages": [message_dto(s, chat_receipt(s, r)) for r in group.timeline(s, limit, q.get("todo") or None, q.get("thread") or None, patrol == "true", queued)],
            "messageLimit": limit, "patrolCount": group.patrol_count(s),
            "management": management(s, queued=queued),
            "unreadOutbox": s.row("SELECT COUNT(*) AS n FROM outbox WHERE seen=0")["n"],
            "thread": {**{k: m.get(k) for k in ("project", "title", "source")}, "goal": thread_goal(m),
                       "chiefStart": m.get("chiefStart"),
                       "createdAt": explicit_epoch(m, "created"),
                       "deliveryDueAt": explicit_epoch(m, "deliveryDueAt"),
                       "deliveredAt": explicit_epoch(m, "deliveredAt"),
                       "progress": progress(s), "artifacts": state_artifacts(s, m),
                       "dispatches": dispatches,
                       "phases": phases, "planState": "recorded" if phases else "none",
                       "pipeline": pipeline.project(s, m.get("pipeline")),
                       **({"developmentBot": {k:bot[k] for k in ("id","name","version")}} if bot else {}),
                       "feedbackCandidate": task_feedback.current_candidate(s,pipeline_owner) if pipeline_owner else None,
                       "supervision": followup.projection(s,pipeline_owner) if pipeline_owner else None,
                       "supervisionBacklog": s.wake_backlog(wake,pipeline_owner) if pipeline_owner else None,
                       "chiefSessionModel": group.chief_model(s, p),
                       "runtimeBindings": {role: {k: v[k] for k in ("ref", "kind", "source", "model", "effort") if k in v} for role, v in bindings.items()},
                       **({"workbenchStart": start_readiness} if start_readiness else {}),
                       "managementFacts": management_fact_list(s),
                       "workStatus": work["status"], "stalled": work["stalled"],
                       **projected},
            "wake": {"id": wake["id"], "state": wake["state"]} if wake else None,
            "rookConfigured": bool(s.row("SELECT 1 FROM rook_account WHERE slot=1"))}


def topic_dto(s, topic_id):
    t = s.topic(topic_id)
    return {**{k: t[k] for k in ("id", "goal", "brief", "cursor", "created", "updated", "todos")},
            "pendingEvents": s.row("SELECT COUNT(*) AS n FROM inbox WHERE topic_id=? AND settled=0", (topic_id,))["n"]}


MEMORY = "SELECT id,kind,scope,source,updated{} FROM memory WHERE active=1"


def get_memory(s, q):
    query(q, set())
    return s.rows(MEMORY.format("") + " ORDER BY updated DESC,id")


def get_memory_item(s, memory_id):
    r = s.row(MEMORY.format(",body") + " AND id=?", (memory_id,))
    if not r:
        raise ApiError(404, "not_found", "unknown memory: " + memory_id)
    return r


def get_todo(s, todo_id):
    exists(s, "todos", todo_id)
    d = inspect_todo(s, todo_id, include_learning=True)
    # The effective brief is inspectable without widening where note bodies are returned.
    learning = d["learning"]
    return {"todo": todos(s, [todo_id])[0], "topic": topic_dto(s, d["topic"]["id"]) if d["topic"] else None,
            "members": members(s, lambda m: m["todo_id"] == todo_id),
            "timers": [{"id": t["id"], "due": t["due"]} for t in d["timers"]], "memory": d["memory"],
            "decisionMemory": {"authority": learning["authority"], "notes": [
                {k: n[k] for k in ("id", "kind", "scope", "source", "updated", "truncated")}
                for n in learning["notes"]]},
            "worktrees": [{k: w[k] for k in ("path", "branch", "state")} for w in d["worktrees"]]}


MESSAGE_OPTIONS = dict.fromkeys(("profile","kind","action","candidate","evidence"), str)


def post_message(s, b):
    if not MESSAGE_ID.fullmatch(b["messageId"]):
        raise ApiError(400, "invalid", "messageId must be 32 lowercase hex characters")
    if b["recipient"] not in ("@chief","@task") or not b["body"].strip():
        raise ApiError(400, "invalid", "send a nonempty message to the Task or @chief")
    todo = task_feedback.owner(s)
    profile = b.get("profile")
    if profile is not None and profile != s.profile()["id"]:
        raise ApiError(409,"conflict","Profile identity changed")
    if todo:
        if b["recipient"] == "@task" and not profile:
            raise ApiError(400,"invalid","Task Feedback requires the Profile ID")
        try:
            return task_feedback.accept(s,todo,b["body"],b["messageId"],profile=profile,
                                        **{k:b[k] for k in ("kind","action","candidate","evidence") if k in b})
        except task_feedback.Invalid as exc:
            raise ApiError(400,"invalid",str(exc)) from exc
        except task_feedback.Forbidden as exc:
            raise ApiError(403,"forbidden",str(exc)) from exc
    if b["recipient"] == "@task" or set(b).intersection(MESSAGE_OPTIONS.keys()-{"profile"}):
        raise ApiError(409,"conflict","Task Feedback requires a bound Pipeline")
    r = group.say(s, None, b["recipient"], b["body"], b["messageId"])
    return {"messageId": r["message_id"], "state": r["state"], "target": r["target"]}


def post_decision(s, b):
    exists(s, "todos", b["todoId"])
    if not b["answer"].strip():
        raise ApiError(400, "invalid", "answer is required")
    s.answer(b["todoId"], b["expectedRevision"], b["decisionId"], b["answer"])
    return todos(s, [b["todoId"]])[0]


# What the user can do with a Task at any time: when it applies, and what it changes. Nothing is erased.
OPEN = lambda t: t["status"] not in TERMINAL
TODO_ACTS = {
    "authorize": (lambda t: OPEN(t) and "launch" not in t["authority"], {"authority": ["worktree", "launch", "send"], "mode": "auto"}),
    "pause": (lambda t: OPEN(t) and t["mode"] != "paused", {"mode": "paused"}),
    "resume": (lambda t: OPEN(t) and t["mode"] == "paused", {"mode": "auto"}),
    "cancel": (OPEN, {"status": "cancelled"}),
    "reopen": (lambda t: t["status"] == "cancelled", {"status": "pending"}),
}


def post_goal(s, b):
    """The user's own act on a Goal: `revision` is the draft they read, or for `accept` the Todo revision,
    with `seen`, the digest of the evidence they read."""
    exists(s, "todos", b["todoId"])
    group.human_only_in(s.root.parent)
    if s.transferred_out(b["todoId"]):
        raise ApiError(409, "conflict", "this Todo was transferred; act on it where it lives now")
    if b["action"] == "accept" and b["seen"]:
        s.accept_goal(b["todoId"], b["revision"], seen=b["seen"])
    elif b["action"] in ("confirm", "discard") and not b["seen"]:
        (s.confirm_goal if b["action"] == "confirm" else s.discard_goal)(b["todoId"], b["revision"])
    elif b["action"] in TODO_ACTS and not b["seen"]:
        t, (allowed, change) = s.todo(b["todoId"]), TODO_ACTS[b["action"]]
        if not allowed(t):
            raise ApiError(409, "conflict", "任务的状态变了，请刷新")
        s.change_todo(b["todoId"], b["revision"], **change)
    else:
        raise ApiError(400, "invalid", "confirm or discard a draft, or accept with the evidence you read")
    return todos(s, [b["todoId"]])[0]


def get_agent(s, member_id):
    """One Agent's management events: the same durable rows the Chat shows, scoped to its Todo."""
    v = projection(s)
    agent = next((a for a in v["agents"] if a["id"] == member_id), None)
    if not agent:
        raise ApiError(404, "not_found", "unknown Agent: " + member_id)
    events = [message_dto(s, chat_receipt(s, r)) for r in group.timeline(s, 200, agent["todoId"], None, False)] if agent["todoId"] else []
    joined = s.row("SELECT joined_at FROM workers WHERE worker_id=?", (member_id,))
    if joined and joined["joined_at"]:
        events.insert(0, {"id": "joined:" + member_id, "kind": "management_record", "speaker": "Chief", "displayName": None,
                          "target": None, "todoId": agent["todoId"], "body": "Agent 绑定到 " + agent["todoId"],
                          "created": joined["joined_at"], "state": None, "runtimeState": None, "replyId": None,
                          "threadId": None, "source": "binding"})
    return {"agent": agent, "events": events}


def thread_artifact(s, index):
    """A thread-only citation is read from the merged thread.json cache by position."""
    items = handoff.merge_artifacts(handoff.meta(s.root).get("artifacts", []))
    if index < 0 or index >= len(items):
        raise ApiError(404, "not_found", "unknown artifact")
    a = items[index]
    if "url" in a:
        return {**a, "current": None, "content": None}
    p = Path(a["path"])
    current = p.is_file() and handoff.sha(p) == a["sha256"]
    content = None
    if current and a["size"] <= 512 * 1024:
        try:
            content = p.read_text()
        except UnicodeDecodeError:
            pass
    return {**a, "current": current, "content": content}


def get_artifact(s, ref, q=""):
    """Resolve a stable id, a thread-only ref, or a legacy index alias; never guess from a stable id."""
    params = query(q, {"version"})
    if ref.startswith("thread:") and ref[7:].isdigit():
        return thread_artifact(s, int(ref[7:]))
    dto = s.artifact(ref, params.get("version"))
    if not dto:
        # Old tabs used a bare array index into thread.json. Keep that spelling,
        # but a stable id or index:<n> that does not resolve is a real 404.
        if not ref.isdigit():
            raise ApiError(404, "not_found", "unknown artifact")
        return thread_artifact(s, int(ref))
    if "url" in dto:
        return {**dto, "current": None, "content": None}
    p = Path(dto["path"])
    current = p.is_file() and handoff.sha(p) == dto["sha256"]
    content = None
    if current and dto["size"] <= 512 * 1024:
        try:
            content = p.read_text()
        except UnicodeDecodeError:
            pass
    return {**dto, "current": current, "content": content}


GET = {"state": get_state, "memory": get_memory}
GET_ITEM = {"memory": get_memory_item, "todos": get_todo, "agents": get_agent, "artifacts": get_artifact}


def _checked_native(h, address, binding):
    """Read only while this binding still names the terminal; no input, no client address."""
    try:
        t = h.read(address)
        if t.get("state") == "finished":
            raise ApiError(409, "ended", "Agent terminal has ended")
        if not same_identity(binding, h.identify(address, t)):
            raise ApiError(409, "identity_changed", "terminal identity changed; rebind before observing")
    except ApiError:
        raise
    except Conflict:
        raise ApiError(409, "identity_changed", "terminal identity changed; rebind before observing")
    except HCError as e:
        if e.kind == "not_found":
            raise ApiError(404, "not_found", "Agent terminal is not available")
        raise ApiError(503, "unavailable", "native terminal unavailable")


def native_snapshot(s, member_id):
    """Read one bound Agent's screen. This surface never accepts input or a client address."""
    w = s.row("SELECT * FROM workers WHERE worker_id=?", (member_id,))
    if not w:
        raise ApiError(404, "not_found", "unknown Agent")
    binding = decode(w["binding"]) if w["binding"] else None
    if w["route_state"] == "detached" or not binding or not binding.get("address"):
        raise ApiError(409, "unavailable", "Agent has no bound native terminal")
    address = binding["address"]
    h = HC()
    _checked_native(h, address, binding)
    try:
        snap = h.screen(address)
    except Conflict:
        raise ApiError(409, "identity_changed", "terminal identity changed; rebind before observing")
    except HCError as e:
        if e.kind == "not_found":
            raise ApiError(404, "not_found", "Agent terminal is not available")
        raise ApiError(503, "unavailable", "native terminal unavailable")
    # Re-confirm after the read: a rebind, detach or identity change while the
    # screen was captured means the text belongs to a terminal this member no longer owns.
    # The GET route pins a read snapshot; end it so this check sees a concurrent change.
    if s.db.in_transaction:
        s.db.execute("COMMIT")
        s.db.execute("BEGIN")
    w = s.row("SELECT * FROM workers WHERE worker_id=?", (member_id,))
    current = decode(w["binding"]) if w and w["binding"] else None
    if not w or not current or not current.get("address"):
        raise ApiError(404, "not_found", "unknown Agent")
    if w["route_state"] == "detached":
        raise ApiError(409, "unavailable", "Agent has no bound native terminal")
    if (current.get("address") != address or current.get("route_epoch") != binding.get("route_epoch")
            or not same_identity(binding, current)):
        raise ApiError(409, "identity_changed", "terminal identity changed; rebind before observing")
    _checked_native(h, address, current)
    return {"memberId": member_id, "address": address, "observedAt": now(),
            "nativeStatus": (decode(w["observed"]) or {}).get("status") or "unobserved",
            "routeState": w["route_state"], **snap}


def management(s, limit=120, queued=None):
    """Structured management actions. Anything without a known ledger kind stays in raw evidence."""
    queued = queued or queued_sends(s)
    kinds = {"send": "dispatch", "launch": "launch", "merge": "merge", "retire": "retire"}
    items = []
    for a in s.rows("SELECT * FROM actions ORDER BY COALESCE(created,updated) DESC,id DESC LIMIT ?", (limit,)):
        kind = kinds.get(a["kind"])
        if not kind:
            continue
        intent, receipt = decode(a["intent"]) or {}, decode(a["receipt"])
        if a["kind"] == "send" and "ciFeedback" in intent:
            kind = "ci_feedback"
        items.append({"id": "action:" + a["id"], "kind": kind, "todoId": a["todo_id"],
                      "workerId": a["worker_id"], "actor": "Human" if a["sender"] == "human" else "Chief",
                      "target": reviewer_handle(s, a["worker_id"]) if a["worker_id"] else a["todo_id"],
                      "body": (intent.get("message") or "")[:400], "state": "queued" if queued(a) else a["state"],
                      "effect": (receipt.get("state") if isinstance(receipt, dict) else receipt) or "",
                      "created": a["created"] or a["updated"]})
    for r in s.rows("SELECT * FROM delivery_reviews ORDER BY updated DESC,id DESC LIMIT ?", (limit,)):
        items.append({"id": "review:" + r["id"], "kind": "review", "todoId": r["todo_id"],
                      "workerId": r["reviewer"], "actor": "Reviewer",
                      "target": reviewer_handle(s, r["reviewer"]),
                      "body": (r["reason"] or "")[:400], "state": r["state"],
                      "effect": r["head_sha"][:12], "created": r["updated"]})
    for o in s.rows("SELECT * FROM outbox WHERE kind LIKE 'decision%' ORDER BY created DESC,id DESC LIMIT ?", (limit,)):
        items.append({"id": o["id"], "kind": "decision", "todoId": o["todo_id"], "workerId": None,
                      "actor": "Human" if o["kind"] == "decision.answered" else "Chief",
                      "target": o["todo_id"], "decisionId": o["id"].split(":", 1)[1] if ":" in o["id"] else None,
                      "body": o["body"][:400], "state": o["kind"], "effect": "",
                      "created": o["created"]})
    for w in s.rows("SELECT worker_id,todo_id,joined_at FROM workers WHERE joined_at IS NOT NULL ORDER BY joined_at DESC LIMIT ?", (limit,)):
        items.append({"id": "binding:" + str(w["worker_id"]), "kind": "binding", "todoId": w["todo_id"],
                      "workerId": w["worker_id"], "actor": "Chief", "target": w["todo_id"],
                      "body": "Agent 绑定", "state": "bound", "effect": "", "created": w["joined_at"]})
    return sorted(items, key=lambda r: (r["created"] or 0, r["id"]), reverse=True)[:limit]
def post_artifact(s, b):
    """Attach an existing local file or link; SQLite pins first, thread.json is the cache."""
    try:
        a = handoff.artifacts([{k: v for k, v in b.items() if v}])[0]
    except Conflict as e:
        raise ApiError(400, "invalid", str(e))
    try:
        dto = s.pin_artifact(None, path=a.get("path"), url=a.get("url"), version=a.get("version"),
                             title=a["title"], created_by="user", pinned_by="user",
                             source_kind="user_attach", source_id="web")
        cache = s.sync_artifact_cache()
        return {**dto, "cache": cache}
    except Conflict as e:
        if "artifact requires a Todo owner" not in str(e) and "artifact owner is ambiguous" not in str(e):
            raise ApiError(400, "invalid", str(e))
        cache = handoff.cite_artifacts(s.root, [a], "web", store=s)
        return {**a, "cache": cache}


POST = {"messages": ({"recipient": str, "body": str, "messageId": str}, post_message),
        "artifacts": ({"path": str, "url": str, "title": str}, post_artifact),
        "decisions": ({"todoId": str, "decisionId": str, "expectedRevision": int, "answer": str}, post_decision),
        "goal": ({"todoId": str, "action": str, "revision": int, "seen": str}, post_goal)}


def herdr_read(*args):
    """Global Herdr observation, not a Chief membership or dispatch operation."""
    try:
        return HC().herdr_read(*args)
    except HCError as e:
        raise ApiError(409 if e.kind in ("changed", "ambiguous", "not_agent") else 503,
                       e.kind or "unavailable", str(e)) from e


class Handler(BaseHTTPRequestHandler):
    server_version = "HoopoeCore"
    sys_version = ""

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def dispatch(self, method):
        self.renewed = {}
        try:
            self.route(method)
        except ApiError as e:
            self.reply(e.status, {"error": {"code": e.code, "message": str(e)}})
        except Conflict as e:
            self.reply(409, {"error": {"code": "conflict", "message": str(e)}})
        except sqlite3.OperationalError as e:
            self.reply(503, {"error": {"code": "unavailable", "message": "Hoopoe task unavailable: " + str(e)}})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            self.log_error("unexpected %s", type(e).__name__)
            self.reply(500, {"error": {"code": "unknown", "message": "result unknown; read back before acting again"}})

    def route(self, method):
        host = self.headers.get("Host", "")
        secure = self.server.public_origin and host.lower() == urlsplit(self.server.public_origin).netloc.lower()
        if not HOST.fullmatch(host) and not secure:
            raise ApiError(403, "forbidden", "Host not allowed")
        url = urlsplit(self.path)
        if not url.path.startswith(PREFIX):
            if method != "GET":
                raise ApiError(404, "not_found", "no such route")
            return self.static(url.path)
        origin = self.server.public_origin if secure else "http://" + host
        if method == "POST" and self.headers.get("Origin") != origin:
            raise ApiError(403, "forbidden", "cross-origin request refused")
        parts = [unquote(p) for p in url.path[len(PREFIX):].split("/")]
        if method == "POST" and parts == ["session"] and not url.query:
            return self.session(self.body({"capability": str}))
        if method == "POST" and parts in (["session", "local"], ["session", "open"]) and not url.query:
            if secure or host.lower() not in (f"localhost:{self.server.server_port}", f"127.0.0.1:{self.server.server_port}"):
                raise ApiError(403, "forbidden", "请从本机网页请求登录。")
            if parts[1] == "open":
                self.body({})
                return self.open_browser()
            return self.local_session(self.body({"code": str})["code"])
        if not self.authenticated():
            raise ApiError(401, "unauthenticated", "此浏览器尚未登录。")
        if parts[:1] == ["machines"]:
            from . import core_bridge
            return core_bridge.route(self, method, parts, url.query)
        if parts[:1] == ["apps"]:
            if url.query:
                raise ApiError(404, "not_found", "no such route")
            try:
                answer = self.server.apps.call(method, "/".join(parts[1:]), self.json_object(apps.MAX) if method == "POST" else None)
            except apps.Unavailable as e:
                raise ApiError(503, "unavailable", str(e))
            if not answer:
                raise ApiError(404, "not_found", "no such route")
            status, value = answer
            if status != 200:
                raise ApiError(status, {400: "invalid", 404: "not_found", 409: "conflict", 503: "unavailable"}.get(status, "unknown"), value["error"])
            return self.reply(200, value)
        if parts[:1] == ["push"]:
            if url.query:
                raise ApiError(404, "not_found", "no such route")
            service = self.server.push
            if parts == ["push", "status"] and method == "GET":
                if not service.enabled:
                    return self.reply(200, {"enabled": False, "reason": "Hoopoe Push helper is not installed or enabled"})
                try:
                    return self.reply(200, service.call("status"))
                except push_bridge.PushUnavailable:
                    raise ApiError(503, "unavailable", "push state unavailable")
            if not service.enabled:
                raise ApiError(503, "unavailable", "push is not enabled on the host")
            try:
                if parts == ["push", "subscribe"] and method == "POST":
                    b = self.body({"subscription": dict})
                    return self.reply(200, service.subscribe(b["subscription"]))
                if parts in (["push", "unsubscribe"], ["push", "test"]) and method == "POST":
                    b = self.body({"endpoint": str})
                    return self.reply(200, service.call(parts[1], b))
            except push_bridge.PushUnavailable:
                raise ApiError(503, "unavailable", "push operation unavailable or invalid")
            raise ApiError(404, "not_found", "no such route")
        # This is a global, authenticated read-only surface. Do not open a Goal
        # store or create membership for Agents that Hoopoe does not manage.
        if parts[0] == "herdr":
            if method != "GET":
                raise ApiError(404, "not_found", "no such route")
            if parts == ["herdr", "agents"] and not url.query:
                return self.reply(200, herdr_read("list"))
            if len(parts) in (3, 4) and parts[1] == "agents" and re.fullmatch(r"(?:[A-Za-z0-9][A-Za-z0-9_.-]*/)?t[0-9a-z]+", parts[2]):
                address = parts[2]
                if len(parts) == 3 and not url.query:
                    return self.reply(200, herdr_read("inspect", address, "--limit", "80"))
                if len(parts) == 4:
                    operation = parts[3]
                    if operation == "queue" and not url.query:
                        queue = herdr_read("queue", address)
                        return self.reply(200, {**queue, "binding": None, "request_id": None, "pullable": False})
                    if operation in ("glance", "status", "commands") and not url.query:
                        return self.reply(200, herdr_read(operation, address))
                    if operation == "picture":
                        try:
                            params = parse_qs(url.query, keep_blank_values=True, max_num_fields=3)
                        except ValueError:
                            raise ApiError(400, "invalid", "invalid picture reference")
                        if set(params) != {"session", "event_id", "sha256"} or any(len(v) != 1 for v in params.values()):
                            raise ApiError(400, "invalid", "invalid picture reference")
                        ref = {key: values[0] for key, values in params.items()}
                        if not ref["session"] or len(ref["session"]) > 256 or not ref["event_id"] or len(ref["event_id"]) > 512 or not re.fullmatch(r"[0-9a-f]{64}", ref["sha256"]):
                            raise ApiError(400, "invalid", "invalid picture reference")
                        return self.reply(200, herdr_read("picture", address, "--ref=" + json.dumps(ref, separators=(",", ":"))))
                    if operation in ("history", "search", "resources"):
                        try:
                            params = parse_qs(url.query, keep_blank_values=True, max_num_fields=4)
                        except ValueError:
                            raise ApiError(400, "invalid", "invalid history query")
                        allowed = {"direction", "cursor", "limit"} | ({"query"} if operation == "search" else set())
                        if set(params) - allowed or any(len(v) != 1 for v in params.values()):
                            raise ApiError(400, "invalid", "invalid history query")
                        direction = params.get("direction", ["older"])[0]
                        limit = params.get("limit", ["200" if operation == "search" else "80"])[0]
                        if direction not in ("older", "newer") or not re.fullmatch(r"[0-9]{1,3}", limit) or not 1 <= int(limit) <= 200:
                            raise ApiError(400, "invalid", "invalid history page")
                        args = [operation, address, "--direction=" + direction, "--limit=" + limit]
                        if "cursor" in params:
                            cursor = params["cursor"][0]
                            if len(cursor.encode()) > 4096:
                                raise ApiError(400, "invalid", "cursor too large")
                            args.append("--cursor=" + cursor)
                        if operation == "search":
                            query = params.get("query", [""])[0]
                            if not query.strip() or len(query) > 512:
                                raise ApiError(400, "invalid", "search query required")
                            args.append("--query=" + query)
                        return self.reply(200, herdr_read(*args))
            raise ApiError(404, "not_found", "no such route")
        if parts == ["goals"] and not url.query:
            if method == "GET":
                return self.reply(200, list_threads(self.server.catalog))
            return self.reply(201, create_thread(self.server.catalog, self.body({"project": str, "title": str})))
        if method == "POST" and len(parts) == 3 and parts[0] == "goals" and parts[2] == "chief" and not url.query:
            self.body({})
            return self.reply(200, start_chief(self.server.catalog, parts[1]))
        if len(parts) < 3 or parts[0] != "goals":
            raise ApiError(404, "not_found", "no such route")
        _, name, resource, *item = parts
        root = goal_root(self.server.catalog, name)
        if not (root / "chief.db").is_file():
            raise ApiError(404, "not_found", "unknown Goal")
        if method == "GET" and resource == "agents" and len(item) == 2 and item[1] == "native":
            if url.query:
                raise ApiError(400, "invalid", "native snapshot takes no query")
            with closing(open_store(root)) as s:
                s.db.execute("BEGIN")
                value = native_snapshot(s, item[0])
            return self.reply(200, value)
        if method == "GET":
            handler = GET.get(resource) if not item else GET_ITEM.get(resource) if len(item) == 1 and item[0] else None
            if not handler:
                raise ApiError(404, "not_found", "no such route")
            with closing(open_store(root)) as s:
                s.db.execute("BEGIN")
                if resource == "artifacts" and item:
                    value = handler(s, item[0], url.query)
                else:
                    value = handler(s, item[0] if item else url.query)
            return self.reply(200, value)
        if item or resource not in POST or url.query:
            raise ApiError(404, "not_found", "no such route")
        fields, handler = POST[resource]
        body = self.body(fields, optional=MESSAGE_OPTIONS if resource == "messages" else None)
        with closing(open_store(root, write=True)) as s:
            group.human_only(s)
            value = handler(s, body)
        self.reply(200, value)

    def body(self, fields, *, optional=None, longest=MAX_TEXT):
        b = self.json_object(max(MAX_BODY, 3 * longest))
        allowed = {**fields, **(optional or {})}
        if not set(fields) <= set(b) <= set(allowed):
            raise ApiError(400, "invalid", "body must have exactly: " + ", ".join(fields))
        for k, kind in allowed.items():
            if k not in b:
                continue
            # bool is an int subclass; a revision must be a real integer.
            if not isinstance(b[k], kind) or isinstance(b[k], bool) or (kind is str and len(b[k]) > longest):
                raise ApiError(400, "invalid", "invalid " + k)
        return b

    def json_object(self, limit):
        if self.headers.get_content_type() != "application/json":
            raise ApiError(400, "invalid", "Content-Type must be application/json")
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise ApiError(400, "invalid", "Content-Length required")
        if not 0 < size <= limit:
            raise ApiError(400, "invalid", "request body too large or empty")
        try:
            b = json.loads(self.rfile.read(size))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "invalid", "body is not JSON")
        if not isinstance(b, dict):
            raise ApiError(400, "invalid", "body must be a JSON object")
        return b

    def cookie_name(self):
        return "chief_time_%d" % self.server.server_address[1]

    def authenticated(self):
        c = SimpleCookie()
        try:
            c.load(self.headers.get("Cookie", ""))
        except CookieError:
            return False
        m = c.get(self.cookie_name())
        if not m:
            return False
        key = self.server.session_key
        if not key:
            return m.value in self.server.sessions
        if not web_session.valid(key, self.session_audience(), m.value):
            return False
        if web_session.due(m.value):
            self.renewed = self.set_cookie(web_session.issue(key, self.session_audience()))
        return True

    def session_audience(self):
        host = self.headers.get("Host", "").lower()
        origin = self.server.public_origin
        return origin if origin and host == urlsplit(origin).netloc.lower() else "http://" + host

    def open_browser(self):
        # Only the owner's default browser receives the same link as hoopoe-core open.
        import webbrowser
        with self.server.open_lock:
            if time.monotonic() >= self.server.open_after:
                if sys.platform != "darwin" and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
                    raise ApiError(503, "unavailable", "本机 Core 没有连接图形桌面。")
                link = f"http://127.0.0.1:{self.server.server_port}/#cap={self.server.capability}"
                if not webbrowser.open(link):
                    raise ApiError(503, "unavailable", "本机 Core 无法打开默认浏览器。")
                self.server.open_after = time.monotonic() + 10
        self.reply(202, {"opened": True})

    def local_session(self, code):
        if not re.fullmatch("[0-9]{6}", code):
            raise ApiError(400, "invalid", "确认码格式不正确。")
        if not self.server.login_lock.acquire(blocking=False):
            raise ApiError(409, "conflict", "本机正在确认另一个登录请求。")
        try:
            if time.monotonic() < self.server.login_after:
                raise ApiError(409, "conflict", "请稍后再请求登录。")
            self.server.login_after = time.monotonic() + 10
            entered = web_session.desktop_code()
            if entered is None:
                raise ApiError(503, "unavailable", "本机无法显示确认窗口。")
            if not secrets.compare_digest(entered.encode(), code.encode()):
                raise ApiError(403, "forbidden", "本机未确认登录。请重新请求并核对确认码。")
            self.issue_session()
        finally:
            self.server.login_lock.release()

    def session(self, b):
        if not secrets.compare_digest(b["capability"].encode(), self.server.capability.encode()):
            raise ApiError(401, "unauthenticated", "登录链接已失效。请重新请求登录。")
        self.issue_session()

    def issue_session(self):
        key = self.server.session_key
        sid = web_session.issue(key, self.session_audience()) if key else secrets.token_urlsafe(32)
        if not key:
            self.server.sessions.add(sid)
        self.reply(200, {"authenticated": True}, self.set_cookie(sid))

    def set_cookie(self, sid):
        secure = self.server.public_origin and self.session_audience() == self.server.public_origin
        # Without an age the browser forgets the sign-in when it quits.
        age = "; Max-Age=%d" % web_session.TTL if self.server.session_key else ""
        return {"Set-Cookie": "%s=%s; HttpOnly; SameSite=Strict; Path=/api/chief/v1/%s%s" %
                (self.cookie_name(), sid, age, "; Secure" if secure else "")}

    def static(self, path):
        parts = [p for p in unquote(path).split("/") if p]
        if any(p.startswith(".") for p in parts):
            raise ApiError(404, "not_found", "no such file")
        assets = parts[:1] == ["assets"]
        file = DIST.joinpath(*parts)
        if not file.is_file():
            if assets:
                raise ApiError(404, "not_found", "no such file")
            file = DIST / "index.html"
        ctype = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype == "application/javascript":
            ctype += "; charset=utf-8"
        # These public PWA assets have stable names rather than hashed bundle
        # names. The worker must be allowed to serve the app root and update.
        pwa = parts in (["assets", "hoopoe-sw.js"], ["assets", "hoopoe.webmanifest"], ["assets", "hoopoe-pwa.svg"])
        headers = {"Cache-Control": "public, max-age=31536000, immutable" if assets and not pwa else "no-store"}
        if parts == ["assets", "hoopoe-sw.js"]:
            headers["Service-Worker-Allowed"] = "/"
            ctype = "application/javascript; charset=utf-8"
        self.send_raw(200, file.read_bytes(), ctype, headers)

    def reply(self, status, value, headers=None):
        self.send_raw(status, json.dumps(value, ensure_ascii=False).encode(), "application/json; charset=utf-8",
                      {"Cache-Control": "no-store", **(headers or {})})

    def send_raw(self, status, data, ctype, headers):
        self.send_response(status)
        for k, v in {"Content-Type": ctype, "Content-Length": str(len(data)), **SECURITY, **self.renewed, **headers}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)


def check_assets():
    if not (DIST / "index.html").is_file():
        raise StartupError("Web assets are not built into this install (%s missing); build hoopoe/web or install a release wheel" % (DIST / "index.html"))
    manifest = DIST / ".vite" / "manifest.json"
    if not manifest.is_file():
        raise StartupError("Web asset manifest missing (%s); rebuild the Web assets" % manifest)
    for entry in json.loads(manifest.read_text()).values():
        for name in [entry.get("file")] + entry.get("css", []) + entry.get("assets", []):
            if name and not (DIST / name).is_file():
                raise StartupError("Web asset %s listed in the manifest is missing; rebuild the Web assets" % name)


class Server(ThreadingHTTPServer):
    def server_bind(self):
        # HTTPServer looks up the host name of 127.0.0.1 here, which can hang for half a minute on macOS.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def server_close(self):
        super().server_close()
        if getattr(self, "apps", None):
            self.drivers.close()
            self.apps.close()


def make_server(catalog, host="127.0.0.1", port=8765):
    """Serve the Goal catalog independently of every Chief and Driver."""
    if host != "127.0.0.1":
        raise StartupError("serve requires 127.0.0.1; use an authorized loopback tunnel for remote access")
    if not 0 <= port <= 65535:
        raise StartupError("port must be between 0 and 65535")
    if group.agent_shell():
        raise StartupError("start Web from a user shell, not from an hc terminal or a native Worker")
    catalog = Path(catalog).expanduser().resolve()
    check_assets()
    try:
        server = Server((host, port), Handler)
    except OSError as e:
        raise StartupError("cannot listen on %s:%d: %s" % (host, port, e.strerror or e))
    server.catalog, server.capability, server.sessions = catalog, secrets.token_urlsafe(32), set()
    server.login_lock, server.login_after = threading.Lock(), 0
    server.open_lock, server.open_after = threading.Lock(), 0
    server.session_key = None
    server.apps, server.drivers = apps.Apps(catalog), drivers.Drivers(catalog)
    try:
        server.public_origin = push_bridge.public_origin(os.environ.get("CHIEF_WEB_ORIGIN", ""))
        server.push = push_bridge.PushBridge(catalog, lambda: push_snapshot(catalog))
        server.bot_tasks = bot_tasks.BotTasks(catalog, server.apps)
    except (ValueError, push_bridge.PushUnavailable) as e:
        server.server_close()
        raise StartupError(str(e)) from e
    return server


def publish_start_link(path, link):
    target = Path(path).expanduser().absolute()
    parent = target.parent
    parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    st = parent.stat()
    if parent.is_symlink() or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError("bootstrap file requires an owner-only directory")
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=parent, delete=False) as out:
            tmp = Path(out.name)
            out.write(link + "\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, target)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def serve(catalog, host, port, *, start_file=None):
    from .native_pipeline import Runner
    from .service import recorded
    native_runner = None
    try:
        server = make_server(catalog, host, port)
    except StartupError as e:
        print("hoopoe-core serve: %s" % e, file=sys.stderr)
        return 2
    # Handoff and thread-status build Thread links from this entry unless CHIEF_TIME_WEB_URL says otherwise.
    origin = server.public_origin or "http://127.0.0.1:%d" % server.server_address[1]
    link = "%s/#cap=%s" % (origin, server.capability)
    previous_term = None
    if threading.current_thread() is threading.main_thread():
        previous_term = signal.signal(signal.SIGTERM,signal.default_int_handler)
    try:
        if start_file is None:
            print(link, flush=True)
        else:
            try:
                server.session_key = web_session.load_key(start_file)
                publish_start_link(start_file, link)
            except (OSError, ValueError) as e:
                print("hoopoe-core: bootstrap file not written: %s" % e, file=sys.stderr)
                return 2
            print("Hoopoe Core ready on %s" % origin, flush=True)
        handoff.record_web_url(server.catalog, origin)
        server.apps.resume()
        server.drivers.start()
        server.push.start()
        server.bot_tasks.start()
        native_runner = Runner(server.catalog)
        native_runner.start()
        with recorded(server.catalog, "http://127.0.0.1:%d" % server.server_address[1]):
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if native_runner:
            native_runner.stop()
        server.push.stop()
        server.bot_tasks.stop()
        server.server_close()
        if previous_term is not None:
            signal.signal(signal.SIGTERM,previous_term)
    return 0
