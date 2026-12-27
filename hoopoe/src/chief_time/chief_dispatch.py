"""The Chief's own `hoopoe.dispatch`: what a turn for the Todo's native Worker pins, whether it may go out, and what it sends.

A dispatch that carries a `plan` belongs to native_pipeline.
"""
from contextlib import ExitStack
import hashlib
from pathlib import Path
import shlex
import subprocess

from . import (core_peer, development_bot, execution_choices, handoff, lifecycle, native_execution, native_pipeline, pipeline, rook,
               runtime_catalog, superagent_effects)
from .store import Conflict, decode

DEFERRED = {"status": "deferred"}
LANE = ("worker.direct_runtime_selected", "worker.direct_runtime_observation")


def host(socket):
    return lambda body: native_execution.local_request(socket, body)


def _task(s, todo):
    return s.profile()["id"] + ":" + todo


def _state(request, task):
    """The host's record of this lane, or None before its first dispatch."""
    try:
        return request({"op": "state", "task": task})
    except Conflict as exc:
        if str(exc) != "native_task_not_registered":
            raise
    return None


def _answered(s, todo):
    row = s.row("SELECT id FROM decisions WHERE todo_id=? AND state='answered' ORDER BY updated DESC,id DESC LIMIT 1", (todo,))
    return row["id"] if row else ""


def _message(s, todo):
    row = s.row("SELECT id FROM inbox WHERE todo_id=? AND kind IN ('task.feedback','human.message','human.takeover')"
                " ORDER BY created DESC,id DESC LIMIT 1", (todo,))
    return row["id"] if row else ""


def run_by(s, todo):
    """Who dispatches native Workers for this Todo: `core` for a native or Rook Pipeline, otherwise `chief`."""
    bound = handoff.meta(s.root).get("pipeline") or {}
    planned = s.row("SELECT 1 FROM inbox WHERE id=?", ("native-pipeline:" + todo,))
    return "core" if planned or (bound.get("id") == pipeline.ROOK and bound.get("ownerTodoId") in (None, todo)) else "chief"


def _occupied(snap):
    if snap["pending"]:
        return "会话里有在途回合"
    if snap["queue"]:
        return "用户排队的消息还没处理"
    if snap["selection"]:
        return "用户换 Runtime 或模型的操作还没生效"
    return None


def basis(s, todo, operation, goal_revision, *, review=False):
    """What the Chief's dispatch pins when it is decided, or why it cannot be dispatched. Creates nothing."""
    task, answered = _task(s, todo), _answered(s, todo)
    t = s.todo(todo)
    revision = t["work_revision"]
    facts = {"work_revision": revision, "answered": answered, "message": _message(s, todo), "turn": None}
    if t["goal_revision"] != goal_revision:
        return {"refused": "Chief 读取任务后 Goal 已变更", "facts": facts}
    try:
        socket = native_execution.configured_socket()
        if not socket:
            raise Conflict("这台机器没有 native host")
        request = host(socket)
        try:
            # A host that predates `instance` names the operation as unknown only when a task comes with it.
            instance = request({"op": "instance", "task": task})
        except Conflict as exc:
            raise Conflict("native host 需要升级" if str(exc) == "native_unknown_operation" else "连不上 native host: " + str(exc)) from exc
        snap = _state(request, task)
        if snap and snap["turns"]:
            facts["turn"] = [snap["turns"][-1][k] for k in ("id", "state")]
        workers = s.rows("SELECT route_state FROM workers WHERE todo_id=?", (todo,))
        if workers:
            raise Conflict("先绑定或解绑导入的 Worker" if any(w["route_state"] == "detached" for w in workers)
                           else "这个 Task 绑定了 HC Worker，用 send")
        if run_by(s, todo) == "core":
            raise Conflict("这个 Task 的 Worker 由 Core 的 Pipeline 派发")
        if snap and _occupied(snap):
            raise Conflict(_occupied(snap))
        lane = {k: snap["task"][k] for k in ("epoch", "runtime", "model", "permissionMode")} if snap else _new_lane(s)
        if snap and snap["task"].get("effort"):
            lane["effort"] = snap["task"]["effort"]
        worktree = _worktree(s, todo)
    except (Conflict, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return {"refused": str(exc), "facts": facts}
    turn = "chief-" + hashlib.sha256((task + "\0" + operation).encode()).hexdigest()[:32]
    pinned = {"socket": socket, "task": task, "turn": turn, "work_revision": revision, "answered": answered,
            "facts": facts, "instance": instance, **lane, "worktree": worktree}
    if review:
        from . import chief_review
        try:
            return chief_review.prepare(s, t, pinned)
        except (Conflict, OSError, subprocess.TimeoutExpired) as exc:
            return {"refused": str(exc), "facts": facts}
    return pinned


def _new_lane(s):
    pick = runtime_catalog.bindings(s.root).get("development") or runtime_catalog.defaults(s.root.parent).get("development")
    if not pick:
        raise Conflict("没有配置开发用的 Runtime")
    runtime = execution_choices.NATIVE.get(pick["kind"])
    if not runtime:
        raise Conflict("native host 只能运行 Claude Code 和 Codex，选中的开发 Runtime 是 " + pick["ref"])
    if pick["machine"] != core_peer.identity(s.root.parent):
        raise Conflict("选中的开发 Runtime 在别的机器上: " + pick["ref"])
    # Nobody attends the first turn. Codex takes its own configuration instead, and its approvals reach the user.
    return {"epoch": 1, "runtime": runtime, "model": pick.get("model"),
            **({"effort": pick["effort"]} if pick.get("effort") else {}), "permissionMode": "auto" if runtime == "claude" else None}


def _worktree(s, todo):
    """The path of the Todo's managed worktree, or `{repo, name}` of the one to create."""
    owned = s.rows("SELECT path FROM worktrees WHERE todo_id=? AND state='owned'", (todo,))
    if len(owned) > 1:
        raise Conflict("这个 Task 有多个受管 worktree")
    name = todo + "-" + s.profile()["id"][:8]
    if not lifecycle.NAME.fullmatch(name):
        name = hashlib.sha256(todo.encode()).hexdigest()[:16] + "-" + s.profile()["id"][:8]
    path = owned[0]["path"] if owned else str(s.root/"worktrees"/name)
    lane = s.row("SELECT payload FROM inbox WHERE id=?", ("direct-runtime:" + todo,))
    if lane and decode(lane["payload"])["worktree"] != path:
        raise Conflict("会话绑定的目录不是这个 Task 的受管 worktree: " + decode(lane["payload"])["worktree"])
    if owned:
        return path
    repo = (handoff.meta(s.root).get("channel") or {}).get("repo")
    if not repo:
        raise Conflict("这个 Task 没有 worktree，也没有 Channel")
    if not lifecycle._read(repo, "rev-parse", "--verify", "--quiet", "refs/remotes/origin/main^{commit}"):
        raise Conflict("仓库没有 origin/main: " + repo)
    return {"repo": repo, "name": name}


def gone(s, t):
    if s.profile()["transfer_id"] or s.transferred_out(t["id"]):
        return "这个 Task 已经转移"
    return "这个 Task 已经结束" if t["status"] in lifecycle.TERMINAL else None


def unready(s, t, needed):
    """Why the Chief may do nothing for this Todo that needs these authorities, or None."""
    if not s.ready(t):
        return "这个 Task 现在不能自动执行: 有没回答的问题、没完成的依赖，或者被暂停"
    missing = needed - set(t["authority"])
    if missing:
        return "这个 Task 没有授权: " + ", ".join(sorted(missing))
    if run_by(s, t["id"]) == "core":
        return "这个 Task 的 Worker 由 Core 的 Pipeline 派发"
    if s.row("SELECT 1 FROM rook_tasks WHERE todo_id=? AND status='done'", (t["id"],)):
        return "关联的 Rook Task 已经完成"
    return None


def blocked(s, todo, pinned):
    """Why this dispatch must fail now, or None. A paused Profile is no such reason: the dispatch waits for it."""
    if pinned.get("refused"):
        return pinned["refused"]
    t = s.todo(todo)
    over = gone(s, t)
    if over:
        return over
    if t["work_revision"] != pinned["work_revision"]:
        return "Goal 在决定派发之后改了"
    if _answered(s, todo) != pinned["answered"]:
        return "用户在决定派发之后回答了问题"
    return unready(s, t, {"launch", "send", *(["worktree"] if isinstance(pinned["worktree"], dict) else [])})


def authorize(s, effect):
    todo, pinned = effect["todo"], effect["input"]
    if blocked(s, todo, pinned):
        return "allow"  # `dispatch` reports the reason; a denied Effect would keep none
    if s.profile()["mode"] != "auto":
        return "defer"
    try:
        rook.gate(s, s.todo(todo), "launch")
        if isinstance(pinned["worktree"], dict):
            with lifecycle.worktree_lock(s, s.root/"worktrees"/pinned["worktree"]["name"]):
                pass
    except Conflict:
        return "defer"
    return "allow"


def dispatch(s, effect):
    """Execute one dispatch of the Chief. A Conflict proves nothing was sent; Unconfirmed leaves it unknown."""
    todo, pinned = effect["todo"], effect["input"]

    def paused():
        reason = blocked(s, todo, pinned)
        if reason:
            raise Conflict(reason)
        return s.profile()["mode"] != "auto"

    if paused():
        return DEFERRED
    request, task, path = host(pinned["socket"]), pinned["task"], pinned["worktree"]
    with ExitStack() as held:
        try:
            if isinstance(path, dict):
                path = lifecycle.ensure_worktree(s, todo, path["repo"], path["name"], generation=s.profile()["generation"],
                                                 revision=s.todo(todo)["revision"])["path"]
            # Until the host has answered, no cleanup may take the directory this turn is about to use.
            held.enter_context(lifecycle.worktree_lock(s, path))
            if "review" in pinned:
                from . import chief_review
                return {"status": "confirmed", "receipt": chief_review.dispatch(s, todo, pinned, request)}
            native_execution.reserve_lane(s, todo, path)
            request({"op": "register", "task": task, "worktree": path,
                     **{k: pinned[k] for k in ("runtime", "model", "permissionMode", "effort") if pinned.get(k)}})
            snap = request({"op": "state", "task": task})
            if (snap["task"].get("effort") != pinned.get("effort") or
                    {"instance": snap["instance"], "cwd": snap["task"]["cwd"], **{k: snap["task"][k] for k in ("epoch", "runtime", "model", "permissionMode")}}
                    != {"cwd": path, **{k: pinned[k] for k in ("instance", "epoch", "runtime", "model", "permissionMode")}}):
                raise Conflict("native host、目录、Runtime 或模型在决定派发之后变了")
            if _occupied(snap):
                raise Conflict(_occupied(snap))
            text = _text(s, todo, path, snap, pinned["text"])
            # Creating a worktree takes long enough for a person to pause the Profile or change the Goal.
            if paused():
                return DEFERRED
        except lifecycle.Busy:
            return DEFERRED
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Conflict("派发前的准备没有完成: " + str(exc)) from exc
        try:
            request({"op": "submit", "task": task, "turn": pinned["turn"], "epoch": pinned["epoch"], "text": text})
        except Conflict as exc:
            raise native_pipeline.Unconfirmed(str(exc)) from exc
    return {"status": "confirmed", "receipt": {k: pinned[k] for k in ("instance", "task", "turn", "epoch")}}


def _text(s, todo, path, snap, text):
    """The Chief's text, after what a new session or a rebuilt worktree does not know yet."""
    parts = []
    made = s.row("SELECT json_extract(intent,'$.commit') AS base FROM actions WHERE id=? AND json_extract(intent,'$.after_cleanup') IS NOT NULL",
                 (lifecycle._last_action(s, path, "create"),))
    if made and lifecycle._read(path, "rev-parse", "HEAD") == made["base"]:
        rebuilt = "This worktree was removed and created again from commit " + made["base"] + "."
        if not any(rebuilt in turn["body"] for turn in snap["turns"]):
            parts.append(rebuilt)
    if not snap["task"]["session"]:
        t = s.todo(todo)
        checks = ["- " + c["text"] + ": `" + shlex.join(c["check"]) + "`" for c in t["criteria"] if c.get("check")]
        parts += [native_pipeline._brief(s, t).strip(),
                  *(["Core runs these checks on your commit:\n" + "\n".join(checks)] if checks else []),
                  development_bot.guidance(s.root, development_bot.for_task(s.root), limit=None),
                  "You are the Development Worker. Do the work yourself in this session. Do not delegate, start background work, or launch Review. "
                  "Finish each requested step before reporting its result. Commit to the current branch. Do not push."]
    return "\n\n".join([*parts, text])


def status(effect):
    pinned = effect["input"]
    # A refused dispatch pins no host, and its execution never reaches one.
    return {"status": "absent"} if pinned.get("refused") else native_pipeline.dispatch_status(effect, host(pinned["socket"]))


def lanes(s):
    """The lanes whose native results belong to the Chief, or None while no native host is there to read them."""
    socket = native_execution.configured_socket()
    if not socket or not Path(socket).exists():
        return None
    unsettled = superagent_effects.unsettled(s)
    out = []
    for row in s.rows("SELECT i.todo_id AS todo,t.status FROM inbox i JOIN todos t ON t.id=i.todo_id"
                      " WHERE i.kind='worker.direct_runtime_selected' ORDER BY i.todo_id"):
        todo = row["todo"]
        if (row["status"] in lifecycle.TERMINAL and todo not in unsettled
                or s.row("SELECT 1 FROM inbox WHERE id=?", ("native-pipeline:" + todo,))):
            continue
        from . import chief_review
        review = chief_review.latest(s, todo)
        if review and not s.row("SELECT 1 FROM inbox WHERE id=?", ("chief-review:" + review["turn"],)):
            out.append({"todo": todo, "task": review["task"], "socket": socket, "asks": []})
        asks = s.rows("SELECT id,ask_key FROM decisions WHERE todo_id=? AND state='open' AND ask_key LIKE 'native-%#%'", (todo,))
        out.append({"todo": todo, "task": _task(s, todo), "socket": socket,
                    "asks": [{"id": a["id"], "about": a["ask_key"].rsplit("#", 1)[0]} for a in asks]})
    return out


def acknowledge_lanes(s):
    """Lane rows are read by the Web; the native events of the lane wake the Chief instead."""
    s.hand_to_superagent([r["id"] for r in s.rows(
        "SELECT id FROM inbox WHERE settled=0 AND wake_id IS NULL AND kind IN (?,?)", LANE)])


def ask_key(about, operation):
    """Ties a question to the native event it asks about, so `lanes` can name it when that event is over."""
    return about + "#" + hashlib.sha256(operation.encode()).hexdigest()[:16]


def withdraw_question(s, todo, decision):
    with s.tx():
        if s.row("SELECT 1 FROM decisions WHERE id=? AND todo_id=? AND state='open'", (decision, todo)):
            s.supersede_decisions(todo, "提问的原因已经不在了", bump=True, decision_id=decision)


def native(s, todo):
    """What the Chief sees of the Todo's native Worker."""
    out = {"runBy": run_by(s, todo)}
    if out["runBy"] == "core" or not s.row("SELECT 1 FROM inbox WHERE id=?", ("direct-runtime:" + todo,)):
        return out
    try:
        snap = _state(host(native_execution.configured_socket() or ""), _task(s, todo))
    except Conflict as exc:
        return {**out, "error": str(exc)}
    return out if not snap else {**out, "runtime": snap["task"]["runtime"], "model": snap["task"]["model"],
                                 "pending": snap["pending"], "turns": snap["turns"][-5:], "requests": snap["requests"]}
