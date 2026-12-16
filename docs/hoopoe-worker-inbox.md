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
