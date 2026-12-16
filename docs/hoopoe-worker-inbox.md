# Hoopoe Worker status fallback

An existing development run reached a native approval prompt while Hoopoe had
no status producer configured. The operator could see the prompt in Herdr but
had to inspect and advance the run manually. A working delivery process must
not depend on a new Hoopoe watcher being deployed first.

For SuperAgent-backed goals, the existing Host poll now reads the exact live
Herdr status envelope when a bound Worker's HC observation suggests attention.
It admits that envelope into the same inbox as a push, using the same event ID
and ownership checks. A push and a poll of the same event therefore persist
one row. The exact native Card is still checked separately; a status is not
an approval, a native response, or an acceptance verdict. Older helpers can
still supply Cards without supporting status envelopes. The poll never sends a
native answer or approval.

This is a fallback, not a new producer. It does not change the legacy native
engine and does not recover a prompt that disappears between polls. Source
push with durable acknowledgment remains useful for that window. Deployment
and an end-to-end run on an existing goal must be done separately.

## Transcript fallback and message coverage

For a verified Claude Code or Codex session, the transcript fallback uses the
durable byte cursor, not the current terminal status or a recent screen tail.
The first pass starts at byte zero; pass size is bounded. Each complete reply,
its canonical inbox ID, and the safe cursor are written in one transaction.
A partial trailing record is retried without advancing the cursor. A bad or
oversized complete record, replaced source, or missing previously bound source
leaves a deduplicated gap event and a visible timeline entry. Replacement does
not automatically move the saved cursor. Restoring the original source permits
recovery from the prior checkpoint. Earlier gaps from older checkpoints cannot
be retroactively certified complete; this also cannot recover transient states
the runtime never recorded or treat the transcript as authority for decisions.

Hoopoe stops waiting for the source to resend after SuperAgent has durably
accepted the same event ID. A lost acknowledgment leaves intake pending at the
source; the host logs and retries it without exiting or issuing another native
effect. Receipt of a message, event processing, and business acceptance are
separate outcomes.
