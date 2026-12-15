--------------------------- MODULE TimerStore ---------------------------
(*
  Timer / occurrence contract from src/timer-delivery.ts.

  Delivery is one atomic step: append the occurrence for the timer's current dueAt, then
  advance a periodic timer past clock or delete a one-shot. Paused timers deliver nothing.
  Re-putting a schedule keeps its pause state. `occurrence` counts completed logical
  deliveries so a re-put of the same dueAt cannot produce a second external occurrence
  (EventLog's stable id is the second line of defence).
*)
EXTENDS Naturals, FiniteSets

CONSTANTS Scopes, Schedules, Step, MaxClock, DueMax, MaxMissed

Due == 0..DueMax
Steps == {0, Step}

VARIABLES timers, occurrence, stamp, lastAdvance, clock

vars == <<timers, occurrence, stamp, lastAdvance, clock>>

Absent == [present |-> FALSE, due |-> 0, step |-> 0, paused |-> FALSE, missed |-> 0]

Init ==
  /\ timers = [s \in Scopes |-> [id \in Schedules |-> Absent]]
  /\ occurrence = [s \in Scopes |-> [id \in Schedules |-> [d \in Due |-> 0]]]
  /\ stamp = [s \in Scopes |-> [id \in Schedules |-> [d \in Due |-> 0]]]
  /\ lastAdvance = [s \in Scopes |-> [id \in Schedules |-> 0]]
  /\ clock = 0

TypeOK ==
  /\ clock \in 0..MaxClock
  /\ timers \in [Scopes -> [Schedules -> [present : BOOLEAN, due : Due, step : Steps,
       paused : BOOLEAN, missed : 0..MaxMissed]]]
  /\ occurrence \in [Scopes -> [Schedules -> [Due -> 0..1]]]
  /\ stamp \in [Scopes -> [Schedules -> [Due -> 0..MaxClock]]]
  /\ lastAdvance \in [Scopes -> [Schedules -> 0..DueMax]]

Put(s, id, due, step) ==
  /\ due \in Due
  /\ step \in Steps
  /\ timers' = [timers EXCEPT ![s][id] =
       [present |-> TRUE, due |-> due, step |-> step,
        paused |-> timers[s][id].paused, missed |-> 0]]
  /\ UNCHANGED <<occurrence, stamp, lastAdvance, clock>>

Pause(s, id) ==
  /\ timers[s][id].present
  /\ timers' = [timers EXCEPT ![s][id].paused = TRUE]
  /\ UNCHANGED <<occurrence, stamp, lastAdvance, clock>>

Resume(s, id) ==
  /\ timers[s][id].present
  /\ timers' = [timers EXCEPT ![s][id].paused = FALSE]
  /\ UNCHANGED <<occurrence, stamp, lastAdvance, clock>>

Cancel(s, id) ==
  /\ timers[s][id].present
  /\ timers' = [timers EXCEPT ![s][id] = Absent]
  /\ UNCHANGED <<occurrence, stamp, lastAdvance, clock>>

Deliver(s, id) ==
  LET t == timers[s][id]
      missed == IF t.step > 0 THEN (clock - t.due) \div t.step ELSE IF clock > t.due THEN 1 ELSE 0
      nextDue == t.due + ((clock - t.due) \div t.step + 1) * t.step
  IN /\ t.present
     /\ ~t.paused
     /\ t.due <= clock
     /\ timers' = [timers EXCEPT ![s][id] =
          IF t.step > 0
          THEN [present |-> TRUE, due |-> nextDue, step |-> t.step, paused |-> FALSE,
                missed |-> IF missed > MaxMissed THEN MaxMissed ELSE missed]
          ELSE Absent]
     /\ occurrence' = [occurrence EXCEPT ![s][id][t.due] =
          IF occurrence[s][id][t.due] = 0 THEN 1 ELSE occurrence[s][id][t.due]]
     /\ stamp' = [stamp EXCEPT ![s][id][t.due] =
          IF occurrence[s][id][t.due] = 0 THEN clock ELSE stamp[s][id][t.due]]
     /\ lastAdvance' = [lastAdvance EXCEPT ![s][id] = IF t.step > 0 THEN nextDue ELSE 0]
     /\ UNCHANGED clock

Tick ==
  /\ clock < MaxClock
  /\ clock' = clock + 1
  /\ UNCHANGED <<timers, occurrence, stamp, lastAdvance>>

Idle == UNCHANGED vars

Next ==
  \/ \E s \in Scopes, id \in Schedules, d \in Due, st \in Steps: Put(s, id, d, st)
  \/ \E s \in Scopes, id \in Schedules: Pause(s, id)
  \/ \E s \in Scopes, id \in Schedules: Resume(s, id)
  \/ \E s \in Scopes, id \in Schedules: Cancel(s, id)
  \/ \E s \in Scopes, id \in Schedules: Deliver(s, id)
  \/ Tick
  \/ Idle

Spec == Init /\ [][Next]_vars

(* A logical due instant has at most one external occurrence. *)
OccurrenceOnce ==
  \A s \in Scopes, id \in Schedules, d \in Due: occurrence[s][id][d] <= 1

(* Every counted occurrence was due when it fired. *)
DeliveredWasDue ==
  \A s \in Scopes, id \in Schedules, d \in Due:
    occurrence[s][id][d] = 1 => stamp[s][id][d] >= d /\ stamp[s][id][d] <= MaxClock

(* A coalesced periodic delivery kept the due it computed at that delivery. *)
PeriodicAdvanced ==
  \A s \in Scopes, id \in Schedules:
    timers[s][id].present /\ timers[s][id].missed > 0 =>
      timers[s][id].due >= lastAdvance[s][id]

(* A cancelled or one-shot-consumed timer is absent; no future occurrence can name it. *)
CancelledAbsent ==
  \A s \in Scopes, id \in Schedules:
    ~timers[s][id].present => timers[s][id] = Absent

ClockBounded == clock <= MaxClock

=============================================================================
