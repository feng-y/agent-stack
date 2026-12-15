# P1 Hoopoe slice evidence, 2026-12-13

Candidate `7d3a720` on `feat/superagent-hoopoe-p1-20261213`. Command `npm run acceptance:hoopoe`.
Result 25/25 checks passed, exit 0. Raw files are in `p1-hoopoe-slice-20261213/`:

- `driver.out` is the driver transcript.
- `checks.json` lists every check with its observed detail.
- `trace.jsonl` holds 114 rows: passes, Runs, bridge calls with replies, submits and the four crashes.
- `notifications.jsonl` holds the person notices delivered through the Outbox.
- `todo-a.log` and `todo-b.log` hold every line HC typed into each worker.

## Isolation

- The workers were two disposable `hc run --bg --no-parent` terminals (`t274`, `t275`), labelled
  `sa-p1=slice`. Each ran `acceptance/hoopoe/worker.sh`. The driver removed both at the end, and
  `hc ls --all --label sa-p1=slice` returned no terminals afterwards.
- The Hoopoe state lived in a fresh `Store` root under `/tmp/sa-p1-slice-*` with mode 0700.
  `superagent_bridge.py` refuses the default Profile, any path under it, `CHIEF_HOME`, and
  relative roots.
- No production Profile, Todo, MR or user terminal was read or written.
- The bridge never wrote Hoopoe's `inbox` or `actions` tables. The effect journal lives in the
  SuperAgent SQLite file.

## What is real and what is scripted

- Real: the HC terminals, OSC 7501 state reports, `hc send --if idle` through Hoopoe's
  `HC.send` with its identity check, `hc read` through `HC.screen`, and the Hoopoe `Store` Todo
  authority, readiness, binding and revocation.
- Real: SQLite, process death (`SIGKILL` of the host process), and restart as a new process.
- Scripted: the Hoopoe judgment runtime. It applies Hoopoe's own rules as code. It sends only
  to an idle worker and never types into a blocked one. It keeps one unresolved instruction per
  Todo. It reports a worker's `done` without completing the Todo. It asks a person when the
  Todo's send authority is gone. The LLM Chief is not in this slice.

## Fault table

| fault | how it was injected | observed |
| --- | --- | --- |
| F1 cursor crash | host killed after `observe`, before `submit` | no event recorded; the next observation produced the same id `hc:t274:<status_ms>:idle` |
| F1 duplicate | every observation submitted twice, across three passes | 2 distinct events; every repeat returned `duplicate=true` |
| F1 Run crash | host killed inside todo-a's Run | the Run was recovered with the same `runId` and `resumed=true`; one intent was recorded |
| F2 crash after send | host killed after `HC.send` returned `turn 1`, before the receipt commit | claim expired, then `unknown`; the screen marker gave `confirmed` with `settledBy=status`; the worker log has one marker |
| F3 crash before send | host killed after the allow recheck, before `HC.send` | `unknown`; status answered `unknown` twice inside the 90 s horizon and `absent` after it; attempt 2 sent once |
| F5 revoke | `revoke` removed `send` from todo-a after its finish intent was recorded | recheck denied it; no marker reached the worker |
| F4 approval | the denial receipt opened a person approval; a new host process answered `approve` twice | one effect `hoopoe:todo-a:approved:<waitId>`, sent once with `turn 2` |
| F7 scope independence | todo-a's status probe was held 8 s while it reconciled | todo-b's send returned 7.6 s before todo-a's status reply; todo-b's `unknown` later did not stop todo-a's approval send |
| F8 restart | a final pass re-observed, re-submitted and dispatched | 16 Runs before and after; worker logs unchanged |
| done is not completion | both workers reported `done` | notices say the acceptance is not verified, and both Todos stay `pending` |

## Operations and receipts

| operation | state | attempts | settled by | markers at worker |
| --- | --- | --- | --- | --- |
| `hoopoe:todo-a:hc:t274:1797172171059:idle` (continue) | confirmed | 1 | status | 1 |
| `hoopoe:todo-a:hc:t274:1797172178567:idle` (finish) | denied | 1 | n/a | 0 |
| `hoopoe:todo-a:approved:235ea4aa-…` (finish, approved) | confirmed | 1 | execute | 1 |
| `hoopoe:todo-b:hc:t275:1797172196067:idle` (continue) | confirmed | 1 | execute | 1 |
| `hoopoe:todo-b:hc:t275:1797172202747:idle` (finish) | confirmed | 2 | execute | 1 |

Each settlement was a receipt event `effect:<operationId>:<attempts>:<state>` in the source Run's
session. The scripted runtime turned each receipt into a person notice. A confirmed send means
the text reached the worker. It does not mean the work is done.

## Conditions and limits

- HC has no idempotency key and no fencing token, so the Hoopoe executor is `idempotent: false`.
  An `unknown` send is resolved only by the screen marker, by `absent` after the settle horizon,
  or by a person.
- `absent` needs a complete screen read without the marker and 90 s past the attempt. That
  covers `hc send`'s 60 s draft wait. If a worker's screen scrolls the marker out of the last
  200 lines, the reconciler can answer `absent` wrongly. The disposable workers print a few lines
  only.
- Revocation between the allow recheck and the HC call is not prevented. The effect lease (4 s
  here) must exceed the recheck-to-call gap.
- The source checkpoint is the HC status word plus `status_ms`. Polling sees states, not every
  edge. A worker that goes idle, working and idle again between two polls produces one event.
