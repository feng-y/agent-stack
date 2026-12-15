---- MODULE RunReleaseExpired ----
(* Negative control: an expired Run claim can still settle. *)
EXTENDS Naturals
VARIABLES state, claimUntil, settledAt, clock
vars == <<state, claimUntil, settledAt, clock>>
Init == state = "running" /\ claimUntil = 1 /\ settledAt = 0 /\ clock = 0
Tick == /\ clock < 3 /\ clock' = clock + 1 /\ UNCHANGED <<state, claimUntil, settledAt>>
Release == /\ state = "running" /\ state' = "completed" /\ settledAt' = clock
           /\ UNCHANGED <<claimUntil, clock>>
Idle == UNCHANGED vars
Next == Release \/ Tick \/ Idle
Spec == Init /\ [][Next]_vars
SettledLive == state /= "completed" \/ settledAt <= claimUntil
====
