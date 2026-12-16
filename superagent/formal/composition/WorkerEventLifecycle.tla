-------------------- MODULE WorkerEventLifecycle --------------------
(* Source history, durable intake, fenced consumers, and business acceptance.
   Two source IDs in one binding; event 1 has a native decision, event 2 is
   terminal status only. A common downstream key is implicit in e in Events.
   Fault is a single deliberately unsound transition, used only in negative
   models. A native callback receipt is modeled separately from its effect. *)
EXTENDS Integers, FiniteSets

CONSTANT Fault
Events == 1..2
Workers == {"a", "b"}
Revisions == 1..2
No == 0
None == "-"
Kinds == {"new", "pending", "claimed", "waiting", "processed"}
Payload(e) == IF e = 1 THEN "approval" ELSE "terminal-done"
Empty == [phase |-> "new", owner |-> None, gen |-> 0, digest |-> None,
          settledBy |-> 0, writes |-> 0]
VARIABLES emitted, history, spool, acked, ackWrong, cursor, gap, inbox,
          grant, attempt, nativeEffect, receipt, revision, reviewed, tested, accepted
vars == <<emitted, history, spool, acked, ackWrong, cursor, gap, inbox,
          grant, attempt, nativeEffect, receipt, revision, reviewed, tested, accepted>>
source == <<emitted, history, spool, acked, ackWrong, cursor, gap>>
effect == <<grant, attempt, nativeEffect, receipt>>
delivery == <<revision, reviewed, tested, accepted>>

Init ==
  /\ emitted = 0 /\ history = {} /\ spool = {} /\ acked = {} /\ ackWrong = {} /\ cursor = 0 /\ gap = FALSE
  /\ inbox = [e \in Events |-> Empty]
  /\ grant = FALSE /\ attempt = 0 /\ nativeEffect = FALSE /\ receipt = "none"
  /\ revision = 1 /\ reviewed = 0 /\ tested = 0 /\ accepted = 0

Durable(e) == inbox[e].phase # "new"
Processed(e) == inbox[e].phase = "processed"

Produce ==
  /\ emitted < 2
  /\ emitted' = emitted + 1
  /\ history' = history \cup {emitted + 1}
  /\ UNCHANGED <<spool, acked, ackWrong, cursor, gap, inbox, effect, delivery>>

PersistSource(e) ==
  /\ e \in history \ (spool \cup acked)
  /\ spool' = spool \cup {e}
  /\ UNCHANGED <<emitted, history, acked, ackWrong, cursor, gap, inbox, effect, delivery>>

Truncate(e) ==
  /\ e \in history
  /\ history' = history \ {e}
  /\ UNCHANGED <<emitted, spool, acked, ackWrong, cursor, gap, inbox, effect, delivery>>

Insert(e, digest) ==
  /\ ~Durable(e)
  /\ inbox' = [inbox EXCEPT ![e] =
       [Empty EXCEPT !.phase = "pending", !.digest = digest, !.writes = 1]]

PushOrPoll(e) ==
  /\ e \in spool
  /\ \/ Insert(e, Payload(e))
     \/ /\ Fault = "duplicate-intake" /\ Durable(e) /\ inbox[e].writes = 1
        /\ inbox' = [inbox EXCEPT ![e].writes = 2]
  /\ UNCHANGED <<source, effect, delivery>>

ReconcileHistory ==
  LET e == cursor + 1 IN
  /\ cursor < emitted
  /\ \/ /\ Durable(e)
        /\ UNCHANGED inbox
     \/ /\ e \in history \cup spool
        /\ Insert(e, Payload(e))
     \/ /\ Fault = "skip-checkpoint"
        /\ UNCHANGED inbox
  /\ cursor' = e
  /\ gap' = FALSE
  /\ UNCHANGED <<emitted, history, spool, acked, ackWrong, effect, delivery>>

ReportGap ==
  LET e == cursor + 1 IN
  /\ Fault # "silent-gap"
  /\ cursor < emitted /\ ~Durable(e) /\ e \notin history \cup spool
  /\ gap' = TRUE
  /\ UNCHANGED <<emitted, history, spool, acked, ackWrong, cursor, inbox, effect, delivery>>

Ack(e, echoedId, echoedDigest) ==
  /\ e \in spool
  /\ \/ /\ echoedId = e /\ echoedDigest = Payload(e) /\ Durable(e)
     \/ /\ Fault = "ack-before-durable" /\ ~Durable(e)
        /\ echoedId = e /\ echoedDigest = Payload(e)
     \/ /\ Fault = "wrong-ack" /\ Durable(e)
        /\ (echoedId # e \/ echoedDigest # Payload(e))
  /\ acked' = acked \cup {e}
  /\ ackWrong' = IF echoedId = e /\ echoedDigest = Payload(e)
                 THEN ackWrong ELSE ackWrong \cup {e}
  /\ spool' = spool \ {e}
  /\ UNCHANGED <<emitted, history, cursor, gap, inbox, effect, delivery>>
(* A lost ACK is no change: retry PushOrPoll/reconcile and re-emit original ACK.
   Wrong ID/digest is rejected; no observable durable change. A conflicting
   payload cannot be inserted at a source key whose digest already exists. *)

Claim(e,w) ==
  /\ inbox[e].phase = "pending"
  /\ \A i \in Events : inbox[i].phase # "claimed"
  /\ inbox[e].gen < 2
  /\ inbox' = [inbox EXCEPT ![e].phase = "claimed", ![e].owner = w,
                 ![e].gen = @ + 1]
  /\ UNCHANGED <<source, effect, delivery>>

Crash(e) ==
  /\ inbox[e].phase = "claimed"
  /\ inbox' = [inbox EXCEPT ![e].phase = "pending", ![e].owner = None]
  /\ UNCHANGED <<source, effect, delivery>>

Waiting(e) ==
  /\ e = 1 /\ inbox[e].phase = "claimed" /\ ~grant
  /\ inbox' = [inbox EXCEPT ![e].phase = "waiting", ![e].owner = None]
  /\ UNCHANGED <<source, effect, delivery>>

Authorise ==
  /\ inbox[1].phase = "waiting" /\ ~grant
  /\ grant' = TRUE
  /\ inbox' = [inbox EXCEPT ![1].phase = "pending"]
  /\ UNCHANGED <<source, attempt, nativeEffect, receipt, delivery>>

Dispatch ==
  /\ inbox[1].phase = "claimed" /\ grant
  /\ \/ attempt = 0
     \/ /\ Fault = "retry-unknown" /\ receipt = "unknown" /\ attempt = 1
  /\ attempt' = attempt + 1
  /\ receipt' = "unknown"
  /\ UNCHANGED <<source, inbox, delivery, grant, nativeEffect>>
(* Dispatch commits a request reservation before a runtime can apply it.
   Crash/reclaim preserves unknown; only exact original evidence may settle it. *)

NativeApplies ==
  /\ attempt # 0 /\ ~nativeEffect
  /\ nativeEffect' = TRUE
  /\ UNCHANGED <<source, inbox, delivery, grant, attempt, receipt>>

ObserveReceipt ==
  /\ receipt = "unknown"
  /\ nativeEffect
  /\ receipt' = "proven"
  /\ UNCHANGED <<source, inbox, delivery, grant, attempt, nativeEffect>>

Finish(e,w,g) ==
  /\ inbox[e].phase = "claimed"
  /\ \/ /\ inbox[e].owner = w /\ inbox[e].gen = g
     \/ /\ Fault = "stale-consumer" /\ g < inbox[e].gen /\ g # 0
  /\ \/ e = 2
     \/ receipt = "proven"
     \/ /\ Fault = "unknown-means-processed" /\ receipt = "unknown"
  /\ inbox' = [inbox EXCEPT ![e].phase = "processed", ![e].owner = None,
                          ![e].settledBy = g]
  /\ UNCHANGED <<source, effect, delivery>>

ChangeCandidate ==
  /\ revision < 2
  /\ revision' = revision + 1
  /\ accepted' = 0
  /\ UNCHANGED <<source, inbox, effect, reviewed, tested>>

Review(r) ==
  /\ r = revision
  /\ reviewed' = r
  /\ UNCHANGED <<source, inbox, effect, revision, tested, accepted>>

Test(r) ==
  /\ r = revision
  /\ tested' = r
  /\ UNCHANGED <<source, inbox, effect, revision, reviewed, accepted>>

Accept ==
  /\ Processed(2)
  /\ \/ /\ reviewed = revision /\ tested = revision
     \/ Fault = "status-means-accepted"
     \/ /\ Fault = "reuse-stale-proof" /\ reviewed # 0 /\ tested # 0
  /\ accepted' = revision
  /\ UNCHANGED <<source, inbox, effect, revision, reviewed, tested>>

Next ==
  \/ Produce \/ ReconcileHistory \/ ReportGap \/ Authorise
  \/ Dispatch \/ NativeApplies \/ ObserveReceipt \/ ChangeCandidate \/ Accept
  \/ \E e \in Events :
       \/ PersistSource(e) \/ Truncate(e) \/ PushOrPoll(e) \/ Waiting(e) \/ Crash(e)
       \/ \E id \in Events, digest \in {"approval", "terminal-done", "wrong"}:
            Ack(e, id, digest)
       \/ \E w \in Workers : Claim(e,w) \/ (\E g \in 1..2 : Finish(e,w,g))
  \/ \E r \in Revisions : Review(r) \/ Test(r)

Spec == Init /\ [][Next]_vars

(* Conditional visibility, not delivery liveness: with a fair reconciler, a
   known unrecoverable head is eventually recorded, or independently admitted.
   If the poller is not running this temporal property is not claimed. *)
FairSpec == Spec /\ WF_vars(ReconcileHistory \/ ReportGap)
MissingHead(e) == /\ e = cursor + 1 /\ e <= emitted
                  /\ ~Durable(e) /\ e \notin history \cup spool
VisibleHistoryGap == \A e \in Events : MissingHead(e) ~> (gap \/ cursor >= e)

TypeOK ==
  /\ emitted \in 0..2 /\ cursor \in 0..emitted /\ gap \in BOOLEAN
  /\ history \subseteq 1..emitted /\ spool \subseteq 1..emitted /\ acked \subseteq 1..emitted
  /\ ackWrong \subseteq acked
  /\ inbox \in [Events -> [phase : Kinds, owner : Workers \cup {None}, gen : 0..2,
       digest : {"approval","terminal-done",None}, settledBy : 0..2, writes : 0..2]]
  /\ grant \in BOOLEAN /\ attempt \in 0..2 /\ nativeEffect \in BOOLEAN
  /\ receipt \in {"none", "unknown", "proven"}
  /\ revision \in Revisions /\ reviewed \in 0..2 /\ tested \in 0..2 /\ accepted \in 0..2

AckAfterDurable == \A e \in acked : Durable(e) /\ inbox[e].digest = Payload(e)
MatchedAckOnly == ackWrong = {}
CheckpointAfterDurable == \A e \in 1..cursor : Durable(e)
GapDoesNotAdvance == gap => cursor < emitted
ExactlyOneInboxRow == \A e \in Events : inbox[e].writes = IF Durable(e) THEN 1 ELSE 0
OneActiveClaim == Cardinality({e \in Events : inbox[e].phase = "claimed"}) <= 1
FencedSettlement == \A e \in Events : Processed(e) => inbox[e].settledBy = inbox[e].gen
UnknownDoesNotRedispatch == attempt <= 1
NeedsExactReceipt == Processed(1) => /\ receipt = "proven" /\ nativeEffect /\ grant
AcceptedAfterCurrentProof == accepted # 0 =>
  /\ accepted = revision /\ reviewed = accepted /\ tested = accepted /\ Processed(2)
=====================================================================

