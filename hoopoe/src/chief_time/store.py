"""Chief durable state. SQLite owns transitions; hc owns real execution facts."""
from contextlib import contextmanager, nullcontext
from pathlib import Path
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import time
import uuid


class Conflict(RuntimeError):
    pass


# rook: create/link/update the Rook Task and its collaboration writes; accept: Rook accept/return.
AUTHORITY={"send","launch","worktree","merge","rook","accept","retire","environment","permission"}
# herdr-tools binds these approvals to one native tool call by exact command.
PERMISSION_TOOLS=("Bash","exec")
GRANT_TARGET=("host","runtime","home","claude_dir","operation")

# v10 has no decision-kind column. Every new Ask carries an invisible Markdown
# marker in its basis. The wording fallback is only for legacy rows without a
# marker; a marked product Ask survives even when its question says "merge".
MERGE_MARKER="<!-- chief:decision=merge -->"
PRODUCT_MARKER="<!-- chief:decision=product -->"
# On a product question about what to change in the current candidate; the user's repair request answers it.
REPAIR_MARKER="<!-- chief:decision=repair -->"
MERGE_ASK=re.compile(r"(?i)\bmerge\b|合入|合并")
# v13 keeps Goal revision bindings in the delivery records. Older Profiles are not migrated.
SCHEMA_VERSION=15


def now():
    return time.time()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def without_route(binding):
    return {k: v for k, v in binding.items() if k != "route_epoch"}


def route_epoch(binding):
    # Rows bound before first binds carried an epoch get a derived one: rewriting their
    # binding would cancel queued sends that pin it, and every route change stores a new epoch.
    return binding.get("route_epoch") or "legacy:" + hashlib.sha256(encode(binding).encode()).hexdigest()[:32]


def native_prompt(card):
    prompt=card.get("prompt") or {}
    bound={"binding":card.get("binding"),"request":card.get("request_id"),"call":prompt.get("native_call_id")}
    if card.get("state")!="ready" or not bound["call"]:
        raise Conflict("only a ready prompt bound to one native call can be decided")
    if prompt.get("kind")=="approval" and prompt.get("tool") in PERMISSION_TOOLS:
        return {**bound,"tool":prompt["tool"],"command":prompt["command"]}
    if prompt.get("kind")=="question":
        questions=[{"id":q["id"],"header":q["header"],"text":q["text"],"options":[o["label"] for o in q["options"]],
                    "multiSelect":q["multi_select"],"allowOther":prompt["supports_other"]} for q in prompt["questions"]]
        return {**bound,"tool":"question","command":json.dumps(questions,ensure_ascii=False,separators=(",",":"))}
    raise Conflict("only a Bash or exec approval, or a question, can be decided")


def decode(value):
    return json.loads(value) if value else None


def native_key(value):
    import re
    m=re.fullmatch(r"(claude|codex):(id|thread):([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",value or "",re.I)
    return m.group(1).lower()+":id:"+m.group(3).lower() if m else None


ENGINE="engine.json"


def engine(root):
    path=Path(root)/ENGINE
    if not path.exists():return "native"
    try:value=json.loads(path.read_text())["engine"]
    except (OSError,ValueError,TypeError,KeyError) as e:raise Conflict("unreadable "+ENGINE+"; repair it before managing this Profile") from e
    if value not in ("native","superagent"):raise Conflict("unknown engine in "+ENGINE+": "+str(value))
    return value


SCHEMA = """
CREATE TABLE IF NOT EXISTS chief (
  slot INTEGER PRIMARY KEY CHECK(slot=1), id TEXT NOT NULL,
  generation INTEGER NOT NULL DEFAULT 0,
  mode TEXT NOT NULL CHECK(mode IN ('auto','manual','stopped')),
  binding TEXT, health TEXT NOT NULL DEFAULT 'unbound', observed_at REAL, activated_at REAL,
  native_session TEXT, worktree TEXT NOT NULL DEFAULT '', transfer_id TEXT
);
CREATE TABLE IF NOT EXISTS topics (
  id TEXT PRIMARY KEY, goal TEXT NOT NULL, brief TEXT NOT NULL DEFAULT '',
  cursor INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS todos (
  id TEXT PRIMARY KEY, priority INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL CHECK(status IN ('pending','active','reviewing','blocked','completed','cancelled')),
  mode TEXT NOT NULL CHECK(mode IN ('auto','manual','paused')),
  revision INTEGER NOT NULL DEFAULT 1, next_action TEXT NOT NULL,
  evidence TEXT NOT NULL DEFAULT '[]', decision TEXT, updated REAL NOT NULL,
  project TEXT NOT NULL DEFAULT '',
  depends_on TEXT NOT NULL DEFAULT '[]', decision_id TEXT, decision_basis TEXT,
  decision_answer TEXT, topic_id TEXT REFERENCES topics(id),
  reopened REAL -- when a completed Todo was last taken back; earlier evidence no longer accepts it
);
CREATE TABLE IF NOT EXISTS workers (
  todo_id TEXT NOT NULL REFERENCES todos(id), address TEXT NOT NULL UNIQUE,
  binding TEXT NOT NULL, observed TEXT, progress_at REAL NOT NULL,
  worktree TEXT NOT NULL DEFAULT '', joined_at REAL,
  worker_id TEXT, native_session TEXT, route_state TEXT NOT NULL DEFAULT 'bound',
  PRIMARY KEY(todo_id,address)
);
CREATE TABLE IF NOT EXISTS wakes (
  id TEXT PRIMARY KEY, generation INTEGER NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('sending','awaiting','uncertain','running','settled','abandoned')),
  created REAL NOT NULL, updated REAL NOT NULL, receipt TEXT, summary TEXT,
  claim_turn INTEGER, claimed INTEGER NOT NULL DEFAULT 0, recoveries INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_wake ON wakes((1))
 WHERE state IN ('sending','awaiting','uncertain','running');
CREATE TABLE IF NOT EXISTS inbox (
  id TEXT PRIMARY KEY, todo_id TEXT REFERENCES todos(id), kind TEXT NOT NULL,
  payload TEXT NOT NULL, created REAL NOT NULL, wake_id TEXT REFERENCES wakes(id),
  settled INTEGER NOT NULL DEFAULT 0, disposition TEXT, topic_id TEXT REFERENCES topics(id)
);
CREATE TABLE IF NOT EXISTS timers (
  id TEXT PRIMARY KEY, todo_id TEXT REFERENCES todos(id), due REAL NOT NULL,
  payload TEXT NOT NULL, fired INTEGER NOT NULL DEFAULT 0,
  cancelled INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS actions (
  id TEXT PRIMARY KEY, wake_id TEXT REFERENCES wakes(id), todo_id TEXT NOT NULL REFERENCES todos(id),
  generation INTEGER NOT NULL, revision INTEGER NOT NULL, goal_revision INTEGER, kind TEXT NOT NULL,
  target TEXT NOT NULL, intent TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('prepared','unknown','confirmed','absent','cancelled')),
  receipt TEXT, updated REAL NOT NULL, association TEXT,
  sender TEXT NOT NULL DEFAULT 'chief', created REAL,
  worker_id TEXT, native_session TEXT, rook_spec TEXT
);
CREATE TABLE IF NOT EXISTS environment_grants (
  id TEXT PRIMARY KEY, todo_id TEXT NOT NULL REFERENCES todos(id), host TEXT NOT NULL, runtime TEXT NOT NULL,
  home TEXT NOT NULL, claude_dir TEXT NOT NULL, operation TEXT NOT NULL, version TEXT NOT NULL,
  fingerprint TEXT NOT NULL, created REAL NOT NULL, revoked REAL
);
CREATE TABLE IF NOT EXISTS mr_grants (
  todo_id TEXT PRIMARY KEY REFERENCES todos(id),
  host TEXT NOT NULL, project TEXT NOT NULL, required_checks TEXT NOT NULL,
  created REAL NOT NULL, revoked REAL
);
CREATE TABLE IF NOT EXISTS outbox (
  id TEXT PRIMARY KEY, todo_id TEXT REFERENCES todos(id),
  kind TEXT NOT NULL, body TEXT NOT NULL, created REAL NOT NULL,
  seen INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS group_inputs (
  id TEXT PRIMARY KEY, body TEXT NOT NULL, created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS group_streams (
  member TEXT PRIMARY KEY, session_id TEXT NOT NULL, path TEXT NOT NULL,
  format TEXT NOT NULL, cursor INTEGER NOT NULL DEFAULT 0,
  inode TEXT NOT NULL DEFAULT '', relation TEXT
);
CREATE TABLE IF NOT EXISTS group_native (
  id TEXT PRIMARY KEY, member TEXT NOT NULL, todo_id TEXT REFERENCES todos(id),
  role TEXT NOT NULL, address TEXT NOT NULL, session_id TEXT,
  kind TEXT NOT NULL, body TEXT NOT NULL, source TEXT NOT NULL,
  relation TEXT, created REAL NOT NULL, captured REAL NOT NULL, worker_id TEXT
);
CREATE INDEX IF NOT EXISTS group_native_time ON group_native(created,id);
-- Business projection only: execution truth remains SuperAgent EventLog/Effect receipts.
CREATE TABLE IF NOT EXISTS dispatches (
  id TEXT PRIMARY KEY, todo_id TEXT NOT NULL REFERENCES todos(id),
  goal_revision INTEGER,
  attempt INTEGER NOT NULL DEFAULT 1, retry_of TEXT,
  worker_id TEXT, target TEXT NOT NULL, candidate_sha TEXT,
  run_id TEXT, receipt_id TEXT,
  state TEXT NOT NULL CHECK(state IN ('prepared','dispatched','running','succeeded','failed','unknown','cancelled')),
  created REAL NOT NULL, updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS dispatches_todo_time ON dispatches(todo_id,created,id);
CREATE TABLE IF NOT EXISTS binding_history (
  id TEXT PRIMARY KEY, member_id TEXT NOT NULL, todo_id TEXT,
  binding TEXT NOT NULL, native_session TEXT, joined_at REAL, retired_at REAL NOT NULL,
  reason TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS binding_history_member ON binding_history(member_id);
CREATE TABLE IF NOT EXISTS launch_profiles (
  name TEXT PRIMARY KEY, argv TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
  id TEXT PRIMARY KEY, todo_id TEXT NOT NULL REFERENCES todos(id), question TEXT NOT NULL,
  basis TEXT NOT NULL, options TEXT NOT NULL DEFAULT '[]', created REAL NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('open','answered','superseded')), answer TEXT, updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS memory (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, scope TEXT NOT NULL,
  body TEXT NOT NULL, source TEXT NOT NULL, updated REAL NOT NULL,
  active INTEGER NOT NULL DEFAULT 1
);
-- The latest keyed write of each Todo and the revision it produced (an idempotency key's stored outcome).
-- Additive: a Store that predates it ignores it, so it needs no schema version.
CREATE TABLE IF NOT EXISTS todo_writes (
  todo_id TEXT PRIMARY KEY REFERENCES todos(id) ON DELETE CASCADE,
  write_key TEXT NOT NULL, revision INTEGER NOT NULL
);
"""


# A quiet settlement has no wake outbox entry. Only pure inspection events
# qualify; a user/worker/decision event or an effect is never routine patrol.
# Reuse the durable journal rather than classify the model's prose.
QUIET_PATROL_WAKES = """SELECT w.id FROM wakes w
 WHERE w.state='settled'
 AND NOT EXISTS (SELECT 1 FROM outbox o WHERE o.id='wake:'||w.id)
 AND NOT EXISTS (SELECT 1 FROM actions a WHERE a.wake_id=w.id)
 AND EXISTS (SELECT 1 FROM inbox i WHERE i.wake_id=w.id)
 AND NOT EXISTS (SELECT 1 FROM inbox i WHERE i.wake_id=w.id
                 AND i.kind NOT IN ('timer.due','worker.inspect'))"""


def environment_evidence_matches(grant, evidence):
    return all(evidence.get(k)==grant[k] for k in ("host","home","claude_dir","version","fingerprint"))


class Store:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        # The state directory is personal data, not a repository or shared workspace.
        if self.root.stat().st_mode & 0o077:
            raise Conflict("state directory must be private (chmod 700)")
        self.db = sqlite3.connect(self.root / "chief.db", timeout=10, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        current = self.db.execute("PRAGMA user_version").fetchone()[0]
        if current not in (0, SCHEMA_VERSION):
            self.close()
            raise Conflict("state schema is newer than this Chief" if current > SCHEMA_VERSION else
                           "this Profile uses schema %d and is not migrated; open it with the Hoopoe release that wrote it" % current)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        from . import acceptance, goal, lifecycle, delivery, rook, schema11, worker_inbox
        self.cache_error = None
        self.db.executescript(SCHEMA+goal.DDL+acceptance.DDL+lifecycle.DDL+delivery.DDL+rook.DDL+worker_inbox.DDL)
        with self.tx(allow_frozen=True):
            if self.db.execute("PRAGMA user_version").fetchone()[0]==0:
                for statement in schema11.statements():
                    self.db.execute(statement)
                self.db.execute("PRAGMA user_version="+str(SCHEMA_VERSION))
            self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS workers_logical_id ON workers(worker_id)")
            self.db.execute("INSERT OR IGNORE INTO chief(slot,id,mode) VALUES(1,?,'stopped')",
                            (uuid.uuid4().hex,))
        try:
            schema11.rebuild_cache(self.root,self.db)
        except (OSError,ValueError,Conflict) as e:
            # SQLite is authoritative; a broken cache is repaired by the next
            # artifact-rebuild or a later open, never by undoing the database.
            self.cache_error=str(e)
        os.chmod(self.root / "chief.db", 0o600)

    def close(self):
        self.db.close()

    @contextmanager
    def tx(self,allow_frozen=False):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if not allow_frozen and self.db.execute("SELECT transfer_id FROM chief WHERE slot=1").fetchone()[0]:
                raise Conflict("profile exported; source is fenced")
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        else:
            self.db.execute("COMMIT")

    def row(self, query, args=()):
        row = self.db.execute(query, args).fetchone()
        return dict(row) if row else None

    def rows(self, query, args=()):
        return [dict(r) for r in self.db.execute(query, args)]

    def profile(self):
        r = self.row("SELECT * FROM chief WHERE slot=1")
        r["binding"] = decode(r["binding"])
        return r

    def open_wake(self):
        return self.row("SELECT * FROM wakes WHERE state IN ('sending','awaiting','uncertain','running')")

    def topics(self):
        return self.rows("SELECT * FROM topics ORDER BY updated DESC,id")

    def topic(self, topic_id):
        r = self.row("SELECT * FROM topics WHERE id=?", (topic_id,))
        if not r:
            raise Conflict("unknown topic: " + topic_id)
        r["todos"] = [x["id"] for x in self.rows(
            "SELECT id FROM todos WHERE topic_id=? ORDER BY priority DESC,updated DESC,id", (topic_id,))]
        return r

    def create_topic(self, topic_id, goal, brief="", generation=None):
        if not topic_id.strip() or not goal.strip():
            raise Conflict("topic id and goal are required")
        if generation is not None:
            raise Conflict("an automatic Chief cannot create a Topic direction; ask the user")
        with self.tx():
            if self.row("SELECT id FROM topics WHERE id=?", (topic_id,)):
                raise Conflict("topic id already used")
            self.db.execute("INSERT INTO topics(id,goal,brief,cursor,created,updated) VALUES(?,?,?,0,?,?)",
                            (topic_id, goal, brief, now(), now()))
        return self.topic(topic_id)

    def change_topic(self, topic_id, brief=None, goal=None, generation=None):
        if goal is not None and not goal.strip():
            raise Conflict("topic goal cannot be empty")
        with self.tx():
            t = self.topic(topic_id)
            if brief is None and goal is None:
                raise Conflict("nothing to change")
            if goal is not None and generation is not None:
                raise Conflict("an automatic Chief cannot change the user's Topic direction; use ask")
            self.db.execute("UPDATE topics SET goal=?,brief=?,updated=? WHERE id=?",
                            (t["goal"] if goal is None else goal, t["brief"] if brief is None else brief, now(), topic_id))
        return self.topic(topic_id)

    def topic_events(self, topic_id, advance=False):
        """Since last turn: this Topic's inbox events after its persisted cursor."""
        t = self.topic(topic_id)
        rows = self.rows("SELECT i.rowid AS seq,i.* FROM inbox i WHERE i.topic_id=? AND i.rowid>? ORDER BY i.rowid",
                         (topic_id, t["cursor"]))
        for r in rows:
            r["payload"] = decode(r["payload"])
        if advance and rows:
            with self.tx():
                self.db.execute("UPDATE topics SET cursor=? WHERE id=?", (rows[-1]["seq"], topic_id))
        return rows

    def todo(self, todo_id):
        r = self.row("SELECT * FROM todos WHERE id=?", (todo_id,))
        if not r:
            raise Conflict("unknown todo: " + todo_id)
        for k in ("evidence", "depends_on", "decision_answer"):
            r[k] = decode(r[k])
        from . import acceptance, goal
        r.update(goal.fields(self,todo_id))
        r["unmet_dependencies"]=[d for d in r["depends_on"] if self.row("SELECT status FROM todos WHERE id=?",(d,))["status"]!="completed"]
        from .rook import summary
        r["rook"]=summary(self,self.row("SELECT * FROM rook_tasks WHERE todo_id=?",(todo_id,)))
        r["criterion_evidence"]=acceptance.read(self,r)
        asked=self.row("SELECT kind FROM decisions WHERE id=?",(r["decision_id"],)) if r["decision"] else None
        r["decision_kind"]=asked["kind"] if asked else None
        r["goal_state"]=goal.state(r)
        return r

    def _keyed(self,todo_id,write_key):
        if write_key:
            self.db.execute("INSERT INTO todo_writes(todo_id,write_key,revision) SELECT id,?,revision FROM todos WHERE id=?"
                            " ON CONFLICT(todo_id) DO UPDATE SET write_key=excluded.write_key,revision=excluded.revision",
                            (write_key,todo_id))

    def wrote(self,todo_id,write_key):
        """True when the write keyed write_key produced this Todo's current revision."""
        return bool(write_key) and bool(self.row(
            "SELECT 1 FROM todo_writes w JOIN todos t ON t.id=w.todo_id WHERE w.todo_id=? AND w.write_key=? AND w.revision=t.revision",
            (todo_id,write_key)))

    def transferred_out(self,todo_id):
        """The source kept this Todo as history; another Profile owns its execution."""
        return bool(self.row("SELECT 1 FROM transfers WHERE todo_id=? AND direction='out'"
                             " AND state IN ('fenced','delivered')",(todo_id,)))

    def ready(self,t):
        return (t["goal_revision"] is not None and t["mode"]=="auto" and t["status"] not in ("completed","cancelled")
                and not t["decision"] and not t["unmet_dependencies"]
                and not self.transferred_out(t["id"]))

    def _dependencies(self,todo_id,items):
        if not isinstance(items,list) or any(not isinstance(d,str) or not d for d in items):
            raise Conflict("dependencies must be existing Todo ids")
        deps=list(dict.fromkeys(items))
        graph={r["id"]:decode(r["depends_on"]) for r in self.rows("SELECT id,depends_on FROM todos")}
        graph[todo_id]=deps
        if any(d not in graph for d in deps):
            raise Conflict("unknown dependency")
        seen=set()
        def visit(n,path):
            if n in path:raise Conflict("cyclic Todo dependency")
            if n in seen:return
            for d in graph[n]:visit(d,path|{n})
            seen.add(n)
        visit(todo_id,set())
        return deps

    def _dependent_change(self,todo_id,revision):
        for r in self.rows("SELECT id,depends_on FROM todos WHERE status NOT IN ('completed','cancelled')"):
            if todo_id in decode(r["depends_on"]):
                self.db.execute("UPDATE actions SET state='cancelled',updated=? WHERE todo_id=? AND state='prepared'",(now(),r["id"]))
                self._event("dependency:"+r["id"]+":"+todo_id+":"+str(revision),r["id"],"dependency.changed",{"dependency":todo_id,"revision":revision})

    def _publish(self,key,todo_id,kind,body):
        self.db.execute("INSERT OR IGNORE INTO outbox(id,todo_id,kind,body,created) VALUES(?,?,?,?,?)",
                        (key,todo_id,kind,body,now()))

    def _legacy_decision(self,t):
        # A decision asked by an older Chief lives only in the todos columns; give it its row once.
        if t["decision"] and not self.row("SELECT 1 FROM decisions WHERE id=?",(t["decision_id"],)):
            self.db.execute("INSERT INTO decisions(id,todo_id,question,basis,created,state,updated) VALUES(?,?,?,?,?,'open',?)",
                            (t["decision_id"],t["id"],t["decision"],t["decision_basis"] or "",t["updated"],t["updated"]))

    def open_decisions(self,todo_id):
        out=[]
        for r in self.rows("SELECT * FROM decisions WHERE todo_id=? AND state='open' ORDER BY created,id",(todo_id,)):
            r["options"]=decode(r["options"])
            if "checklist" in r.keys():
                r["checklist"]=decode(r["checklist"]) or []
            out.append(r)
        return out

    @staticmethod
    def _decision_kind(d):
        if d.get("kind"):
            return d["kind"]
        basis=d.get("basis") or ""
        if MERGE_MARKER in basis:return "merge"
        if PRODUCT_MARKER in basis:return "product"
        return "merge" if MERGE_ASK.search(d.get("question") or "") else "product"

    def supersede_decisions(self,todo_id,reason,kind=None,bump=False,decision_id=None):
        """Inside a tx: void open decisions whose delivery context changed; the user must see them as stale.

        `kind="merge"` only voids merge-authorization Asks, so a product/scope
        decision on the same Todo survives a candidate change. `kind=None`
        voids every open decision and is reserved for an explicit user change.
        `decision_id` voids exactly one open Ask whose own basis is gone, so a
        same-kind authorization Ask on the same Todo stays answerable.
        `bump` advances the Todo revision when no later change_todo does so.
        """
        if kind not in (None,"product","merge","scope","retire"):
            raise Conflict("unknown decision kind")
        t=self.todo(todo_id)
        if t["decision"]:
            self._legacy_decision(t)
        opened=self.open_decisions(todo_id)
        if decision_id is not None:
            opened=[d for d in opened if d["id"]==decision_id]
            if not opened:
                raise Conflict("decision is not open on this todo")
        elif kind is not None:
            opened=[d for d in opened if self._decision_kind(d)==kind]
        if not opened:
            return False
        for d in opened:
            self._publish("superseded:"+d["id"],todo_id,"decision.superseded",reason+": "+d["question"])
            self.db.execute("UPDATE outbox SET seen=1 WHERE id=?",("decision:"+d["id"],))
            self.db.execute("UPDATE decisions SET state='superseded',updated=? WHERE id=?",(now(),d["id"]))
        if self.open_decisions(todo_id):
            self._gate(todo_id)
        else:
            status="active" if t["status"]=="blocked" else t["status"]
            next_action=reason if t["next_action"] in (None,"","await user decision") else t["next_action"]
            self.db.execute("UPDATE todos SET decision=NULL,decision_id=NULL,decision_basis=NULL,status=?,next_action=?,updated=? WHERE id=?",
                            (status,next_action,now(),todo_id))
        if bump:
            self.db.execute("UPDATE todos SET revision=revision+1,updated=? WHERE id=?",(now(),todo_id))
        return True

    def _gate(self,todo_id):
        """The todos decision columns mirror the oldest open decision; they stay the one gate every reader checks."""
        first=(self.open_decisions(todo_id) or [None])[0]
        if first:
            self.db.execute("UPDATE todos SET decision=?,decision_id=?,decision_basis=?,status='blocked',next_action='await user decision' WHERE id=?",
                            (first["question"],first["id"],first["basis"],todo_id))
        else:
            self.db.execute("UPDATE todos SET decision=NULL,decision_id=NULL,decision_basis=NULL,status='active',next_action='apply user decision' WHERE id=?",(todo_id,))

    def ask(self,todo_id,expected,generation,question,basis,options=(),kind=None,*,
            agent_id=None,candidate=None,checklist=(),report_ref=None,ask_key=None):
        if not question.strip() or not basis.strip():raise Conflict("decision requires question and impact/recommendation")
        if kind not in (None,"product","merge","scope","retire","repair"):
            raise Conflict("unknown decision kind")
        if kind=="repair":
            kind,basis="product",basis.rstrip()+"\n\n"+REPAIR_MARKER
        if kind=="merge" and MERGE_MARKER not in basis:
            basis=basis.rstrip()+"\n\n"+MERGE_MARKER
        elif kind in (None,"product") and PRODUCT_MARKER not in basis:
            basis=basis.rstrip()+"\n\n"+PRODUCT_MARKER
        if any(not isinstance(o,str) or not o.strip() or len(o)>40 for o in options) or len(options)>4:
            raise Conflict("decision options are up to 4 short labels")
        if not isinstance(checklist,(list,tuple)) or len(checklist)>20 or any(
                not isinstance(c,str) or not c.strip() or len(c)>200 for c in checklist):
            raise Conflict("decision checklist is up to 20 short items")
        checklist=list(checklist)
        if candidate is not None and (not isinstance(candidate,str) or len(candidate)>2000):
            raise Conflict("decision candidate must be text up to 2000 characters")
        if report_ref is not None and (not isinstance(report_ref,str) or not report_ref.strip()):
            raise Conflict("decision report_ref must be a stable artifact id")
        if ask_key is not None and (not isinstance(ask_key,str) or not ask_key.strip() or len(ask_key)>200):
            raise Conflict("ask_key must be text up to 200 characters")
        effective_kind=kind or "product"
        with self.tx():
            self.check_generation(generation)
            t=self.todo(todo_id)
            bound=self.rows("SELECT worker_id FROM workers WHERE todo_id=? AND route_state<>'detached' ORDER BY joined_at,address",(todo_id,))
            if agent_id is None and len(bound)==1:
                agent_id=bound[0]["worker_id"]
            if agent_id is not None and not self.row("SELECT 1 FROM workers WHERE worker_id=? AND todo_id=?",(agent_id,todo_id)):
                raise Conflict("decision agent is not bound to this Todo")
            content=(question,basis,list(options),effective_kind,agent_id,candidate or None,list(checklist),report_ref or None)
            if ask_key:
                existing=self.row("SELECT * FROM decisions WHERE ask_key=?",(ask_key,))
                if existing:
                    stored=(existing["question"],existing["basis"],decode(existing["options"]) or [],
                            existing["kind"],existing["agent_id"],existing["candidate"],
                            decode(existing["checklist"]) or [],existing["report_ref"])
                    if existing["todo_id"]!=todo_id or stored!=content:
                        raise Conflict("ask_key already belongs to a different Ask")
                    return self.todo(todo_id)
            # A Todo already blocked only by open decisions may take another one; anything else must be ready.
            blocked_by_decision=t["decision"] and t["mode"]=="auto" and t["status"]=="blocked" and not t["unmet_dependencies"]
            if t["revision"]!=expected or not (self.ready(t) or blocked_by_decision):
                raise Conflict("Todo changed or not eligible for a new decision")
            if report_ref and not self.row("SELECT 1 FROM artifacts WHERE id=? AND todo_id=?",(report_ref,todo_id)):
                raise Conflict("report_ref is not an artifact of this Todo")
            if report_ref and not self.row("SELECT 1 FROM artifact_versions WHERE artifact_id=?",(report_ref,)):
                raise Conflict("report_ref has no pinned version")
            self._legacy_decision(t)
            did=uuid.uuid4().hex
            key=ask_key or uuid.uuid4().hex
            cur=self.db.execute(
                "INSERT INTO decisions(id,todo_id,question,basis,options,created,state,updated,kind,agent_id,candidate,checklist,report_ref,ask_key)"
                " VALUES(?,?,?,?,?,?,'open',?,?,?,?,?,?,?) ON CONFLICT(ask_key) WHERE ask_key IS NOT NULL DO NOTHING",
                (did,todo_id,question,basis,encode(list(options)),now(),now(),effective_kind,agent_id,
                 candidate or None,encode(list(checklist)),report_ref or None,key))
            if cur.rowcount==0:
                existing=self.row("SELECT * FROM decisions WHERE ask_key=?",(key,))
                stored=(existing["question"],existing["basis"],decode(existing["options"]) or [],
                        existing["kind"],existing["agent_id"],existing["candidate"],
                        decode(existing["checklist"]) or [],existing["report_ref"])
                if existing["todo_id"]!=todo_id or stored!=content:
                    raise Conflict("ask_key already belongs to a different Ask")
                return self.todo(todo_id)
            if report_ref:
                # The Ask is bound to the version that existed when it was asked.
                self._link_artifact(report_ref,"decision",did)
            self.db.execute("UPDATE todos SET decision_answer=NULL,revision=revision+1,updated=? WHERE id=?",(now(),todo_id))
            self._gate(todo_id)
            self.db.execute("UPDATE actions SET state='cancelled',updated=? WHERE todo_id=? AND state='prepared'",(now(),todo_id))
            self._publish("decision:"+did,todo_id,"decision",question+"\n"+basis)
        return self.todo(todo_id)

    def answer(self,todo_id,expected,decision_id,answer):
        from . import acceptance
        if not answer.strip():raise Conflict("answer is required")
        with self.tx():
            t=self.todo(todo_id)
            self._legacy_decision(t)
            d=self.row("SELECT * FROM decisions WHERE id=? AND todo_id=?",(decision_id,todo_id))
            if not d:
                raise Conflict("decision is stale or already answered")
            if d["state"]=="answered":
                # A lost HTTP response retries with the revision from before the
                # answer. The stored answer is the receipt; equal answers are a
                # read, not a second revision.
                if d["answer"]==answer:
                    return self.todo(todo_id)
                raise Conflict("decision is stale or already answered")
            if d["state"]!="open" or t["revision"]!=expected or t["status"] in ("completed","cancelled"):
                raise Conflict("decision is stale or already answered")
            accepted=d["kind"]=="accept" and answer==acceptance.ACCEPT
            result={"id":decision_id,"question":d["question"],"answer":answer,"source":"user"}
            self.db.execute("UPDATE decisions SET state='answered',answer=?,updated=? WHERE id=?",(answer,now(),decision_id))
            self.db.execute("UPDATE todos SET decision_answer=?,revision=revision+1,updated=? WHERE id=?",(encode(result),now(),todo_id))
            self._gate(todo_id)
            self._event("answer:"+decision_id,todo_id,"decision.answered",result)
            self._publish("answer:"+decision_id,todo_id,"decision.answered",answer)
            self.db.execute("UPDATE outbox SET seen=1 WHERE id=?",("decision:"+decision_id,))
            if accepted:
                self._accept_asked(self.todo(todo_id),d)
        return self.todo(todo_id)

    def ack(self,ids):
        with self.tx():
            self.db.executemany("UPDATE outbox SET seen=1 WHERE id=?",[(i,) for i in ids])

    def _artifact_todo(self,todo_id):
        if todo_id:
            self.todo(todo_id)
            return todo_id
        rows=self.rows("SELECT id,status FROM todos ORDER BY updated DESC,id")
        if len(rows)==1:return rows[0]["id"]
        active=[r for r in rows if r["status"] not in ("completed","cancelled")]
        if len(active)==1:return active[0]["id"]
        if not rows:raise Conflict("artifact requires a Todo owner")
        raise Conflict("artifact owner is ambiguous; specify the Todo")

    def _source_exists(self,todo_id,kind,source_id):
        if kind=="action":
            return bool(self.row("SELECT 1 FROM actions WHERE id=? AND todo_id=?",(source_id,todo_id)))
        if kind=="review":
            return bool(self.row("SELECT 1 FROM delivery_reviews WHERE id=? AND todo_id=?",(source_id,todo_id)))
        if kind=="decision":
            return bool(self.row("SELECT 1 FROM decisions WHERE id=? AND todo_id=?",(source_id,todo_id)))
        if kind=="message":
            return bool(self.row("SELECT 1 FROM group_native WHERE id=? AND (todo_id=? OR todo_id IS NULL)",(source_id,todo_id))
                        or self.row("SELECT 1 FROM group_inputs WHERE id=?",(source_id,)))
        if kind=="worker":
            return bool(self.row("SELECT 1 FROM workers WHERE worker_id=? AND todo_id=?",(source_id,todo_id))
                        or self.row("SELECT 1 FROM binding_history WHERE member_id=? AND todo_id=?",(source_id,todo_id)))
        if kind=="artifact":
            return bool(self.row("SELECT 1 FROM artifacts WHERE id=? AND todo_id=?",(source_id,todo_id)))
        return False

    def _link_artifact(self,artifact_id,link_kind,link_id):
        """Bind the artifact's latest version at write time; the version is the evidence, not the current file."""
        v=self.row("SELECT id FROM artifact_versions WHERE artifact_id=? ORDER BY created DESC,id DESC LIMIT 1",(artifact_id,))
        if not v:
            return None
        self.db.execute("INSERT INTO artifact_links(artifact_id,version_id,link_kind,link_id,created)"
                        " VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING",(artifact_id,v["id"],link_kind,link_id,now()))
        return v["id"]

    def upsert_phase(self,todo_id,phase_key,title,ordinal,status,acceptance="",evidence=(),
                     generation=None,expected_revision=None,write_key=None):
        from .schema11 import PHASE_STATUS
        if generation is None:raise Conflict("phase write requires a Chief generation")
        if not isinstance(phase_key,str) or not phase_key.strip() or len(phase_key)>100:
            raise Conflict("phase_key must be 1..100 characters")
        if phase_key.startswith("delivery/"):
            raise Conflict("a bound delivery stage is written through pipeline.record")
        if not isinstance(title,str) or not title.strip() or len(title)>200:
            raise Conflict("phase title must be 1..200 characters")
        if status not in PHASE_STATUS:raise Conflict("unknown phase status")
        if not isinstance(ordinal,int) or isinstance(ordinal,bool):
            raise Conflict("phase ordinal must be an integer")
        if not isinstance(evidence,(list,tuple)) or any(not isinstance(e,str) or not e.strip() for e in evidence):
            raise Conflict("phase evidence must be a list of texts")
        with self.tx():
            self.check_generation(generation)
            return self._upsert_phase_row(todo_id,phase_key,title,ordinal,status,acceptance,evidence,expected_revision,write_key)

    def _upsert_phase_row(self,todo_id,phase_key,title,ordinal,status,acceptance,evidence,expected_revision,write_key=None):
        """Internal Core phase write; actor provenance for takeover lives in its Inbox event."""
        if not self.db.in_transaction:
            raise Conflict("phase write must be in the enclosing transaction")
        t=self.todo(todo_id)
        goal_revision = t["work_revision"]
        if goal_revision is None:
            raise Conflict("the user has not confirmed this Goal")
        row=self.row("SELECT * FROM phases WHERE todo_id=? AND phase_key=? AND goal_revision=?",
                     (todo_id,phase_key,goal_revision))
        unchanged=bool(row) and (row["title"],row["ordinal"],row["status"],row["acceptance"],
                                 decode(row["evidence"]))==(title,ordinal,status,acceptance,list(evidence))
        if expected_revision is not None and t["revision"]!=expected_revision:
            # A retry that would not change the phase is a read, like an
            # already-answered Ask. Anything else is a stale write.
            if unchanged:
                r=dict(row);r["evidence"]=decode(r["evidence"]);return r
            raise Conflict("todo revision changed")
        if unchanged:
            r=dict(row);r["evidence"]=decode(r["evidence"]);return r
        stamp=now()
        if row:
            self.db.execute("UPDATE phases SET title=?,ordinal=?,status=?,acceptance=?,evidence=?,updated_by='chief',updated=?"
                            " WHERE id=?",(title,ordinal,status,acceptance,encode(list(evidence)),stamp,row["id"]))
        else:
            row={"id":uuid.uuid4().hex}
            self.db.execute("INSERT INTO phases(id,todo_id,goal_revision,phase_key,ordinal,title,status,acceptance,evidence,updated_by,created,updated)"
                            " VALUES(?,?,?,?,?,?,?,?,?,'chief',?,?)",
                            (row["id"],todo_id,goal_revision,phase_key,ordinal,title,status,acceptance,encode(list(evidence)),stamp,stamp))
        # The revision is the phase contract's fence: a write with the old
        # value must not land after this one. No gate or dispatch is replayed.
        self.db.execute("UPDATE todos SET revision=revision+1,updated=? WHERE id=?",(stamp,todo_id))
        self._keyed(todo_id,write_key)
        r=self.row("SELECT * FROM phases WHERE id=?",(row["id"],))
        r["evidence"]=decode(r["evidence"])
        return r

    def upsert_work_item(self,todo_id,agent_id,item_key,title,ordinal,status,next_step="",evidence=(),
                         generation=None,expected_revision=None):
        from .schema11 import CURRENT_WORK,WORK_ITEM_STATUS
        if generation is None:raise Conflict("work item write requires a Chief generation")
        if not isinstance(agent_id,str) or not agent_id:raise Conflict("work item requires an Agent")
        if not isinstance(item_key,str) or not item_key.strip() or len(item_key)>100:
            raise Conflict("item_key must be 1..100 characters")
        if not isinstance(title,str) or not title.strip() or len(title)>200:
            raise Conflict("work item title must be 1..200 characters")
        if status not in WORK_ITEM_STATUS:raise Conflict("unknown work item status")
        if not isinstance(ordinal,int) or isinstance(ordinal,bool):
            raise Conflict("work item ordinal must be an integer")
        if not isinstance(evidence,(list,tuple)) or any(not isinstance(e,str) or not e.strip() for e in evidence):
            raise Conflict("work item evidence must be a list of texts")
        with self.tx():
            self.check_generation(generation)
            t=self.todo(todo_id)
            if expected_revision is not None and t["revision"]!=expected_revision:
                raise Conflict("todo revision changed")
            if not self.row("SELECT 1 FROM workers WHERE worker_id=? AND todo_id=?",(agent_id,todo_id)):
                raise Conflict("work item agent is not bound to this Todo")
            stamp=now()
            if status in CURRENT_WORK:
                # One current item per Agent. Demote the old one in this same
                # transaction before promoting the new one.
                self.db.execute("UPDATE work_items SET status='pending',updated_by='chief',updated=?"
                                " WHERE todo_id=? AND agent_id=? AND status IN ('active','reviewing','blocked')"
                                " AND item_key<>?",(stamp,todo_id,agent_id,item_key))
            row=self.row("SELECT * FROM work_items WHERE todo_id=? AND agent_id=? AND item_key=?",
                         (todo_id,agent_id,item_key))
            if row:
                self.db.execute("UPDATE work_items SET title=?,ordinal=?,status=?,next_step=?,evidence=?,updated_by='chief',updated=?"
                                " WHERE id=?",(title,ordinal,status,next_step,encode(list(evidence)),stamp,row["id"]))
            else:
                row={"id":uuid.uuid4().hex}
                self.db.execute("INSERT INTO work_items(id,todo_id,agent_id,item_key,ordinal,title,status,next_step,evidence,updated_by,created,updated)"
                                " VALUES(?,?,?,?,?,?,?,?,?,'chief',?,?)",
                                (row["id"],todo_id,agent_id,item_key,ordinal,title,status,next_step,encode(list(evidence)),stamp,stamp))
            r=self.row("SELECT * FROM work_items WHERE id=?",(row["id"],))
            r["evidence"]=decode(r["evidence"])
            return r

    def record_management_fact(self,todo_id,fact_key,kind,title,reason,action,result,
                               source_kind,source_id,next_step="",agent_id=None,refs=(),
                               generation=None,expected_revision=None):
        from .schema11 import FACT_KINDS,FACT_SOURCES
        if generation is None:raise Conflict("management fact write requires a Chief generation")
        for name,value,limit in (("fact_key",fact_key,200),("title",title,200),("reason",reason,4000),
                                 ("action",action,4000),("result",result,4000)):
            if not isinstance(value,str) or not value.strip() or len(value)>limit:
                raise Conflict("%s must be 1..%d characters"%(name,limit))
        if not isinstance(next_step,str) or len(next_step)>2000:
            raise Conflict("next_step must be up to 2000 characters")
        if kind not in FACT_KINDS:raise Conflict("unknown management fact kind")
        if source_kind not in FACT_SOURCES:raise Conflict("unknown management fact source")
        if not isinstance(source_id,str) or not source_id.strip():
            raise Conflict("management fact requires a source id")
        if not isinstance(refs,(list,tuple)):raise Conflict("refs must be a list")
        clean=[]
        for ref in refs:
            if not isinstance(ref,dict) or set(ref)!={"kind","id"}:
                raise Conflict("each ref must be {kind,id}")
            if ref["kind"] not in ("artifact","review","action","decision","message","worker"):
                raise Conflict("unknown ref kind")
            if not isinstance(ref["id"],str) or not ref["id"].strip():
                raise Conflict("ref id is required")
            clean.append((ref["kind"],ref["id"]))
        if len({x for x in clean})!=len(clean):raise Conflict("duplicate ref")
        with self.tx():
            self.check_generation(generation)
            t=self.todo(todo_id)
            if expected_revision is not None and t["revision"]!=expected_revision:
                raise Conflict("todo revision changed")
            if agent_id is not None and not self._source_exists(todo_id,"worker",agent_id):
                raise Conflict("management fact agent is not bound to this Todo")
            if not self._source_exists(todo_id,source_kind,source_id):
                raise Conflict("management fact source does not belong to this Todo")
            for ref_kind,ref_id in clean:
                if not self._source_exists(todo_id,ref_kind,ref_id):
                    raise Conflict("management fact ref does not belong to this Todo: "+ref_kind+":"+ref_id)
            content=(todo_id,agent_id,kind,title,reason,action,result,next_step,source_kind,source_id,tuple(clean))
            old=self.row("SELECT * FROM management_facts WHERE fact_key=?",(fact_key,))
            if old:
                stored=(old["todo_id"],old["agent_id"],old["kind"],old["title"],old["reason"],old["action"],
                        old["result"],old["next_step"],old["source_kind"],old["source_id"],
                        tuple((r["ref_kind"],r["ref_id"]) for r in self.rows(
                            "SELECT ref_kind,ref_id FROM management_fact_refs WHERE fact_id=? ORDER BY ordinal,ref_kind,ref_id",
                            (old["id"],))))
                if stored!=content:
                    raise Conflict("fact_key already belongs to a different management fact")
                return self._management_fact(old["id"])
            fid=uuid.uuid4().hex
            stamp=now()
            self.db.execute("INSERT INTO management_facts(id,fact_key,todo_id,agent_id,kind,title,reason,action,result,next_step,"
                            "actor,source_kind,source_id,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,'chief',?,?,?,?)",
                            (fid,fact_key,todo_id,agent_id,kind,title,reason,action,result,next_step,
                             source_kind,source_id,stamp,stamp))
            for ordinal,(ref_kind,ref_id) in enumerate(clean):
                self.db.execute("INSERT INTO management_fact_refs(fact_id,ordinal,ref_kind,ref_id) VALUES(?,?,?,?)",
                                (fid,ordinal,ref_kind,ref_id))
                if ref_kind=="artifact":
                    # The fact cites the version that existed when it was written.
                    self._link_artifact(ref_id,"management",fid)
            return self._management_fact(fid)

    def _management_fact(self,fact_id):
        r=self.row("SELECT * FROM management_facts WHERE id=?",(fact_id,))
        r["refs"]=[{"kind":x["ref_kind"],"id":x["ref_id"]} for x in self.rows(
            "SELECT ref_kind,ref_id FROM management_fact_refs WHERE fact_id=? ORDER BY ordinal,ref_kind,ref_id",(fact_id,))]
        return r

    def pin_artifact(self,todo_id=None,*,path=None,url=None,version=None,title="",category="other",
                     created_by="chief",source_kind="chief_cite",source_id=None,pinned_by="chief",
                     link_kind="message",generation=None,expected_revision=None, _already_in_tx=False):
        from . import handoff, schema11
        if (path is None)==(url is None):raise Conflict("artifact needs exactly one of path or url")
        raw={"path":path} if path is not None else {"url":url,"version":version or ""}
        if title:raw["title"]=title
        a=handoff.artifacts([raw])[0]
        if "url" in a and not a["version"]:raise Conflict("artifact URL requires a pinned version")
        if category not in schema11.CATEGORIES:raise Conflict("unknown artifact category")
        if created_by not in ("chief","user"):raise Conflict("unknown artifact creator")
        if pinned_by not in schema11.PINNED_BY:raise Conflict("unknown artifact pinner")
        if source_kind not in schema11.SOURCE_KINDS:raise Conflict("unknown artifact source kind")
        if link_kind not in ("review","decision","management","message"):raise Conflict("unknown artifact link kind")
        if created_by=="chief" and generation is None:
            raise Conflict("Chief artifact pin requires a generation")
        if _already_in_tx and not self.db.in_transaction:
            raise RuntimeError("artifact pin requires a SQLite transaction")
        with nullcontext() if _already_in_tx else self.tx():
            if generation is not None:self.check_generation(generation)
            owner=self._artifact_todo(todo_id)
            if link_kind=="review" and source_id:
                # The write path refuses a review that is missing or belongs to
                # another Todo; historical links stay readable but not verified.
                review=self.row("SELECT todo_id FROM delivery_reviews WHERE id=?",(source_id,))
                if not review or review["todo_id"]!=owner:
                    raise Conflict("review does not belong to this Todo")
            t=self.todo(owner)
            if expected_revision is not None and t["revision"]!=expected_revision:
                raise Conflict("todo revision changed")
            source_key=("file:"+a["path"]) if "path" in a else ("url:"+a["url"])
            version_key=a["sha256"] if "path" in a else (a["url"]+"@"+a["version"])
            stamp=now()
            row=self.row("SELECT * FROM artifacts WHERE todo_id=? AND source_key=?",(owner,source_key))
            if row:
                artifact_id=row["id"]
                if title and title!=row["title"]:
                    self.db.execute("UPDATE artifacts SET title=?,updated=? WHERE id=?",(title,stamp,artifact_id))
            else:
                artifact_id=uuid.uuid4().hex
                self.db.execute("INSERT INTO artifacts(id,todo_id,source_key,title,category,created_by,created,updated)"
                                " VALUES(?,?,?,?,?,?,?,?)",
                                (artifact_id,owner,source_key,title or a["title"],category,created_by,stamp,stamp))
            version_key += ":goal-" + str(t["work_revision"])
            v=self.row("SELECT * FROM artifact_versions WHERE artifact_id=? AND version_key=?",(artifact_id,version_key))
            if v:
                version_id=v["id"]
                if source_id and not self.row("SELECT 1 FROM artifact_links WHERE artifact_id=? AND version_id=? AND link_kind=? AND link_id=?",
                                              (artifact_id,version_id,link_kind,source_id)):
                    self.db.execute("INSERT INTO artifact_links(artifact_id,version_id,link_kind,link_id,created) VALUES(?,?,?,?,?)",
                                    (artifact_id,version_id,link_kind,source_id,stamp))
            else:
                version_id=uuid.uuid4().hex
                if "path" in a:
                    self.db.execute("INSERT INTO artifact_versions(id,artifact_id,version_key,kind,path,sha256,size,source_kind,source_id,pinned_by,goal_revision,created)"
                                    " VALUES(?,?,?,'file',?,?,?,?,?,?,?,?)",
                                    (version_id,artifact_id,version_key,a["path"],a["sha256"],a["size"],
                                     source_kind,source_id,pinned_by,t["work_revision"],stamp))
                else:
                    self.db.execute("INSERT INTO artifact_versions(id,artifact_id,version_key,kind,url,version,source_kind,source_id,pinned_by,goal_revision,created)"
                                    " VALUES(?,?,?,'url',?,?,?,?,?,?,?)",
                                    (version_id,artifact_id,version_key,a["url"],a["version"],
                                     source_kind,source_id,pinned_by,t["work_revision"],stamp))
                if source_id:
                    self.db.execute("INSERT INTO artifact_links(artifact_id,version_id,link_kind,link_id,created) VALUES(?,?,?,?,?)",
                                    (artifact_id,version_id,link_kind,source_id,stamp))
            if not self.row("SELECT 1 FROM artifact_aliases WHERE artifact_id=?",(artifact_id,)):
                used=[r["alias"] for r in self.rows("SELECT alias FROM artifact_aliases")]
                nums=[]
                for alias in used:
                    m=re.fullmatch(r"index:(\d+)",alias)
                    if m:nums.append(int(m.group(1)))
                self.db.execute("INSERT INTO artifact_aliases(alias,artifact_id,created) VALUES(?,?,?)"
                                " ON CONFLICT(alias) DO NOTHING",
                                ("index:"+str(max(nums,default=-1)+1),artifact_id,stamp))
        if _already_in_tx:
            return schema11.artifact_dto(self.db,artifact_id,version_id)
        try:
            cache=self.sync_artifact_cache()
        except (OSError,ValueError) as e:
            cache={"state":"failed","error":str(e)[:300]}
        return {**schema11.artifact_dto(self.db,artifact_id,version_id),"cache":cache}

    def resolve_artifact(self,ref):
        if not isinstance(ref,str) or not ref:return None
        alias=ref if ref.startswith("index:") else ("index:"+ref if ref.isdigit() else None)
        if alias:
            row=self.row("SELECT artifact_id FROM artifact_aliases WHERE alias=?",(alias,))
            return row["artifact_id"] if row else None
        return ref if self.row("SELECT 1 FROM artifacts WHERE id=?",(ref,)) else None

    def artifact(self,ref,version_id=None):
        from . import schema11
        artifact_id=self.resolve_artifact(ref)
        if not artifact_id:return None
        return schema11.artifact_dto(self.db,artifact_id,version_id)

    def artifact_list(self,todo_id=None):
        from . import schema11
        out=[]
        for e in schema11.artifact_entries(self.db):
            if todo_id and e.get("taskId")!=todo_id:continue
            dto=schema11.artifact_dto(self.db,e["artifact_id"],e["version_id"])
            if dto:out.append({**dto,**{k:v for k,v in e.items() if k not in dto}})
        return out

    def sync_artifact_cache(self):
        from . import schema11
        return schema11.rebuild_cache(self.root,self.db)

    def rebuild_artifact_cache(self):
        return self.sync_artifact_cache()

    def save_launch_profile(self,name,argv):
        if not name or not isinstance(argv,list) or not argv or any(not isinstance(a,str) or not a for a in argv):
            raise Conflict("profile requires a name and explicit argv array")
        with self.tx():
            self.db.execute("INSERT INTO launch_profiles(name,argv) VALUES(?,?) ON CONFLICT(name) DO UPDATE SET argv=excluded.argv",(name,encode(argv)))

    def launch_profile(self,name):
        r=self.row("SELECT argv FROM launch_profiles WHERE name=?",(name,))
        if not r:raise Conflict("unknown user-configured launch profile")
        return decode(r["argv"])


    def check_generation(self, generation, auto=True):
        p = self.profile()
        if p["transfer_id"]:raise Conflict("profile exported; source is fenced")
        if p["generation"] != generation or not (p["binding"] or engine(self.root)=="superagent"):
            raise Conflict("stale or unbound chief generation")
        if auto and p["mode"] != "auto":
            raise Conflict("chief is not in automatic mode")
        return p

    def takeover_retired(self, binding):
        """A terminal is not a replacement just because it still has Chief labels."""
        key = ("core", "address", "created_ms", "pid")
        return any(all(old.get(k) == binding.get(k) for k in key)
                   for old in (decode(r["binding"]) for r in self.rows(
            "SELECT binding FROM binding_history WHERE member_id=(SELECT id FROM chief WHERE slot=1) "
            "AND todo_id IS NULL AND reason='operator takeover'")))

    def takeover_pending(self):
        return self.rows("SELECT id,kind,todo_id FROM actions WHERE state='unknown' ORDER BY id")

    def takeover(self, generation, reason):
        """Fence an admitted Chief while preserving original input and effects."""
        reason = reason.strip()
        if not reason or len(reason) > 500:
            raise Conflict("provide a takeover reason (1 to 500 characters)")
        with self.tx():
            p = self.profile()
            event_id = "chief-takeover:" + str(generation)
            prior = self.row("SELECT payload FROM inbox WHERE id=?", (event_id,))
            if prior:
                if (decode(prior["payload"])["reason"] != reason or p["generation"] != generation + 1
                        or p["mode"] != "stopped" or p["binding"]):
                    raise Conflict("takeover no longer matches the current Chief")
                return {"chief":p,"receipt":event_id,"unresolved":self.takeover_pending()}
            self.check_generation(generation, auto=False)
            if not p["binding"]:
                raise Conflict("takeover requires a bound native Chief")
            self.db.execute("UPDATE actions SET state='cancelled',updated=? WHERE state='prepared' AND sender='chief'",
                            (now(),))
            w = self.open_wake()
            if w:
                self._release_wake(w["id"])
                self.db.execute("UPDATE wakes SET state='abandoned',summary='operator takeover',updated=? WHERE id=?",
                                (now(),w["id"]))
            self._archive_binding(p["id"],None,p["binding"],p["native_session"],p["activated_at"],"operator takeover")
            self.db.execute("UPDATE chief SET generation=generation+1,binding=NULL,native_session=NULL,"
                            "mode='stopped',health='operator takeover',observed_at=? WHERE slot=1", (now(),))
            self._event(event_id,None,"chief.takeover",{"reason":reason,"generation":generation,
                        "previous_address":p["binding"]["address"],"previous_wake":w and w["id"]})
            return {"chief":self.profile(),"receipt":event_id,"unresolved":self.takeover_pending()}

    def activate(self, binding, auto=False, replace=False, worktree=""):
        with self.tx():
            p = self.profile()
            if p["transfer_id"]:raise Conflict("profile exported; source is fenced")
            if self.row("SELECT address FROM workers WHERE address=?",(binding["address"],)):
                raise Conflict("detach the Worker before using it as Chief")
            if self.takeover_retired(binding):
                raise Conflict("the retired Chief terminal cannot be selected for takeover")
            same = p["binding"] == binding
            if same:
                if not auto:
                    self.db.execute("UPDATE actions SET state='cancelled',updated=? WHERE state='prepared' AND sender='chief'", (now(),))
                self.db.execute("UPDATE chief SET mode=?,health='ready',worktree=CASE WHEN ?<>'' THEN ? ELSE worktree END WHERE slot=1",
                                ("auto" if auto else "manual",worktree,worktree))
                return self.profile()
            if p["binding"] and (p["mode"] == "auto" or not replace):
                raise Conflict("pause old chief and explicitly replace its binding")
            # Old in-flight effects retain their identity. A replacement must
            # reconcile them, never silently put them back in the dispatch queue.
            if (p["binding"] or self.row("SELECT 1 FROM binding_history WHERE member_id=? AND reason='operator takeover' LIMIT 1", (p["id"],))) and self.takeover_pending():
                raise Conflict("reconcile unknown external actions before replacing chief")
            self.db.execute("UPDATE actions SET state='cancelled',updated=? WHERE state='prepared' AND sender='chief'", (now(),))
            w = self.open_wake()
            if w:
                self.db.execute("UPDATE actions SET state='cancelled',updated=? WHERE wake_id=? AND state='prepared'",
                                (now(), w["id"]))
                self._release_wake(w["id"])
                self.db.execute("UPDATE wakes SET state='abandoned',updated=?,summary='explicit replacement' WHERE id=?",
                                (now(), w["id"]))
            if p["binding"]:
                self._archive_binding(p["id"],None,p["binding"],p["native_session"],p["activated_at"],"explicit replacement")
            self.db.execute("UPDATE chief SET generation=generation+1,binding=?,mode=?,health='ready',activated_at=?,native_session=?,worktree=? WHERE slot=1",
                            (encode(binding), "auto" if auto else "manual",now(),native_key(binding.get("session")),worktree))
            return self.profile()

    def set_mode(self, mode):
        if mode not in ("auto", "manual", "stopped"):
            raise Conflict("invalid chief mode")
        with self.tx():
            if self.profile()["transfer_id"]:raise Conflict("profile exported; source is fenced")
            if mode == "auto" and not self.profile()["binding"] and engine(self.root) != "superagent":
                raise Conflict("activate a chief first")
            self.db.execute("UPDATE chief SET mode=?,health=CASE WHEN ?='stopped' AND health='unbound' "
                            "AND EXISTS (SELECT 1 FROM inbox WHERE kind='pipeline.native_plan') "
                            "THEN 'operator stopped' ELSE health END WHERE slot=1", (mode,mode))
            if mode != "auto":
                self.db.execute("UPDATE actions SET state='cancelled',updated=? WHERE state='prepared' AND sender='chief'", (now(),))
        return self.profile()

    def set_health(self, message):
        with self.tx():
            self.db.execute("UPDATE chief SET health=?,observed_at=? WHERE slot=1", (message,now()))

    def _release_wake(self, wake_id):
        self.db.execute("UPDATE inbox SET settled=1,disposition='terminal todo on wake release' WHERE wake_id=? AND settled=0"
                        " AND todo_id IN (SELECT id FROM todos WHERE status IN ('completed','cancelled'))",(wake_id,))
        self.db.execute("UPDATE inbox SET wake_id=NULL WHERE wake_id=? AND settled=0",(wake_id,))

    def _event(self, event_id, todo_id, kind, payload, force_pending=False):
        terminal = topic = None
        if todo_id:
            t = self.todo(todo_id)
            terminal = t["status"] in ("completed","cancelled") and not force_pending
            topic = t["topic_id"]
        self.db.execute("INSERT OR IGNORE INTO inbox(id,todo_id,topic_id,kind,payload,created,settled,disposition) VALUES(?,?,?,?,?,?,?,?)",
                        (event_id, todo_id, topic, kind, encode(payload), now(),int(bool(terminal)),
                         "terminal todo on event arrival" if terminal else None))

    def event(self, event_id, todo_id, kind, payload):
        with self.tx():
            self._event(event_id, todo_id, kind, payload)

    def create_todo(self, todo_id, goal, acceptance, authority, priority=0, auto=False, project="",spec_ref="",depends_on=None,topic="",*,authorization=None,draft=False):
        with self.tx():
            return self._create_todo(todo_id,goal,acceptance,authority,priority,auto,project,spec_ref,depends_on,topic,authorization=authorization,draft=draft)

    def _create_todo(self, todo_id, goal, acceptance, authority, priority=0, auto=False, project="",spec_ref="",depends_on=None,topic="",*,authorization=None,draft=False):
        """Same canonical create operation, callable inside a batch transaction. A `draft` waits for the user's confirmation."""
        if not set(authority) <= AUTHORITY:
            raise Conflict("unknown automatic action scope")
        if self.row("SELECT id FROM todos WHERE id=?", (todo_id,)):
            raise Conflict("todo id already used")
        if authorization is not None:
            # Scope, wake and one-time use travel with this transaction, not a prior read.
            mid = authorization.get("message_id")
            if (authorization.get("todo_id") != todo_id or authorization.get("project") != project
                    or not set(authority) <= set(authorization.get("allow") or ())):
                raise Conflict("Todo registration exceeds the human delegation")
            if not mid or not authorization.get("wake") or self.row("SELECT id FROM inbox WHERE id=?", ("delegate:" + mid,)):
                raise Conflict("delegation message already used for a Todo")
            self.check_generation(authorization.get("generation"))
            e = self.row("SELECT kind,wake_id,settled FROM inbox WHERE id=?", ("group:" + mid,))
            w = self.row("SELECT generation,state FROM wakes WHERE id=?", (authorization["wake"],))
            body = self.row("SELECT body FROM group_inputs WHERE id=?", (mid,))
            if (not e or e["kind"] != "human.message" or e["wake_id"] != authorization["wake"]
                    or e["settled"] or not w or w["state"] != "running"
                    or w["generation"] != authorization["generation"]
                    or not body or body["body"] != authorization.get("body")):
                raise Conflict("delegation message no longer belongs to the current wake")
            from .group import NO_DELEGATION
            if NO_DELEGATION.search(body["body"]):
                raise Conflict("the human message explicitly refuses delegation")
        if topic and not self.row("SELECT id FROM topics WHERE id=?", (topic,)):
            raise Conflict("unknown topic: " + topic)
        deps=self._dependencies(todo_id,depends_on or [])
        self.db.execute(
            "INSERT INTO todos(id,priority,status,mode,next_action,updated,project,depends_on,topic_id)"
            " VALUES(?,?,'pending',?,?,?,?,?,?)",
            (todo_id, priority, "auto" if auto else "manual", "inspect current facts", now(),project,encode(deps),topic or None))
        from . import goal as goals
        goals.write(self,todo_id,goal,acceptance,spec_ref,authority,"chief" if draft else "user",
                    "message:"+authorization["message_id"] if authorization else "",confirmed=not draft)
        payload={"revision": 1}
        if authorization:
            payload["authorization"]=authorization
            self.db.execute("INSERT INTO inbox(id,todo_id,topic_id,kind,payload,created,settled,disposition)"
                            " VALUES(?,?,?,'todo.registered',?,?,1,'human delegation receipt')",
                            ("delegate:"+authorization["message_id"], todo_id, topic or None, encode(authorization), now()))
        self._event("todo:"+todo_id+":1", todo_id, "todo.changed", payload)
        return self.todo(todo_id)

    def _candidate_completion_ready(self, t):
        phases = self.rows("SELECT status FROM phases WHERE todo_id=? AND goal_revision=? ORDER BY ordinal,id",
                           (t["id"], t["work_revision"]))
        if not phases:
            return
        if any(p["status"] != "completed" for p in phases):
            raise Conflict("completion requires every recorded Pipeline phase to be completed")
        facts = self.rows("SELECT result FROM management_facts WHERE todo_id=? AND kind='milestone' ORDER BY created DESC,id DESC",
                          (t["id"],))
        sealed = None
        for fact in facts:
            result = fact["result"] or ""
            if "sealed" in result.lower():
                match = re.search(r"(?<![0-9a-f])[0-9a-f]{7,40}(?![0-9a-f])", result, re.I)
                if match:
                    sealed = match.group(0).lower()
                    break
        if not sealed:
            raise Conflict("completion requires a sealed candidate receipt for the current Pipeline")
        project = (t["project"] or "").strip()
        if project and os.path.isdir(project):
            try:
                head = subprocess.run(["git", "-C", project, "rev-parse", "HEAD"],
                                      capture_output=True, text=True, check=True, timeout=10).stdout.strip().lower()
            except (OSError, subprocess.SubprocessError):
                raise Conflict("completion cannot verify the current candidate HEAD")
            if not (head == sealed or head.startswith(sealed) or sealed.startswith(head)):
                raise Conflict("sealed candidate receipt does not match the current project HEAD")

    def change_todo(self, todo_id, expected, *, generation=None, mode=None, status=None,
                    next_action=None, evidence=None, decision=None, goal=None,
                    acceptance=None, authority=None, priority=None,project=None,spec_ref=None,depends_on=None,topic=None,
                    delivery=None,supersede_decision=False,decision_reason="superseded by the current assessment",decision_kind=None,
                    supersede_decision_id=None,delivery_evidence=None,confirmed_by=None,
                    confirmation_basis=None,confirmed=None,write_key=None,confirm_revision=None):
        """`generation` marks the Chief. Its `completed` is a claim: Core completes the Goal only under the user's
        grant, and otherwise asks the user to accept it."""
        with self.tx():
            self._change_todo(todo_id,expected,generation=generation,mode=mode,status=status,next_action=next_action,
                              evidence=evidence,decision=decision,goal=goal,acceptance=acceptance,authority=authority,
                              priority=priority,project=project,spec_ref=spec_ref,depends_on=depends_on,topic=topic,
                              delivery=delivery,supersede_decision=supersede_decision,decision_reason=decision_reason,
                              decision_kind=decision_kind,supersede_decision_id=supersede_decision_id,
                              delivery_evidence=delivery_evidence,confirmed_by=confirmed_by,
                              confirmation_basis=confirmation_basis,confirmed=confirmed,write_key=write_key,
                              confirm_revision=confirm_revision)
        return self.todo(todo_id)

    def accept_goal(self,todo_id,expected,confirm=(),waive=(),reason="",seen=None):
        """The user accepts the Goal in force, naming each criterion that rests on their own word.

        `seen` is the digest of the evidence they were shown; it refuses evidence that changed since."""
        from . import acceptance
        from .rook import completion_ready
        with self.tx():
            t=self.todo(todo_id)
            if t["revision"]!=expected:raise Conflict("todo revision changed")
            if t["goal_revision"] is None:raise Conflict("the user has not confirmed this Goal")
            if t["status"] in ("completed","cancelled"):raise Conflict("terminal todo")
            unknown=set(confirm)|set(waive)
            unknown-={c["id"] for c in t["criteria"]}
            if unknown or set(confirm)&set(waive):
                raise Conflict("name each criterion of this Goal once: "+", ".join(sorted(unknown or set(confirm)&set(waive))))
            if waive and not reason.strip():raise Conflict("accepting an unmet criterion needs the user's reason")
            if seen is not None and acceptance.digest(acceptance.current(self,t))!=seen:
                raise Conflict("the commit or its evidence changed after you read it; read it again")
            completion_ready(self,t,fresh_only=False)
            rows={r["id"]:r for r in t["criterion_evidence"]}
            acceptance.by_person(self,t,[rows[c] for c in confirm],{"by":"user"})
            acceptance.by_person(self,t,[rows[c] for c in waive],{"by":"user","reason":reason},waive=True)
            asked=next((d for d in self.open_decisions(todo_id) if d["kind"]=="accept"),None)
            if asked:
                self.db.execute("UPDATE decisions SET state='answered',answer=?,updated=? WHERE id=?",
                                (acceptance.ACCEPT,now(),asked["id"]))
                self.db.execute("UPDATE outbox SET seen=1 WHERE id=?",("decision:"+asked["id"],))
                self._gate(todo_id)
            proposal=(decode(asked["proposal"]) if asked else None) or {}
            self._change_todo(todo_id,expected,status="completed",evidence=proposal.get("evidence"),delivery=proposal.get("delivery"))
        return self.todo(todo_id)

    def _accept_asked(self,t,d):
        """The user accepted exactly the candidate and criteria the open acceptance decision listed."""
        from . import acceptance
        proposal=decode(d["proposal"])
        from .delivery import contract
        from .rook import completion_ready
        rows=acceptance.current(self,t)
        if contract(t)!=proposal["contract"] or acceptance.checklist(rows)!=decode(d["checklist"]) or rows[0]["basis"]!=d["candidate"]:
            raise Conflict("the candidate or its evidence changed after this acceptance was asked; answer "+acceptance.REJECT+
                           " and the Chief will check and ask again")
        completion_ready(self,t,fresh_only=False)
        proof={"by":"user","decision":d["id"]}
        acceptance.by_person(self,t,[r for r in rows if r["result"] is None],proof)
        acceptance.by_person(self,t,[r for r in rows if r["result"]=="failed"],proof,waive=True)
        self._change_todo(t["id"],t["revision"],status="completed",evidence=proposal["evidence"],delivery=proposal["delivery"])

    def _ask_acceptance(self,t,generation,evidence,delivery,write_key):
        """The Chief has no grant to accept: put the criteria and their evidence before the user."""
        from . import acceptance
        from .delivery import contract
        rows=acceptance.current(self,t)
        acceptance.refuse(acceptance.needs_work(rows))
        if delivery and "retire" in t["authority"]:
            from .retirement import accepted
            accepted(self,t,delivery)
        did=uuid.uuid4().hex
        failed=sum(r["result"]=="failed" for r in rows)
        question="请验收目标"+("（有 %d 条未通过）"%failed if failed else "")+"："+t["goal"]
        basis="Chief 说明：\n"+"\n".join("- "+e for e in evidence)
        self.db.execute("UPDATE todos SET decision_answer=NULL,revision=revision+1,updated=? WHERE id=?",(now(),t["id"]))
        self.db.execute(
            "INSERT INTO decisions(id,todo_id,question,basis,options,created,state,updated,kind,candidate,checklist,ask_key,proposal)"
            " VALUES(?,?,?,?,?,?,'open',?,'accept',?,?,?,?)",
            (did,t["id"],question,basis,encode([acceptance.ACCEPT,acceptance.REJECT]),now(),now(),rows[0]["basis"],
             encode(acceptance.checklist(rows)),write_key or uuid.uuid4().hex,
             encode({"contract":contract(t),"evidence":list(evidence),"delivery":delivery})))
        self._gate(t["id"])
        self._keyed(t["id"],write_key)
        self.db.execute("UPDATE actions SET state='cancelled',updated=? WHERE todo_id=? AND state='prepared'",(now(),t["id"]))
        self._publish("decision:"+did,t["id"],"decision",question+"\n"+basis)

    def _change_todo(self, todo_id, expected, *, generation=None, mode=None, status=None,
                    next_action=None, evidence=None, decision=None, goal=None,
                    acceptance=None, authority=None, priority=None,project=None,spec_ref=None,depends_on=None,topic=None,
                    delivery=None,supersede_decision=False,decision_reason="superseded by the current assessment",decision_kind=None,
                    supersede_decision_id=None,delivery_evidence=None,confirmed_by=None,
                    confirmation_basis=None,confirmed=None,write_key=None,confirm_revision=None,relayed=False):
        """The body of `change_todo`, in the caller's transaction."""
        from . import acceptance as proven, goal as goals
        t = self.todo(todo_id)
        if t["revision"] != expected:
            raise Conflict("todo revision changed")
        if supersede_decision or supersede_decision_id is not None:
            self.supersede_decisions(todo_id,decision_reason,kind=decision_kind,decision_id=supersede_decision_id)
            t = self.todo(todo_id)
        if generation is not None:
            self.check_generation(generation)
            if t["mode"] != "auto" or t["status"] in ("completed", "cancelled"):
                raise Conflict("todo is not automatically managed")
            if status == "cancelled":
                raise Conflict("only the user can cancel a goal")
            if any(x is not None for x in (mode,goal,acceptance,authority,priority,project,spec_ref,depends_on,decision,confirm_revision)):
                raise Conflict("automatic chief cannot change user authority or goal; use ask for decisions")
            if topic is not None and t["topic_id"] and topic != t["topic_id"]:
                raise Conflict("an automatic Chief cannot move a Todo to another Topic; ask the user")
            # A partial supersede may leave a real Ask open; progress notes are allowed,
            # but the Todo stays blocked and no status may bypass the remaining gate.
            superseded = supersede_decision or supersede_decision_id is not None
            blocked_by_decision = (t["decision"] and t["mode"] == "auto" and t["status"] == "blocked"
                                   and not t["unmet_dependencies"])
            if not self.ready(t) and not (superseded and blocked_by_decision and status is None):
                raise Conflict("Todo awaits dependency or user decision")
        if authority is not None and not set(authority) <= AUTHORITY:
            raise Conflict("unknown automatic action scope")
        first_goal = t["goal_revision"] is None and any(x is not None for x in (goal,acceptance,spec_ref,authority))
        if first_goal and None in (goal,acceptance,authority):
            raise Conflict("this Goal is not confirmed: confirm its draft, or state goal, acceptance and authority together")
        if confirm_revision is not None:
            chosen = goals.settle(self,todo_id,confirm_revision,"confirmed_at")
            goal,acceptance,spec_ref,authority = (chosen["goal"],chosen["criteria"],
                                                  chosen["spec_ref"],chosen["authority"])
        if status == "completed" and t["goal_revision"] is None:
            raise Conflict("the user has not confirmed this Goal")
        if status == "completed":
            from .task_feedback import repair_requested
            if generation is not None and repair_requested(self,todo_id):
                raise Conflict("the user requested a repair of this candidate; Core runs it")
            if generation is not None and "merge" in t["authority"]:
                from .delivery import completion_ready
                completion_ready(self,t,delivery_evidence=delivery_evidence,confirmed_by=confirmed_by,
                                 confirmation_basis=confirmation_basis,confirmed=confirmed)
            if generation is not None:
                from . import handoff, pipeline as pipeline_mod
                bound = (handoff.meta(self.root).get("pipeline") or {})
                from .rook import completion_ready as rook_done
                rook_done(self,t)
                if bound.get("id") == pipeline_mod.ROOK:
                    self._candidate_completion_ready(t)
            if t["decision"] or t["unmet_dependencies"]:
                raise Conflict("resolve dependencies and decisions before completion")
            if generation is not None and not evidence or not all(isinstance(e,str) and e.strip() for e in evidence or ()):
                raise Conflict("completion requires explicit acceptance evidence")
            if self.row("SELECT id FROM actions WHERE todo_id=? AND state='unknown' LIMIT 1",(todo_id,)):
                raise Conflict("reconcile unknown actions before completing the todo")
            if generation is not None and "retire" in t["authority"]:
                if not delivery or self.row("SELECT id FROM actions WHERE todo_id=? AND state='prepared' LIMIT 1",(todo_id,)):
                    raise Conflict("retirement requires accepted native delivery and no pending action")
        if t["status"] in ("completed","cancelled") and generation is not None:
            raise Conflict("terminal todo")
        if decision is not None:
            raise Conflict("use ask/answer for versioned decisions")
        new = dict(t)
        # The joined text that readers see, sent back unchanged, is not an edit.
        kept = goals.items(t["criteria"])
        criteria = kept
        if acceptance is not None and acceptance != t["acceptance"]:
            criteria = goals.items(acceptance, t["criteria"] if t["goal_revision"] is not None else ())
            acceptance = "\n".join(c["text"] for c in criteria)
        for k,v in dict(mode=mode,status=status,next_action=next_action,evidence=evidence,
                        goal=goal,acceptance=acceptance,authority=authority,priority=priority,
                        project=project,spec_ref=spec_ref).items():
            if v is not None:
                new[k] = v
        if topic is not None:
            new["topic_id"] = topic or None
        if new["topic_id"] and not self.row("SELECT id FROM topics WHERE id=?", (new["topic_id"],)):
            raise Conflict("unknown topic: " + new["topic_id"])
        if depends_on is not None:
            new["depends_on"]=self._dependencies(todo_id,depends_on)
        if not new["goal"].strip() or not new["acceptance"].strip():
            raise Conflict("goal and acceptance are required")
        if new["status"]=="completed" and any(self.todo(d)["status"]!="completed" for d in new["depends_on"]):
            raise Conflict("unmet dependency")
        if status == "completed":
            from .pipeline import guard_completion
            from . import chief_review
            asking = generation is not None and not proven.chief_may_accept(self, t)
            local = chief_review.record_stages(self, t, asking=asking)
            guard_completion(self, t, new, awaiting_user=local and asking)
            if local:
                new["revision"] = self.todo(todo_id)["revision"]
            if confirm_revision is not None or criteria!=kept or any(new[k]!=t[k] for k in ("goal","spec_ref","authority")):
                raise Conflict("change the Goal first; its new revision needs its own evidence")
            if asking:
                self._ask_acceptance(t,generation,evidence,delivery,write_key)
                return
            rows=proven.current(self,t)
            proven.refuse([r for r in rows if not proven.met(r)])
            new["evidence"]=list(evidence or map(proven.describe,rows))
        new_goal = confirm_revision is None and (first_goal or
            criteria!=kept or any(new[k]!=t[k] for k in ("goal","spec_ref","authority")))
        if new_goal:
            goals.write(self,todo_id,new["goal"],criteria,new["spec_ref"],new["authority"],"user",confirmed=True,relayed=t if relayed else None)
        if new_goal or confirm_revision is not None or any(new[k]!=t[k] for k in ("depends_on","project")) or new["status"]=="cancelled":
            if t["decision"]:
                self._legacy_decision(t)
                for d in self.open_decisions(todo_id):
                    self._publish("superseded:"+d["id"],todo_id,"decision.superseded","Decision superseded by a user change: "+d["question"])
                    self.db.execute("UPDATE outbox SET seen=1 WHERE id=?",("decision:"+d["id"],))
                self.db.execute("UPDATE decisions SET state='superseded',updated=? WHERE todo_id=? AND state='open'",(now(),todo_id))
                new["decision"]=None
                new["decision_id"]=None
                new["decision_basis"]=None
                if status is None and new["status"]=="blocked":
                    new["status"]="active"
            new["decision_answer"]=None
            if new["status"]=="completed" and status!="completed":
                new["status"]="reviewing"
                new["evidence"]=[]
        new["revision"] += 1
        self.db.execute(
            "UPDATE todos SET status=?,mode=?,next_action=?,evidence=?,decision=?,revision=?,updated=?,priority=?,project=?,depends_on=?,decision_id=?,decision_basis=?,decision_answer=?,topic_id=?,reopened=? WHERE id=?",
            (new["status"], new["mode"],
             new["next_action"], encode(new["evidence"]), new["decision"], new["revision"], now(),new["priority"],
             new["project"],encode(new["depends_on"]),new["decision_id"],new["decision_basis"],
             encode(new["decision_answer"]) if new["decision_answer"] else None,new["topic_id"],
             now() if t["status"]=="completed"!=new["status"] else t["reopened"],todo_id))
        self._keyed(todo_id,write_key)
        self.db.execute("UPDATE actions SET state='cancelled',updated=? WHERE todo_id=? AND state='prepared'",
                        (now(), todo_id))
        if status=="completed" and delivery and "retire" in t["authority"]:
            from .retirement import prepare
            try:
                prepare(self,new,self.profile()["generation"],delivery)
            except Conflict as e:
                if generation is not None:raise
                # The user's acceptance stands even when the Worker can no longer be retired.
                self._publish("retire-attention:"+todo_id+":"+str(new["revision"]),todo_id,"attention",str(e))
        if new["status"] in ("completed","cancelled"):
            self.db.execute("UPDATE timers SET cancelled=1 WHERE todo_id=? AND fired=0",(todo_id,))
            self.db.execute("UPDATE inbox SET settled=1,disposition=? WHERE todo_id=? AND settled=0 AND wake_id IS NULL",
                            ("todo terminal: "+new["status"],todo_id))
        # Agent-authored progress is not a new external wake.
        elif generation is None:
            self._event("todo:"+todo_id+":"+str(new["revision"]),todo_id,"todo.changed",{"revision":new["revision"]})
        if (new["status"]=="completed")!=(t["status"]=="completed"):
            self._dependent_change(todo_id,new["revision"])

    def propose_goal(self,todo_id,expected,generation,*,goal=None,acceptance=None,spec_ref=None,basis=""):
        """The Chief drafts the next Goal revision. The confirmed one stays in force until the user confirms the draft."""
        from . import goal as goals
        if not basis.strip():raise Conflict("a proposed Goal needs its basis")
        with self.tx():
            self.check_generation(generation)
            t=self.todo(todo_id)
            if t["revision"]!=expected:raise Conflict("todo revision changed")
            if t["mode"]!="auto" or t["status"] in ("completed","cancelled") or self.transferred_out(todo_id):
                raise Conflict("todo is not automatically managed")
            base=goals.current(self,todo_id) or goals.latest(self,todo_id)
            content=(goal if goal is not None else base["goal"],
                     goals.items(acceptance if acceptance is not None else base["criteria"], base["criteria"]),
                     spec_ref if spec_ref is not None else base["spec_ref"])
            d=t["goal_draft"]
            if d and (d["goal"],goals.items(d["criteria"]),d["spec_ref"],d["basis"])==(*content,basis):
                return t
            number=goals.write(self,todo_id,*content,base["authority"],"chief",basis)
            checks=["%s：%s" % (c["text"]," ".join(c["check"])) for c in content[1] if c.get("check")]
            self._publish("goal:"+todo_id+":"+str(number),todo_id,"goal.proposed","\n".join([basis,*(["Core 将运行的检查：",*checks] if checks else [])]))
        return self.todo(todo_id)

    def confirm_goal(self,todo_id,revision):
        return self.change_todo(todo_id,self.todo(todo_id)["revision"],confirm_revision=revision)

    def discard_goal(self,todo_id,revision):
        from . import goal as goals
        with self.tx():
            goals.settle(self,todo_id,revision,"discarded_at")
        return self.todo(todo_id)

    def _archive_binding(self,member_id,todo_id,binding,native_session,joined_at,reason):
        self.db.execute("INSERT INTO binding_history(id,member_id,todo_id,binding,native_session,joined_at,retired_at,reason) VALUES(?,?,?,?,?,?,?,?)",
                        (uuid.uuid4().hex,member_id,todo_id,encode(binding),native_session,joined_at,now(),reason))

    def remember_native(self,member_id,expected,native_session):
        native_session=native_key(native_session)
        if not native_session:return False
        with self.tx():
            p=self.profile()
            if member_id==p["id"]:
                if p["binding"]!=expected or p["native_session"] not in (None,native_session):return False
                if p["native_session"] is None:
                    self.db.execute("UPDATE chief SET native_session=? WHERE slot=1",(native_session,))
                return True
            w=self.row("SELECT * FROM workers WHERE worker_id=?",(member_id,))
            if not w or decode(w["binding"])!=expected or w["native_session"] not in (None,native_session):return False
            if w["native_session"] is None:
                self.db.execute("UPDATE workers SET native_session=? WHERE worker_id=?",(native_session,member_id))
                self.db.execute("UPDATE actions SET native_session=? WHERE worker_id=? AND target=? AND native_session IS NULL",
                                (native_session,member_id,w["binding"]))
            return True

    def rebind_worker(self,worker_id,expected,binding,native_session,reason,worktree=None):
        """The caller has verified unique hc-session or managed-label continuity.
        Preserve logical ownership; historical effects retain the actual target."""
        with self.tx():
            return self._rebind_worker(worker_id,expected,binding,native_session,reason,worktree)

    def _rebind_worker(self,worker_id,expected,binding,native_session,reason,worktree=None):
        w=self.row("SELECT * FROM workers WHERE worker_id=?",(worker_id,))
        if not w or decode(w["binding"])!=expected:return False
        t=self.todo(w["todo_id"])
        if t["status"] in ("completed","cancelled"):return False
        other=self.row("SELECT worker_id FROM workers WHERE address=?",(binding["address"],))
        p=self.profile()
        if (other and other["worker_id"]!=worker_id) or (p["binding"] and p["binding"]["address"]==binding["address"]):
            raise Conflict("replacement address is already managed")
        native_session=native_key(native_session)
        if expected==binding and w["native_session"]==native_session:return False
        if w["route_state"]=="bound":
            self._archive_binding(worker_id,w["todo_id"],expected,w["native_session"],w["joined_at"],reason)
        binding={**binding,"route_epoch":uuid.uuid4().hex}
        joined=w["joined_at"] if native_session and native_session==w["native_session"] else now()
        self.db.execute("UPDATE workers SET address=?,binding=?,native_session=?,observed=NULL,progress_at=?,joined_at=?,route_state='bound',worktree=? WHERE worker_id=?",
                        (binding["address"],encode(binding),native_session,now(),joined,w["worktree"] if worktree is None else worktree,worker_id))
        # Only never-invoked or positively not-sent human mail follows the
        # same logical member. Unknown/confirmed effects never retarget.
        self.db.execute("UPDATE actions SET target=?,native_session=?,updated=? WHERE worker_id=? AND state='prepared' AND sender='human'",
                        (encode(binding),native_session,now(),worker_id))
        self.db.execute("UPDATE actions SET state='cancelled',receipt=?,updated=? WHERE worker_id=? AND state='prepared' AND sender='chief'",
                        (encode({"reason":"physical Worker binding changed; revalidate goal"}),now(),worker_id))
        self._event("rebound:"+uuid.uuid4().hex,w["todo_id"],"worker.rebound",
                    {"worker_id":worker_id,"previous":expected["address"],"address":binding["address"],"same_native_session":bool(native_session and native_session==w["native_session"]),"reason":reason})
        return True

    def rebind_chief(self,expected,binding,native_session,reason):
        """Recover an existing authorized Chief; fence the old controller."""
        with self.tx():
            p=self.profile()
            native_session=native_key(native_session)
            if p["binding"]!=expected or p["mode"]=="stopped" or (expected==binding and p["native_session"]==native_session):return False
            binding={**binding,"route_epoch":uuid.uuid4().hex}
            if self.row("SELECT address FROM workers WHERE address=?",(binding["address"],)):
                raise Conflict("replacement Chief is a managed Worker")
            self._archive_binding(p["id"],None,expected,p["native_session"],p["activated_at"],reason)
            self.db.execute("UPDATE actions SET state='cancelled',updated=? WHERE state='prepared' AND sender='chief'",(now(),))
            w=self.open_wake()
            if w:
                self._release_wake(w["id"])
                self.db.execute("UPDATE wakes SET state='abandoned',summary=?,updated=? WHERE id=?",("controller recovered: "+reason,now(),w["id"]))
            self.db.execute("UPDATE chief SET binding=?,generation=generation+1,native_session=?,activated_at=?,health='recovered; reconcile pending work' WHERE slot=1",
                            (encode(binding),native_session,now()))
            self._event("chief-rebound:"+uuid.uuid4().hex,None,"chief.rebound",
                        {"previous":expected["address"],"address":binding["address"],"same_native_session":bool(native_session and native_session==p["native_session"]),"reason":reason})
            return True

    def _bind(self,todo_id,binding,worktree=""):
        t=self.todo(todo_id)
        if t["status"] in ("completed","cancelled"):raise Conflict("cannot bind to terminal todo")
        if self.transferred_out(todo_id):raise Conflict("Todo ownership was transferred to another Profile; bind it there")
        p=self.profile()
        if p["binding"] and p["binding"]["address"]==binding["address"]:raise Conflict("Chief cannot bind itself as worker")
        current=self.row("SELECT * FROM workers WHERE address=?",(binding["address"],))
        if current and current["todo_id"]!=todo_id:raise Conflict("worker belongs to another Todo; explicitly unbind first")
        binding=without_route(binding)
        if current and without_route(decode(current["binding"]))==binding and current["worktree"]==worktree:return False
        wid=current["worker_id"] if current else "w-"+uuid.uuid4().hex
        binding={**binding,"route_epoch":uuid.uuid4().hex}
        if current:self._archive_binding(wid,todo_id,decode(current["binding"]),current["native_session"],current["joined_at"],"explicit rebind")
        self.db.execute("INSERT INTO workers(todo_id,address,binding,progress_at,worktree,joined_at,worker_id,native_session) VALUES(?,?,?,?,?,?,?,?)"
                        " ON CONFLICT(todo_id,address) DO UPDATE SET binding=excluded.binding,observed=NULL,progress_at=excluded.progress_at,worktree=excluded.worktree,joined_at=excluded.joined_at,native_session=excluded.native_session",
                        (todo_id,binding["address"],encode(binding),now(),worktree,now(),wid,native_key(binding.get("session"))))
        self.db.execute("UPDATE actions SET state='cancelled',updated=? WHERE todo_id=? AND state='prepared'",(now(),todo_id))
        return True

    def bind(self,todo_id,binding,worktree=""):
        """Returns the binding as stored, with the route_epoch later pins compare against."""
        with self.tx():
            self._bind(todo_id,binding,worktree)
            return decode(self.row("SELECT binding FROM workers WHERE todo_id=? AND address=?",(todo_id,binding["address"]))["binding"])

    def unbind(self,todo_id,address):
        with self.tx():
            if self.row("SELECT id FROM actions WHERE todo_id=? AND state='unknown' LIMIT 1",(todo_id,)):
                raise Conflict("reconcile uncertain effects before unbinding")
            w=self.row("SELECT * FROM workers WHERE todo_id=? AND address=?",(todo_id,address))
            if not w:raise Conflict("worker not bound to this Todo")
            self._archive_binding(w["worker_id"],todo_id,decode(w["binding"]),w["native_session"],w["joined_at"],"explicit release")
            self.db.execute("DELETE FROM workers WHERE todo_id=? AND address=?",(todo_id,address))
            self.db.execute("UPDATE actions SET state='cancelled',updated=? WHERE todo_id=? AND state='prepared'",(now(),todo_id))
            self._event("unbind:"+uuid.uuid4().hex,todo_id,"worker.unbound",{"address":address})

    def pending_launches(self):
        return [{**r,"target":decode(r["target"]),"receipt":decode(r["receipt"])} for r in self.rows(
            "SELECT * FROM actions WHERE kind='launch' AND state='confirmed' AND association IS NULL ORDER BY updated")]

    def associate_launch(self,action_id,binding=None,worktree="",reason=None,native_status=None):
        with self.tx():
            a=self.row("SELECT * FROM actions WHERE id=? AND kind='launch' AND state='confirmed' AND association IS NULL",(action_id,))
            if not a:return False
            t=self.todo(a["todo_id"])
            if t["status"] in ("completed","cancelled") or self.transferred_out(a["todo_id"]):
                self.db.execute("UPDATE actions SET association='ignored' WHERE id=?",(action_id,))
                return False
            if binding is not None:
                intent=decode(a["intent"])
                recovering=intent.get("recover_worker")
                if intent.get("expected_native_session") and native_key(binding.get("session"))!=intent["expected_native_session"]:
                    raise Conflict("resumed process has not proved the same native session; leave launch pending")
                if recovering:
                    old=self.row("SELECT * FROM workers WHERE worker_id=? AND todo_id=?",(recovering,a["todo_id"]))
                    if not old or decode(old["binding"])!=intent.get("previous_binding"):
                        raise Conflict("recovery binding changed; inspect the launched Worker")
                    if not self._rebind_worker(recovering,decode(old["binding"]),binding,binding.get("session"),
                                               "verified recovery launch",worktree):
                        raise Conflict("recovery Worker did not establish a new binding")
                else:self._bind(a["todo_id"],binding,worktree)
                result="bound"
                kind="worker.ready" if native_status in ("idle","done") and not intent.get("worker_check") else "worker.associated"
                payload={"action":action_id,"address":binding["address"],"worktree":worktree,"status":native_status}
            else:
                result="failed"
                kind="worker.launch_failed"
                payload={"action":action_id,"reason":reason}
            owner=self.row("SELECT worker_id FROM workers WHERE todo_id=? AND address=?", (a["todo_id"],binding["address"])) if binding is not None else None
            self.db.execute("UPDATE actions SET association=?,worker_id=COALESCE(?,worker_id) WHERE id=?",
                            (result,owner["worker_id"] if owner else None,action_id))
            self._event("launch:"+action_id,a["todo_id"],kind,payload)
            return True

    def workers(self, active_only=True):
        rs=self.rows("SELECT w.*,t.mode,t.status,t.revision FROM workers w JOIN todos t ON w.todo_id=t.id"
                     +(" WHERE t.status NOT IN ('completed','cancelled')" if active_only else ""))
        for r in rs:
            r["binding"]=decode(r["binding"]); r["observed"]=decode(r["observed"])
        return rs

    def observe(self, todo_id, address, observed, stamp=None, expected_binding=None):
        with self.tx():
            w=self.row("SELECT * FROM workers WHERE todo_id=? AND address=?", (todo_id,address))
            if not w or self.todo(todo_id)["status"] in ("completed","cancelled"):
                return
            if expected_binding is not None and decode(w["binding"])!=expected_binding:
                return
            old=decode(w["observed"])
            if old == observed:
                return
            status=observed.get("status")
            self.db.execute("UPDATE workers SET observed=?,progress_at=? WHERE todo_id=? AND address=?",
                            (encode(observed),stamp or now(),todo_id,address))
            kind=None
            if engine(self.root)=="superagent":
                # Raw idle/done/blocked is useful in the Viewer, not a durable business transition.
                if status in ("error","finished","missing","identity_changed","unavailable"):
                    kind="worker.inspect"
            elif status in ("done","blocked","error","finished","missing","identity_changed","unavailable"):
                kind="worker."+status
            elif status in ("idle","working") and (old or {}).get("status") in ("blocked","error","unavailable","identity_changed","missing"):
                kind="worker.resumed"
            if kind:
                # The previous observation epoch distinguishes separate real
                # recovery/failure transitions; equal consecutive observations
                # already returned above.
                import hashlib
                digest=hashlib.sha256(encode([decode(w["binding"]),w["progress_at"],observed]).encode()).hexdigest()
                self._event("hc:"+digest,todo_id,kind,{"address":address,**observed})

    def timer(self, timer_id, todo_id, due, payload):
        if timer_id=="survey.watch":raise Conflict("use survey-watch for recurring discovery")
        with self.tx():
            if todo_id and self.todo(todo_id)["status"] in ("completed","cancelled"):
                raise Conflict("cannot schedule terminal todo")
            if isinstance(payload,dict) and "awaitDispatch" in payload:
                from . import dispatch_receipts
                if timer_id=="rook.poll" or not todo_id:
                    raise Conflict("a Dispatch timer needs a Todo and an ordinary timer ID")
                current=next(iter(dispatch_receipts.project(self,todo_id)),None)
                if not current or current["id"]!=payload["awaitDispatch"] or not current["input"]:
                    raise Conflict("a Dispatch timer must name the current accepted Dispatch")
                payload={**payload,"dispatchDeferrals":0}
            if self.row("SELECT id FROM timers WHERE id=?", (timer_id,)):
                raise Conflict("timer id already used")
            self.db.execute("INSERT INTO timers(id,todo_id,due,payload) VALUES(?,?,?,?)",
                            (timer_id,todo_id,due,encode(payload)))

    def fire_timers(self, stamp=None, *, live_workers=()):
        from . import dispatch_receipts
        stamp=now() if stamp is None else stamp
        fired=0
        with self.tx():
            rs=self.rows("SELECT * FROM timers WHERE fired=0 AND cancelled=0 AND id NOT IN ('survey.watch','rook.poll') AND due<=?",(stamp,))
            for r in rs:
                payload=decode(r["payload"])
                dispatch=payload.get("awaitDispatch") if isinstance(payload,dict) else None
                if dispatch:
                    attempts=dispatch_receipts.project(self,r["todo_id"])
                    current=next(iter(attempts),None)
                    reported=any(v["id"]==dispatch and v["report"] for v in attempts)
                    if reported or (current and current["input"] and current["id"]!=dispatch):
                        # A newer attempt or its exact durable report makes this
                        # timer obsolete. Do not acknowledge the report itself.
                        self.db.execute("UPDATE timers SET cancelled=1 WHERE id=?",(r["id"],))
                        continue
                    if (current and current["id"]==dispatch and current["state"]=="input_received" and current["workerId"] in live_workers
                            and payload.get("dispatchDeferrals",0)<2):
                        # The same driver pass verified a live, working Worker.
                        # Recheck twice, then let the normal patrol inspect it.
                        payload["dispatchDeferrals"]=payload.get("dispatchDeferrals",0)+1
                        self.db.execute("UPDATE timers SET due=?,payload=? WHERE id=?",
                                        (stamp+60,encode(payload),r["id"]))
                        continue
                self._event("timer:"+r["id"],r["todo_id"],"timer.due",payload)
                self.db.execute("UPDATE timers SET fired=1 WHERE id=?",(r["id"],))
                fired+=1
        return fired

    def next_timer_due(self):
        return self.row("SELECT MIN(due) AS due FROM timers WHERE fired=0 AND cancelled=0")["due"]

    def waiting_after_quiet_patrol(self,t):
        """Stop implicit polling of an unchanged, quiescent blocked goal.

        An explicit timer, fresh evidence, or a goal revision still re-enters
        normal management. Do not suppress a running/unverified Worker.
        """
        if t["status"]!="blocked":return False
        if self.row("SELECT id FROM actions WHERE todo_id=? AND state IN ('prepared','unknown')",(t["id"],)):
            return False
        for w in self.rows("SELECT observed,route_state FROM workers WHERE todo_id=?",(t["id"],)):
            if w["route_state"]!="bound" or (decode(w["observed"]) or {}).get("status") not in ("idle","done","finished"):
                return False
        event=self.row("SELECT kind,wake_id,settled FROM inbox WHERE todo_id=? ORDER BY created DESC,id DESC LIMIT 1",(t["id"],))
        if not event or event["kind"]!="timer.due" or not event["settled"]:return False
        return bool(self.row("SELECT created FROM wakes WHERE id=? AND created>=? AND id IN ("+
                             QUIET_PATROL_WAKES+")",(event["wake_id"],t["updated"])))

    def ensure_followups(self,delay=900,stamp=None):
        """Eligible goals get a follow-up unless an unchanged blocked goal is waiting on evidence."""
        from . import followup, handoff
        stamp=now() if stamp is None else stamp
        created=[]
        with self.tx():
            if self.profile()["mode"]!="auto":return created
            owner = (handoff.meta(self.root).get("pipeline") or {}).get("ownerTodoId")
            for row in self.rows("SELECT id FROM todos WHERE status NOT IN ('completed','cancelled')"):
                t=self.todo(row["id"])
                if not self.ready(t):continue
                if t["id"]==owner and self.row("SELECT 1 FROM inbox WHERE todo_id=? AND kind=? LIMIT 1",
                                              (owner,followup.KIND)):continue
                if self.row("SELECT id FROM inbox WHERE todo_id=? AND settled=0 LIMIT 1",(t["id"],)):continue
                if self.row("SELECT id FROM timers WHERE todo_id=? AND fired=0 AND cancelled=0 LIMIT 1",(t["id"],)):continue
                if self.waiting_after_quiet_patrol(t):continue
                key="watch:"+uuid.uuid4().hex
                self.db.execute("INSERT INTO timers(id,todo_id,due,payload) VALUES(?,?,?,?)",
                                (key,t["id"],stamp+delay,encode({"reason":"unresolved goal periodic reconciliation; inspect evidence, do not merely repeat prompts"})))
                created.append(key)
        return created

    def wake_backlog(self, wake, todo_id=None):
        """Project unclaimed delivery evidence without acknowledging or replaying it."""
        if not wake or wake["state"] != "running":
            return None
        args = (todo_id,) if todo_id else ()
        scope = " AND i.todo_id=?" if todo_id else ""
        r = self.row(
            "SELECT count(*) AS count, min(i.created) AS oldest,"
            " sum(CASE WHEN i.kind='worker.candidate_reported' THEN 1 ELSE 0 END) AS candidates"
            " FROM inbox i JOIN todos t ON t.id=i.todo_id"
            " WHERE i.settled=0 AND i.wake_id IS NULL"
            " AND i.kind IN ('worker.candidate_reported','worker.done')"
            " AND t.mode='auto' AND t.status NOT IN ('completed','cancelled')" + scope, args)
        if not r["count"]:
            return None
        # updated is the durable claim time while the wake remains running.
        return {"pendingCount":r["count"],"candidateCount":r["candidates"],
                "oldestQueuedAt":r["oldest"],"claimedAt":wake["updated"],
                "delayed":now()-r["oldest"]>=120}

    def pending_events(self, control_kinds=("effect.resolve",)):
        # Paused/manual/terminal tasks remain visible but do not trigger
        # autonomous work; pending events can be handled after resume.
        return [e for e in self.rows("SELECT i.* FROM inbox i LEFT JOIN todos t ON t.id=i.todo_id"
                         " WHERE i.settled=0 AND i.wake_id IS NULL AND i.kind<>'task.feedback' ORDER BY COALESCE(t.priority,0) DESC,i.created,i.id")
                if e["todo_id"] is None or e["kind"] in control_kinds or self.ready(self.todo(e["todo_id"])) or
                   (e["kind"] in ("worker.post","rook.spec_changed") and self.todo(e["todo_id"])["mode"]=="auto"
                    and self.todo(e["todo_id"])["status"] not in ("completed","cancelled")
                    and not self.transferred_out(e["todo_id"]))]

    def hand_to_superagent(self, event_ids):
        with self.tx():
            self.db.executemany("UPDATE inbox SET settled=1,disposition='superagent' WHERE id=? AND settled=0 AND wake_id IS NULL",
                                [(i,) for i in event_ids])

    def stop_for_chief_switch(self, wake_id):
        with self.tx():
            p=self.profile()
            wake=self.open_wake()
            if (p["transfer_id"] or p["mode"]!="auto" or not p["binding"] or not wake
                    or wake["id"]!=wake_id or not self.unclaimed_wake_exhausted(wake)):
                raise Conflict("the Chief wake changed; refresh before switching")
            if self.row("SELECT 1 FROM actions WHERE state IN ('prepared','unknown')"):
                raise Conflict("resolve prepared or unknown native actions before switching to SuperAgent")
            self.db.execute("UPDATE chief SET mode='stopped' WHERE slot=1")

    def engage_superagent(self, resume=False):
        with self.tx():
            p=self.profile()
            if p["transfer_id"]:raise Conflict("profile exported; source is fenced")
            if p["binding"] and p["mode"]=="auto":raise Conflict("stop the native Chief before switching this Profile to SuperAgent")
            wake=self.open_wake()
            if wake and (resume or p["mode"]!="stopped" or not self.unclaimed_wake_exhausted(wake)):
                raise Conflict("settle the open native wake before switching this Profile to SuperAgent")
            # On resume every in-flight action belongs to a SuperAgent Effect, which the running host reconciles by status.
            if not resume and self.row("SELECT 1 FROM actions WHERE state IN ('prepared','unknown')"):
                raise Conflict("resolve prepared or unknown native actions before switching this Profile to SuperAgent")
            if wake:
                self._release_wake(wake["id"])
                self.db.execute("UPDATE wakes SET state='abandoned',summary=?,updated=? WHERE id=?",
                                ("unclaimed wake released for SuperAgent",now(),wake["id"]))
            if p["binding"]:
                self._archive_binding(p["id"],None,p["binding"],p["native_session"],p["activated_at"],"superagent engine")
                self.db.execute("UPDATE chief SET generation=generation+1,binding=NULL,native_session=NULL WHERE slot=1")
            self.db.execute("UPDATE chief SET mode='auto',health='superagent' WHERE slot=1")
        return self.profile()

    def prepare_wake(self, generation):
        with self.tx():
            self.check_generation(generation)
            if self.open_wake():
                return None
            events=self.pending_events()
            if not events:
                return None
            wake_id=uuid.uuid4().hex
            self.db.execute("INSERT INTO wakes(id,generation,state,created,updated) VALUES(?,?,'sending',?,?)",
                            (wake_id,generation,now(),now()))
            self.db.executemany("UPDATE inbox SET wake_id=? WHERE id=?",[(wake_id,e["id"]) for e in events])
            return wake_id

    def delivery(self, wake_id, result, receipt):
        if result not in ("awaiting","uncertain","not_sent"):
            raise Conflict("invalid delivery result")
        with self.tx():
            w=self.row("SELECT * FROM wakes WHERE id=?",(wake_id,))
            if not w or w["state"] not in ("sending","awaiting","uncertain"):
                return False # actual claim/settlement beats the transport response
            if result == "not_sent":
                if w["claimed"]:
                    self.db.execute("UPDATE wakes SET state='uncertain',receipt=?,updated=? WHERE id=?",
                                    (encode(receipt),now(),wake_id))
                    return True
                self._release_wake(wake_id)
                result="abandoned"
            self.db.execute("UPDATE wakes SET state=?,receipt=?,updated=? WHERE id=?",
                            (result,encode(receipt),now(),wake_id))
            return True

    def _wake_batch_key(self,wake_id):
        ids=[r["id"] for r in self.rows("SELECT id FROM inbox WHERE wake_id=? AND settled=0 ORDER BY id",(wake_id,))]
        return "superseded notification:"+encode(ids)

    def unclaimed_wake_exhausted(self,wake):
        return (wake["state"]=="uncertain" and not wake["claimed"] and bool(self.row(
            "SELECT id FROM wakes WHERE generation=? AND summary=? LIMIT 1",
            (wake["generation"],self._wake_batch_key(wake["id"])))))

    def supersede_unclaimed(self,wake_id,generation,minimum_age=120):
        """Fence an inert notification before requeuing its events; never retry an external effect."""
        with self.tx():
            self.check_generation(generation)
            w=self.row("SELECT * FROM wakes WHERE id=?",(wake_id,))
            if not w or w["generation"]!=generation or w["state"]!="uncertain" or w["claimed"] or now()-w["updated"]<minimum_age:
                return False
            # At most one automatic supersession of an identical event batch.
            # Subsequent unresolved transport stays visible for operator reconciliation.
            if self.unclaimed_wake_exhausted(w):
                return False
            key=self._wake_batch_key(wake_id)
            self._release_wake(wake_id)
            self.db.execute("UPDATE wakes SET state='abandoned',summary=?,updated=? WHERE id=?",
                            (key,now(),wake_id))
            return True

    def recover_transport(self):
        with self.tx():
            self.db.execute("UPDATE wakes SET state='uncertain',updated=? WHERE state IN ('sending','awaiting')",(now(),))

    def claim(self, wake_id, generation, turn=None):
        with self.tx():
            self.check_generation(generation)
            w=self.row("SELECT * FROM wakes WHERE id=?",(wake_id,))
            if not w or w["generation"] != generation or w["state"] not in ("sending","awaiting","uncertain"):
                raise Conflict("wake not claimable")
            self.db.execute("UPDATE wakes SET state='running',claimed=1,claim_turn=?,updated=? WHERE id=?",(turn,now(),wake_id))
            return self.events_for(wake_id)

    def events_for(self, wake_id):
        return [{**r,"payload":decode(r["payload"])} for r in self.rows(
            "SELECT i.* FROM inbox i LEFT JOIN todos t ON i.todo_id=t.id WHERE i.wake_id=? AND i.settled=0"
            " ORDER BY COALESCE(t.priority,0) DESC, CASE WHEN i.kind='timer.due' THEN 1 ELSE 0 END,"
            " i.created,i.id",(wake_id,))]

    def recover_running(self, wake_id, generation, evidence):
        if not evidence.strip():
            raise Conflict("recovery requires evidence of ended control turn")
        with self.tx():
            self.check_generation(generation,auto=False)
            w=self.row("SELECT * FROM wakes WHERE id=?",(wake_id,))
            if not w or w["generation"]!=generation or w["state"]!="running":
                raise Conflict("wake not running")
            self.db.execute("UPDATE wakes SET state='uncertain',receipt=?,updated=? WHERE id=?",
                            (encode({"interrupted":evidence}),now(),wake_id))

    def resume_claimed(self, wake_id, generation):
        with self.tx():
            self.check_generation(generation)
            w=self.row("SELECT * FROM wakes WHERE id=?",(wake_id,))
            if not w or w["generation"]!=generation or w["state"]!="uncertain" or not w["claimed"] or w["recoveries"]>=2:
                return False
            self.db.execute("UPDATE wakes SET state='sending',recoveries=recoveries+1,updated=? WHERE id=?",(now(),wake_id))
            return True

    def cancel_action(self, action_id, reason):
        with self.tx():
            self.db.execute("UPDATE actions SET state='cancelled',receipt=?,updated=? WHERE id=? AND state='prepared'",
                            (encode({"reason":reason}),now(),action_id))

    def _project_dispatch(self, action_id, todo_id, kind, target, intent, worker_id=None):
        if kind not in ("send", "launch", "rook") or (kind == "send" and "ciFeedback" in intent):
            return None
        dispatch_id = "dispatch:" + action_id
        candidate_sha = intent.get("candidateSha") or intent.get("candidate_sha")
        state = "prepared"
        row = self.row("SELECT id FROM dispatches WHERE id=?", (dispatch_id,))
        if row:
            self.db.execute("UPDATE dispatches SET todo_id=?,goal_revision=?,worker_id=?,target=?,candidate_sha=?,state=?,updated=? WHERE id=?",
                            (todo_id, self.todo(todo_id)["work_revision"], worker_id, encode(target), candidate_sha, state, now(), dispatch_id))
        else:
            previous = self.row("SELECT id,attempt,state FROM dispatches WHERE todo_id=? ORDER BY created DESC LIMIT 1", (todo_id,))
            attempt = (previous["attempt"] + 1) if previous else 1
            retry_of = previous["id"] if previous and previous["state"] in ("failed", "unknown") else None
            self.db.execute("INSERT INTO dispatches(id,todo_id,goal_revision,attempt,retry_of,worker_id,target,candidate_sha,state,created,updated)"
                            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                            (dispatch_id,todo_id,self.todo(todo_id)["work_revision"],attempt,retry_of,worker_id,encode(target),candidate_sha,state,now(),now()))
        return dispatch_id

    def _sync_dispatch(self, action_id, state, receipt=None):
        row = self.row("SELECT id FROM dispatches WHERE id=?", ("dispatch:" + action_id,))
        if not row:
            return
        receipt = receipt or {}
        mapped = {"confirmed": "succeeded", "absent": "failed", "unknown": "unknown",
                  "prepared": "prepared", "cancelled": "cancelled"}.get(state, state)
        self.db.execute("UPDATE dispatches SET state=?,run_id=?,receipt_id=?,updated=? WHERE id=?",
                        (mapped, receipt.get("runId") or receipt.get("run_id"),
                         receipt.get("receiptId") or receipt.get("eventId") or action_id, now(),
                         "dispatch:" + action_id))

    def prepare_action(self, generation, todo_id, revision, action_id, kind, target, intent, wake_id=None, reply_to=None):
        with self.tx():
            self.check_generation(generation)
            t=self.todo(todo_id)
            if t["revision"] != revision or not self.ready(t):
                raise Conflict("todo changed or not automatically managed")
            if kind not in t["authority"]:
                raise Conflict("action not authorized for todo")
            from .rook import gate,gated
            spec=gate(self,t,kind) if gated(kind,intent) else None
            if kind=="launch":
                if self.row("SELECT 1 FROM inbox WHERE id IN (?,?)",("direct-runtime:"+todo_id,"native-pipeline:"+todo_id)):
                    raise Conflict("this Todo is bound to the direct Runtime, not a terminal Worker")
                if self.row("SELECT a.id FROM actions a JOIN inbox i ON i.id='chief-takeover:' || a.generation "
                            "WHERE a.todo_id=? AND a.kind='launch' AND a.state='confirmed' AND a.association IS NULL LIMIT 1",
                            (todo_id,)):
                    raise Conflict("associate the retired Chief's confirmed launch before dispatching another Worker")
                from .pipeline import guard_development_launch
                guard_development_launch(self,todo_id,target,intent,action_id)
            if kind=="merge":
                from .pipeline import guard_merge
                guard_merge(self,todo_id,intent)
            wid=None;sid=None
            if kind=="send":
                bound=self.row("SELECT binding,worker_id,native_session FROM workers WHERE todo_id=? AND address=? AND route_state='bound'",(todo_id,target["address"]))
                if not bound or decode(bound["binding"])!=target:
                    raise Conflict("worker identity is not bound to this todo")
                wid=bound["worker_id"];sid=bound["native_session"]
                from .launch_readiness import require_check
                require_check(self,todo_id,wid,sid)
                if "repair_of" in intent:
                    from .dispatch_receipts import guard_repair
                    guard_repair(self,todo_id,wid,intent["repair_of"],review=intent.get("review"))
            association=None
            if reply_to:
                if kind!="send" or intent.get("reply_to")!=reply_to or not wake_id:
                    raise Conflict("a queued reply must be a claimed, scoped send")
                post=self.row("SELECT * FROM group_native WHERE id=? AND kind='worker_post'",(reply_to,))
                if not post or post["todo_id"]!=todo_id or post["worker_id"]!=wid:
                    raise Conflict("reply must target the original Worker and Todo")
                association="reply:"+reply_to
            if wake_id:
                w=self.row("SELECT * FROM wakes WHERE id=?",(wake_id,))
                if not w or w["generation"]!=generation or w["state"]!="running":
                    raise Conflict("wake is not running")
            else:
                w=self.open_wake()
                if w:
                    raise Conflict("an open automatic wake must be claimed before acting")
            if self.row("SELECT id FROM actions WHERE todo_id=? AND state IN ('prepared','unknown') AND id<>? LIMIT 1",(todo_id,action_id)):
                raise Conflict("another action on this todo remains unresolved")
            if self.row("SELECT id FROM actions WHERE todo_id=? AND kind=? AND intent=? AND state='confirmed' AND ((? IS NOT NULL AND worker_id=?) OR (worker_id IS NULL AND target=?)) LIMIT 1",
                        (todo_id,kind,encode(intent),wid,wid,encode(target))):
                raise Conflict("same logical action already confirmed; inspect its receipt")
            previous=self.row("SELECT * FROM actions WHERE id=?",(action_id,))
            if previous:
                if ((previous["todo_id"],previous["kind"],previous["intent"]) != (todo_id,kind,encode(intent)) or
                    (previous["worker_id"]!=wid if wid else previous["target"]!=encode(target))):
                    raise Conflict("action id already belongs to different intent")
                if previous["state"] not in ("absent","cancelled"):
                    raise Conflict("action already recorded: "+previous["state"])
                self.db.execute("UPDATE actions SET generation=?,revision=?,goal_revision=?,wake_id=?,state='prepared',receipt=NULL,target=?,native_session=?,updated=?,association=?,rook_spec=? WHERE id=?",
                                (generation,revision,t["work_revision"],wake_id,encode(target),sid,now(),association,spec,action_id))
            else:
                self.db.execute("INSERT INTO actions(id,wake_id,todo_id,generation,revision,goal_revision,kind,target,intent,state,updated,created,worker_id,native_session,association,rook_spec)"
                                " VALUES(?,?,?,?,?,?,?,?,?,'prepared',?,?,?,?,?,?)",
                                (action_id,wake_id,todo_id,generation,revision,t["work_revision"],kind,encode(target),encode(intent),now(),now(),wid,sid,association,spec))
            self._project_dispatch(action_id, todo_id, kind, target, intent, wid)

    def grant_environment(self, todo_id, host, runtime, home, claude_dir, operation, version, fingerprint):
        if runtime!="claude-code" or operation!="install":
            raise Conflict("only the claude-code install repair is supported")
        if not all(os.path.isabs(p) and os.path.realpath(p)==p for p in (home,claude_dir)):
            raise Conflict("a grant names canonical absolute target directories")
        if not (host and version and fingerprint):
            raise Conflict("a grant binds the host, the component version and its artifact fingerprint")
        self.todo(todo_id)
        gid=uuid.uuid4().hex
        with self.tx():
            self.db.execute("INSERT INTO environment_grants(id,todo_id,host,runtime,home,claude_dir,operation,version,fingerprint,created)"
                            " VALUES(?,?,?,?,?,?,?,?,?,?)",(gid,todo_id,host,runtime,home,claude_dir,operation,version,fingerprint,now()))
        return self.row("SELECT * FROM environment_grants WHERE id=?",(gid,))

    def revoke_environment(self, grant_id):
        with self.tx():
            if not self.db.execute("UPDATE environment_grants SET revoked=? WHERE id=? AND revoked IS NULL",(now(),grant_id)).rowcount:
                raise Conflict("no active environment grant "+grant_id)

    def environment_scope(self, a, evidence):
        target=decode(a["target"])
        g=self.row("SELECT * FROM environment_grants WHERE id=? AND revoked IS NULL",(target.get("grant"),))
        if not g or g["todo_id"]!=a["todo_id"] or any(target.get(k)!=g[k] for k in GRANT_TARGET):
            raise Conflict("environment repair is outside an active user grant")
        if not environment_evidence_matches(g,evidence) or evidence.get("operation")!=decode(a["intent"]).get("operation"):
            raise Conflict("current environment evidence differs from the grant")
        return g

    def bound_worker(self, todo_id, address):
        self.todo(todo_id)
        if not self.row("SELECT 1 FROM workers WHERE todo_id=? AND address=? AND route_state='bound'",(todo_id,address)):
            raise Conflict("worker is not bound to this todo")

    def queue_native_decision(self, todo_id, address, card, decision, answers=None):
        if decision not in ("allow_once","deny","answer","revoke"):
            raise Conflict("a native prompt is decided allow_once, deny or answer, or revoked")
        if (decision=="answer")!=(answers is not None):
            raise Conflict("answers go with the decision answer, and only there")
        if engine(self.root)!="superagent":
            raise Conflict("native prompts are decided through SuperAgent; this Profile is not on the SuperAgent engine")
        request={"worker":address,**native_prompt(card)}
        if decision!="revoke" and (decision=="answer")!=(request["tool"]=="question"):
            raise Conflict("a question takes answers; an approval takes allow_once or deny")
        payload={"decision":decision,"request":request}
        if answers is not None:
            # SuperAgent validates the answers against the question; this only renames herdr-tools' fields.
            if not isinstance(answers,list) or not all(isinstance(a,dict) and set(a)<={"question_id","picks","other"} for a in answers):
                raise Conflict('answers are a JSON list of {"question_id","picks","other"}')
            payload["answers"]=[{"questionId":a.get("question_id"),"picks":a.get("picks"),**({"other":a["other"]} if a.get("other") is not None else {})}
                                for a in answers]
        event_id="native-decision:"+uuid.uuid4().hex
        with self.tx():
            self.bound_worker(todo_id,address)
            self._event(event_id,todo_id,"native.decision",payload)
        return {"queued":event_id,**payload}

    def queue_effect_resolution(self, todo_id, operation_id, outcome, evidence):
        """A person's evidence settles one unknown SuperAgent effect through the host."""
        if outcome not in ("confirmed","absent"):
            raise Conflict("an effect resolution is confirmed or absent")
        if not isinstance(operation_id,str) or not operation_id.strip() or len(operation_id)>200:
            raise Conflict("an effect operation id is required")
        if not isinstance(evidence,str) or not evidence.strip() or len(evidence)>8000:
            raise Conflict("effect resolution requires concrete evidence")
        if operation_id.startswith("hoopoe.dispatch:"):
            return self._resolve_dispatch(todo_id,operation_id,outcome,evidence)
        if engine(self.root)!="superagent":
            raise Conflict("effect resolution applies to the SuperAgent engine")
        event_id="effect-resolve:"+uuid.uuid4().hex
        payload={"operationId":operation_id.strip(),"outcome":outcome,"evidence":evidence.strip()}
        with self.tx():
            self.todo(todo_id)
            self._event(event_id,todo_id,"effect.resolve",payload,force_pending=True)
        return {"queued":event_id,"todo":todo_id,**payload}

    def _resolve_dispatch(self, todo_id, operation_id, outcome, evidence):
        """Record a person's word for `native_pipeline.dispatch_status`, which uses it only once another host answers for the pinned one."""
        from . import superagent_effects
        if outcome!="absent":
            raise Conflict("the Runtime confirms a dispatch by itself; a person can only say that it is not running")
        self.todo(todo_id)
        unknown=[e["operationId"] for e in superagent_effects.dispatches(self,todo_id) if e["state"]=="unknown"]
        if operation_id not in unknown:
            raise Conflict("this Todo has no unknown dispatch "+operation_id+"; its unknown dispatches: "+(", ".join(unknown) or "none"))
        payload={"operationId":operation_id,"outcome":outcome,"evidence":evidence.strip()}
        event_id="dispatch-resolve:"+uuid.uuid4().hex
        with self.tx():
            self._event(event_id,todo_id,"dispatch.resolve",payload)
            # Evidence for the next probe, never a wake for the Chief.
            self.db.execute("UPDATE inbox SET settled=1,disposition='evidence' WHERE id=?",(event_id,))
        return {"recorded":event_id,"todo":todo_id,**payload}

    def recheck_environment(self, action_id, generation, evidence):
        with self.tx():
            self.check_generation(generation)
            a=self.row("SELECT * FROM actions WHERE id=? AND kind='environment' AND state='unknown'",(action_id,))
            t=self.todo(a["todo_id"]) if a else None
            if not a or a["generation"]!=generation or t["revision"]!=a["revision"] or not self.ready(t) or "environment" not in t["authority"]:
                raise Conflict("environment repair lost authority")
            return self.environment_scope(a,evidence)

    def begin_action(self, action_id, generation, evidence=None):
        with self.tx():
            self.check_generation(generation)
            a=self.row("SELECT * FROM actions WHERE id=?",(action_id,))
            if not a or a["generation"]!=generation or a["state"]!="prepared":
                raise Conflict("action not prepared by current generation")
            t=self.todo(a["todo_id"])
            if t["revision"]!=a["revision"] or not self.ready(t) or a["kind"] not in t["authority"]:
                raise Conflict("action lost authority")
            from .rook import admitted
            admitted(self,t,a)
            if a["wake_id"]:
                w=self.row("SELECT * FROM wakes WHERE id=?",(a["wake_id"],))
                if not w or w["state"]!="running" or w["generation"]!=generation:
                    raise Conflict("action lost its wake")
            if a["kind"]=="environment":
                self.environment_scope(a,evidence or {})
            if a["kind"]=="send":
                target=decode(a["target"])
                bound=self.row("SELECT binding FROM workers WHERE todo_id=? AND address=? AND route_state='bound'",(a["todo_id"],target["address"]))
                if not bound or decode(bound["binding"])!=target:
                    raise Conflict("worker identity no longer bound")
                from .launch_readiness import require_check
                require_check(self,a["todo_id"],a["worker_id"],a["native_session"])
                pending = decode(a["intent"])
                if "ciFeedback" in pending or "ciRepair" in pending:
                    from .dispatch_receipts import guard_ci_feedback
                    checks = pending["ciRepair"] if "ciRepair" in pending else pending["ciFeedback"]
                    guard_ci_feedback(self, a["todo_id"], a["worker_id"], checks,
                                      repair_of=pending.get("repair_of"), prepared_action_id=action_id)
                if "repair_of" in pending:
                    from .dispatch_receipts import guard_repair
                    guard_repair(self,a["todo_id"],a["worker_id"],pending["repair_of"],ignore=action_id,review=pending.get("review"))
            if a["kind"]=="launch":
                intent=decode(a["intent"])
                from .pipeline import guard_development_launch
                guard_development_launch(self,a["todo_id"],decode(a["target"]),intent,action_id)
                if intent.get("recover_worker"):
                    bound=self.row("SELECT binding,route_state FROM workers WHERE worker_id=? AND todo_id=?",(intent["recover_worker"],a["todo_id"]))
                    if not bound or bound["route_state"]!="bound" or decode(bound["binding"])!=intent.get("previous_binding"):
                        raise Conflict("recovery binding changed before launch admission")
            if a["kind"]=="merge":
                from .pipeline import guard_merge
                guard_merge(self,a["todo_id"],decode(a["intent"]))
            # This commit is the boundary at which the external call is in
            # flight. A later takeover cannot recall an already started call.
            self.db.execute("UPDATE actions SET state='unknown',updated=? WHERE id=?",(now(),action_id))
        return {**a,"target":decode(a["target"]),"intent":decode(a["intent"])}

    def group_input(self,body,message_id=None,require_binding=True):
        if not body.strip():raise Conflict("message is empty")
        mid=message_id or uuid.uuid4().hex
        with self.tx():
            if self.row("SELECT 1 FROM inbox WHERE id=?",("task-feedback:"+mid,)):
                raise Conflict("message id belongs to Task Feedback")
            if self.row("SELECT id FROM actions WHERE id=?",(mid,)):
                raise Conflict("message id belongs to a Worker instruction")
            old=self.row("SELECT body FROM group_inputs WHERE id=?",(mid,))
            if old:
                if old["body"]!=body:raise Conflict("message id belongs to different content")
                return mid
            # A handoff is durable before its Chief exists, so a later start reads it;
            # the interactive composer still waits for a bound Chief.
            if require_binding and not self.profile()["binding"]:raise Conflict("activate Chief before sending a group message")
            self.db.execute("INSERT INTO group_inputs(id,body,created) VALUES(?,?,?)",(mid,body,now()))
            self._event("group:"+mid,None,"human.message",{"message_id":mid,"body":body,"source":"explicit local group input"})
        return mid

    def queue_human_send(self,todo_id,binding,expected,body,message_id=None):
        """Durably accept a user message; no hc call on the composer path."""
        if not body.strip():raise Conflict("message is empty")
        with self.tx():
            t=self.todo(todo_id)
            w=self.row("SELECT binding,worker_id,native_session FROM workers WHERE todo_id=? AND address=?",(todo_id,binding["address"]))
            if not w or decode(w["binding"])!=binding:raise Conflict("Worker binding changed")
            if message_id:
                if self.row("SELECT 1 FROM inbox WHERE id=?",("task-feedback:"+message_id,)):
                    raise Conflict("message id belongs to Task Feedback")
                if self.row("SELECT id FROM group_inputs WHERE id=?",(message_id,)):
                    raise Conflict("message id belongs to a Chief instruction")
                previous=self.row("SELECT * FROM actions WHERE id=?",(message_id,))
                if previous:
                    if previous["sender"]!="human" or previous["worker_id"]!=w["worker_id"] or decode(previous["intent"])!={"message":body}:
                        raise Conflict("message id belongs to another recipient or content")
                    return message_id
            if t["revision"]!=expected or t["status"] in ("completed","cancelled"):
                raise Conflict("Todo changed or ended")
            revision=expected
            if t["mode"]!="manual":
                revision+=1
                self.db.execute("UPDATE todos SET mode='manual',revision=?,updated=? WHERE id=?",(revision,now(),todo_id))
                self.db.execute("UPDATE actions SET state='cancelled',updated=? WHERE todo_id=? AND state='prepared'",(now(),todo_id))
            aid=message_id or uuid.uuid4().hex
            # The user's own message skips the Chief dispatch gate but stays bound to the Rook Spec version it was written against.
            from .rook import version
            link=self.row("SELECT * FROM rook_tasks WHERE todo_id=?",(todo_id,))
            self.db.execute("INSERT INTO actions(id,todo_id,generation,revision,kind,target,intent,state,updated,sender,created,worker_id,native_session,rook_spec)"
                            " VALUES(?,?,?,?,'send',?,?,'prepared',?,'human',?,?,?,?)",
                            (aid,todo_id,self.profile()["generation"],revision,encode(binding),encode({"message":body}),now(),now(),w["worker_id"],w["native_session"],
                             version(link) if link else None))
            self._event("takeover:"+aid,todo_id,"human.takeover",{"action":aid,"address":binding["address"]})
            return aid

    def queued_human(self):
        return [{**r,"target":decode(r["target"]),"intent":decode(r["intent"])} for r in self.rows(
            "SELECT * FROM actions WHERE sender='human' AND kind='send' AND state='prepared' ORDER BY created,id")]

    def admit_human_send(self,aid):
        """One in-flight effect per Todo; queued messages stay explicit."""
        with self.tx():
            if self.profile()["mode"]=="stopped" or self.profile()["transfer_id"]:return False
            a=self.row("SELECT * FROM actions WHERE id=? AND sender='human' AND state='prepared'",(aid,))
            if not a:return False
            t=self.todo(a["todo_id"]);b=decode(a["target"])
            w=self.row("SELECT binding FROM workers WHERE todo_id=? AND address=?",(a["todo_id"],b["address"]))
            detached=self.row("SELECT route_state FROM workers WHERE worker_id=?",(a["worker_id"],))
            if detached and detached["route_state"]=="detached":return False
            if (t["mode"]!="manual" or t["revision"]!=a["revision"] or t["status"] in ("completed","cancelled")
                    or not w or decode(w["binding"])!=b):
                self.db.execute("UPDATE actions SET state='cancelled',receipt=?,updated=? WHERE id=?",
                                (encode({"reason":"user scope or binding changed while queued"}),now(),aid))
                return False
            if t["rook"] and a["rook_spec"]!=t["rook"]["spec_version"]:
                reason="Rook Spec changed from %s to %s after this message was written; read RK and resend"%(a["rook_spec"],t["rook"]["spec_version"])
                self.db.execute("UPDATE actions SET state='cancelled',receipt=?,updated=? WHERE id=?",(encode({"reason":reason}),now(),aid))
                self._event("human-send-stale:"+aid,a["todo_id"],"human.send_cancelled",{"action":aid,"reason":reason})
                return False
            if self.row("SELECT id FROM actions WHERE todo_id=? AND state='unknown' LIMIT 1",(a["todo_id"],)):return False
            # Preserve FIFO and do not send a second message to the same target
            # while an earlier accepted turn has not yielded a native response.
            earlier=self.row("SELECT id FROM actions WHERE todo_id=? AND sender='human' AND state='prepared' AND (created<? OR (created=? AND id<?)) LIMIT 1",
                             (a["todo_id"],a["created"],a["created"],aid))
            if earlier:return False
            self.db.execute("UPDATE actions SET state='unknown',updated=? WHERE id=?",(now(),aid))
            return {**a,"target":b,"intent":decode(a["intent"])}

    def cancel_human_send(self,aid,reason):
        with self.tx():
            a=self.row("SELECT todo_id FROM actions WHERE id=? AND sender='human' AND state='prepared'",(aid,))
            if not a:return
            self.db.execute("UPDATE actions SET state='cancelled',receipt=?,updated=? WHERE id=?",(encode({"reason":reason}),now(),aid))
            self._event("human-send-stale:"+aid,a["todo_id"],"human.send_cancelled",{"action":aid,"reason":reason})

    def defer_human_send(self,aid,reason):
        # Only called when the adapter proves that no send was attempted.
        with self.tx():
            self.db.execute("UPDATE actions SET state='prepared',receipt=?,updated=? WHERE id=? AND sender='human' AND state='unknown'",
                            (encode({"reason":reason}),now(),aid))

    def post_worker(self,member,message_id,body,kind,relation,candidate=None):
        """A verified member submits evidence, never a grant of authority."""
        if kind not in ("progress","help","decision","complete","review") or not body.strip() or len(body)>16000:
            raise Conflict("post requires a supported kind and 1..16000 characters")
        with self.tx():
            self._current_member(member)
            if self.todo(member["todo_id"])["status"] in ("completed","cancelled"):
                raise Conflict("Worker's goal has ended")
            if relation:
                a=self.row("SELECT * FROM actions WHERE id=? AND kind='send'",(relation,))
                if (not a or a["worker_id"]!=member["member_id"] or a["todo_id"]!=member["todo_id"]
                        or a["state"] not in ("confirmed","unknown")
                        or not (decode(a["target"])==member["binding"] or
                                (a["native_session"] and a["native_session"]==member["native_session"]))):
                    raise Conflict("post reply-to is not a delivered or in-flight instruction for this Worker")
            if relation and kind=="progress":
                from .dispatch_receipts import input_receipt
                input_receipt(self,member,relation,member.get("native_session"),"worker_ack")
            if candidate is not None:
                if kind!="complete" or not relation:
                    raise Conflict("--candidate requires a completion post linked with --reply-to")
                from .dispatch_receipts import report_receipt
                report_receipt(self, member, relation, candidate, message_id)
            source="worker post / "+kind
            linked="chief-msg:"+relation if relation else None
            old=self.row("SELECT * FROM group_native WHERE id=?",(message_id,))
            if old:
                if (old["kind"],old["worker_id"],old["todo_id"],old["body"],old["source"],old["relation"])!=(
                    "worker_post",member["member_id"],member["todo_id"],body,source,linked):
                    raise Conflict("message id belongs to different content")
                return message_id
            stamp=now()
            self.db.execute("INSERT INTO group_native(id,member,todo_id,role,address,session_id,kind,body,source,relation,created,captured,worker_id)"
                            " VALUES(?,?,?,'worker',?,?, 'worker_post',?,?,?,?,?,?)",
                            (message_id,member["key"],member["todo_id"],member["address"],member["native_session"],
                             body,source,linked,stamp,stamp,member["member_id"]))
            self._event("post:"+message_id,member["todo_id"],"worker.post",
                        {"message_id":message_id,"worker_id":member["member_id"],"address":member["address"],"kind":kind,"relation":linked})
            return message_id

    def _current_member(self,member):
        w=self.row("SELECT * FROM workers WHERE worker_id=? AND route_state='bound'",(member["member_id"],))
        if not w or decode(w["binding"])!=member["binding"] or w["todo_id"]!=member["todo_id"]:
            raise Conflict("Worker membership changed")
        return w

    def queued_replies(self):
        return [{**r,"target":decode(r["target"]),"intent":decode(r["intent"])} for r in self.rows(
            "SELECT * FROM actions WHERE kind='send' AND sender='chief' AND state='prepared' AND association LIKE 'reply:%' ORDER BY created,id")]

    def admit_reply(self,aid,member=None,read_mail=False):
        """Exactly one path claims a queued reply: native send or Worker pull.
        A pull receipt is retrievable again after a lost CLI response.
        """
        with self.tx():
            a=self.row("SELECT * FROM actions WHERE id=? AND kind='send' AND sender='chief' AND association LIKE 'reply:%'",(aid,))
            if not a:return None
            t=self.todo(a["todo_id"]);b=decode(a["target"])
            w=self.row("SELECT * FROM workers WHERE worker_id=? AND route_state='bound'",(a["worker_id"],))
            if member:
                self._current_member(member)
                if a["worker_id"]!=member["member_id"] or a["todo_id"]!=member["todo_id"]:raise Conflict("reply belongs to another Worker")
            p=self.profile()
            receipt=decode(a["receipt"]) or {}
            # Do not surface an old instruction as new work after scope changes.
            valid=(p["mode"]=="auto" and p["generation"]==a["generation"] and t["revision"]==a["revision"]
                   and self.ready(t) and "send" in t["authority"] and w and decode(w["binding"])==b)
            if valid and a["state"]=="prepared":
                from .rook import admitted
                try:admitted(self,t,a)
                except Conflict:valid=False
            if a["state"]=="confirmed":
                if read_mail and valid and receipt.get("mail_read"):
                    return {**a,"target":b,"intent":decode(a["intent"]),"receipt":receipt}
                return None
            if a["state"]!="prepared":return None
            if not valid:
                self.db.execute("UPDATE actions SET state='cancelled',receipt=?,updated=? WHERE id=?",
                                (encode({"reason":"queued reply no longer has current authority or binding"}),now(),aid))
                return None
            if self.row("SELECT id FROM actions WHERE todo_id=? AND state='unknown' LIMIT 1",(a["todo_id"],)):return None
            if read_mail:
                if not member:raise Conflict("verified Worker required")
                receipt={"mail_read":True,"worker_id":a["worker_id"],"address":member["address"]}
                self.db.execute("UPDATE actions SET state='confirmed',receipt=?,updated=? WHERE id=?",(encode(receipt),now(),aid))
                a["state"]="confirmed"
            else:
                self.db.execute("UPDATE actions SET state='unknown',updated=? WHERE id=?",(now(),aid))
                a["state"]="unknown"
            return {**a,"target":b,"intent":decode(a["intent"]),"receipt":receipt}

    def defer_reply(self,aid,reason):
        with self.tx():
            self.db.execute("UPDATE actions SET state='prepared',receipt=?,updated=? WHERE id=? AND association LIKE 'reply:%' AND state='unknown'",
                            (encode({"reason":reason}),now(),aid))

    def coordinate(self,generation,wake,source_id,target,expected,note):
        """Persist a cross-goal observation, not an implicit dependency/authority edit."""
        if not note.strip() or len(note)>4000:raise Conflict("coordination requires a bounded specific finding")
        with self.tx():
            self.check_generation(generation)
            w=self.open_wake()
            if not w or w["id"]!=wake or w["state"]!="running" or w["generation"]!=generation:
                raise Conflict("coordination requires the current claimed wake")
            src=self.row("SELECT * FROM group_native WHERE id=? AND role='worker' AND kind IN ('worker_post','native_reply')",(source_id,))
            if not src or not src["todo_id"] or src["todo_id"]==target:raise Conflict("coordinate from actual evidence in another goal")
            t=self.todo(target)
            if t["revision"]!=expected or not self.ready(t) or "send" not in t["authority"]:
                raise Conflict("target goal is not currently delegated")
            import hashlib
            ident="coord:"+hashlib.sha256(encode([source_id,target]).encode()).hexdigest()
            payload={"source_message":source_id,"source_todo":src["todo_id"],"finding":note}
            old=self.row("SELECT payload FROM inbox WHERE id=?",(ident,))
            if old:
                if decode(old["payload"])!=payload:raise Conflict("coordination already recorded for this evidence")
                return ident
            self._event(ident,target,"goal.coordination",payload)
            self._publish(ident,target,"coordination","From "+src["todo_id"]+" / "+source_id+": "+note)
            return ident

    def capture_group(self,member,records,stream=None,*,gap=None,inputs=(),input_session=None):
        """Atomically persist actual native records and their worker wake events."""
        with self.tx():
            # Fence a scan against a concurrent membership replacement or release.
            archive=None
            if member.get("archive_id"):
                archive=self.row("SELECT * FROM binding_history WHERE id=?",(member["archive_id"],))
                native=stream["format"]+":id:"+stream["session_id"] if stream else None
                if (not archive or archive["member_id"]!=member.get("member_id") or
                    decode(archive["binding"])!=member["binding"] or archive["native_session"]!=native):
                    return 0
                records=[r for r in records if r["kind"]=="native_reply" and
                         archive["joined_at"]<=r["created"]<=archive["retired_at"]]
            elif member["role"]=="chief":
                p=self.profile()
                if p["binding"]!=member["binding"] or p["activated_at"]!=member["joined"]:return 0
            else:
                w=self.row("SELECT * FROM workers WHERE todo_id=? AND address=?",(member["todo_id"],member["address"]))
                if not w or decode(w["binding"])!=member["binding"] or w["joined_at"]!=member["joined"]:return 0
                t=self.todo(member["todo_id"])
                if t["status"] in ("completed","cancelled"):
                    records=[r for r in records if r["created"]<=t["updated"] and r["kind"]=="native_reply"]
            if stream:
                native=stream["format"]+":id:"+stream["session_id"]
                if archive:pass
                elif member["role"]=="worker":
                    if w["native_session"] not in (None,native):return 0
                    self.db.execute("UPDATE workers SET native_session=? WHERE worker_id=?",(native,w["worker_id"]))
                    self.db.execute("UPDATE actions SET native_session=? WHERE worker_id=? AND target=? AND native_session IS NULL",
                                    (native,w["worker_id"],w["binding"]))
                else:
                    if p["native_session"] not in (None,native):return 0
                    self.db.execute("UPDATE chief SET native_session=? WHERE slot=1",(native,))
            if gap and not archive:
                from .group import key
                ident="transcript-gap:"+key(member["key"],gap)
                self._event(ident,member["todo_id"],"worker.transcript_gap" if member["role"]=="worker" else "chief.transcript_gap",gap)
                self._publish(ident,member["todo_id"],"transcript_gap",
                              "Native transcript recovery is incomplete: "+gap["reason"]+" at byte "+str(gap["offset"]))
            if inputs and not archive and member["role"]=="worker" and t["status"] not in ("completed","cancelled"):
                from .dispatch_receipts import input_receipt
                # Native receipts require an exact stream. Pi records are read
                # through its separately verified native binding.
                sid = native if stream else input_session or (w["native_session"] if member["binding"].get("pi_ref") else None)
                if sid and w["native_session"] in (None,sid):
                    for aid in inputs:
                        input_receipt(self,member,aid,sid,"native_transcript")
            added=0
            for r in records:
                n=self.db.execute("INSERT OR IGNORE INTO group_native(id,member,todo_id,role,address,session_id,kind,body,source,relation,created,captured,worker_id)"
                                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (r["id"],member["key"],member["todo_id"],member["role"],member["address"],r.get("session_id"),
                                 r["kind"],r["body"],r["source"],r.get("relation"),r["created"],now(),member.get("member_id"))).rowcount
                added+=n
                if n and member["role"]=="worker" and r["kind"]=="native_reply":
                    relation=r.get("relation") or ""
                    if relation.startswith("chief-msg:"):
                        aid=relation.split(":",1)[1]
                        a=self.row("SELECT * FROM actions WHERE id=? AND state='unknown' AND kind='send'",(aid,))
                        if a and a["todo_id"]==member["todo_id"] and (decode(a["target"])==member["binding"] or
                                (a["worker_id"]==member.get("member_id") and stream and a["native_session"]==native)) :
                            self.db.execute("UPDATE actions SET state='confirmed',receipt=?,updated=? WHERE id=? AND state='unknown'",
                                            (encode({"native_reply":r["id"],"source":r["source"],"transport_uncertain":True}),now(),aid))
                    if not archive or self.row("SELECT worker_id FROM workers WHERE worker_id=?",(member.get("member_id"),)):
                        self._event("reply:"+r["id"],member["todo_id"],"worker.reply",
                                    {"message_id":r["id"],"address":member["address"],"relation":r.get("relation")})
            if stream:
                self.db.execute("INSERT INTO group_streams(member,session_id,path,format,cursor,inode,relation) VALUES(?,?,?,?,?,?,?)"
                                " ON CONFLICT(member) DO UPDATE SET session_id=excluded.session_id,path=excluded.path,format=excluded.format,cursor=excluded.cursor,inode=excluded.inode,relation=excluded.relation",
                                (member["key"],stream["session_id"],stream["path"],stream["format"],stream["cursor"],stream["inode"],stream.get("relation")))
            return added

    def action_result(self, action_id, state, receipt):
        if state not in ("confirmed","absent","unknown"):
            raise Conflict("invalid action receipt")
        if not receipt:
            raise Conflict("receipt/evidence required")
        with self.tx(allow_frozen=True):
            a=self.row("SELECT * FROM actions WHERE id=?",(action_id,))
            if a and a["state"]=="confirmed" and any((decode(a["receipt"]) or {}).get(k) for k in ("native_reply","native_input")):
                return
            if not a or a["state"]!="unknown":
                raise Conflict("only in-flight/uncertain actions can be reconciled")
            self.db.execute("UPDATE actions SET state=?,receipt=?,updated=? WHERE id=?",
                            (state,encode(receipt),now(),action_id))
            self._sync_dispatch(action_id, state, receipt)

    def settle(self, wake_id, generation, summary, defer_unknown=False, quiet=False):
        if not summary.strip():
            raise Conflict("settlement requires a disposition")
        with self.tx():
            self.check_generation(generation,auto=False)
            w=self.row("SELECT * FROM wakes WHERE id=?",(wake_id,))
            if not w or w["generation"]!=generation or w["state"]!="running":
                raise Conflict("wake not running")
            if self.row("SELECT id FROM actions WHERE wake_id=? AND state='prepared' AND COALESCE(association,'') NOT LIKE 'reply:%' LIMIT 1",(wake_id,)):
                raise Conflict("prepared actions remain")
            unknown=self.rows("SELECT id,todo_id FROM actions WHERE wake_id=? AND state='unknown'",(wake_id,))
            if unknown and not defer_unknown:
                raise Conflict("unknown actions remain; reconcile or explicitly defer")
            for a in unknown:
                self.db.execute("INSERT OR IGNORE INTO outbox(id,todo_id,kind,body,created) VALUES(?,?,'attention',?,?)",
                                ("action:"+a["id"],a["todo_id"],"Uncertain action requires reconciliation: "+a["id"],now()))
            if quiet and self.row("SELECT id FROM actions WHERE wake_id=? LIMIT 1",(wake_id,)):
                raise Conflict("a wake with external actions must have a visible disposition")
            if not quiet:
                self.db.execute("INSERT INTO outbox(id,kind,body,created) VALUES(?,'wake',?,?)",
                                ("wake:"+wake_id,summary,now()))
            self.db.execute("UPDATE inbox SET settled=1,disposition=? WHERE wake_id=?",("wake:"+wake_id,wake_id))
            self.db.execute("UPDATE wakes SET state='settled',summary=?,updated=? WHERE id=?",(summary,now(),wake_id))

    def note(self, note_id, kind, scope, body, source):
        if kind not in ("preference","project","lesson") or not body.strip() or not source.strip():
            raise Conflict("memory needs type, content and a source; authority is not memory")
        with self.tx():
            self.db.execute("INSERT INTO memory(id,kind,scope,body,source,updated) VALUES(?,?,?,?,?,?)"
                            " ON CONFLICT(id) DO UPDATE SET kind=excluded.kind,scope=excluded.scope,body=excluded.body,"
                            " source=excluded.source,updated=excluded.updated,active=1",
                            (note_id,kind,scope,body,source,now()))

    def retire_note(self,note_id):
        with self.tx():
            self.db.execute("UPDATE memory SET active=0,updated=? WHERE id=?",(now(),note_id))

    def snapshot(self):
        return {"chief":self.profile(),"todos":[self.todo(x["id"]) for x in self.rows("SELECT id FROM todos ORDER BY priority DESC,updated DESC")],
                "workers":self.workers(active_only=False),"wake":self.open_wake(),"pending":self.rows("SELECT id,todo_id,kind,wake_id FROM inbox WHERE settled=0 ORDER BY created"),
                "uncertain":self.rows("SELECT * FROM actions WHERE state IN ('unknown','prepared') ORDER BY updated"),
                "outbox":self.rows("SELECT * FROM outbox ORDER BY created DESC LIMIT 20"),
                "memory":self.rows("SELECT id,kind,scope,source,updated FROM memory WHERE active=1 ORDER BY updated DESC"),
                "launch_profiles":[r["name"] for r in self.rows("SELECT name FROM launch_profiles ORDER BY name")],
                "timers":self.rows("SELECT id,todo_id,due,payload FROM timers WHERE fired=0 AND cancelled=0 ORDER BY due"),
                "pending_launches":self.pending_launches()}
