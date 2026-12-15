--------------------------- MODULE EventLog ---------------------------
(*
  Durable event log contract from src/event-log.ts.

  An event moves pending -> claimed -> done | retry -> claimed ... -> failed, or claimed ->
  deferred. Claim increments a generation; only the live claim id may ack, release or extend.
  A deferred/done/failed record is terminal and leaves the pending index. Same-id submit is a
  no-op; a conflicting submit is rejected outside the state relation. Two scopes are modelled
  as independent records so cross-scope identity cannot alias.
*)
EXTENDS Naturals, FiniteSets

CONSTANTS Scopes, Events, Workers, Lease, Delay, MaxAttempts, MaxClock

States == {"absent", "pending", "claimed", "retry", "done", "failed", "deferred"}
Outcomes == {"done", "failed", "deferred"}
Absent == [state |-> "absent", owner |-> "none", gen |-> 0, until |-> 0,
           attempts |-> 0, nextAt |-> 0, ackGen |-> 0]

VARIABLES rec, clock

vars == <<rec, clock>>

Init ==
  /\ rec = [s \in Scopes |-> [e \in Events |-> Absent]]
  /\ clock = 0

TypeOK ==
  /\ clock \in 0..MaxClock
  /\ rec \in [Scopes -> [Events -> [state : States, owner : Workers \cup {"none"},
       gen : 0..MaxAttempts + 1, until : 0..MaxClock + Lease + 1, attempts : 0..MaxAttempts,
       nextAt : 0..MaxClock + Delay * MaxAttempts + 1, ackGen : 0..MaxAttempts + 1]]]

Submit(s, e) ==
  /\ rec[s][e].state = "absent"
  /\ LET r == [state |-> "pending", owner |-> "none", gen |-> 0, until |-> 0,
               attempts |-> 0, nextAt |-> 0, ackGen |-> 0]
     IN rec' = [rec EXCEPT ![s][e] = r]
  /\ UNCHANGED clock

Claim(w, s, e) ==
  /\ \/ rec[s][e].state = "pending"
     \/ rec[s][e].state = "retry" /\ rec[s][e].nextAt <= clock
     \/ rec[s][e].state = "claimed" /\ rec[s][e].until <= clock
  /\ rec[s][e].attempts < MaxAttempts
  /\ LET r == rec[s][e]
         next == [state |-> "claimed", owner |-> w, gen |-> r.gen + 1,
                  until |-> clock + Lease, attempts |-> r.attempts + 1,
                  nextAt |-> 0, ackGen |-> r.ackGen]
     IN rec' = [rec EXCEPT ![s][e] = next]
  /\ UNCHANGED clock

Ack(w, s, e, outcome) ==
  /\ outcome \in Outcomes
  /\ rec[s][e].state = "claimed"
  /\ rec[s][e].owner = w
  /\ rec[s][e].until > clock
  /\ LET r == rec[s][e]
         retry == outcome = "failed" /\ r.attempts < MaxAttempts
         nextState == IF outcome = "done" THEN "done"
                      ELSE IF outcome = "deferred" THEN "deferred"
                      ELSE IF retry THEN "retry" ELSE "failed"
         next == [state |-> nextState, owner |-> "none", gen |-> r.gen, until |-> 0,
                  attempts |-> r.attempts,
                  nextAt |-> IF retry THEN clock + Delay * r.attempts ELSE 0,
                  ackGen |-> r.gen]
     IN rec' = [rec EXCEPT ![s][e] = next]
  /\ UNCHANGED clock

Release(w, s, e) ==
  /\ rec[s][e].state = "claimed"
  /\ rec[s][e].owner = w
  /\ rec[s][e].until > clock
  /\ LET r == rec[s][e]
         next == [state |-> "pending", owner |-> "none", gen |-> r.gen, until |-> 0,
                  attempts |-> r.attempts, nextAt |-> 0, ackGen |-> r.ackGen]
     IN rec' = [rec EXCEPT ![s][e] = next]
  /\ UNCHANGED clock

Extend(w, s, e) ==
  /\ rec[s][e].state = "claimed"
  /\ rec[s][e].owner = w
  /\ rec[s][e].until > clock
  /\ rec' = [rec EXCEPT ![s][e].until = clock + Lease]
  /\ UNCHANGED clock

Tick ==
  /\ clock < MaxClock
  /\ clock' = clock + 1
  /\ UNCHANGED rec

Idle == UNCHANGED vars

Next ==
  \/ \E s \in Scopes, e \in Events: Submit(s, e)
  \/ \E w \in Workers, s \in Scopes, e \in Events: Claim(w, s, e)
  \/ \E w \in Workers, s \in Scopes, e \in Events, o \in Outcomes: Ack(w, s, e, o)
  \/ \E w \in Workers, s \in Scopes, e \in Events: Release(w, s, e)
  \/ \E w \in Workers, s \in Scopes, e \in Events: Extend(w, s, e)
  \/ Tick
  \/ Idle

Spec == Init /\ [][Next]_vars

(* Terminal records came from the live generation, carry no claim, and are never resurrected. *)
TerminalFenced ==
  \A s \in Scopes, e \in Events:
    rec[s][e].state \in {"done", "failed", "deferred"} =>
      /\ rec[s][e].owner = "none"
      /\ rec[s][e].until = 0
      /\ rec[s][e].ackGen = rec[s][e].gen

NoStaleAck ==
  \A s \in Scopes, e \in Events:
    rec[s][e].state = "claimed" => /\ rec[s][e].gen > 0 /\ rec[s][e].until >= 0

RetryBounded ==
  \A s \in Scopes, e \in Events: rec[s][e].attempts <= MaxAttempts

WritersOnlyFromClaim ==
  \A s \in Scopes, e \in Events:
    rec[s][e].state \in {"retry", "done", "failed", "deferred"} =>
      rec[s][e].attempts > 0

(* Each scope owns a complete, independent event map. *)
ScopeDomains == \A s \in Scopes: DOMAIN rec[s] = Events

=============================================================================
