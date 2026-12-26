"""Read-only view of the Effects SuperAgent committed (superagent/README.md, "Committed reads")."""
from contextlib import closing
import json
import sqlite3
from urllib.parse import quote


def _records(s, where):
    path = s.root/"superagent"/"superagent.db"
    if not path.is_file():
        return []
    with closing(sqlite3.connect("file:"+quote(str(path))+"?mode=ro", uri=True)) as db:
        # The Core is still creating the file: nothing is committed yet.
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'superagent_document_v1'").fetchone():
            return []
        rows = db.execute("SELECT content FROM superagent_document_v1 "
                          "WHERE document_scope = 'superagent-effect' AND owner_id = ? AND " + where, (s.profile()["id"],)).fetchall()
    return [json.loads(content) for content, in rows]


def dispatches(s, todo):
    """The `hoopoe.dispatch` records of this Profile's Todo; SuperAgent is their only writer."""
    return [r for r in _records(s, "json_extract(content,'$.kind')='hoopoe.dispatch'")
            if (r["scope"]["module"], r["scope"].get("workRef")) == ("hoopoe-followup", todo)]


def unsettled(s):
    """Todos with a dispatch or merge request of the Chief that has no outcome yet. Ended or paused, they still need it settled."""
    return {r["scope"].get("workRef") for r in _records(
        s, "json_extract(content,'$.kind') IN ('hoopoe.dispatch','hoopoe.open_mr')"
           " AND json_extract(content,'$.state') IN ('pending','claimed','unknown') AND json_extract(content,'$.scope.module')='hoopoe'")}
