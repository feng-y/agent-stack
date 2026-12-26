"""The Chief's own `hoopoe.open_mr`: the person's grant, what one request pins, and whether it may push now.

delivery.open_chief_mr pushes, opens and registers the MR.
"""
import subprocess

from . import acceptance, chief_dispatch, delivery, lifecycle, rook
from .bridge import HCError
from .store import Conflict, decode, encode, now

ABSENT = {"status": "absent"}
UNCHECKED = "开 MR 前的检查没有完成: "


class Held(Conflict):
    """Nothing is wrong with the request; it may go on once the Profile runs or Rook allows it."""


def grant(s, todo, host, project, required_checks):
    """A person lets the Chief open this Todo's MR. The checks decide later what may be merged."""
    delivery.check_open_mr({"host": host, "project": project, "required_checks": required_checks})
    with s.tx():
        s.todo(todo)
        s.db.execute("INSERT INTO mr_grants VALUES(?,?,?,?,?,NULL) ON CONFLICT(todo_id) DO UPDATE SET host=excluded.host,"
                     "project=excluded.project,required_checks=excluded.required_checks,created=excluded.created,revoked=NULL",
                     (todo, host, project, encode(required_checks), now()))
    return {"todo": todo, **granted(s, todo)}


def revoke(s, todo):
    with s.tx():
        if not s.db.execute("UPDATE mr_grants SET revoked=? WHERE todo_id=? AND revoked IS NULL", (now(), todo)).rowcount:
            raise Conflict("no active MR grant for " + todo)
        pushing = s.row("SELECT 1 FROM actions WHERE todo_id=? AND kind='push' AND sender='chief' AND state='unknown'", (todo,))
    return {"revoked": todo, **({"notice": "这个 Task 有一次推送还没有结果，它可能已经发出"} if pushing else {})}


def granted(s, todo):
    r = s.row("SELECT host,project,required_checks FROM mr_grants WHERE todo_id=? AND revoked IS NULL", (todo,))
    return {**r, "required_checks": decode(r["required_checks"])} if r else None


def basis(s, todo, operation, goal_revision):
    """What opening the MR pins when it is decided, or why it cannot be opened. Only fetches origin/main."""
    allowed = s.row("SELECT created FROM mr_grants WHERE todo_id=? AND revoked IS NULL", (todo,))
    owned = s.rows("SELECT path,repo,branch FROM worktrees WHERE todo_id=? AND state='owned'", (todo,))
    root = owned[0]["path"] if len(owned) == 1 else None
    t = s.todo(todo)
    facts = {"candidate": None, "base": None, "granted": allowed and allowed["created"], "answered": chief_dispatch._answered(s, todo),
             "message": chief_dispatch._message(s, todo)}
    if t["goal_revision"] != goal_revision:
        return {"refused": "Chief 读取任务后 Goal 已变更", "facts": facts}
    try:
        facts["candidate"] = candidate = root and lifecycle._read(root, "rev-parse", "HEAD")
        if candidate and allowed:
            # GitLab compares with its own main, which holds this Todo's earlier MR once that is merged.
            lifecycle.fetch_origin(owned[0]["repo"], "main")
            facts["base"] = lifecycle._read(root, "merge-base", "HEAD", "origin/main")
        pinned = {"candidate": candidate, "base": facts["base"], "contract": delivery.contract(t), "worktree": root,
                  "branch": root and owned[0]["branch"], "grant": granted(s, todo), "turn": operation, "facts": facts}
        refused = blocked(s, todo, pinned)
    except (OSError, subprocess.TimeoutExpired) as exc:
        refused = UNCHECKED + str(exc)
    except Conflict as exc:
        refused = str(exc)
    return {"refused": refused, "facts": facts} if refused else pinned


def _ungranted(s, t, pinned):
    todo = t["id"]
    reason = chief_dispatch.gone(s, t) or chief_dispatch.unready(s, t, {"worktree", "launch"})
    if reason:
        return reason
    if s.row("SELECT 1 FROM delivery_targets WHERE todo_id=?", (todo,)):
        return "这个 Task 已经登记了 MR"
    if not pinned["grant"] or granted(s, todo) != pinned["grant"] or not s.row(
            "SELECT 1 FROM mr_grants WHERE todo_id=? AND created=? AND revoked IS NULL", (todo, pinned["facts"]["granted"])):
        return "用户还没有授权开 MR，或者改了、撤回了授权: grant-mr"
    return None


def blocked(s, todo, pinned):
    """Why this commit may not be pushed, or None. A paused Profile is no such reason: the request waits for it."""
    if pinned.get("refused"):
        return pinned["refused"]
    t = s.todo(todo)
    reason = _ungranted(s, t, pinned)
    if reason:
        return reason
    root, candidate = pinned["worktree"], pinned["candidate"]
    row = root and s.row("SELECT repo,branch FROM worktrees WHERE path=? AND todo_id=? AND state='owned'", (root, todo))
    facts = lifecycle.checkout_facts(row["repo"], root) if row else None
    if not facts or not candidate or facts["branch"] != row["branch"]:
        return "这个 Task 没有受管 worktree，或者它不在自己的分支上"
    if facts["head"] != candidate:
        return "worktree 在决定开 MR 之后有了新提交"
    if lifecycle._read(root, "status", "--porcelain") != "":
        return acceptance.DIRTY
    if not pinned["base"] or lifecycle._read(root, "merge-base", "HEAD", "origin/main") != pinned["base"]:
        return "读不到提交和 origin/main 的共同起点，或者它变了"
    if pinned["base"] == candidate:
        return "worktree 里没有 origin/main 之外的提交"
    try:
        lifecycle._lane_idle(s, todo)
    except Conflict as exc:
        return str(exc)
    unproven = [r for r in acceptance.current(s, t) if r.get("check") and not (acceptance.met(r) and r["candidate"] == candidate)]
    if unproven:
        return "验收标准的命令还没有在这个提交上通过: " + "；".join(map(acceptance.describe, unproven))
    return None


def admit(s, todo, pinned):
    """What a person can take back at any moment. Asked in the transaction that starts a push, a revocation that returned first stops it."""
    t = s.todo(todo)
    reason = _ungranted(s, t, pinned)
    if reason:
        raise Conflict(reason)
    if delivery.contract(t) != pinned["contract"]:
        raise Conflict("Goal 在决定开 MR 之后改了")
    if s.profile()["mode"] != "auto":
        raise Held("Profile 已暂停")
    try:
        rook.gate(s, t, "launch")
    except Conflict as exc:
        raise Held(str(exc)) from exc


def permit(s, todo, pinned):
    try:
        reason = blocked(s, todo, pinned)
    except (OSError, subprocess.TimeoutExpired) as exc:
        reason = UNCHECKED + str(exc)
    if reason:
        raise Conflict(reason)
    admit(s, todo, pinned)


def authorize(s, effect):
    try:
        permit(s, effect["todo"], effect["input"])
    except Held:
        return "defer"
    except Conflict:
        pass  # `open_mr` reports the reason; a denied Effect would keep none
    return "allow"


def _row(s, todo, turn):
    return s.row("SELECT id,state,receipt FROM actions WHERE todo_id=? AND kind='push' AND json_extract(intent,'$.review_turn')=?", (todo, turn))


def _advance(s, effect):
    """One pass of delivery.open_chief_mr. While its row is unknown, nothing it raises proves anything."""
    todo, pinned = effect["todo"], effect["input"]
    try:
        waiting = delivery.open_chief_mr(s, todo, pinned, lambda: permit(s, todo, pinned), lambda: admit(s, todo, pinned))
    except Exception as exc:
        row = _row(s, todo, pinned["turn"])
        if row and row["state"] == "unknown":
            raise HCError(str(exc), "open_mr_unconfirmed") from exc
        raise
    if waiting:
        raise HCError(waiting, "open_mr_unconfirmed")


def _confirmed(s, effect):
    pinned = effect["input"]
    return {"status": "confirmed", "receipt": {"host": pinned["grant"]["host"], "project": pinned["grant"]["project"],
                                               **decode(_row(s, effect["todo"], pinned["turn"])["receipt"])}}


def open_mr(s, effect):
    """Execute one request. A Conflict proves it opened no MR to register; HCError leaves it unknown."""
    if effect["input"].get("refused"):
        raise Conflict(effect["input"]["refused"])
    try:
        _advance(s, effect)
    except Held:
        return chief_dispatch.DEFERRED
    return _confirmed(s, effect)


def status(s, effect):
    todo, pinned = effect["todo"], effect["input"]
    if pinned.get("refused"):
        return ABSENT
    if not _row(s, todo, pinned["turn"]):
        delivery.settle_chief_push(s, todo, pinned)
    row = _row(s, todo, pinned["turn"])
    if row["state"] == "unknown":
        try:
            _advance(s, effect)
        except HCError:
            return {"status": "unknown"}
        except Conflict:
            pass
        row = _row(s, todo, pinned["turn"])
    if row["state"] == "confirmed":
        return _confirmed(s, effect)
    receipt = decode(row["receipt"])
    return {**ABSENT, **({"error": receipt["reason"]} if receipt.get("reason") else {})}
