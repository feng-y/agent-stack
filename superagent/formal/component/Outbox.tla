--------------------------- MODULE Outbox ---------------------------
(*
  Outbox store / dispatcher contract from src/outbox.ts.

  Enqueue is idempotent per messageId. Claim is fenced by generation and lease. The external
  send (SendExternal) and the durable outcome (RecordSent/RecordUnknown/RecordFailed) are
  separate actions: a crash after the receiver accepted but before the receipt commits leaves
  the message claimed, and expiry moves it to unconfirmed. An expired claim is never claimed
  again and never blindly resent; only status() reconciliation resolves it. A retryable
  transport failure with no external effect returns to pending. reported is written only after
  a confirmed sent.
*)
EXTENDS Naturals, FiniteSets

CONSTANTS Scopes, Messages, Workers, Lease, RetryDelay, MaxAttempts, MaxClock, MaxGen

States == {"absent", "pending", "claimed", "sent", "failed", "unconfirmed"}

VARIABLES msg, effectCount, clock

vars == <<msg, effectCount, clock>>

Absent == [state |-> "absent", attempts |-> 0, dueAt |-> 0, claimGen |-> 0,
           claimWorker |-> "none", claimUntil |-> 0, reported |-> FALSE, delivered |-> FALSE]

Init ==
  /\ msg = [s \in Scopes |-> [m \in Messages |-> Absent]]
  /\ effectCount = [s \in Scopes |-> [m \in Messages |-> 0]]
  /\ clock = 0

TypeOK ==
  /\ clock \in 0..MaxClock
  /\ msg \in [Scopes -> [Messages -> [state : States, attempts : 0..MaxAttempts,
       dueAt : 0..MaxClock + RetryDelay * MaxAttempts, claimGen : 0..MaxGen,
       claimWorker : (Workers \cup {"none"}), claimUntil : 0..MaxClock + Lease,
       reported : BOOLEAN, delivered : BOOLEAN]]]
  /\ effectCount \in [Scopes -> [Messages -> 0..1]]

Enqueue(s, m) ==
  /\ msg[s][m].state = "absent"
  /\ msg' = [msg EXCEPT ![s][m] = [Absent EXCEPT !.state = "pending", !.dueAt = clock]]
  /\ UNCHANGED <<effectCount, clock>>

(* Only fresh pending work is claimed. An expired claimed record is expired by Expire. *)
Claim(w, s, m) ==
  /\ msg[s][m].state = "pending"
  /\ msg[s][m].dueAt <= clock
  /\ msg[s][m].attempts < MaxAttempts
  /\ msg[s][m].claimGen < MaxGen
  /\ LET cur == msg[s][m]
         next == [cur EXCEPT !.state = "claimed", !.attempts = cur.attempts + 1,
                  !.claimGen = cur.claimGen + 1, !.claimWorker = w,
                  !.claimUntil = clock + Lease]
     IN msg' = [msg EXCEPT ![s][m] = next]
  /\ UNCHANGED <<effectCount, clock>>

(* The transport call that can produce the external effect. It deliberately does not write sent. *)
SendExternal(w, s, m) ==
  /\ msg[s][m].state = "claimed"
  /\ msg[s][m].claimWorker = w
  /\ msg[s][m].claimUntil > clock
  /\ ~msg[s][m].delivered
  /\ msg' = [msg EXCEPT ![s][m].delivered = TRUE]
  /\ effectCount' = [effectCount EXCEPT ![s][m] = effectCount[s][m] + 1]
  /\ UNCHANGED clock

RecordSent(w, s, m) ==
  /\ msg[s][m].state = "claimed"
  /\ msg[s][m].claimWorker = w
  /\ msg[s][m].claimUntil > clock
  /\ msg[s][m].delivered
  /\ msg' = [msg EXCEPT ![s][m] = [msg[s][m] EXCEPT !.state = "sent", !.claimUntil = 0]]
  /\ UNCHANGED <<effectCount, clock>>

RecordUnknown(w, s, m) ==
  /\ msg[s][m].state = "claimed"
  /\ msg[s][m].claimWorker = w
  /\ msg[s][m].claimUntil > clock
  /\ msg[s][m].delivered
  /\ msg' = [msg EXCEPT ![s][m] = [msg[s][m] EXCEPT !.state = "unconfirmed", !.claimUntil = 0]]
  /\ UNCHANGED <<effectCount, clock>>

(* A transport-level failure before the receiver accepted: no external effect. *)
RecordFailed(w, s, m, retryable) ==
  /\ msg[s][m].state = "claimed"
  /\ msg[s][m].claimWorker = w
  /\ msg[s][m].claimUntil > clock
  /\ ~msg[s][m].delivered
  /\ msg' = [msg EXCEPT ![s][m] =
       [msg[s][m] EXCEPT
         !.state = IF retryable /\ msg[s][m].attempts < MaxAttempts THEN "pending" ELSE "failed",
         !.dueAt = IF retryable /\ msg[s][m].attempts < MaxAttempts
                   THEN clock + RetryDelay * msg[s][m].attempts ELSE msg[s][m].dueAt,
         !.claimUntil = 0]]
  /\ UNCHANGED <<effectCount, clock>>

(* Expiry is not a claim. A delivered or possibly-delivered message becomes unconfirmed. *)
Expire(s, m) ==
  /\ msg[s][m].state = "claimed"
  /\ msg[s][m].claimUntil <= clock
  /\ msg' = [msg EXCEPT ![s][m] =
       [msg[s][m] EXCEPT !.state = "unconfirmed", !.claimUntil = 0]]
  /\ UNCHANGED <<effectCount, clock>>

(* Process death while the claim is held: the durable outcome is unknown, never a resend. *)
Crash(s, m) ==
  /\ msg[s][m].state = "claimed"
  /\ msg' = [msg EXCEPT ![s][m] =
       [msg[s][m] EXCEPT !.state = "unconfirmed", !.claimUntil = 0]]
  /\ UNCHANGED <<effectCount, clock>>

ReconcileSent(s, m) ==
  /\ msg[s][m].state = "unconfirmed"
  /\ msg[s][m].delivered
  /\ msg' = [msg EXCEPT ![s][m].state = "sent"]
  /\ UNCHANGED <<effectCount, clock>>

ReconcileFailed(s, m) ==
  /\ msg[s][m].state = "unconfirmed"
  /\ ~msg[s][m].delivered
  /\ msg' = [msg EXCEPT ![s][m].state = "failed"]
  /\ UNCHANGED <<effectCount, clock>>

Report(s, m) ==
  /\ msg[s][m].state = "sent"
  /\ ~msg[s][m].reported
  /\ msg' = [msg EXCEPT ![s][m].reported = TRUE]
  /\ UNCHANGED <<effectCount, clock>>

Tick ==
  /\ clock < MaxClock
  /\ clock' = clock + 1
  /\ UNCHANGED <<msg, effectCount>>

Idle == UNCHANGED vars

Next ==
  \/ \E s \in Scopes, m \in Messages: Enqueue(s, m)
  \/ \E w \in Workers, s \in Scopes, m \in Messages: Claim(w, s, m)
  \/ \E w \in Workers, s \in Scopes, m \in Messages: SendExternal(w, s, m)
  \/ \E w \in Workers, s \in Scopes, m \in Messages: RecordSent(w, s, m)
  \/ \E w \in Workers, s \in Scopes, m \in Messages: RecordUnknown(w, s, m)
  \/ \E w \in Workers, s \in Scopes, m \in Messages, r \in BOOLEAN: RecordFailed(w, s, m, r)
  \/ \E s \in Scopes, m \in Messages: Expire(s, m)
  \/ \E s \in Scopes, m \in Messages: Crash(s, m)
  \/ \E s \in Scopes, m \in Messages: ReconcileSent(s, m)
  \/ \E s \in Scopes, m \in Messages: ReconcileFailed(s, m)
  \/ \E s \in Scopes, m \in Messages: Report(s, m)
  \/ Tick
  \/ Idle

Spec == Init /\ [][Next]_vars

(* The external receiver sees at most one logical send. *)
OneEffect ==
  \A s \in Scopes, m \in Messages: effectCount[s][m] <= 1

ReportedOnlySent ==
  \A s \in Scopes, m \in Messages:
    msg[s][m].reported => msg[s][m].state = "sent"

SettledNoLease ==
  \A s \in Scopes, m \in Messages:
    msg[s][m].state \in {"sent", "failed", "unconfirmed"} =>
      msg[s][m].claimUntil = 0

ClaimShape ==
  \A s \in Scopes, m \in Messages:
    msg[s][m].state = "claimed" =>
      /\ msg[s][m].claimWorker /= "none"
      /\ msg[s][m].claimGen > 0
      /\ msg[s][m].claimUntil > 0

AttemptsBound ==
  \A s \in Scopes, m \in Messages: msg[s][m].attempts <= MaxAttempts

SentHasEffect ==
  \A s \in Scopes, m \in Messages:
    msg[s][m].state = "sent" => effectCount[s][m] = 1

(* A message with a possible external effect never returns to a sendable pending state. *)
UnconfirmedNoResend ==
  \A s \in Scopes, m \in Messages:
    msg[s][m].state = "unconfirmed" => msg[s][m].claimUntil = 0

CheckClock == clock <= MaxClock

=============================================================================
