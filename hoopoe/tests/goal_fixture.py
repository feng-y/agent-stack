"""Shared test seams."""
import os

from chief_time import acceptance
from chief_time.store import encode

# The tests act as a person, also when a native Worker runs them.
os.environ.pop("HOOPOE_NATIVE_WORKER", None)


def grant(s, todo, authority):
    """Give a fixture Todo an authority without the revision and event a real user edit writes."""
    s.db.execute("DROP TRIGGER IF EXISTS goal_revision_is_immutable")
    s.db.execute("UPDATE goal_revisions SET authority=? WHERE todo_id=?", (encode(list(authority)), todo))


def confirm(s, todo):
    """The user's word on every open criterion, without accepting the Goal."""
    with s.tx():
        t = s.todo(todo)
        acceptance.by_person(s, t, [r for r in t["criterion_evidence"] if not acceptance.met(r)], {"by": "user"})


def accept(s, todo):
    """The user accepts the Goal: on the open acceptance decision, or naming each open criterion."""
    t = s.todo(todo)
    if t["decision_kind"] == "accept":
        return s.answer(todo, t["revision"], t["decision_id"], acceptance.ACCEPT)
    return s.accept_goal(todo, t["revision"], [r["id"] for r in t["criterion_evidence"] if not acceptance.met(r)])
