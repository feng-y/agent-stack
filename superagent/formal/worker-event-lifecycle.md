# Worker event lifecycle: Herdr → Hoopoe inbox → SuperAgent → delivery

Use one immutable source identity per bound native event. Push and history replay enter the same persistent inbox; restart or a lost ACK never makes a new logical event. Keep four facts separate:

| Layer | Durable transition / responsibility |
|---|---|
| Herdr source | Journal observation before attempting delivery. Retry the original ID only; retire after the inbox acknowledges the same ID and digest. If the ACK is lost, the receiver returns the stored receipt. |
| Hoopoe inbox | Insert by source ID and immutable payload digest, then acknowledge. Push and history scans dedupe on that same ID. Compare identity/binding before admission. Backfill from a checkpoint; never checkpoint past an event that has not been durably admitted. If an unrecoverable sequence interval is detected, record a gap rather than claiming full coverage. |
| SuperAgent | Claim per scope and fence commits by claim generation. Approval / answer requires the exact original native receipt; ambiguity waits for reconciliation instead of repeating the operation or reporting it processed. |
| Hoopoe delivery | Agent done/idle and inbox processing are signals, not acceptance. Review and pre-release verification must independently name the current candidate; changing it invalidates prior evidence. |

Run with the same TLA+ toolchain as SuperAgent core:

```bash
TLA2TOOLS=/path/to/tla2tools.jar bash superagent/formal/verify-worker-events.sh
```

The bounded composition models two event IDs in one binding, two competing consumers, two claim generations, two candidate revisions, durable outbox/inbox state, a lost or mismatched ACK, history loss and fallback, lease/claim loss, an ambiguous native command, and candidate-scoped evidence. A lost ACK is stuttering at the persistence boundary. The negative controls fail on specific invariants: premature or mismatched ACK, cursor skipping, an unreported gap, duplicate rows, old generation settlement, redispatch with an unknown receipt, confusing unknown with processed, confusing terminal status with acceptance, and reusing stale evidence.

This checks **bounded safety** and one conditional progress property: under weak fairness of the reconciler, a known unrecoverable history head is eventually reported as a gap or durably admitted. It is not a native integration test or end-to-end liveness proof. It assumes an observed source sequence (if a runtime never produced/retained an event, the model cannot recover its payload), intact durable stores, and a valid original native receipt with the effective action and session binding. Availability of the poller and durable backing stores, session identity across transports, delivery/processing latency, retention policy, multiple scopes, real database/lease behavior and production rollout still need separate tests. A gap is a visible degraded outcome, not a successful delivery. There is no guarantee that an event never observed by any source can be reconstructed.

