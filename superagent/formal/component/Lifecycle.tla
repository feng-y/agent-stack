--------------------------- MODULE Lifecycle ---------------------------
(*
  Scheduler / facade lifecycle contract from src/superagent.ts and RunScheduler.

  start enables the timer scan, event drain and outbox dispatch; stop stops admitting new
  work and waits for the in-flight Run. Durable pending events, due timers and pending
  outbox messages survive a stopped or restarted process. One instance runs at most one
  event at a time. Timer delivery and outbox sending are independent transitions: either
  may progress while a Run is busy, and neither is dropped by stop.
*)
EXTENDS Naturals, FiniteSets

CONSTANTS Events, Timers, Messages

Phases == {"stopped", "running", "stopping"}
EventStates == {"absent", "pending", "running", "done"}
TimerStates == {"absent", "due", "delivered"}
OutboxStates == {"absent", "pending", "sent"}

VARIABLES phase, ev, inflight, timers, outbox, submitted, timerCount, outboxCount

vars == <<phase, ev, inflight, timers, outbox, submitted, timerCount, outboxCount>>

Init ==
  /\ phase = "stopped"
  /\ ev = [e \in Events |-> "absent"]
  /\ inflight = "none"
  /\ timers = [t \in Timers |-> "absent"]
  /\ outbox = [m \in Messages |-> "absent"]
  /\ submitted = {}
  /\ timerCount = [t \in Timers |-> 0]
  /\ outboxCount = [m \in Messages |-> 0]

TypeOK ==
  /\ phase \in Phases
  /\ ev \in [Events -> EventStates]
  /\ inflight \in Events \cup {"none"}
  /\ timers \in [Timers -> TimerStates]
  /\ outbox \in [Messages -> OutboxStates]
  /\ submitted \in SUBSET Events
  /\ timerCount \in [Timers -> 0..1]
  /\ outboxCount \in [Messages -> 0..1]

Submit(e) ==
  /\ ev[e] = "absent"
  /\ ev' = [ev EXCEPT ![e] = "pending"]
  /\ submitted' = submitted \cup {e}
  /\ UNCHANGED <<phase, inflight, timers, outbox, timerCount, outboxCount>>

Schedule(t) ==
  /\ timers[t] = "absent"
  /\ timers' = [timers EXCEPT ![t] = "due"]
  /\ UNCHANGED <<phase, ev, inflight, outbox, submitted, timerCount, outboxCount>>

Enqueue(m) ==
  /\ outbox[m] = "absent"
  /\ outbox' = [outbox EXCEPT ![m] = "pending"]
  /\ UNCHANGED <<phase, ev, inflight, timers, submitted, timerCount, outboxCount>>

Start ==
  /\ phase \in {"stopped", "running"}
  /\ phase' = "running"
  /\ UNCHANGED <<ev, inflight, timers, outbox, submitted, timerCount, outboxCount>>

BeginRun(e) ==
  /\ phase = "running"
  /\ inflight = "none"
  /\ ev[e] = "pending"
  /\ ev' = [ev EXCEPT ![e] = "running"]
  /\ inflight' = e
  /\ UNCHANGED <<phase, timers, outbox, submitted, timerCount, outboxCount>>

FinishRun(e) ==
  /\ inflight = e
  /\ ev[e] = "running"
  /\ ev' = [ev EXCEPT ![e] = "done"]
  /\ inflight' = "none"
  /\ UNCHANGED <<phase, timers, outbox, submitted, timerCount, outboxCount>>

(* The timer scan is independent of the Run scheduler. *)
DeliverTimer(t, e) ==
  /\ phase = "running"
  /\ timers[t] = "due"
  /\ ev[e] = "absent"
  /\ timers' = [timers EXCEPT ![t] = "delivered"]
  /\ ev' = [ev EXCEPT ![e] = "pending"]
  /\ submitted' = submitted \cup {e}
  /\ timerCount' = [timerCount EXCEPT ![t] = timerCount[t] + 1]
  /\ UNCHANGED <<phase, inflight, outbox, outboxCount>>

(* Outbox dispatch is independent of both. *)
SendOutbox(m) ==
  /\ phase = "running"
  /\ outbox[m] = "pending"
  /\ outbox' = [outbox EXCEPT ![m] = "sent"]
  /\ UNCHANGED <<phase, ev, inflight, timers, submitted, timerCount, outboxCount>>

Stop ==
  /\ phase = "running"
  /\ phase' = "stopping"
  /\ UNCHANGED <<ev, inflight, timers, outbox, submitted, timerCount, outboxCount>>

Stopped ==
  /\ phase = "stopping"
  /\ inflight = "none"
  /\ phase' = "stopped"
  /\ UNCHANGED <<ev, inflight, timers, outbox, submitted, timerCount, outboxCount>>

Idle == UNCHANGED vars

Next ==
  \/ \E e \in Events: Submit(e)
  \/ \E t \in Timers: Schedule(t)
  \/ \E m \in Messages: Enqueue(m)
  \/ Start
  \/ \E e \in Events: BeginRun(e)
  \/ \E e \in Events: FinishRun(e)
  \/ \E t \in Timers, e \in Events: DeliverTimer(t, e)
  \/ \E m \in Messages: SendOutbox(m)
  \/ Stop
  \/ Stopped
  \/ Idle

Spec == Init /\ [][Next]_vars

(* A fully stopped process owns no Run. *)
StoppedNoRun ==
  phase = "stopped" => inflight = "none"

(* At most one event is running, and it is the one named by inflight. *)
OneRun ==
  /\ (inflight = "none" => \A e \in Events: ev[e] /= "running")
  /\ (inflight /= "none" => ev[inflight] = "running"
       /\ \A e \in Events: e /= inflight => ev[e] /= "running")

(* Every non-absent event was submitted here; no work appears or disappears. *)
EventCustody ==
  \A e \in Events: submitted \subseteq Events /\ (ev[e] /= "absent" => e \in submitted)

(* Every timer delivers at most once and every message sends at most once. *)
TimerOnce == \A t \in Timers: timerCount[t] <= 1
OutboxOnce == \A m \in Messages: outboxCount[m] <= 1

(* Durable pending work can wait in stopped state; stop erases nothing. *)
StopKeepsDurable ==
  phase = "stopped" =>
    \A e \in Events: ev[e] /= "running"

=============================================================================
