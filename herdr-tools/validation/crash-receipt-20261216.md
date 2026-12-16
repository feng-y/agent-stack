# Remote helper crash acceptance

Mac HC client to Linux HC 0.1.23, with disposable native Codex Plan-mode and
Claude Code question-only terminals. All messages were synthetic. A test-only
shim killed the Node helper after the real HC send/answer key returned but
before the helper wrote the final receipt. A fresh CLI used the original
request ID and binding to recover, without retrying either action.

| Runtime | Marked Send after crash | Answer after crash | Native transcript |
|---|---|---|---|
| Codex | accepted; durable lookup | confirmed; exact labels | Same session, one input, one answer and one reply |
| Claude Code | accepted; durable lookup | confirmed; exact labels | Same session, one input, one answer and one reply |

Previously Send stayed unproven and Answer lookup was null under the same
fault. This covers helper death, not full host power loss. Approve shares the
checkpoint but did not get a live fault re-run. Unmarked inputs and partial
logs are not promoted. The disposable terminals were closed, with no change
to the installed production helper or runtime settings.
