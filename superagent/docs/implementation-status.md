# Implementation status

Source: standalone component imported into `superagent/` on 2026-12-13.
The npm package remains private and has not been published. This repository owns the reusable
component. Rook and Hoopoe integrate later through its public entry and adapters.
The import contains generic source, storage adapters and acceptance code, not business code,
private configuration or credentials. Prior development and original verification records remain
preserved in the local migration source.

## Backend-neutral interface

`DocumentStore` previously exposed `mysql2` `PoolConnection` in its public signatures. That
dependency is gone:

- `TransactionContext` is an opaque `{ handle }` owned by the adapter that created it.
- Core imports only its own modules and Node builtins; `scripts/superagent-boundary-check.ts`
  enforces that.
- SQLite is the local default, MySQL is optional, and both run the same
  `test/store-contract.ts` suite.

## Verified on this machine

- `npm run typecheck` and `npm run build` pass for the standalone package.
- `npm test` passes 54 tests (53 pass, 1 skipped MySQL marker): core primitives, batching,
  long-Run heartbeats, the shared store and snapshot contracts on SQLite, SQLite lifecycle
  cases, cross-scope deferred isolation, and SQLite regressions for expired outbox/Run leases
  and atomic receipt+report.
- With `SUPERAGENT_TEST_MYSQL_URL` set, the same suites also run against an isolated MySQL test database; no MySQL run was made for this candidate.
  Verification uses a local isolated test database and a host-provided mysql2 3.24.6 driver;
  mysql2 is not a dependency of this package.
- `npm run verify:formal` passes 10 bounded positive models and 7 negative counterexamples;
  `npm run check` passes on the P0 HOLD candidate `cca9f30b74ef`.
- `npm run acceptance:legacy` recorded the historical linear scenarios with the real Codex runtime
  and SQLite (run 8 failed at its imprecise O1 assertion; it is exploration evidence, not a pass).
  The manifest-bound suite `npm run acceptance` is built and frozen; its results are recorded only
  after execution on the exact candidate.
- `npm run package:check` packs the built package, installs it into a temporary consumer and
  loads every public entry; an import of `@superagent/core/dist/memory.js` fails with
  `ERR_PACKAGE_PATH_NOT_EXPORTED`. Transcript: `acceptance/evidence/package-20261213.log`.

Acceptance transcript: `acceptance/evidence/sqlite-20261213.log`.

### P1: Durable Effects and per-scope lanes

Design, gaps, invariants and fault table: `docs/p1-hoopoe-slice.md`.

- Gap probes on the P0 baseline `8241bb5` show both defects:
  `acceptance/evidence/p1-counterexamples-p0-20261213.log`. After P1, CE2 is fixed. CE1 stays
  observable for a runtime that calls upstream directly inside a Run. The fix is to return the
  call as an effect intent. `test/effects.test.ts` F2 proves that path calls once.
- `npm run verify:formal` passes 11 positive models and 12 negative counterexamples. The new
  `Effect` model has 14,230,048 distinct states. Logs are in `formal/evidence/`.
- `npm run check` passes 63 tests (62 pass, 1 skipped MySQL marker). `test/effects.test.ts` covers
  F1 to F9 on real SQLite.
- The P1 slice passed 25/25 checks on real HC with two disposable workers at `a5d74b1`.
  Evidence: `acceptance/evidence/p1-hoopoe-slice-20261213.md`. Its scripted runtime and bridge ops
  were retired once Hoopoe's real management entry ran on SuperAgent; see
  `hoopoe/docs/superagent-management-integration.md`.
- `npm run acceptance:ledger` passed 5/5 checks. It is a test-only consumer, not a Rook module:
  `acceptance/evidence/p1-ledger-20261213.log`.

### Native decision delivery

Migration step 1 in `hoopoe/docs/superagent-ownership-migration.md`. Hoopoe is wired
to this contract; a real-machine run is still open.

- `DeferredRequests` gains an approval `delivery`, `claimDecision` and single-request `revoke`.
  `SuperAgent.answer` records the delivery Effect with the answer, and `EffectDispatcher` spends
  the wait before the executor runs. A completed Run opens `waits` without blocking its lane or
  other scopes.
- `test/native-decision.test.ts` drives the contract from a non-Hoopoe consumer (`ci-bot`) with a
  fake port: N1 two waits in one Run plus another scope, N2 foreign scope and revoke timing,
  N3 refused, aborted, mismatched and thrown receipts with reconcile and no resend, N4 a forged
  operation, N5 `nativeWaitId` naming one wait per prompt and scope. Five mutations of the guards
  each fail at least one test.
- `formal/component/NativeDecision.tla` has 1,936 distinct states with no error. The negatives
  `NativeNoClaim`, `NativeResendUnknown` and `NativeConfirmUnproven` violate
  `KeyMatchesDecision`, `OneKey` and `NoFalseConfirm`. Summary:
  `formal/evidence/native-summary.tsv`. The other models were unchanged and were not rerun.
- `npm run check` passes 69 tests (68 pass, 1 skipped). `npm run package:check` loads the new
  `./adapters/native-interaction` entry.

Migration step 2 adds structured answers on the same contract.

- `DeferredAsk.questions` and `answer(..., { answers })`. Core validates the answers against the
  questions and puts them in the answer digest. An input wait carries a delivery only with
  questions, and `claimDecision` spends it with the decision `answer`. `nativeWait` maps a native
  approval or question to its wait. The port's `answer` confirms only on `answerMatch: true`, and
  answer status stays unknown until a person settles it.
- `test/native-decision.test.ts` N6 and N7 cover invalid answers, one exact delivery, repeat and
  conflict, revoke after answer, a forged Effect on an unanswered question and an unmatched
  receipt with no resend. Seven mutations of the answer rules each fail at least one test.
- `formal/component/NativeDecision.tla` now has approvals, questions and answers: 2,200 distinct
  states, depth 13, no error. New negatives `NativeReanswer` and `NativeAbsentOnUnproven` violate
  `KeyMatchesDecision` and `RefusedOrDeniedNoKey`; `NativeConfirmUnproven` now confirms an
  unmatched answer. The other models were unchanged and were not rerun.
- `npm run check` passes 71 tests (70 pass, 1 skipped).

### Transaction contract

The shared store contract now proves these behaviours on SQLite and MySQL:

- A read or snapshot without a context sees committed rows only while another transaction is open.
- An independent write runs in its own transaction and survives another transaction's rollback;
  it never silently joins and then disappears.
- Two independent transactions run concurrently (serialized by the adapter) instead of being
  rejected as nested.
- A transaction context is owned by one store instance and one transaction; a finished or foreign
  context is rejected with `transaction_context_invalid`. Nested or no-context calls inside an
  action are rejected with `transaction_context_required`.

SQLite specifics stay inside the adapter: WAL, one writer with `BEGIN IMMEDIATE`, a per-canonical
path in-process write queue, a separate reader connection for committed-only external reads, and a
`busy_timeout` for writers in other processes. `close` refuses to run during an open transaction
and rejects later calls.

### Backend migration acceptance

`npm run acceptance:migration` creates one uniquely named isolated MySQL test database, drives
SQLite -> MySQL -> fresh SQLite with the real Codex runtime, and drops the database afterwards.
It passed on 2026-12-13 with 28 snapshot records and 8 runs:

1. Source SQLite holds completed, deferred, pending-timer, uncertain-Outbox and crashed-claim state.
2. SQLite -> isolated test MySQL snapshot round-trip preserves count, checksum and every field;
   the identical retry imports nothing.
3. MySQL resumes the crashed claim, fires the pending timer, keeps the approval waiting, accepts
   the answer, and reconciles the uncertain Outbox without a resend.
4. New MySQL writes roll back into a fresh SQLite, and the target does not replay old work.
5. Conflict, checksum tamper, codec mismatch and MySQL length/encoding violations are rejected
   with no partial writes.

Transcript: `acceptance/evidence/migration-20261213.log`. Procedure and boundaries:
`docs/migration.md`.

### Acceptance scenarios

The canonical mechanism mapping is [anthropic-acceptance.md](anthropic-acceptance.md).
`scripts/anthropic-suite.ts` runs each case in an isolated workspace and supports
`--list` and `--case <id>`.

Manifest-bound cases: `I01`-`I05` event ingress, `T01`-`T03` timers, `M01`-`M05` memory,
`P01`-`P06` permissions/deferred, `O01`-`O02` outbox, `C01` full cycle, `R01`-`R02` regressions.
Each manifest assertion maps to a selector in `acceptance/cases/anthropic-v1.coverage.json`.

Additional mechanism cases: `L1`-`L11` (runtime lifecycle, restart, crash, races, unknown receipt,
scopes, long Run, busy slot), `A1` batch, `A2` ACK-before-Run/wake/dedupe, `A3a` mid-run ingress,
`A3b` session routing, `T1` follow-up, `T2` real periodic occurrences plus missed recurrence, `M1`
memory categories, `M2` new-session recovery, `P1` tool allow/deny/ask through an independent
upstream, `P2c` deferred non-blocking/duplicate answer, `P2d` crash between consume and tool effect,
`O1` silent/retry by message id, `Z1` alive idle host, `R1` natural-language runtime decisions
(note detail, write, follow-up, send).

## Open work

- Tool permission is a host callback (`policy`), not a first-class Gate/Assessment record.
- Hoopoe is integrated only as the isolated P1 slice below. Its production Driver still uses its
  own inbox and actions ledger. No Rook integration has been attempted.
- P1 todo, not built: Gate/Assessment, Watchdog, proactive topic selection, Outbox as an effect
  kind, Outbox per-scope lanes, and event-document retention. See `docs/p1-hoopoe-slice.md`.
- The MySQL adapter takes a caller-created mysql2 pool. A distribution decision for the
  optional driver is still open.
- SQLite transactions are serialized per canonical database file inside one process (path aliases
  are resolved), so two instances on one file do not race in-process; across processes the adapter
  relies on `busy_timeout`. Long-running work stays outside the transaction.
- Offline snapshots require a quiesced source and a single writer on the target. They cover
  SuperAgent documents only; native runtime sessions, workspace files, credentials and transport
  receipts are external. Changing codec ids requires an application-level re-encryption step.
- Snapshot files contain durable business payloads and must not be committed or shared as evidence.
