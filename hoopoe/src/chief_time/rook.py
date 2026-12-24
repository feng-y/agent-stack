"""Rook Kanban as the only business Task source for delegated Todos.

Rook owns the Task id, Spec, acceptance criteria, business status and
collaboration activity. A Rook-backed Todo is created only after Rook returns
its RK-ID; the local row is the control anchor (mode, scopes, Workers, waits).
This module keeps a read-only cache of the Task, the Todo-to-Task link and an
activity cursor. Rook writes go through the existing actions ledger; a create
is first persisted as a control intent with its full desired Spec. All calls
use the installed rook-chat script with JSON stdin and the user's existing
SSO; no credential is read or printed here.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from .store import Conflict, AUTHORITY, now, encode, decode
from .bridge import action_key

DDL = """
CREATE TABLE IF NOT EXISTS rook_account (
  slot INTEGER PRIMARY KEY CHECK(slot=1), username TEXT NOT NULL, script TEXT NOT NULL,
  node TEXT NOT NULL, machine TEXT NOT NULL DEFAULT '', script_sha TEXT NOT NULL,
  interface_sha TEXT NOT NULL, scopes TEXT NOT NULL, interval REAL NOT NULL, configured REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS rook_tasks (
  todo_id TEXT PRIMARY KEY REFERENCES todos(id), task_id INTEGER NOT NULL UNIQUE,
  revision INTEGER NOT NULL, status TEXT NOT NULL, task TEXT NOT NULL, details TEXT,
  spec_sha TEXT NOT NULL, spec_rev INTEGER NOT NULL, confirmed TEXT,
  cursor INTEGER NOT NULL DEFAULT 0, observed REAL NOT NULL, error TEXT, linked REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS rook_intents (
  id TEXT PRIMARY KEY, username TEXT NOT NULL, desired TEXT NOT NULL, request TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('prepared','unknown','created','absent','ready','blocked')),
  task_id INTEGER, created_revision INTEGER, receipt TEXT, generation INTEGER NOT NULL,
  wake_id TEXT, created REAL NOT NULL, updated REAL NOT NULL
);
"""

# Server limits from Rook kanban-views.ts saveDetails and kanban.ts create.
LIMITS = {"title": 200, "description": 1000, "plan": 2000, "relatedUrl": 1000,
          "criteria": (20, 300), "evidence": (10, 80, 500)}
DETAIL_KEYS = ("criteria", "plan", "priority", "relatedUrl", "projectId", "evidence")
# Rook stores activity text inline up to 2000 chars; longer text needs the chunked agent store.
ACTIVITY_TEXT_LIMIT = 2000
# The user's delegation. The automatic Chief records progress in plan and evidence; it never edits
# these fields on its own, because it would then confirm its own change to the goal.
USER_SPEC = ("title", "description", "criteria", "priority", "relatedUrl", "projectId")
OPS = {"claim": "claimTask", "message": "messageTask", "question": "questionTask", "reply": "replyTask",
       "deliver": "deliverTask", "enable": "enableTask", "accept": "acceptTask", "return": "returnTask"}
REVIEW_OPS = {"acceptTask", "returnTask"}
READBACK_OPS = {"updateTaskDetails", "confirmTaskPlan"}
# Activity that may need a management decision; everything else only advances the cache.
WAKE_KINDS = {"message", "question", "reply", "delivery", "accepted", "returned", "reviewer_changed",
              "assignee_changed", "project_changed", "dismissed", "plan_confirmed"}
# Rejections after the server's requestId lookup: a replay with the same requestId would have
# returned the earlier result, so a collaboration write with this answer does not exist.
NOT_APPLIED = {"kanban_request_conflict", "kanban_task_conflict", "kanban_task_action_forbidden", "kanban_invalid_action"}
SCRIPT_CANDIDATES = ("~/.claude/skills/rook-chat/scripts/rook-chat.mjs", "~/.codex/skills/rook-chat/scripts/rook-chat.mjs",
                     "~/.agents/skills/rook-chat/scripts/rook-chat.mjs")
REQUIRED_ACTIONS = {"createTask", "getTaskDetails", "updateTaskDetails", "getTaskActivity", "confirmTaskPlan", "acceptTask"}


class RookChat:
    """One rook-chat invocation per call, locally or through an existing hc machine connection."""

    def __init__(self, account, hc=None, cwd=None):
        self.account = account
        self.hc = hc
        # The project of a Todo created through Rook is a Rook project id, not a directory.
        self.cwd = str(Path(cwd).expanduser().resolve()) if cwd and cwd.startswith(("/", "~")) else ""
        self.skill_root, self.load_mode, self.fallback_reason = self._discover_skill()

    def _discover_skill(self):
        if not self.cwd:
            return "", "installed_fallback", "task_worktree_missing"
        roots = (
            Path(self.cwd) / ".claude" / "skills" / "rook-chat",
            Path(self.cwd) / ".codex" / "skills" / "rook-chat",
            Path(self.cwd) / ".agents" / "skills" / "rook-chat",
            Path(self.cwd) / "skills" / "rook-chat",
        )
        for root in roots:
            if (root / "SKILL.md").is_file():
                return str(root), "task_local", ""
        return "", "installed_fallback", "task_local_skill_missing"

    def for_task(self, cwd):
        return RookChat(self.account, self.hc, cwd=cwd)

    def receipt(self):
        return {"cwd": self.cwd, "skillRoot": self.skill_root,
                "loadMode": self.load_mode, "fallbackReason": self.fallback_reason}

    def _run(self, argv, stdin):
        a = self.account
        if a["machine"]:
            from .bridge import HC, HCError
            # hc exec carries no stdin; the same bytes travel as one argv value.
            script = 'printf %s "$1" | env -u ROOK_TASK_TOKEN "$2" "$3"; true' if stdin is not None else 'env -u ROOK_TASK_TOKEN "$2" "$3"; true'
            if self.cwd:
                script = ('cd "$4" && ' + script)
            try:
                return (self.hc or HC()).exec_text(
                    ["sh", "-c", script, "rook-chat", stdin or "", *argv, self.cwd],
                    a["machine"], timeout=60)
            except HCError as e:
                raise OSError(str(e)) from e
        # SSO only: a Task token in this environment must never reach management calls.
        env = {k: v for k, v in os.environ.items() if k != "ROOK_TASK_TOKEN"}
        if self.skill_root:
            env["ROOK_SKILL_ROOT"] = self.skill_root
        return subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=60,
                              env=env, cwd=self.cwd or None).stdout

    def __call__(self, action, **fields):
        a = self.account
        payload = json.dumps({"action": action, "expectedUsername": a["username"], **fields}, ensure_ascii=False)
        try:
            raw = self._run([a["node"], a["script"]], payload)
        except (OSError, subprocess.TimeoutExpired) as e:
            return {"error": "rook_transport_unavailable", "detail": str(e)[:300],
                    "resultUncertain": True, "receipt": self.receipt()}
        try:
            result = json.loads(raw.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {"error": "rook_chat_output_invalid", "resultUncertain": True,
                    "receipt": self.receipt()}
        if not isinstance(result, dict):
            result = {"error": "rook_chat_output_invalid", "resultUncertain": True}
        return {**result, "receipt": {**(result.get("receipt") or {}), **self.receipt()}}

    def script_sha(self):
        a = self.account
        if not a["machine"]:
            return hashlib.sha256(Path(a["script"]).read_bytes()).hexdigest()
        out = self._run(["sh", "-c", 'sha256sum "$0" 2>/dev/null || shasum -a 256 "$0"', a["script"]], None)
        return out.split()[0] if out.strip() else ""


def account(s):
    a = s.row("SELECT * FROM rook_account WHERE slot=1")
    if not a:
        raise Conflict("no Rook account configured; the user runs rook-account first")
    return a


def transport(s, hc=None):
    return RookChat(account(s), hc)


def _open_effects(s):
    return (s.row("SELECT id FROM actions WHERE kind='rook' AND state IN ('prepared','unknown') LIMIT 1") or
            s.row("SELECT id FROM rook_intents WHERE state IN ('prepared','unknown') LIMIT 1"))


def configure(s, username, script=None, node=None, machine="", interval=60, hc=None, scopes=()):
    """Human-only, once: the account, installed rook-chat script and execution location, and the
    automatic scopes a goal the user delegates may carry. The Chief creates or links the Rook Task
    for each delegated goal itself; it never grants a scope outside `scopes`.

    script_sha is the sha256 of the script file; interface_sha is the sha256 of its help output.
    """
    if not set(scopes) <= AUTHORITY - {"rook"}:
        raise Conflict("delegation scopes must come from " + ", ".join(sorted(AUTHORITY - {"rook"})))
    if not isinstance(username, str) or not username.strip():
        raise Conflict("Rook username required")
    if not 30 <= interval <= 3600:
        raise Conflict("Rook poll interval must be 30..3600 seconds")
    if machine:
        if not script or not node:
            raise Conflict("a remote execution location needs absolute --script and --node paths on that machine")
    else:
        script = script or next((str(Path(c).expanduser()) for c in SCRIPT_CANDIDATES if Path(c).expanduser().is_file()), None)
        node = node or shutil.which("node")
        if not script or not Path(script).is_file():
            raise Conflict("installed rook-chat script not found; pass --script")
        if not node:
            raise Conflict("node not found; pass --node")
        script, node = str(Path(script).resolve()), str(Path(node).resolve())
    candidate = {"username": username.strip(), "script": script, "node": node, "machine": machine or ""}
    old = s.row("SELECT * FROM rook_account WHERE slot=1")
    if old and _open_effects(s) and any(old[k] != candidate[k] for k in ("username", "machine")):
        raise Conflict("unresolved Rook writes belong to %s; reconcile them before changing account or location" % old["username"])
    tr = RookChat(candidate, hc)
    usage = tr("help")
    missing = REQUIRED_ACTIONS - set((usage.get("actions") or {}) if isinstance(usage, dict) else {})
    if missing:
        raise Conflict("this rook-chat lacks " + ", ".join(sorted(missing)) + ": " + encode(usage)[:300])
    script_sha = tr.script_sha()
    if len(script_sha) != 64:
        raise Conflict("cannot hash the rook-chat script at its execution location")
    with s.tx():
        s.db.execute("INSERT INTO rook_account(slot,username,script,node,machine,script_sha,interface_sha,scopes,interval,configured)"
                     " VALUES(1,?,?,?,?,?,?,?,?,?) ON CONFLICT(slot) DO UPDATE SET username=excluded.username,script=excluded.script,"
                     "node=excluded.node,machine=excluded.machine,script_sha=excluded.script_sha,interface_sha=excluded.interface_sha,"
                     "scopes=excluded.scopes,interval=excluded.interval,configured=excluded.configured",
                     (candidate["username"], script, node, candidate["machine"], script_sha,
                      hashlib.sha256(encode(usage).encode()).hexdigest(), encode(sorted(set(scopes))), interval, now()))
        s.db.execute("INSERT INTO timers(id,todo_id,due,payload) VALUES('rook.poll',NULL,?,?)"
                     " ON CONFLICT(id) DO UPDATE SET due=excluded.due,payload=excluded.payload,fired=0,cancelled=0",
                     (now(), encode({"interval": interval})))
    return {**{k: v for k, v in account(s).items() if k != "slot"}, "scopes": sorted(set(scopes))}


# Rook stores trimmed text except relatedUrl, priority and projectId (kanban-views.ts saveDetails).
def normalized(details, description=None):
    n = {"criteria": [x.strip() for x in details["criteria"]], "plan": details["plan"].strip(), "priority": details["priority"],
         "relatedUrl": details["relatedUrl"], "projectId": details["projectId"],
         "evidence": [{"label": x["label"].strip(), "value": x["value"].strip()} for x in details["evidence"]]}
    if description is not None:
        n["description"] = description.strip()
    return n


def holds(d, target):
    """The full readback DTO equals the target DTO as Rook stores it."""
    want = normalized(target, target.get("description"))
    have = normalized(d["details"], d["task"].get("description") if "description" in target else None)
    return have == want


def spec_sha(task, details):
    """The user-owned Spec. plan and evidence are the Chief's working record, not the Spec."""
    spec = {"title": task.get("title"), "description": task.get("description", ""), "criteria": details.get("criteria"),
            "relatedUrl": details.get("relatedUrl")}
    return hashlib.sha256(encode(spec).encode()).hexdigest()


def check_lengths(fields):
    """Reject, never truncate. A longer Spec needs a canonical https document referenced from Rook."""
    hint = "; the text is not truncated. Keep the full text in a canonical https document and reference it in relatedUrl/evidence"
    for key in ("title", "description", "plan", "relatedUrl"):
        value = fields.get(key)
        if value is not None and (not isinstance(value, str) or len(value) > LIMITS[key]):
            raise Conflict(f"Rook {key} is {len(value) if isinstance(value, str) else type(value).__name__} chars; limit {LIMITS[key]}{hint}")
    if "title" in fields and (not fields["title"].strip() or any(ord(c) < 32 or ord(c) == 127 for c in fields["title"])):
        raise Conflict("Rook title must be one non-blank line")
    if fields.get("relatedUrl") and not fields["relatedUrl"].startswith("https://"):
        raise Conflict("Rook relatedUrl must be https")
    if "priority" in fields and fields["priority"] not in ("", "low", "medium", "high"):
        raise Conflict("Rook priority must be '', low, medium or high")
    if "projectId" in fields and not isinstance(fields["projectId"], str):
        raise Conflict("Rook projectId must be a string")
    count, size = LIMITS["criteria"]
    c = fields.get("criteria")
    if c is not None and (not isinstance(c, list) or len(c) > count or any(not isinstance(x, str) or not x.strip() or len(x) > size for x in c)):
        raise Conflict(f"Rook criteria must be at most {count} non-blank items of {size} chars{hint}")
    count, label, size = LIMITS["evidence"]
    ev = fields.get("evidence")
    if ev is not None and (not isinstance(ev, list) or len(ev) > count or any(
            not isinstance(x, dict) or not isinstance(x.get("label"), str) or not x["label"].strip() or len(x["label"]) > label
            or not isinstance(x.get("value"), str) or len(x["value"]) > size for x in ev)):
        raise Conflict(f"Rook evidence must be at most {count} items, label {label} and value {size} chars{hint}")


def link(s, todo_id):
    r = s.row("SELECT * FROM rook_tasks WHERE todo_id=?", (todo_id,))
    if not r:
        return None
    for k in ("task", "details"):
        r[k] = decode(r[k])
    return r


def version(r):
    return "%s@%s" % (r["spec_sha"], r["spec_rev"])


ORIGIN = re.compile(r"ROOK_APP_ORIGIN\s*\|\|\s*['\"](https?://[A-Za-z0-9.:-]+)['\"]")


def task_page(s, task_id):
    """Where a person opens the Task. Only the installed rook-chat knows its server, so ask it; None when it cannot say."""
    origin = os.environ.get("ROOK_APP_ORIGIN", "")
    a = s.row("SELECT script,machine FROM rook_account WHERE slot=1")
    if not origin and a and not a["machine"]:
        try:
            found = ORIGIN.search(Path(a["script"]).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            found = None
        origin = found[1] if found else ""
    return "%s/chat?kanban=%s" % (origin.rstrip("/"), task_id) if origin else None


def summary(s, r):
    """Link facts shown with a Todo; the full cache stays in rook-show."""
    if not r:
        return None
    return {"task": "RK-%s" % r["task_id"], "revision": r["revision"], "status": r["status"], "spec_sha": r["spec_sha"],
            "spec_version": version(r), "spec_confirmed": r["confirmed"] == version(r), "observed": r["observed"],
            "error": r["error"], "link": task_page(s, r["task_id"])}


def _interval(s):
    a = s.row("SELECT interval FROM rook_account WHERE slot=1")
    return a["interval"] if a else 60


def fresh(s, r):
    return bool(r) and not r["error"] and now() - r["observed"] <= max(3 * _interval(s), 180)


def gate(s, t, kind):
    """Return the current Spec gate for a linked Todo, or None for a local Goal."""
    r = s.row("SELECT * FROM rook_tasks WHERE todo_id=?", (t["id"],))
    if not r:
        return None
    task = "RK-%s" % r["task_id"]
    if r["error"]:
        raise Conflict("blocked: Rook %s is unavailable (%s); no %s on a stale Task" % (task, r["error"], kind))
    if not fresh(s, r):
        raise Conflict("blocked: Rook %s observation is stale; run rook-show --refresh first" % task)
    if r["status"] == "planning":
        raise Conflict("blocked: Rook %s plan is not confirmed" % task)
    if r["status"] == "done" and kind in ("send", "launch"):
        raise Conflict("blocked: Rook %s is done; no new dispatch" % task)
    if r["confirmed"] != version(r):
        raise Conflict("blocked: Rook %s Spec changed or is unconfirmed; read it and run rook-confirm-spec" % task)
    return version(r)


def hold(s, todo_id):
    """Why Core may not dispatch a native turn for this Todo now, or None.

    The poll belongs to the Chief's loop, and a native plan also runs without a Chief: before the last
    observation holds a dispatch, or when it is too old to carry one, Rook is read again here."""
    try:
        gate(s, s.todo(todo_id), "launch")
        return None
    except Conflict:
        pass
    try:
        refresh(s, todo_id, transport(s))
        gate(s, s.todo(todo_id), "launch")
    except Conflict as exc:
        return str(exc)
    except (KeyError, TypeError, AttributeError) as exc:
        return "blocked: Rook gave an incomplete answer (%s: %s)" % (type(exc).__name__, exc)
    return None


def gated(kind, intent):
    """Effects that dispatch, merge or judge a review run only against a confirmed current Rook Spec."""
    return kind in ("send", "launch", "merge", "retire") or (kind == "rook" and intent.get("op") in REVIEW_OPS)


def admitted(s, t, a):
    """Inside a tx, at the in-flight boundary: the Spec must still be the one the effect was prepared against."""
    intent = decode(a["intent"]) if isinstance(a["intent"], str) else a["intent"]
    if not gated(a["kind"], intent):
        return
    current = gate(s, t, intent.get("op") if a["kind"] == "rook" else a["kind"])
    if current != a["rook_spec"]:
        raise Conflict("blocked: the Rook Spec changed since this %s was prepared (%s -> %s)" % (a["kind"], a["rook_spec"], current))


def completion_ready(s, t, fresh_only=True):
    r = s.row("SELECT * FROM rook_tasks WHERE todo_id=?", (t["id"],))
    if not r:
        return
    if fresh_only and not fresh(s, r) or r["status"] != "done":
        raise Conflict("completion requires a fresh Rook observation of RK-%s as done (observed %s)" % (r["task_id"], r["status"]))


def _read(tr, task_id):
    d = tr("getTaskDetails", taskId=task_id)
    if d.get("error") == "task_changed_during_read":
        d = tr("getTaskDetails", taskId=task_id)
    return d


def _error(d):
    return str(d.get("error")) + (" (HTTP %s)" % d["status"] if d.get("status") else "")


def _activity_end(tr, task_id, after):
    """Page to the end. Returns (cursor, items, error)."""
    items = []
    for _ in range(200):
        page = tr("getTaskActivity", taskId=task_id, after=after)
        if page.get("error"):
            return after, items, _error(page)
        for item in page.get("items") or []:
            items.append(item)
            after = item["id"]
        if page.get("next") is None:
            return after, items, None
    return after, items, None


def _unavailable(s, todo_id, error):
    """Inside a tx. A failed read marks the link unavailable; it never means the Task is gone or was not created."""
    r = s.row("SELECT error FROM rook_tasks WHERE todo_id=?", (todo_id,))
    s.db.execute("UPDATE rook_tasks SET error=? WHERE todo_id=?", (error, todo_id))
    if r and not r["error"]:
        s._event("rook-down:%s:%s" % (todo_id, now()), todo_id, "rook.unavailable",
                 {"error": error, "effect": "new dispatch and review acceptance are blocked until Rook is observed again"})


def _observe(s, todo_id, d, *, cursor=None, confirm=False, own=False):
    """Inside a tx. The single cache update for poll, refresh and own writes.

    Revisions only move forward. A changed Spec gets a new version (sha@revision), voids live
    reviews, and wakes the Chief. `confirm` puts only the first Spec of a Todo in force, by whoever linked or
    created it; any later Spec needs rook-confirm-spec. `own`: this reads back the caller's own first Spec.
    """
    r = s.row("SELECT * FROM rook_tasks WHERE todo_id=?", (todo_id,))
    if d["revision"] < r["revision"]:
        return False
    confirm = confirm and not r["confirmed"]
    sha = spec_sha(d["task"], d["details"])
    rev = r["spec_rev"] if sha == r["spec_sha"] else d["revision"]
    changed = bool(r["spec_sha"]) and sha != r["spec_sha"]
    s.db.execute("UPDATE rook_tasks SET revision=?,status=?,task=?,details=?,spec_sha=?,spec_rev=?,observed=?,error=NULL"
                 + (",cursor=?" if cursor is not None else "") + " WHERE todo_id=?",
                 (d["revision"], d["task"]["status"], encode(d["task"]), encode(d["details"]), sha, rev, now(),
                  *([cursor] if cursor is not None else []), todo_id))
    t = s.row("SELECT status,revision FROM todos WHERE id=?", (todo_id,))
    if t["status"] == "completed" and r["status"] == "done" and d["task"]["status"] != "done":
        # Rook owns business status: a reopened Task reopens the local control anchor.
        s.db.execute("UPDATE todos SET status='active',revision=revision+1,next_action=?,updated=?,reopened=? WHERE id=?",
                     ("Rook RK-%s reopened as %s; read its activity" % (r["task_id"], d["task"]["status"]), now(), now(), todo_id))
        s._event("rook-reopened:%s:%s" % (r["task_id"], d["revision"]), todo_id, "rook.reopened",
                 {"task": "RK-%s" % r["task_id"], "status": d["task"]["status"], "revision": d["revision"]})
    if changed:
        from .delivery import _invalidate
        _invalidate(s, todo_id, None, "Rook Spec changed")
        if not own:
            s._event("rook-spec:%s:%s" % (r["task_id"], d["revision"]), todo_id, "rook.spec_changed",
                     {"task": "RK-%s" % r["task_id"], "revision": d["revision"], "spec_version": "%s@%s" % (sha, rev),
                      "effect": "dispatch and review acceptance are blocked until rook-confirm-spec"})
    if confirm:
        _confirm(s, todo_id)
    return True


def _confirm(s, todo_id):
    """Inside a tx: put the observed Spec in force. One that replaces an earlier Spec is a change of the Goal:
    it starts a Goal revision, so the work and evidence of the old Spec stay history. False: the Todo is over."""
    r, t = s.row("SELECT * FROM rook_tasks WHERE todo_id=?", (todo_id,)), s.todo(todo_id)
    if r["confirmed"] == version(r):
        return True
    running = s.row("SELECT 1 FROM inbox WHERE id=?", ("native-pipeline:" + todo_id,))  # pinned before the link
    over = t["status"] in ("completed", "cancelled")
    if over and r["confirmed"]:
        return False
    if (r["confirmed"] or running) and not over and t["goal_revision"] is not None:
        base = t["spec_ref"].split("#spec=")[0]
        s._change_todo(todo_id, t["revision"], spec_ref="%s#spec=%s@%s" % (base, r["spec_sha"][:12], r["spec_rev"]), relayed=True)
    s.db.execute("UPDATE rook_tasks SET confirmed=? WHERE todo_id=?", (version(r), todo_id))
    return True


def refresh(s, todo_id, tr, wrote=None):
    """Live read of the linked Task. wrote: the first Spec this caller just wrote."""
    r = link(s, todo_id)
    if not r:
        raise Conflict("this Todo has no Rook Task")
    d = _read(tr, r["task_id"])
    with s.tx():
        if d.get("error"):
            _unavailable(s, todo_id, _error(d))
        else:
            _observe(s, todo_id, d, own=wrote is not None and holds(d, wrote))
    return show(s, todo_id)


def show(s, todo_id):
    r = link(s, todo_id)
    if not r:
        raise Conflict("this Todo has no Rook Task")
    spec = None
    if r["details"]:
        spec = {"title": r["task"].get("title"), "description": r["task"].get("description", ""), **r["details"]}
    return {**summary(s, r), "todo": todo_id, "cursor": r["cursor"], "spec": spec, "task_cache": r["task"]}


def confirm_spec(s, generation, todo_id, spec_version):
    """The Chief read the current Rook Spec at this version; it takes effect. Voided reviews stay void."""
    with s.tx():
        if generation is not None:
            s.check_generation(generation)
        r = s.row("SELECT * FROM rook_tasks WHERE todo_id=?", (todo_id,))
        if not r:
            raise Conflict("this Todo has no Rook Task")
        if version(r) != spec_version:
            raise Conflict("Rook Spec is now %s; read it again before confirming" % version(r))
        if not fresh(s, r):
            raise Conflict("Rook observation is stale or unavailable; refresh first")
        if not _confirm(s, todo_id):
            raise Conflict("this Todo is over; confirm the new Spec once its Rook Task is reopened")
    return show(s, todo_id)


def delegated(s, message_id, authority):
    """Inside a tx: the user's own group message is the goal; scopes stay inside the one-time grant."""
    m = s.row("SELECT body FROM group_inputs WHERE id=?", (message_id,)) if message_id else None
    if not m:
        raise Conflict("a Chief-created Rook Task must come from the user's delegation message (--message group input id)")
    grant = set(decode(account(s)["scopes"]))
    if not set(authority) <= grant:
        raise Conflict("scopes %s exceed the user's delegation grant %s" % (sorted(set(authority) - grant), sorted(grant)))
    return m["body"]


def _link_row(s, todo_id, task):
    s.db.execute("INSERT INTO rook_tasks(todo_id,task_id,revision,status,task,spec_sha,spec_rev,observed,linked)"
                 " VALUES(?,?,0,?,?,'',0,0,?)", (todo_id, task["id"], task["status"], encode(task), now()))


def _new_todo(s, task, source, desired):
    todo_id = "RK-%s" % task["id"]
    authority = sorted(set(desired.get("authority") or []) | {"rook"})
    s._create_todo(todo_id, source, "Rook RK-%s acceptance criteria (Rook is the source)" % task["id"], authority,
                   desired.get("priority", 0), desired.get("auto", True), task.get("projectId") or "",
                   task_page(s, task["id"]) or "rook:RK-%s" % task["id"], [])
    _link_row(s, todo_id, task)
    return todo_id


def attach(s, generation, task_id, tr, todo_id=None, authority=(), priority=0, message_id=None, auto=True):
    """Associate an existing Rook Task.

    Without todo_id it becomes the formal Todo RK-n: the Chief needs the user's delegation message, the
    user needs nothing more. With todo_id the user maps one legacy local Todo onto it (explicit import;
    nothing is copied into Rook).
    """
    d = _read(tr, task_id)
    if d.get("error"):
        raise Conflict("cannot read Rook Task %s: %s" % (task_id, _error(d)))
    cursor, _, err = _activity_end(tr, d["task"]["id"], 0)
    if err:
        raise Conflict("cannot read Rook activity: " + err)
    if not set(authority) <= AUTHORITY:
        raise Conflict("unknown automatic action scope")
    with s.tx():
        source = None
        if generation is not None:
            s.check_generation(generation)
            if todo_id is not None:
                raise Conflict("mapping a legacy local Todo onto Rook is the user's explicit import")
            source = delegated(s, message_id, authority)
        if s.row("SELECT todo_id FROM rook_tasks WHERE task_id=?", (d["task"]["id"],)):
            raise Conflict("RK-%s is already linked" % d["task"]["id"])
        if todo_id is None:
            todo_id = _new_todo(s, d["task"], source or "Rook RK-%s: %s" % (d["task"]["id"], d["task"]["title"]),
                                {"authority": list(authority), "priority": priority, "auto": auto})
        else:
            s.todo(todo_id)
            if s.row("SELECT 1 FROM rook_tasks WHERE todo_id=?", (todo_id,)):
                raise Conflict("this Todo is already linked")
            _link_row(s, todo_id, d["task"])
        # The linking actor read this exact Spec; it is the confirmed dispatch basis.
        _observe(s, todo_id, d, cursor=cursor, confirm=True)
    return show(s, todo_id)


def request_id(*parts):
    """Deterministic for one logical write, so rerunning the same command reuses the original request."""
    import uuid
    return str(uuid.UUID(hex=hashlib.sha256(encode(parts).encode()).hexdigest()[:32], version=4))


def _classify(result):
    if not result.get("error"):
        return "confirmed"
    return "unknown" if result.get("resultUncertain") else "absent"


def _write(s, generation, todo_id, wake_id, op, request, tr, first=False):
    """Persist the full request and account in the ledger, then make the one Rook call. first: it states a new Task's Spec."""
    t = s.todo(todo_id)
    if op in REVIEW_OPS and "accept" not in t["authority"]:
        raise Conflict("Rook accept/return needs the user's explicit accept scope on this Todo")
    intent = {"op": op, "request": request, "account": account(s)["username"]}
    target = {"rook": todo_id}
    key = action_key(todo_id, t["revision"], "rook", target, intent)
    s.prepare_action(generation, todo_id, t["revision"], key, "rook", target, intent, wake_id)
    try:
        s.begin_action(key, generation)
    except Conflict:
        s.cancel_action(key, "admission failed before Rook invocation")
        raise
    result = tr(op, **request)
    if op in READBACK_OPS and result.get("resultUncertain"):
        # The script already read back once without resending; finish the same judgement here.
        return key, _readback(s, key, todo_id, op, request, tr, result)
    state = _classify(result)
    receipt = {"rook": op, **{k: v for k, v in result.items() if k not in ("task", "details")}}
    if state == "unknown":
        receipt["reconcile"] = "rook-reconcile " + key
    _settle(s, key, state, receipt)
    if state == "confirmed":
        refresh(s, todo_id, tr, wrote=request if first else None)
    return key, {"action": key, "state": state, "receipt": receipt}


def _settle(s, key, state, receipt):
    with s.tx(allow_frozen=True):
        a = s.row("SELECT state FROM actions WHERE id=?", (key,))
        if not a or a["state"] != "unknown":
            raise Conflict("only in-flight Rook actions can be settled")
        s.db.execute("UPDATE actions SET state=?,receipt=?,updated=? WHERE id=?", (state, encode(receipt), now(), key))


def _readback(s, key, todo_id, op, request, tr, first=None):
    """Judge an uncertain PATCH only from a readback; never resend it.

    holds and revision base+1: our CAS write is the only write since base. holds later: the target is in
    effect, authorship indeterminate. Not holding at base: not observed, may still land (stays unknown).
    Not holding after base: superseded; whether ours applied first is indeterminate.
    """
    d = _read(tr, request["taskId"])
    if d.get("error"):
        return {"action": key, "state": "unknown", "observed": _error(d), "first": first}
    base = request["revision"]
    reached = holds(d, request) if op == "updateTaskDetails" else d["task"]["status"] == "todo"
    if d["revision"] <= base:
        return {"action": key, "state": "unknown", "observed": {"revision": d["revision"], "readback": "not observed; may still land"}}
    if reached:
        state, outcome = "confirmed", "applied" if d["revision"] == base + 1 else "target holds; authorship indeterminate"
    else:
        state, outcome = "absent", "superseded; whether this write applied first is indeterminate"
    receipt = {"rook": op, "readback": outcome, "revision": d["revision"], "base": base, "resent": False}
    _settle(s, key, state, receipt)
    with s.tx():
        if s.row("SELECT 1 FROM rook_tasks WHERE todo_id=?", (todo_id,)):
            _observe(s, todo_id, d)
    return {"action": key, "state": state, "receipt": receipt}


def update(s, generation, todo_id, changes, tr, wake_id=None):
    """Full-DTO read-modify-write of Rook details at the current revision, then full readback.

    An automatic Chief records progress (plan, evidence). It cannot edit the user's Spec fields. Ask the user instead.
    """
    if generation is not None and set(changes) & set(USER_SPEC):
        raise Conflict("an automatic Chief cannot change the user's Rook Spec fields (%s); ask the user"
                       % ", ".join(sorted(set(changes) & set(USER_SPEC))))
    check_lengths(changes)
    if set(changes) - set(DETAIL_KEYS) - {"description"}:
        raise Conflict("updatable Rook fields: description, " + ", ".join(DETAIL_KEYS))
    r = link(s, todo_id)
    if not r:
        raise Conflict("this Todo has no Rook Task")
    d = _read(tr, r["task_id"])
    if d.get("error"):
        with s.tx():
            _unavailable(s, todo_id, _error(d))
        raise Conflict("cannot read Rook details before update: " + _error(d))
    request = {"taskId": r["task_id"], "revision": d["revision"], **{k: d["details"][k] for k in DETAIL_KEYS}, **changes}
    return _write(s, generation, todo_id, wake_id, "updateTaskDetails", request, tr)[1]


def act(s, generation, todo_id, op_name, tr, wake_id=None, text=None, link_url=None, reply_to=None, reviewer=None):
    """One native Rook collaboration write at the freshly read revision."""
    op = OPS.get(op_name)
    if not op:
        raise Conflict("unknown Rook operation; use " + ", ".join(OPS))
    r = link(s, todo_id)
    if not r:
        raise Conflict("this Todo has no Rook Task")
    refresh(s, todo_id, tr)
    r = link(s, todo_id)
    if r["error"]:
        raise Conflict("cannot %s: Rook RK-%s is unavailable (%s)" % (op_name, r["task_id"], r["error"]))
    request = {"taskId": r["task_id"], "revision": r["revision"]}
    for k, v in (("text", text), ("link", link_url), ("replyTo", reply_to), ("reviewer", reviewer)):
        if v is not None:
            request[k] = v
    request["requestId"] = request_id(todo_id, op, request)
    return _write(s, generation, todo_id, wake_id, op, request, tr)[1]


def _replay_allowed(s, a, intent):
    """Replays keep the original account, Todo scope and Chief authority, or they do not happen."""
    if intent.get("account") != account(s)["username"]:
        raise Conflict("this Rook write was made as %s; it is never replayed under another account" % intent.get("account"))
    if s.profile()["mode"] != "auto":
        raise Conflict("Chief is not in automatic mode; no Rook replay")
    t = s.todo(a["todo_id"])
    need = {"rook"} | ({"accept"} if intent["op"] in REVIEW_OPS else set())
    if not s.ready(t) or not need <= set(t["authority"]):
        raise Conflict("the Todo no longer authorizes this Rook write; settle it with readback or user evidence")


def reconcile(s, action_id, tr):
    """Unknown collaboration writes replay the exact request; details or plan PATCH is only read back."""
    if s.row("SELECT id FROM rook_intents WHERE id=?", (action_id,)):
        raise Conflict("this is a create intent; continue it with rook-advance")
    a = s.row("SELECT * FROM actions WHERE id=? AND kind='rook'", (action_id,))
    if not a:
        raise Conflict("unknown Rook action")
    if a["state"] != "unknown":
        return {"action": action_id, "state": a["state"], "receipt": decode(a["receipt"])}
    intent = decode(a["intent"])
    op, request = intent["op"], intent["request"]
    if op in READBACK_OPS:
        return _readback(s, action_id, a["todo_id"], op, request, tr)
    _replay_allowed(s, a, intent)
    result = tr(op, **request)
    state = _classify(result)
    if state == "absent" and result.get("error") not in NOT_APPLIED:
        # Auth, DNS or permission failures on a replay say nothing about the first call.
        return {"action": action_id, "state": "unknown", "observed": result}
    if state == "unknown":
        return {"action": action_id, "state": "unknown", "observed": result}
    receipt = {"rook": op, "replayed": True, **{k: v for k, v in result.items() if k not in ("task", "details")}}
    _settle(s, action_id, state, receipt)
    if state == "confirmed":
        refresh(s, a["todo_id"], tr)
    return {"action": action_id, "state": state, "receipt": receipt}


def _desired(spec):
    details = spec.get("details")
    if not isinstance(details, dict) or set(details) != set(DETAIL_KEYS) - {"projectId"}:
        raise Conflict("details must be the full DTO: criteria, plan, priority, relatedUrl, evidence")
    project = spec.get("projectId", "")
    fields = {"title": spec.get("title"), "description": spec.get("description", ""), "projectId": project, **details}
    check_lengths(fields)
    authority = spec.get("authority", [])
    if not isinstance(authority, list) or not set(authority) <= AUTHORITY:
        raise Conflict("authority must name delegated scopes from " + ", ".join(sorted(AUTHORITY)))
    labels = spec.get("labelIds")
    if labels is not None and (not isinstance(labels, list) or not all(isinstance(x, str) for x in labels)):
        raise Conflict("labelIds must be strings")
    if not isinstance(spec.get("message"), str):
        raise Conflict("message: the user's delegation group input id is required")
    return {"message": spec["message"], "title": spec["title"], "description": fields["description"], "projectId": project,
            "labelIds": labels, "details": {**details, "projectId": project}, "authority": authority,
            "priority": int(spec.get("priority", 0)), "depends_on": list(spec.get("depends_on") or [])}


def create(s, generation, spec, tr, wake_id=None):
    """Persist the delegated Rook Task as a control intent, then advance it to a dispatchable formal Todo."""
    desired = _desired(spec)
    user = account(s)["username"]
    request = {"title": desired["title"], "description": desired["description"], "status": "planning",
               "projectId": desired["projectId"], **({"labelIds": desired["labelIds"]} if desired["labelIds"] is not None else {})}
    intent_id = request_id(user, "createTask", desired)
    request["requestId"] = intent_id
    with s.tx():
        s.check_generation(generation)
        if wake_id:
            w = s.row("SELECT * FROM wakes WHERE id=?", (wake_id,))
            if not w or w["generation"] != generation or w["state"] != "running":
                raise Conflict("wake is not running")
        elif s.open_wake():
            raise Conflict("an open automatic wake must be claimed before acting")
        desired["source"] = delegated(s, desired["message"], desired["authority"])
        if len(desired["source"]) > ACTIVITY_TEXT_LIMIT:
            raise Conflict("the user's delegation is %d chars; a Rook activity message is limited to %d and is never "
                           "truncated; split the delegation or keep the full text in a canonical https document"
                           % (len(desired["source"]), ACTIVITY_TEXT_LIMIT))
        s._dependencies("RK-new", desired["depends_on"])
        if not s.row("SELECT id FROM rook_intents WHERE id=?", (intent_id,)):
            s.db.execute("INSERT INTO rook_intents(id,username,desired,request,state,generation,wake_id,created,updated)"
                         " VALUES(?,?,?,?,'prepared',?,?,?,?)",
                         (intent_id, user, encode(desired), encode(request), generation, wake_id, now(), now()))
    return advance(s, generation, intent_id, tr, wake_id)


def _intent(s, intent_id):
    i = s.row("SELECT * FROM rook_intents WHERE id=?", (intent_id,))
    if not i:
        raise Conflict("unknown Rook create intent")
    return {**i, "desired": decode(i["desired"]), "request": decode(i["request"]), "receipt": decode(i["receipt"])}


def _mark(s, intent_id, state, receipt=None, **fields):
    sets = ",".join(k + "=?" for k in fields)
    s.db.execute("UPDATE rook_intents SET state=?,receipt=COALESCE(?,receipt),updated=?" + ("," + sets if sets else "") + " WHERE id=?",
                 (state, encode(receipt) if receipt is not None else None, now(), *fields.values(), intent_id))


def _source_mark(s, intent_id, fields):
    """Merge one source-step fact into the create intent's receipt; the create receipt stays."""
    with s.tx():
        i = _intent(s, intent_id)
        receipt = dict(i["receipt"] or {})
        receipt["source"] = {**(receipt.get("source") or {}), **fields}
        _mark(s, intent_id, i["state"], receipt)


def _source_step(s, intent_id, i, tr, generation, wake_id):
    """Post the user's verbatim delegation as the Task's provenance, once, through the action ledger.

    The words are persisted locally as the goal; Rook must carry them too. A pending request is
    resent as the exact same bytes, so the server's requestId lookup returns the first activity
    instead of a duplicate. Returns None once confirmed, otherwise the shape advance returns.
    """
    source = i["desired"]["source"]
    sha = hashlib.sha256(source.encode()).hexdigest()
    src = (i["receipt"] or {}).get("source") or {}
    if src.get("state") == "confirmed" and src.get("sha256") == sha:
        return None
    todo_id = "RK-%s" % i["task_id"]
    d = _read(tr, i["task_id"])
    if d.get("error"):
        with s.tx():
            _unavailable(s, todo_id, _error(d))
        return {"intent": intent_id, "state": i["state"], "todo": todo_id, "unavailable": _error(d)}
    with s.tx():
        _observe(s, todo_id, d)
    request = src.get("request")
    if not request:
        request = {"taskId": i["task_id"], "revision": d["revision"], "text": source,
                   "requestId": request_id(intent_id, "source", sha, d["revision"])}
        _source_mark(s, intent_id, {"state": "pending", "sha256": sha, "base": d["revision"], "request": request})
    else:
        # A previous run may have settled the write and died before recording the marker.
        for a in s.rows("SELECT receipt,intent FROM actions WHERE todo_id=? AND kind='rook' AND state='confirmed'", (todo_id,)):
            if ((decode(a["intent"]) or {}).get("request") or {}).get("requestId") == request["requestId"]:
                _source_mark(s, intent_id, {"state": "confirmed", "activity": (decode(a["receipt"]) or {}).get("eventId"),
                                            "sha256": sha, "base": request["revision"], "request": None})
                return None
    step = _write(s, generation, todo_id, wake_id, "messageTask", request, tr)[1]
    if step["state"] == "confirmed":
        _source_mark(s, intent_id, {"state": "confirmed", "activity": step["receipt"].get("eventId"),
                                    "sha256": sha, "base": request["revision"], "request": None})
        return None
    if step["state"] == "absent":
        # A definite rejection or a pre-delivery DNS failure: not applied, so a later attempt may
        # form a fresh request at the then-current revision.
        _source_mark(s, intent_id, {"state": "absent", "request": None})
    return {"intent": intent_id, "state": i["state"], "todo": todo_id, "step": step}


def advance(s, generation, intent_id, tr, wake_id=None):
    """Idempotent: create (replaying the same requestId and payload) -> full details -> plan confirmed -> ready.

    Each step is decided from the persisted intent and the current Rook readback, so a crash at any
    point resumes without losing the desired Spec and without a second Task.
    """
    i = _intent(s, intent_id)
    if i["username"] != account(s)["username"]:
        raise Conflict("this create intent belongs to Rook account %s; it is never replayed under another" % i["username"])
    if i["state"] in ("prepared", "unknown", "absent"):
        # absent: Rook definitely refused or never received it; the same requestId and payload are retried.
        replay = i["state"] == "unknown"
        with s.tx():
            s.check_generation(generation)
            _mark(s, intent_id, "unknown")
        result = tr("createTask", **i["request"])
        state = _classify(result)
        if state == "confirmed":
            task = result["task"]
            with s.tx():
                todo_id = _new_todo(s, task, i["desired"]["source"], i["desired"])
                _mark(s, intent_id, "created", {"task": result["taskId"], "revision": task["revision"]},
                      task_id=task["id"], created_revision=task["revision"])
        else:
            receipt = {"rook": "createTask", **result}
            if state == "absent" and replay:
                # A failed replay never proves the first call missed; list same-title Tasks for the user.
                found = tr("listTasks", q=i["request"]["title"], mine=True)
                receipt["candidates"] = ["RK-%s" % x["id"] for x in found.get("items") or [] if x.get("title") == i["request"]["title"]]
                state = "unknown"
            with s.tx():
                _mark(s, intent_id, state, receipt)
            return {"intent": intent_id, "state": state, "receipt": receipt}
    i = _intent(s, intent_id)
    if i["state"] == "ready":
        return {"intent": intent_id, "state": "ready", "todo": "RK-%s" % i["task_id"], "link": show(s, "RK-%s" % i["task_id"])}
    todo_id = "RK-%s" % i["task_id"]
    target = {**i["desired"]["details"], "description": i["desired"]["description"]}
    open_action = s.row("SELECT id FROM actions WHERE todo_id=? AND state IN ('prepared','unknown')", (todo_id,))
    if open_action:
        return {"intent": intent_id, "state": i["state"], "todo": todo_id, "blocked": "reconcile Rook action " + open_action["id"]}
    blocked = _source_step(s, intent_id, i, tr, generation, wake_id)
    if blocked:
        return blocked
    with s.tx():
        # Our provenance write is one action, so the Task is now at base+1. It counts as ours only
        # if base is still the creation revision; otherwise someone else wrote first and the
        # creation guard below stays in force.
        src = (_intent(s, intent_id)["receipt"] or {}).get("source") or {}
        if src.get("state") == "confirmed" and src.get("base") == i["created_revision"]:
            i["created_revision"] = src["base"] + 1
            _mark(s, intent_id, "created", created_revision=i["created_revision"])
    for _ in range(4):  # details, plan, ready, and one more when a poll came in between
        open_action = s.row("SELECT id FROM actions WHERE todo_id=? AND state IN ('prepared','unknown')", (todo_id,))
        if open_action:
            return {"intent": intent_id, "state": i["state"], "todo": todo_id, "blocked": "reconcile Rook action " + open_action["id"]}
        d = _read(tr, i["task_id"])
        if d.get("error"):
            with s.tx():
                _unavailable(s, todo_id, _error(d))
            return {"intent": intent_id, "state": i["state"], "todo": todo_id, "unavailable": _error(d)}
        with s.tx():
            _observe(s, todo_id, d)
        r = link(s, todo_id)
        # The desired Spec, or a Spec the Chief explicitly read and confirmed at this version.
        if not (holds(d, target) and d["task"]["title"].strip() == i["desired"]["title"].strip()) and r["confirmed"] != version(r):
            if d["revision"] != i["created_revision"]:
                reason = "the Rook Task changed after creation; read it and confirm or update it explicitly"
                with s.tx():
                    _mark(s, intent_id, "blocked", {"reason": reason, "revision": d["revision"]})
                return {"intent": intent_id, "state": "blocked", "todo": todo_id, "reason": reason}
            request = {"taskId": i["task_id"], "revision": d["revision"], **target}
            step = _write(s, generation, todo_id, wake_id, "updateTaskDetails", request, tr, first=True)[1]
        elif d["task"]["status"] == "planning":
            step = _write(s, generation, todo_id, wake_id, "confirmTaskPlan", {"taskId": i["task_id"], "revision": d["revision"]}, tr)[1]
        else:
            with s.tx():
                if not _observe(s, todo_id, d, confirm=True):
                    continue  # a poll saw a later revision meanwhile; judge that one
                # Dependencies gate dispatch, not the Spec setup above.
                deps = s._dependencies(todo_id, i["desired"]["depends_on"])
                s.db.execute("UPDATE todos SET depends_on=? WHERE id=?", (encode(deps), todo_id))
                receipt = {**(_intent(s, intent_id)["receipt"] or {}),
                           "task": todo_id, "revision": d["revision"], "status": d["task"]["status"]}
                _mark(s, intent_id, "ready", receipt)
            return {"intent": intent_id, "state": "ready", "todo": todo_id, "link": show(s, todo_id)}
        if step["state"] != "confirmed":
            return {"intent": intent_id, "state": i["state"], "todo": todo_id, "step": step}
    return {"intent": intent_id, "state": i["state"], "todo": todo_id, "blocked": "no convergence after four steps"}


def poll(s, tr=None, force=False):
    """Driver step. No Rook change and no new decision-worthy activity write nothing that wakes the Chief."""
    stamp = now()
    due = s.row("SELECT * FROM timers WHERE id='rook.poll' AND cancelled=0 AND fired=0" + ("" if force else " AND due<=?"),
                () if force else (stamp,))
    if not due:
        return None
    acct = account(s)
    tr = tr or RookChat(acct)
    seen = []
    # A single malformed/stale Rook task must not stop the profile poll. Keep the
    # failure on that task and continue the rest of the batch; the next tick can
    # retry it after the underlying task or transport is repaired.
    rows = s.rows("SELECT r.*, COALESCE(t.project, '') AS worktree FROM rook_tasks r "
                  "JOIN todos t ON t.id=r.todo_id WHERE t.status<>'cancelled'")
    for r in rows:
        try:
            seen.append(_poll_one(s, tr, r))
        except Exception as exc:
            todo_id = r["todo_id"]
            reason = "poll_error:%s:%s" % (type(exc).__name__, str(exc)[:300])
            try:
                with s.tx():
                    _unavailable(s, todo_id, reason)
            except Exception:
                # Preserve the original task failure and keep the profile alive
                # even when its error projection is itself unavailable.
                pass
            seen.append({"todo": todo_id, "error": reason})
    with s.tx():
        s.db.execute("UPDATE timers SET due=? WHERE id='rook.poll' AND cancelled=0", (stamp + acct["interval"],))
    return seen


def _own_events(s, todo_id):
    """Activity ids this Chief's own confirmed Rook writes created; the same SSO used by the human is not a filter."""
    ids = set()
    for a in s.rows("SELECT receipt FROM actions WHERE todo_id=? AND kind='rook' AND state='confirmed'", (todo_id,)):
        receipt = decode(a["receipt"]) or {}
        if receipt.get("eventId") is not None:
            ids.add(receipt["eventId"])
        if receipt.get("rook") == "confirmTaskPlan":
            # Rook returns no event id for it; a plan is confirmed once, and the ledger says it was this Chief.
            ids.add("plan_confirmed")
    return ids


def _rook_result(tr, value):
    return {**value, "receipt": tr.receipt()}


def _poll_one(s, tr, r):
    todo_id, task_id = r["todo_id"], r["task_id"]
    worktree = r["worktree"] if "worktree" in r.keys() else ""
    tr = tr.for_task(worktree) if hasattr(tr, "for_task") else tr
    t = tr("getTask", taskId=task_id)
    if t.get("error"):
        with s.tx():
            _unavailable(s, todo_id, _error(t))
        return _rook_result(tr, {"todo": todo_id, "error": _error(t)})
    cursor, items, err = _activity_end(tr, task_id, r["cursor"])
    d = None
    if not err and (t["task"]["revision"] != r["revision"] or not r["details"]):
        d = _read(tr, task_id)
        err = _error(d) if d.get("error") else None
    if err:
        with s.tx():
            _unavailable(s, todo_id, err)
        return _rook_result(tr, {"todo": todo_id, "error": err})
    own = _own_events(s, todo_id)
    events = []
    with s.tx():
        latest = s.row("SELECT cursor,task_id FROM rook_tasks WHERE todo_id=?", (todo_id,))
        if not latest or latest["task_id"] != task_id or latest["cursor"] != r["cursor"]:
            return _rook_result(tr, {"todo": todo_id, "skipped": "link changed during poll"})
        if d:
            _observe(s, todo_id, d, cursor=cursor)
        else:
            s.db.execute("UPDATE rook_tasks SET cursor=?,observed=?,error=NULL WHERE todo_id=?", (cursor, now(), todo_id))
        for item in items:
            if item.get("kind") not in WAKE_KINDS or item["id"] in own or item["kind"] in own:
                continue
            s._event("rook:%s:%s" % (task_id, item["id"]), todo_id, "rook.activity",
                     {"task": "RK-%s" % task_id, "activity": item["id"], "kind": item["kind"], "author": item.get("author"),
                      "authorKind": item.get("authorKind"), "replyTo": item.get("replyTo"), "link": item.get("link"),
                      "text": item.get("text"), "createdAt": item.get("createdAt"),
                      # Rook: a delivery still awaiting accept/return at read time.
                      "awaitingReview": bool(item.get("pending"))})
            events.append(item["kind"])
    return _rook_result(tr, {"todo": todo_id, "revision": t["task"]["revision"], "cursor": cursor, "events": events})
