---- MODULE TimerDouble ----
(* Negative control: deliver without advancing/deleting the timer. *)
EXTENDS Naturals
VARIABLES due, effects
vars == <<due, effects>>
Init == due = TRUE /\ effects = 0
Deliver == /\ due /\ effects' = effects + 1 /\ UNCHANGED due
Idle == UNCHANGED vars
Next == Deliver \/ Idle
Spec == Init /\ [][Next]_vars
OccurrenceOnce == effects <= 1
====
