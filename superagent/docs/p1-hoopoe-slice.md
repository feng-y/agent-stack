# P1: Hoopoe vertical slice and the minimal public enhancements

Status: frozen before implementation on 2026-12-13, baseline `main` 8241bb5.
This document records the gaps the real Hoopoe slice proved, the state machine added for them, its
invariants, and the fault cases the gates must cover. Results are in `implementation-status.md`
and `acceptance/evidence/p1-hoopoe-slice-20261213.md`.

## 1. Gaps, with the counterexample that proves each

`scripts/p1-counterexamples.ts` runs on the public API with real SQLite. On the P0 baseline it
prints (log `acceptance/evidence/p1-counterexamples-p0-20261213.log`):

```
DEFECT CE1 run recovery re-executes external call: upstream calls=2 sameRunId=true
DEFECT CE2 one scope blocks another: while todo-a waits 500ms: todo-b state=pending ran=[]
```

| gap | real case | why P0 does not cover it | decision |
| --- | --- | --- | --- |
| CE1 external effect inside a Run | Hoopoe sends an instruction to an HC worker (`hc send`). HC has no idempotency key; each send types the text again. | A Run that calls the tool and dies before its outcome commits is recovered with the same `runId` and calls again. The permission `policy` is a callback with no durable intent, and Outbox only delivers user messages. Hoopoe works around this with its own `actions` ledger (`prepared → unknown → confirmed/absent`) whose unknown state is resolved only by a person. | Add **Durable Effects** to core. |
| CE2 scope head-of-line blocking | Hoopoe supervises one worker per Todo. A send to worker A can wait up to 80 s (`hc send` waits for a person's draft). | `RunScheduler.tick` drains scopes one after another inside one single-flight pass, so scope B waits for scope A's Run. | Run and effect dispatch become **per-scope lanes**. |
| Source checkpoint | Hoopoe polls `hc get`. Each status change carries `status_ms` (when the word last changed) and `state`. | Not a gap. An event id `hc:<address>:<status_ms>:<state>` repeats exactly when the same state is observed again, and `EventLog.submit` already rejects the duplicate in the insert transaction (`duplicate: true`). A crash between observing and submitting re-observes the same id. No cursor is needed because the source is a state snapshot, not a stream. | **No core change.** Recorded limit: polling sees states, not every edge; a `done → working → done` between two polls is one observation. Same as Hoopoe today. |

DeepSeek reference (8c32a9d) was checked for the same mechanisms. Its `effects.ts` is a coalescing
work queue with no lease, stored intent, unknown state or attempt limit. Its safety comes from
per-handler idempotency (a marker scanned before resend, deterministic session message ids). We
adopt the generic parts: record the intent in the same transaction as the domain change, run after
commit, put a deterministic marker into every outbound action, re-read live authorization right
before the call. Ticket/Mandate/Thread models are domain-specific and not copied.

Not done in this round (todo): Gate/Assessment records, Watchdog, proactive topic selection,
Outbox as an effect kind (it keeps its verified state machine), Outbox per-scope lanes (message
sends are short; revisit if a channel can hang), event-document retention.

## 2. Durable Effects state machine

An effect is one authorized external operation. Core stores it; the host supplies one executor per
`kind`. Core never sees HC, Git or Rook types: `kind`, `target`, `input` and `authorization` are
opaque JSON.

```
            record (same txn as Run completion + event ack, or standalone)
                │
                ▼
   ┌──────── pending ◄──────────────┐
   │            │ claim (lease)     │ failed retryable & attempts<max
   │            ▼                   │ status=absent & attempts<max
   │         claimed ───────────────┤ unknown & idempotent & attempts<max
   │   recheck │  │ deny            │
   │   allow   │  └──────► denied   │
   │           ▼                    │
   │       execute ──► confirmed    │
   │           │  └── failed(no effect, retryable?) ──┘
   │           │ throw / lost receipt / lease expired
   │           ▼
   └──────► unknown ── status=confirmed ──► confirmed
                     ── status=absent ───► pending | failed
                     ── person resolves ─► confirmed | failed
```

Terminal: `confirmed`, `failed`, `denied`. Every settlement (including entering `unknown`)
submits one receipt event `effect:<operationId>:<attempts>:<state>` to the same scope in the same transaction,
continuing the source session, so the agent's next Run sees the receipt and decides what it means.
A confirmed effect is a receipt for the operation, not completion of the business work.

Executor contract (`EffectExecutor`):

- `idempotent`: executing twice with the same `operationId` has one external effect (for example an
  upstream that dedupes an idempotency key). Only then may an `unknown` effect be re-executed
  without a status answer.
- `authorize(effect)`: re-reads live authorization immediately before execute. `deny` settles
  `denied` without calling execute.
- `execute(effect)`: returns `confirmed` with a receipt, or `failed` only when it can prove the
  external call did not happen (`retryable` decides retry). Throwing means unknown.
- `status(effect)` (optional): `confirmed`, `absent` or `unknown`. It may answer `absent` only when
  no earlier execute can still land (for HC: after the send's draft-wait horizon). An `absent` may
  carry an `error` with the reason; it becomes the effect's `error` and reaches its receipt event. Without
  `status` and without `idempotent`, `unknown` waits for `SuperAgent.resolveEffect` by a person.

## 3. Invariants (checked by `formal/component/Effect.tla`)

- **OneEffect**: the receiver sees at most one logical effect per operation.
- **ConfirmedHasEffect**: `confirmed` implies the receiver saw it.
- **DeniedNoEffect / FailedNoEffect**: `denied` and `failed` imply no effect happened and none
  is in flight.
- **ExecuteAfterRecheck**: execute runs only after an allow recheck inside the same claim.
- **IntentWithAck**: an event is acknowledged by its Run exactly when its intent is recorded.
- **NoDirectEffect**: an external effect exists only for a recorded intent.
- **SettledNoLease / ClaimShape / AttemptsBound**: structural.

The `uncertain` flag carries an unresolved earlier attempt. TLC found the counterexample that
needed it: an idempotent `unknown` effect was requeued, then revoked and settled `denied` although
its first attempt had landed. Once an attempt is uncertain, a later deny or non-retryable failure
settles `unknown`, not `denied`/`failed`. Only a status `absent` answer clears the flag.

Scope independence is structural: no effect or Run action of one scope reads another scope's
state, and the schedulers run one lane per scope. It is proven by test, not TLC liveness.

Negative controls each remove one guard: expired claim re-executed, `absent` accepted while a send
is in flight, non-idempotent `unknown` requeued without status, execute without recheck, effect
executed inside the Run (CE1).

Recorded residual windows (not hidden): revocation between the allow recheck and the external call
is not prevented; the claim lease must exceed the recheck-to-call latency because HC cannot verify
a fencing token.

## 4. Fault cases the gates must cover

| id | fault | expected |
| --- | --- | --- |
| F1 | the same worker observation submitted twice, and a crash between observe and submit | one event, one Run |
| F2 | crash after the external call, before the receipt commits | `unknown`; status reconcile confirms; no second call |
| F3 | crash before the external call (claim expires) | `unknown`; status `absent`; retried once; one effect |
| F4 | approval: ask → approve executes once; deny → no effect | wait survives restart; recheck on resume |
| F5 | revoke after the intent is recorded, before dispatch | `denied`, no call |
| F6 | `unknown` with no status and not idempotent | stays `unknown`, never resent; person resolves |
| F7 | scope A waits/unknown/failed while scope B has work | B's Run and effect complete |
| F8 | restart of the whole host between every step | no duplicate confirmed operation, receipts notify |
| F9 | second consumer (different module) cannot read or answer Hoopoe's records | default deny |

## 5. Slice layout

- `superagent/src/effects.ts`: `EffectStore`, `EffectDispatcher`, types. Facade option `effects`.
- The Hoopoe slice host and its bridge ops lived at `a5d74b1`. The real Hoopoe integration that
  replaced them is recorded in `hoopoe/docs/superagent-management-integration.md`.
- Second consumer: `superagent/acceptance/ledger/` (not a Rook module) writes to an independent
  test upstream with an idempotency key and a status endpoint.
