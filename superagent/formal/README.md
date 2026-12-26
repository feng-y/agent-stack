# SuperAgent formal state-machine gate (G0)

`bash formal/verify-formal.sh` (also `npm run verify:formal`) runs TLC 2.19, which parses with SANY first, for
every bounded model below, several at a time (`FORMAL_JOBS`, `TLC_WORKERS`), writes the raw SANY/TLC output and the toolchain identity to
`formal/evidence/`, and fails unless:

- every positive model exhausts its state graph and prints `Model checking completed. No error has been found.`;
- every negative control produces the named invariant violation, proving the invariant is not vacuous.

The script needs Java 11+ and `TLA2TOOLS` (or the two cached `tla2tools-1.7.4.jar` paths).
It does not install anything.

## Scope and bounds

Positive models are finite and exhaustive. TLC is told the exact constants in each `.cfg`.

| model | scopes | workers | events/schedules | clock/generation | notes |
|---|---|---|---|---|---|
| DocumentStore | n/a | 2 txns | 2 docs, 2 value pairs | 2 revisions | multi-document atomic commit + snapshot |
| EventLog | 2 | 2 | 1 event/scope | clock 4, attempts 2, 3 generations | claim, retry, expiry, fencing, deferred/terminal index |
| TimerStore | 1 | n/a | 1 schedule | clock 3, due ≤ 6, one-shot + periodic | atomic occurrence + advance, pause, cancel |
| RunHost | 1 | 2 | 1 event | clock 3, 3 generations | one active Run, resume/recover, lease fencing |
| Deferred | 2 | n/a | 1 wait/scope | n/a | answer/approve/deny/consume/invalidate, scope binding |
| Memory | 2 | n/a | 2 source keys × 2 digests, 1 message | n/a | dedupe, reported only after sent |
| Outbox | 2 | 2 | 1 message/scope | clock 3, attempts 2 | claim fencing, effect vs receipt, expiry→unconfirmed, status reconciliation |
| EffectStatus, EffectIdempotent, EffectPerson, EffectPair | 1, 1, 1, 2 (`split/`) | 2 | 1 Run + 1 effect/scope | clock 3, lease 1, attempts 2 | Run intent+ack atomic, claim fencing, recheck/deny/revoke, unknown → status/idempotent requeue/person, uncertain retry |
| Lifecycle | n/a | n/a | 2 events, 1 timer, 1 message | n/a | start/stop/restart/wake, independent schedulers |
| CompositionAtomic | 2 | 2 | work + timer event/scope | clock 1, 2 generations | X01/X03/X04/X05/X06 cross-boundary; effect vs receipt |
| CompositionDeferred | 2 | 2 | work + answer event/scope | clock 1, 2 generations | X02 approval/consume/crash |

`Effect` with all three scopes is 28,460,096 distinct states and took eight of the gate's nine minutes. Each of its actions
and invariants concerns one scope; scopes share only `clock`, `paused` and two flags that are the OR of what each scope
adds. So every step of the whole is a step, or no step, of each scope alone, and the three single-scope models decide the
same invariants. `EffectPair` checks two scopes together, to notice when a later change breaks that premise. The whole
model still runs weekly, and with `FORMAL_FULL=1`.

`CompositionAtomic` and `CompositionDeferred` are split only to keep each exhaustive
state graph tractable. Together they cover the X01–X06 boundaries; the split is not a
claim that the omitted feature is unverified in the other model.

The negative controls under `formal/negative/` deliberately remove one guard each:
scope-free event writes, resend from `unconfirmed`, re-claim of an expired outbox lease,
foreign-scope answer, admit without the one-active-run guard, release of an expired Run
lease, delivery without advancing a timer, and for `Effect`: re-execution of an expired
claim, `absent` accepted while a send is in flight, blind requeue of a non-idempotent
`unknown`, execute without the allow recheck, an external call inside the Run, and a host pause that spends the attempt. Their TLC logs contain the counterexample
traces that the script requires.

## Actions → implementation → tests

| spec action | source contract | storage / effect boundary | executable G1 test |
|---|---|---|---|
| `DocumentStore.Begin/WriteLocal/Commit/Abort/RefreshSnapshot` | `ports.ts` `DocumentStore.transaction/read/readForUpdate/write`; SQLite adapter | one transaction; revision compare; snapshot update | `state-machines` (store coverage in existing contract tests), `composition` restart |
| `EventLog.Submit` | `EventLog.submit/submitWithin` | per-scope event doc + index in one transaction; same-id no-op, conflict outside relation | EventLog test 1 |
| `EventLog.Claim/Ack/Release/Extend` | `EventLog.claim/ack/release/extend` | claim generation/lease; terminal leaves index | EventLog tests 1–2 |
| `TimerStore.Put/Pause/Resume/Cancel/Deliver` | `TimerStore.put/pause/resume/cancel/deliverDue` | occurrence event + timer advance in the same transaction | Timer test 3 |
| `RunHost.Admit/Release/Extend/Recover` | `RunHost.admit/release/extend/recover` | run + session docs; one active Run per scope; release requires live run and session leases; new claim generation on resume | RunHost test 4 |
| `Deferred.Open/Answer/Consume/Recheck/Invalidate` | `DeferredRequests.*`, `DeferredCoordinator.*` | wait doc; immutable operation digest; answer and wake event share the caller transaction | Deferred tests 5–6 |
| `Memory.Remember/Duplicate/Report` | `MemoryStore.remember/recordReported` | processed digest map; reported only after dispatcher success | Memory test 7 |
| `Outbox.Enqueue/Claim/SendExternal/RecordSent/RecordUnknown/RecordFailed/Expire/Crash/Reconcile/Report` | `OutboxStore.*`, `OutboxDispatcher.*` | message doc + index; fenced claim; external send is a separate step from the receipt; expired claim becomes `unconfirmed` and never resends blindly | Outbox test 8 |
| `Effect.Commit/Claim/Recheck/Deny/Execute/Confirm/Fail/Unknown/Expire/Reconcile*/RequeueIdempotent/PersonResolve/Revoke` | `RunPipeline.apply` (intents), `EffectStore.*`, `EffectDispatcher.*`, `SuperAgent.resolveEffect` | effect doc + index; intent in the Run completion transaction; fenced claim; execute is a separate step from its receipt; every settlement submits one receipt event in the same transaction | `test/effects.test.ts` F1–F9 |
| `Effect.Pause/Resume/Defer` | `EffectAuthorization` `defer`, `EffectResult` `deferred`, `SuperAgentOptions.effectScopes` | a deferred settlement returns the claimed attempt and submits no receipt | `test/effects.test.ts` F11–F12, `test/native-decision.test.ts` N8 |
| `Lifecycle.Start/Begin/Finish/DeliverTimer/SendOutbox/Stop/Restart` | `SuperAgent.start/stop/tick/restart`, `RunScheduler`/`TimerScheduler` | durable work outlives stop; in-flight Run is awaited | SuperAgent test 9 |
| `CompositionAtomic.*` | `RunPipeline.apply`, `SuperAgent.submit/schedule/answer`, `OutboxDispatcher` | event+memory+outbox+run release in one transaction; timer event+advance in one transaction | X01, X03, X04, X05, X06 |
| `CompositionDeferred.*` | `RunPipeline.execute` deferred branch, `DeferredCoordinator.recheck/consume` | answer+wake atomic; consume before runtime; receipt dedupe | X02 |

The specs are not a second implementation: every transition names the public operation
and the durable-state boundary it represents. A TLC pass is necessary G0 evidence, not a
substitute for the G1/G2 tests against the real `DocumentStore` and facade.

## System invariants checked

- `DocumentStore`: no lost update, both documents advance atomically, snapshot names one
  committed revision, no torn read.
- `EventLog`: terminal/claimed shape, retry bound (the default rule, not a definition's `retry`), writers only after a claim, independent
  scope maps, fenced terminal state.
- `TimerStore`: one occurrence per due instant, delivered only when due, coalesced advance,
  cancelled/one-shot absence.
- `RunHost`: one active Run, session matches the active lease, settled lease is zero,
  generation matches, no Run without a session.
- `Deferred`: no foreign mutation, effect once and only after a permit, consumed digest
  bound, denied/invalidated have no effect, answer once.
- `Memory`: no duplicate per source+digest, entry count matches processed, reported only
  after sent, scope structure.
- `Outbox`: one external send per message, reported only after a durable `sent` receipt,
  settled lease free, claim shape, retry/attempt bound, sent implies an effect, an expired
  or crashed inflight claim becomes `unconfirmed` and is resolved only by `status`.
- `Effect`: one external effect per operation, confirmed implies the effect, denied and
  failed imply no effect and none in flight, execute only after an allow recheck in the same
  claim, intent recorded exactly when the event is acknowledged, no effect without an intent,
  settled lease free, claim shape, attempt bound.
- `Lifecycle`: stopped has no in-flight Run, one Run at a time, event/timer/outbox custody,
  no double send/delivery.
- `CompositionAtomic`: per-scope one Run, completed event implies memory/outbox, timer once
  and session inheritance, `reported` only after `sent`, one effect, no early report,
  send effect and receipt are separate transitions so a crash between them is modeled.
- `CompositionDeferred`: answer wakes with the waiting session, consume bound to the
  digest, denied/invalidated no effect, effect once after consume, done after receipt,
  one Run per scope.

- [Worker event lifecycle](worker-event-lifecycle.md): the Herdr → Hoopoe → SuperAgent
  composition checks persisted source/ACK identity, history-gap fallback, fenced
  processing, exact receipt recovery and candidate-scoped acceptance. Its separate gate
  also checks conditional gap visibility with a fair reconciler.

## Explicit non-guarantees and assumptions

- **External exactly-once is conditional.** The model proves at most one *send attempt
  outcome* per message: a `pending` message may be sent once, an `inflight`/`unconfirmed`
  message is never sent again and is resolved only by `status` (`Reconcile`). A true
  external exactly-once effect still needs an idempotent receiver or a working `status()`
  query; the spec does not prove the remote system is idempotent.
- **Liveness is not absolute.** Apart from the conditional gap-visibility check above, no `<>` property is claimed. Under a fair scheduler with
  no permanent `Stop` or permanent crash, pending events/timers/outbox work can progress;
  the models permit legal idle/stutter steps and a stopped owner, so an unfair or stopped
  deployment can leave durable work waiting. That is intentional, not a hidden deadlock.
- **Crash atomicity stops at the DocumentStore API.** A transaction either commits all
  modeled writes or none; torn storage and MySQL adapter divergence are outside TLC. The
  crash window between an external send and its receipt is explicit: `SendExternal` sets
  `delivered`, then `Crash` moves `inflight` to `unconfirmed` without undoing the effect.
  The MySQL contract is exercised by the adapter tests, not by TLC.
- **Time is logical.** TLC uses discrete clock ticks, not wall-clock scheduling. It does
  not model OS scheduling jitter; the real tests use fake clocks and barriers.
- **Tool identity** (Java version, JAR SHA-256, TLC version) and per-spec generated /
  distinct states / depth are recorded in `formal/evidence/summary.tsv` and the raw logs.
