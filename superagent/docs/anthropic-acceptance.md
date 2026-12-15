# Anthropic custom-build acceptance

Source: https://claude.com/resources/articles/building-always-on-agents (2026-11-13).

The frozen requirement manifest is `acceptance/cases/anthropic-v1.json` (SHA256
`16350904ee8f5d3e94244932eaca6173579644d983aa9c3e5957f0e110b3840d`). This document is the
implementation and evidence mapping, not a second specification. Per-assertion bindings live in
`acceptance/cases/anthropic-v1.coverage.json`.

`scripts/anthropic-suite.ts` is the executable suite. Every case gets a fresh workspace and SQLite
file and its own host processes. Run one case with `npm run acceptance:case -- <id>`, list with
`npm run acceptance -- --list`, run all with `npm run acceptance`.

Proof levels:

- **contract** — deterministic implementation contract or the existing regression suite.
- **host** — the host drives a real native runtime and observes durable state; the fixture payload
  states the task.
- **fault** — controlled failure injection with durable state and an independently observed effect.
- **runtime** — a natural-language task; the real model chooses controlled tool actions. No payload
  field preselects the follow-up, memory read, write, send or defer.

Evidence is written after execution to `acceptance/evidence/anthropic-v1-<date>.log` and records the
candidate commit, suite commit, runtime/provider version, commands, exit codes and observed state.

## Manifest bindings

| Manifest | Executable | Level | PASS oracle |
| --- | --- | --- | --- |
| I01 | I01 | fault | ACK before Run, canonical per-source ids, wake, stopped-worker recovery, conflict, redelivery dedupe |
| I02 | I02 | runtime | one batch Run for three messages, all done, one delivery containing both constraints |
| I03 | I03, R01 | fault | one active Run, next-round event, independent scope advances, no stale-claim replay |
| I04 | I04 | runtime | resumed Codex thread answers with the earlier fact; unrelated work uses a new session |
| I05 | I05, R01 | fault | heartbeat across both leases, crash recovery, fencing, unknown-effect reconciliation via O02/P06 |
| T01 | T01 | runtime | model schedules followup; one-shot timer resumes same session; reply text delivered; timer settled |
| T02 | T02 | runtime | real 45s recurring schedule, two source versions delivered, alive idle, missed >= 2 after stop, no duplicate occurrence |
| T03 | T03 | fault | aborted event insert leaves timer and no event; retry runs once; cancel does not fire |
| M01 | M01 | runtime | instructions in every Run; model writes role/preference; fresh transcript uses corrected preference |
| M02 | M02 | runtime | index only; exactly one note.read and one progress.read; both random details in the answer |
| M03 | M03 | runtime | pointer note, fresh session re-queries issue and returns NEW_FACT, never OLD_FACT |
| M04 | M04 | runtime | progress written then read in a new session; phase two completes; phase one write not repeated |
| M05 | M05, O02 | runtime | reported follows real delivery; undelivered value resent; delivered value silent; no silent/dedupe flags |
| P01 | P01 | runtime | allowed read executes; denied write has no file/upstream call; TOOL_DENIED visible |
| P02 | P02 | runtime | independent upstream validates synthetic credential; runtime-visible files have none; unauthorized request 401 |
| P03 | P03, P05, P06 | runtime | visible wait with original operation; other events run; approval executes once through the stored continuation |
| P04 | P04 | runtime | model asks, durable input wait, answer BLUE used, independent event runs while waiting |
| P05 | P05, contract.test | fault | deny/revoke no effect; duplicate answer one Run; foreign owner/module cannot read/answer; state stays open |
| P06 | P06, R01 | fault | crash after effect; same operationId replay; exactly one non-replay upstream call; consumed only with receipt |
| O01 | O01 | runtime | model chooses silence, one send, or an ask; one delivery, no intermediate output |
| O02 | O02 | fault | exact messageId; retryable failure retries; unknown receipt reconciles without resend; reported matches |
| C01 | C01 | runtime | check/followup/send/ask/answer/later event in one durable cycle; alive idle; state survives fresh host processes |
| R01 | R01 | contract | `npm test`: store access, SQLite concurrency, revisions, rollback, close/restart fencing |
| R02 | R02 | contract | package build/install/public entries/deep-import rejection; boundary; SQLite→MySQL→SQLite migration or explicit BLOCKED |

Legacy cases L1–L11, A1, A2, A3a, A3b, T1, T2, M1, M2, P1, P2c, P2d, O1, Z1, R1 remain as
additional mechanism checks; they do not substitute for a manifest binding.

## Recorded corrections

- Deferred reads and mutations now verify the full scope workRef prefix, not only owner+waitId. A
  foreign answer leaves the request open and writes no event in the foreign scope (P05 and the
  contract unit test).
- The ingress adapter canonicalizes `source + eventId` to `src:<encoded source>:<local id>` before
  EventLog. Direct `submit` keeps the raw id, so the EventLog contract is unchanged. I01 proves two
  sources reuse a local id and same-source redelivery still dedupes.

## Status

Test-suite construction is complete and frozen at the checkpoint commit. No PASS is recorded from
run 8 or from fixture-host runs.

Gate order is now G0 formal/state machine -> G1 real deterministic component tests -> G2 composition
and fault recovery -> G3 Anthropic real Runtime. On candidate `146f7b4` G0 passes 10 bounded positive
TLA+ models with 5 negative counterexamples (`npm run verify:formal`, evidence under `formal/`). On
`2d52994` G1 passes 9/9 and G2 passes 6/6; X03 exposed a real missing `reported` receipt after
`OutboxDispatcher.reconcile` confirmed delivery, now fixed. Full `npm test` is 49 pass and 1 MySQL
skip; `npm run check`, package check and build pass.

C01 reached three valid failures under the old wall-clock fixture: the 5 s follow-up fired before
the external reply was stored, so `reply.check` saw `waiting`. The durable timer/run path was
correct; the user chose a controlled logical-clock fixture. C01 now schedules its follow-up on a
shared `SUPERAGENT_CLOCK_FILE`, proves an idle host while the timer is not due, stores the
independent reply, then advances the clock to the due time. A single targeted run passed on
`ef48c63` (109652ms), with one real timer occurrence in the original session. The three historical
failures remain in `acceptance/evidence/C01-third-failure.md`; they are not reclassified as product
passes. Per the no-mechanical-rerun instruction, unchanged cases reuse prior evidence and no
same-version 24/24 claim is made.

Known PARTIAL boundaries kept explicit: tool permission is a host callback rather than a
first-class Gate/Assessment record; external tool effects are deduped by operation id in the
acceptance host's independent upstream, not by a component-level journal; batch grouping remains an
application decision. Dreaming and Anthropic's proprietary classifier are excluded; functional
allow/deny/defer is required and covered.
