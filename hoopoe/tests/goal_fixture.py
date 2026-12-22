"""Shared test seams."""
from chief_time.store import encode


def grant(s, todo, authority):
    """Give a fixture Todo an authority without the revision and event a real user edit writes."""
    s.db.execute("DROP TRIGGER IF EXISTS goal_revision_is_immutable")
    s.db.execute("UPDATE goal_revisions SET authority=? WHERE todo_id=?", (encode(list(authority)), todo))
