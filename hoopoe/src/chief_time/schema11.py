"""Artifact, phase, work-item and decision tables, and the artifact projection. SQLite owns artifacts; thread.json is a cache."""
from pathlib import Path
import hashlib
import json
import re
import sqlite3


DDL = """
-- A decision now records its kind, owner and the delivery context it was
-- asked against. agent_id is a stable workers.worker_id, not a row id.
-- Multi-Agent Todos must set it explicitly; legacy rows keep null when the
-- Todo had zero or several workers (Thread-level, as schema 10 projected).
ALTER TABLE decisions ADD COLUMN kind TEXT NOT NULL DEFAULT 'product'
  CHECK(kind IN ('product','merge','scope','retire','accept'));
ALTER TABLE decisions ADD COLUMN agent_id TEXT;
ALTER TABLE decisions ADD COLUMN candidate TEXT;
ALTER TABLE decisions ADD COLUMN checklist TEXT NOT NULL DEFAULT '[]';
ALTER TABLE decisions ADD COLUMN report_ref TEXT;
ALTER TABLE decisions ADD COLUMN ask_key TEXT;
-- What the Chief handed over with an 'accept' decision: evidence notes, next action, Worker reply to retire on.
ALTER TABLE decisions ADD COLUMN proposal TEXT;

CREATE UNIQUE INDEX decisions_ask_key ON decisions(ask_key)
 WHERE ask_key IS NOT NULL;
CREATE INDEX decisions_todo_kind ON decisions(todo_id, state, kind, created);
CREATE INDEX decisions_agent_open ON decisions(agent_id, todo_id)
 WHERE state = 'open';

-- An Ask owner must be an Agent bound to the same Todo. Null stays Thread-level.
CREATE TRIGGER decisions_agent_on_todo_insert
BEFORE INSERT ON decisions
FOR EACH ROW
WHEN NEW.agent_id IS NOT NULL AND NOT EXISTS (
  SELECT 1 FROM workers w WHERE w.worker_id = NEW.agent_id AND w.todo_id = NEW.todo_id
)
BEGIN SELECT RAISE(ABORT, 'decision agent is not bound to this Todo'); END;

CREATE TRIGGER decisions_agent_on_todo_update
BEFORE UPDATE OF agent_id ON decisions
FOR EACH ROW
WHEN NEW.agent_id IS NOT NULL AND NOT EXISTS (
  SELECT 1 FROM workers w WHERE w.worker_id = NEW.agent_id AND w.todo_id = NEW.todo_id
)
BEGIN SELECT RAISE(ABORT, 'decision agent is not bound to this Todo'); END;

-- The Thread plan is an ordered list of real phases. A Thread with no rows
-- has no recorded plan; readers show "尚未记录计划", never invented stages.
CREATE TABLE phases (
  id TEXT PRIMARY KEY,
  todo_id TEXT NOT NULL REFERENCES todos(id) ON DELETE CASCADE,
  goal_revision INTEGER,
  phase_key TEXT NOT NULL,
  ordinal INTEGER NOT NULL,
  title TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('pending','active','reviewing','completed','blocked')),
  acceptance TEXT NOT NULL DEFAULT '',
  evidence TEXT NOT NULL DEFAULT '[]',
  updated_by TEXT NOT NULL CHECK(updated_by = 'chief'),
  created REAL NOT NULL,
  updated REAL NOT NULL,
  UNIQUE(todo_id, phase_key, goal_revision)
);
CREATE INDEX phases_todo_order ON phases(todo_id, goal_revision, ordinal, id);

-- One row per Agent checklist item. agent_id is the stable worker_id; it is
-- intentionally not a foreign key because detach deletes workers rows while
-- binding_history keeps the identity. At most one item per Agent can be the
-- current item (active, reviewing or blocked).
CREATE TABLE work_items (
  id TEXT PRIMARY KEY,
  todo_id TEXT NOT NULL REFERENCES todos(id) ON DELETE CASCADE,
  agent_id TEXT NOT NULL,
  item_key TEXT NOT NULL,
  ordinal INTEGER NOT NULL,
  title TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('pending','active','reviewing','accepted','blocked')),
  next_step TEXT NOT NULL DEFAULT '',
  evidence TEXT NOT NULL DEFAULT '[]',
  updated_by TEXT NOT NULL CHECK(updated_by = 'chief'),
  created REAL NOT NULL,
  updated REAL NOT NULL,
  UNIQUE(todo_id, agent_id, item_key)
);
CREATE INDEX work_items_agent_order ON work_items(todo_id, agent_id, ordinal, id);
CREATE UNIQUE INDEX work_items_one_current ON work_items(todo_id, agent_id)
 WHERE status IN ('active','reviewing','blocked');

-- New checklist items belong to an Agent bound to that Todo. Existing rows
-- survive a detach; only INSERT is checked.
CREATE TRIGGER work_items_agent_on_todo
BEFORE INSERT ON work_items
FOR EACH ROW
WHEN NOT EXISTS (
  SELECT 1 FROM workers w WHERE w.worker_id = NEW.agent_id AND w.todo_id = NEW.todo_id
)
BEGIN SELECT RAISE(ABORT, 'work item agent is not bound to this Todo'); END;

-- A management fact is a user-facing judgment or milestone, not an event log.
-- It is written by Chief in the same transaction as the fact it records, and
-- never writes Inbox or Outbox (therefore never wakes the Chief).
CREATE TABLE management_facts (
  id TEXT PRIMARY KEY,
  fact_key TEXT NOT NULL UNIQUE,
  todo_id TEXT NOT NULL REFERENCES todos(id) ON DELETE CASCADE,
  agent_id TEXT,
  kind TEXT NOT NULL CHECK(kind IN ('supervision','milestone')),
  title TEXT NOT NULL,
  reason TEXT NOT NULL,
  action TEXT NOT NULL,
  result TEXT NOT NULL,
  next_step TEXT NOT NULL DEFAULT '',
  actor TEXT NOT NULL CHECK(actor = 'chief'),
  source_kind TEXT NOT NULL CHECK(source_kind IN ('action','review','decision','message','worker')),
  source_id TEXT NOT NULL,
  created REAL NOT NULL,
  updated REAL NOT NULL
);
CREATE INDEX management_facts_timeline ON management_facts(todo_id, created, id);
CREATE INDEX management_facts_agent ON management_facts(todo_id, agent_id, created);

CREATE TABLE management_fact_refs (
  fact_id TEXT NOT NULL REFERENCES management_facts(id) ON DELETE CASCADE,
  ordinal INTEGER NOT NULL DEFAULT 0,
  ref_kind TEXT NOT NULL CHECK(ref_kind IN ('artifact','review','action','decision','message','worker')),
  ref_id TEXT NOT NULL,
  PRIMARY KEY(fact_id, ref_kind, ref_id)
);

-- A stable artifact identity. source_key is the logical file path or URL;
-- content/version changes create artifact_versions rows under the same ID.
CREATE TABLE artifacts (
  id TEXT PRIMARY KEY,
  todo_id TEXT NOT NULL REFERENCES todos(id) ON DELETE CASCADE,
  source_key TEXT NOT NULL,
  title TEXT NOT NULL,
  category TEXT NOT NULL CHECK(category IN ('design','code','review','backtest','report','screenshot','other')),
  created_by TEXT NOT NULL CHECK(created_by IN ('chief','user')),
  created REAL NOT NULL,
  updated REAL NOT NULL,
  invalidated_at REAL,
  invalidated_reason TEXT,
  UNIQUE(todo_id, source_key),
  CHECK(source_key LIKE 'file:%' OR source_key LIKE 'url:%')
);

-- A pinned version. File identity is sha256; URL identity is url+version.
CREATE TABLE artifact_versions (
  id TEXT PRIMARY KEY,
  artifact_id TEXT NOT NULL REFERENCES artifacts(id) ON DELETE CASCADE,
  version_key TEXT NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('file','url')),
  path TEXT,
  url TEXT,
  sha256 TEXT,
  size INTEGER,
  version TEXT,
  source_kind TEXT NOT NULL CHECK(source_kind IN ('worker_post','review_report','chief_cite','user_attach')),
  source_id TEXT,
  pinned_by TEXT NOT NULL CHECK(pinned_by IN ('chief','user','reviewer')),
  goal_revision INTEGER,
  created REAL NOT NULL,
  invalidated_at REAL,
  invalidated_reason TEXT,
  UNIQUE(artifact_id, version_key),
  CHECK(
    (kind = 'file' AND path IS NOT NULL AND sha256 IS NOT NULL AND length(sha256) = 64
      AND url IS NULL AND version IS NULL)
    OR
    (kind = 'url' AND url IS NOT NULL AND version IS NOT NULL
      AND path IS NULL AND sha256 IS NULL AND size IS NULL)
  )
);
CREATE INDEX artifact_versions_latest ON artifact_versions(artifact_id, created DESC, id DESC);

-- A version must belong to the artifact whose source_key it claims. The FK
-- only proves the artifact exists; this trigger rejects a version pinned to
-- artifact A but carrying B's path or URL.
CREATE TRIGGER artifact_versions_same_identity_insert
BEFORE INSERT ON artifact_versions
FOR EACH ROW
WHEN NOT EXISTS (
  SELECT 1 FROM artifacts a
   WHERE a.id = NEW.artifact_id
     AND ((NEW.kind = 'file' AND a.source_key = 'file:' || NEW.path)
       OR (NEW.kind = 'url' AND a.source_key = 'url:' || NEW.url))
)
BEGIN SELECT RAISE(ABORT, 'artifact version identity does not match its artifact'); END;

CREATE TRIGGER artifact_versions_same_identity_update
BEFORE UPDATE OF artifact_id, kind, path, url ON artifact_versions
FOR EACH ROW
WHEN NOT EXISTS (
  SELECT 1 FROM artifacts a
   WHERE a.id = NEW.artifact_id
     AND ((NEW.kind = 'file' AND a.source_key = 'file:' || NEW.path)
       OR (NEW.kind = 'url' AND a.source_key = 'url:' || NEW.url))
)
BEGIN SELECT RAISE(ABORT, 'artifact version identity does not match its artifact'); END;

-- source_key is the artifact's logical identity. Once a version exists, it
-- cannot move to another path or URL in place; create a new artifact instead.
CREATE TRIGGER artifacts_source_key_immutable
BEFORE UPDATE OF source_key ON artifacts
FOR EACH ROW
WHEN OLD.source_key <> NEW.source_key
 AND EXISTS (SELECT 1 FROM artifact_versions av WHERE av.artifact_id = OLD.id)
BEGIN SELECT RAISE(ABORT, 'artifact source_key is immutable once versions exist'); END;

-- A review verifies one version, never "the artifact" in general. A new
-- version therefore cannot inherit an older passed review.
CREATE TABLE artifact_links (
  artifact_id TEXT NOT NULL REFERENCES artifacts(id) ON DELETE CASCADE,
  version_id TEXT NOT NULL REFERENCES artifact_versions(id) ON DELETE CASCADE,
  link_kind TEXT NOT NULL CHECK(link_kind IN ('review','decision','management','message')),
  link_id TEXT NOT NULL,
  created REAL NOT NULL,
  PRIMARY KEY(artifact_id, version_id, link_kind, link_id)
);
-- One review verifies at most one version of a given artifact. It may cover
-- several artifacts, so the unique key includes artifact_id.
CREATE UNIQUE INDEX artifact_links_one_review_version
  ON artifact_links(link_kind, link_id, artifact_id)
  WHERE link_kind = 'review';

-- A link is a claim about a version of one artifact. Foreign keys prove both
-- rows exist, not that the version belongs to the artifact. Without this
-- check, artifact A can link artifact B's legal version and pass
-- foreign_key_check. Cover both insert and update; a link keeps its pair.
CREATE TRIGGER artifact_links_same_artifact_insert
BEFORE INSERT ON artifact_links
FOR EACH ROW
WHEN NOT EXISTS (
  SELECT 1 FROM artifact_versions av
   WHERE av.id = NEW.version_id AND av.artifact_id = NEW.artifact_id
)
BEGIN SELECT RAISE(ABORT, 'artifact link version does not belong to this artifact'); END;

CREATE TRIGGER artifact_links_same_artifact_update
BEFORE UPDATE OF artifact_id, version_id ON artifact_links
FOR EACH ROW
WHEN NOT EXISTS (
  SELECT 1 FROM artifact_versions av
   WHERE av.id = NEW.version_id AND av.artifact_id = NEW.artifact_id
)
BEGIN SELECT RAISE(ABORT, 'artifact link version does not belong to this artifact'); END;

-- The legacy Web route addressed artifacts by thread.json array index. Keep
-- that spelling as a read alias so old tabs keep working during the rollout.
CREATE TABLE artifact_aliases (
  alias TEXT PRIMARY KEY,
  artifact_id TEXT NOT NULL REFERENCES artifacts(id) ON DELETE CASCADE,
  created REAL NOT NULL
);
"""


PHASE_STATUS = ("pending", "active", "reviewing", "completed", "blocked")
WORK_ITEM_STATUS = ("pending", "active", "reviewing", "accepted", "blocked")
CURRENT_WORK = ("active", "reviewing", "blocked")
FACT_KINDS = ("supervision", "milestone")
FACT_SOURCES = ("action", "review", "decision", "message", "worker")
CATEGORIES = ("design", "code", "review", "backtest", "report", "screenshot", "other")
SOURCE_KINDS = ("worker_post", "review_report", "chief_cite", "user_attach")
PINNED_BY = ("chief", "user", "reviewer")


def statements():
    """Yield one statement at a time; SQLite commits neither BEGIN nor COMMIT here."""
    buf = ""
    for line in DDL.splitlines(True):
        buf += line
        if sqlite3.complete_statement(buf):
            stmt = buf.strip()
            buf = ""
            if stmt:
                yield stmt


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _json_path(root):
    return Path(root) / "thread.json"


def read_meta(root):
    """A malformed cache is a real error."""
    p = _json_path(root)
    if not p.exists():
        return {}
    value = json.loads(p.read_text())
    return value if isinstance(value, dict) else {}


def write_meta(root, value):
    from .deployment import atomic_json
    atomic_json(_json_path(root), value)


def _latest(conn, artifact_id, version_id=None):
    if version_id:
        return conn.execute("SELECT * FROM artifact_versions WHERE id=? AND artifact_id=?",
                            (version_id, artifact_id)).fetchone()
    return conn.execute("SELECT * FROM artifact_versions WHERE artifact_id=?"
                        " ORDER BY created DESC,id DESC LIMIT 1", (artifact_id,)).fetchone()


def _requests(conn, artifact_id, version_id):
    return [r[0] for r in conn.execute(
        "SELECT link_id FROM artifact_links WHERE artifact_id=? AND version_id=?"
        " AND link_kind='message' ORDER BY created,link_id", (artifact_id, version_id))]


def _state(conn, artifact, version):
    if artifact["invalidated_at"] is not None or version["invalidated_at"] is not None:
        return "invalid"
    # A review only vouches for an artifact of its own Todo; a cross-Todo or
    # missing review stays a diagnosable link but never turns the version green.
    passed = conn.execute(
        "SELECT 1 FROM artifact_links l JOIN delivery_reviews r ON r.id=l.link_id"
        " WHERE l.artifact_id=? AND l.version_id=? AND l.link_kind='review' AND r.state='passed'"
        " AND r.todo_id=?", (artifact["id"], version["id"], artifact["todo_id"])).fetchone()
    if passed:
        return "verified"
    linked = conn.execute("SELECT 1 FROM artifact_links WHERE artifact_id=? AND version_id=? LIMIT 1",
                          (artifact["id"], version["id"])).fetchone()
    return "pending" if linked else "current"


def artifact_dto(conn, artifact_id, version_id=None):
    a = conn.execute("SELECT * FROM artifacts WHERE id=?", (artifact_id,)).fetchone()
    if not a:
        return None
    v = _latest(conn, artifact_id, version_id)
    if not v:
        return None
    out = {"id": a["id"], "versionId": v["id"], "state": _state(conn, a, v),
           "category": a["category"], "taskId": a["todo_id"], "title": a["title"],
           "provenance": {"sourceKind": v["source_kind"], "sourceId": v["source_id"],
                          "pinnedBy": v["pinned_by"]},
           "requests": _requests(conn, a["id"], v["id"])}
    if v["kind"] == "file":
        out.update(path=v["path"], sha256=v["sha256"], size=v["size"], current=None)
    else:
        out.update(url=v["url"], version=v["version"], current=None)
    return out


def artifact_entries(conn):
    """Cache-shaped entries in alias order, then artifacts without an alias."""
    seen, out = set(), []
    for alias, artifact_id in conn.execute("SELECT alias,artifact_id FROM artifact_aliases"):
        if artifact_id not in seen:
            seen.add(artifact_id)
            out.append((alias, artifact_id))
    order = []
    for alias, artifact_id in out:
        m = re.fullmatch(r"index:(\d+)", alias)
        order.append((int(m.group(1)) if m else 10 ** 9, alias, artifact_id))
    order.sort()
    ids = [x[2] for x in order]
    for row in conn.execute("SELECT id FROM artifacts ORDER BY created,id"):
        if row["id"] not in ids:
            ids.append(row["id"])
    entries = []
    for artifact_id in ids:
        a = conn.execute("SELECT * FROM artifacts WHERE id=?", (artifact_id,)).fetchone()
        v = _latest(conn, artifact_id)
        if not a or not v:
            continue
        entry = {"title": a["title"], "requests": _requests(conn, a["id"], v["id"]),
                 "artifact_id": a["id"], "version_id": v["id"], "taskId": a["todo_id"]}
        if v["kind"] == "file":
            entry.update(path=v["path"], sha256=v["sha256"], size=v["size"])
        else:
            entry.update(url=v["url"], version=v["version"])
        entries.append(entry)
    return entries


def rebuild_cache(root, conn):
    """Rewrite thread.json from SQLite; thread-only legacy entries stay."""
    from .handoff import merge_artifacts
    meta = read_meta(root)
    old = meta.get("artifacts") or []
    entries = artifact_entries(conn)
    sources = {("path", e["path"]): e for e in entries if "path" in e}
    sources.update({("url", e["url"]): e for e in entries if "url" in e})
    kept = []
    for a in old:
        if not isinstance(a, dict):
            continue
        identity = ("path", a.get("path")) if "path" in a else ("url", a.get("url"))
        if identity in sources:
            continue
        kept.append(a)
    merged = merge_artifacts(kept + entries)
    if merged == old:
        return {"state": "unchanged", "artifacts": len(entries)}
    write_meta(root, {**meta, "artifacts": merged})
    return {"state": "written", "artifacts": len(entries)}
