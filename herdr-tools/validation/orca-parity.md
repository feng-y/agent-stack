# Orca interaction alignment

Compare the session interaction layer, not Orca's worktree manager, Bot or task orchestration.
The Herdr path keeps the existing original terminal. Use the Orca terminal path where available
and the documented structured Chat contract for observable outcomes. Never infer that a terminal
adapter can provide every managed-runtime operation.

| Surface | Orca reference | Herdr status and acceptance |
| --- | --- | --- |
| Find and read the right conversation | Agent list/show/read and native transcript, not pane text | list/inspect/glance + native session binding. Measure active round, pending action, latest evidence, and visible unsupported/unresolved status. No global full-history requirement. |
| Send and recover a receipt | Chat send returns request ID; exact retry recovers original, without another message | guarded send and retained claim; read-only send-receipt for accepted/queued/unknown. Recovery must require exact terminal, session binding and request ID; never dispatch on lookup. |
| Relate a send to its turn | Chat wait distinguishes terminal outcome, shared, unproven and still pending | Remaining gap: report proven turn ID and outcome; no claim where terminal/native records do not correlate. No inferred completion from idle or done. |
| Answer or approve the open native request | Chat request-specific structured cards and receipts | guarded native cards for Claude/Codex; original receipt lookup, unknown without proof. Cross-host test the response-loss vs helper-loss boundaries separately. |
| Queue / steer / stop | Chat queue, steer, and target turn interruption | native queued send already exists on supported layouts. Do not pretend queued input is a steer; unsupported operations stay explicit. Prove a demand and safe transport before implementation. |

Dogfood baseline (candidate 317b90a): one local host, eight existing Codex / Claude sessions.
Six exposed a known current/latest turn and recent result; one had no authoritative session binding,
one had contradictory session evidence. No blocked session observed in that sample. Separate seeded
disposable Codex and Claude sessions each accepted one guarded Send, returned one native reply and
made the duplicate request a no-op. Neither cross-host approvals nor a reliable latency percentile
was established. Do not loosen identity checking to improve the ratio.

- [Orca CLI contract](https://orca.dev/docs/cli/reference#agents-by-id)
- [Orca structured and terminal-backed Chat](https://orca.dev/docs/agents/native-chat)
- [Orca source baseline](https://github.com/stablyai/orca/tree/fe03581b09cecff9dbd922c862a840cea0a080f8/src/main/native-chat)
