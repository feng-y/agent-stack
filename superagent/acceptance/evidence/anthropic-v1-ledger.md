# Anthropic v1 acceptance ledger

- Manifest: `acceptance/cases/anthropic-v1.json`, SHA256 `16350904ee8f5d3e94244932eaca6173579644d983aa9c3e5957f0e110b3840d`, frozen.
- Coverage: `acceptance/cases/anthropic-v1.coverage.json`.
- Environment: SQLite default, Codex CLI 0.177.3, Node v22.23.2.
- Rule: one valid FAIL sequence per case; three consecutive valid FAILs stop automatic repair for that case. A harness/oracle defect is recorded separately and does not count as a product pass.

## Candidate runs

| Run | Candidate / suite SHA | Command | Result |
| --- | --- | --- | --- |
| focused contract/fault 1 | 13eb9fe | `--case T03` | PASS T03 |
| focused contract/fault 2 | 13eb9fe | `--case O02 R01 R02` | PASS O02/R01/R02 |
| focused fault 3 | 13eb9fe | `--case I01 I05 P05 P06` | PASS I01/I05/P05; FAIL P06 (oracle: global ask overwritten), then PASS P06 |
| focused deferred rerun | 9dc1621 | `--case P03 P06 P2d` | PASS P03/P06/P2d |
| runtime batch 1 | 9dc1621 | `--case I02 I03 I04 T01 T02 M01 M02 M03 M04 M05 P01 P02 P04 O01 C01 P1 A2` | 11 PASS, 2 FAIL, 7 pending at first report; see per-case rows |
| runtime rerun 2 | 566fb60 | `--case I03 A2 M02 P01 P02 P04 M05 C01` | PASS A2/I03/M02/M05/P01/P02/P04; FAIL C01 (attempt 2) |
| strengthened C01 batch | 566fb60 (+ uncommitted oracle edits) | `--case M05 P01 P02 P04 C01` | PASS M05/P01/P02/P04; FAIL C01 (attempt 3, valid) |
| formal G0 | 146f7b4 | `npm run verify:formal` | PASS 10 positive models, 5 negative counterexamples |
| deterministic G1/G2 | 2d52994 | `npm test`, `npm run check`, `package:check` | PASS 49, 1 skip; formal product fix for reconcile receipt |
| P0 HOLD fixes | cca9f30b74ef | `--case O02`, `--case M05`, `--case I05`, `--case R02`, `npm run check`, `npm run verify:formal` | O02 FAIL then PASS, M05 PASS, I05 PASS, R02 PASS; formal 10 positive + 7 negative; check 53 pass/1 skip |

## Per-case state

| Manifest | Latest valid result | Failure sequence | Notes |
| --- | --- | --- | --- |
| I01 | PASS 13eb9fe | 0 | three sources share a local id; conflict and redelivery checked |
| I02 | PASS 9dc1621 | 0 | one batch Run, one delivery, three done |
| I03 | PASS 566fb60 | 1 valid FAIL (oracle) | release-gate fixture with competing host-b; not a product pass until the final candidate run |
| I04 | PASS 9dc1621 | 0 | native continuation and fresh unrelated session |
| I05 | PASS cca9f30b74ef | 0 | leases and crash recovery; expired release now rejected |
| T01 | PASS 9dc1621 | 0 | model followup, one-shot timer, reply delivered |
| T02 | PASS 9dc1621 | 0 | two occurrences, updated source, missed recurrence |
| T03 | PASS 13eb9fe | 0 | atomic timer insert and cancel |
| M01 | PASS 9dc1621 | 0 | instruction, role/preference, correction, fresh transcript |
| M02 | PASS 566fb60 | 0 valid FAIL | missing `randomUUID` import was a harness defect; fixed before the pass |
| M03 | PASS 9dc1621 | 0 | pointer re-query returned NEW_FACT |
| M04 | PASS 9dc1621 | 0 | progress across sessions, phase one not repeated |
| M05 | PASS cca9f30b74ef; PASS 566fb60; PASS strengthened 566fb60+edits | 1 valid FAIL (oracle) | retryable failure is `pending` with dueAt; now retries the same messageId to one receipt and checks reported after delivery |
| P01 | PASS 566fb60; PASS strengthened 566fb60+edits | 1 valid FAIL (oracle) | work split into allowed read+send and denied write; allowed delivery reached upstream |
| P02 | PASS 566fb60; PASS strengthened 566fb60+edits | 1 valid FAIL (oracle) | probe now during the Run; gateway and credential-holding upstream ports differ |
| P03 | PASS 9dc1621 | 0 | visible wait, other work, stored operation once |
| P04 | PASS 566fb60; PASS strengthened 566fb60+edits | 1 valid FAIL (oracle) | task handles an existing answer; resume session and injected answer text asserted |
| P05 | PASS 13eb9fe | 0 | deny/revoke/duplicate/foreign scope |
| P06 | FAIL 13eb9fe twice, PASS 9dc1621 | 2 valid FAIL | oracle: global ask captured a read; gateway now blocks calls after pending; ask only for write |
| O01 | PASS 9dc1621 | 0 | silence, send, ask chosen by the model |
| O02 | PASS cca9f30b74ef (one FAIL then PASS in the same candidate) | 0 valid product FAIL; the intermediate failure is recorded in `p0-hold-20261213.md` | exact messageId, failure retry, unknown reconciliation; first rerun failed its initial `unconfirmed` assertion and the workspace was deleted before diagnosis |
| C01 | PASS ef48c63 (targeted), after 3 valid FAILs under the wall-clock fixture | 3 valid FAILs (old fixture), then 1 PASS (new mechanism) | The old 5 s follow-up raced the initial Run. Controlled logical clock now drives follow-up dueAt, occurredAt and schedulers; idle host proven while timer not due, reply stored, clock advanced, real timer Run sent C01_REPLY. Historical trace: `acceptance/evidence/C01-third-failure.md`. |
| R01 | PASS 13eb9fe | 0 | `npm test` |
| R02 | PASS cca9f30b74ef; PASS 13eb9fe | 0 | package/boundary and SQLite→MySQL→SQLite migration; runner now counts BLOCKED separately and exits 3 instead of reporting PASS |

Auxiliary A2: PASS 566fb60 (canonical ingress id).
Auxiliary P1: PASS 9dc1621.

## Formal and deterministic gates

- G0: `formal/` contains bounded TLA+ models for DocumentStore, EventLog, TimerStore, RunHost, Deferred, Memory, Outbox, lifecycle and two cross-component compositions. `verify:formal` records SANY/TLC identities, bounds, state counts, depth and raw logs in `formal/evidence/`. The negative controls reproduce the guarded-bug counterexamples; `cca9f30b74ef` passes 10 positive models and 7 negative counterexamples, including expired outbox re-claim and expired Run release.
- G1: `test/state-machines.test.ts` passes 13/13 on `cca9f30b74ef`, including four SQLite regressions for the P0 blockers.
- G2: `test/composition.test.ts` passes 6/6 on `cca9f30b74ef`; X03 exposed and fixed `OutboxDispatcher.reconcile` not calling `onSent` after confirmed status resolution.
- `npm run check`, `npm run package:check` and `npm run build` pass on `cca9f30b74ef`; `npm test` is 53 pass, 1 MySQL skip.

## Final status and evidence boundaries

- Historical cumulative: C01 accumulated three valid failures under the wall-clock fixture. Those failures remain recorded in `acceptance/evidence/C01-third-failure.md`; they are not erased by the later pass.
- Same-candidate executions: earlier G0 at `146f7b4`; G1/G2 and the outbox receipt fix at `2d52994`; C01 targeted pass at `ef48c63`. The P0 HOLD candidate `cca9f30b74ef` reran G0, G1, G2, O02, M05, I05 and R02; details are in `acceptance/evidence/p0-hold-20261213.md`.
- C01 latest result is PASS under the controlled logical-clock fixture. This is a test-mechanism change, not a product timer fix. The P0 HOLD fix fences the follow-up timer write; the live-lease behavior is covered by G2 X06, and C01 was not rerun per the targeted-rerun rule.
- Per the user's no-mechanical-rerun instruction, the cases that already passed with unchanged code/oracle are reused as historical evidence; no same-version full 24-case batch was rerun. No claim of 24/24 on one candidate is made.
- MySQL acceptance is skipped in this environment; the SQLite path is the executed storage. TLA+ results are finite bounded safety checks, not unbounded proofs; liveness and external exactly-once conditions are stated in `formal/README.md`.
