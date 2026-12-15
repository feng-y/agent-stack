# Learning context (implementation and follow-up)

## Implemented

Reuse the existing private Profile memory store (preference, project, lesson);
no new database, model, agent or scheduler. The current native inspect CLI
includes an additive learning projection. Internal decision-context callers
can request it with inspect_todo(store, todo_id, include_learning=True).

The projection retains source and scope. It loads at most four preferences,
two project references and four lessons from this Todo, its project and
global notes in the same Profile. Reserve up to two preference, one project
and two lesson slots for global guidance. Retired and unrelated notes are
excluded. Bodies and sources are bounded (1000 and 512 characters); the
existing note-show operation reads the full selected note. The existing Web
Todo projection is unchanged. This is guidance, not execution authority.

## Remaining work

Wire the existing SuperAgent brief to the same opt-in projection. Add a
lightweight extraction step at material user corrections and verified work
settlements: record explicit user decisions as preferences, stable project
contracts as references, and evidenced reusable methods as lessons. Preserve
source, scope and conditions; update corrected notes by stable ID. Do not
store a transient result as a standing rule, infer user consent from model
behavior, or convert memory into a permission grant. Reuse the existing
Authorization component and action journal for execution.

Validate with real work: show that a later related decision uses the
extracted experience without another user instruction; show that a revoked
or out-of-scope authorization still prevents execution. This is an open
acceptance item, not a claim of autonomous learning.

## Verification boundary

Product tests exercise scoped selection, bounds, inactive/unrelated
exclusion, global guidance retention and unchanged authority/Web projection.
A read-only check against an existing private Profile also verified recall.
Private note bodies are not committed. Keep the historical evaluated runtime
instructions and their byte pins unchanged. Do not claim a new native
behavioral eval from this additive context projection or this design note.
