"""Read-only view of the Effects SuperAgent committed (superagent/README.md, "Committed reads")."""
from contextlib import closing
import json
import sqlite3
from urllib.parse import quote


def dispatches(s, todo):
    """The `hoopoe.dispatch` records of this Profile's Todo; SuperAgent is their only writer."""
    path = s.root/"superagent"/"superagent.db"
    if not path.is_file():
        return []
    with closing(sqlite3.connect("file:"+quote(str(path))+"?mode=ro", uri=True)) as db:
        # The Core is still creating the file: nothing is committed yet.
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'superagent_document_v1'").fetchone():
            return []
        rows = db.execute("SELECT content FROM superagent_document_v1 "
                          "WHERE document_scope = 'superagent-effect' AND owner_id = ?", (s.profile()["id"],)).fetchall()
    records = [json.loads(content) for content, in rows]
    return [r for r in records if r["kind"] == "hoopoe.dispatch"
            and (r["scope"]["module"], r["scope"].get("workRef")) == ("hoopoe-followup", todo)]
